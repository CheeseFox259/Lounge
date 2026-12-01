import type { CodexRunBinding } from "./codex/types.ts";
import { randomUUID } from "node:crypto";
import { join } from "node:path";
import type {
  Dispatch, DispatchAuthority, DispatchContinuation, DispatchHistory, DispatchProposal, PiRunBinding,
} from "./dispatch-protocol.ts";
import type { WorkCheck, WorkEvidence } from "./orchestration-protocol.ts";
import type { DispatchStore } from "./dispatch-store.ts";
import {
  createDispatchWorktree, gitDiagnostic, inspectDispatchTarget, inspectWorkEvidence, privateRunDirectory, verifyDispatchWorktree,
} from "./dispatch-worktree.ts";
import { TaskError, taskId, type Project } from "./task-protocol.ts";

export type DispatchObservation =
  | { type: "session"; binding: PiRunBinding }
  | { type: "output"; text: string; replace?: boolean }
  | { type: "codex"; binding: CodexRunBinding }
  | { type: "report"; outcome: "complete" | "blocked"; summary: string }
  | { type: "check"; check: WorkCheck }
  | { type: "stopped"; evidence: NonNullable<Dispatch["stopEvidence"]> };

export class DispatchRunError extends Error {
  readonly state: "unknown" | "interrupted" | "failed";

  constructor(state: DispatchRunError["state"], message: string) {
    super(message);
    this.state = state;
  }
}

export type DispatchAdapter = {
  validate(): Promise<void>;
  tools(operations: string[]): string[];
  history?(dispatch: Dispatch, directory: string, signal: AbortSignal, cursor?: string): Promise<DispatchHistory>;
  run(dispatch: Dispatch, directory: string, observe: (event: DispatchObservation) => void, signal: AbortSignal,
    continuation?: DispatchContinuation): Promise<void>;
};

type Options = {
  state: string;
  store: DispatchStore;
  adapters: ReadonlyMap<string, DispatchAdapter>;
  authority: (scope: string, role: string, project: string, harness: string, taskId: string) => Promise<DispatchAuthority>;
  resultRecorded: (taskId: string, projectId: string) => void;
  repository: (taskId: string, project?: string) => Project;
};

function text(value: unknown, label: string, max: number): string {
  if (typeof value !== "string" || !value.trim() || value.includes("\0") || Buffer.byteLength(value) > max) {
    throw new TaskError(2, `${label} must contain text and be at most ${max} bytes`);
  }
  return value;
}

export class DispatchService {
  readonly #options: Options;
  readonly #decisions = new Map<string, Promise<{ dispatch: Dispatch; receipt: NonNullable<Dispatch["receipt"]> }>>();
  readonly #stop = new AbortController();
  readonly #runs = new Set<Promise<void>>();

  constructor(options: Options) {
    this.#options = options;
  }

  async request(method: string, params: Record<string, unknown>, signal?: AbortSignal): Promise<unknown> {
    const task = taskId(method === "dispatch.continue" ? params.taskId : params.id);
    const store = this.#options.store;
    if (method === "dispatch.propose") {
      const project = this.#options.repository(task,
        params.project === undefined ? undefined : text(params.project, "Repository", 128));
      const id = randomUUID();
      const scope = text(params.scope, "Approved scope", 128);
      const role = text(params.role, "Role", 200);
      const instructions = text(params.instructions, "Instructions", 65_536);
      const ref = text(params.ref ?? "HEAD", "Git starting point", 255);
      const harness = text(params.harness ?? "pi", "Harness", 64);
      const retryOf = params.retryOf === undefined ? undefined : taskId(params.retryOf);
      const adapter = this.#adapter(harness);
      await adapter.validate();
      const authority = await this.#options.authority(scope, role, project.id, harness, task);
      const worktree = join(this.#options.state, "dispatch", id, "checkout");
      const target = await inspectDispatchTarget(authority.project, ref, worktree);
      const proposal: DispatchProposal = { taskId: task, harness, role, instructions, target, authority,
        tools: adapter.tools(authority.operations), ...(retryOf && { retryOf }) };
      store.checkRetry(proposal);
      if (this.#stop.signal.aborted) throw new TaskError(3, "Lounge daemon is stopping");
      signal?.throwIfAborted();
      return { dispatch: store.propose(id, proposal) };
    }
    this.#options.repository(task);
    if (method === "dispatch.list") return { dispatches: store.list(task) };
    const id = taskId(method === "dispatch.continue" ? params.dispatchId : params.dispatch);
    if (method === "dispatch.show") return store.show(task, id);
    if (method === "dispatch.history") {
      const { dispatch } = store.show(task, id);
      const cursor = params.cursor === undefined ? undefined : text(params.cursor, "History cursor", 4096);
      return this.#history(dispatch, cursor);
    }
    if (method === "dispatch.continue") return this.continueRun(store.show(task, id).dispatch, params);
    if (method !== "dispatch.decide") throw new TaskError(2, "Unknown dispatch request");

    const { dispatch } = store.show(task, id);
    const decision = params.decision;
    if (decision !== "approve" && decision !== "deny") throw new TaskError(2, "Choose approve or deny");
    if (params.digest !== dispatch.digest) throw new TaskError(4, "Decision must match the displayed dispatch digest");
    const existing = this.#decisions.get(id);
    if (existing) {
      const prior = await existing;
      if (prior.receipt.decision !== decision) throw new TaskError(4, `Dispatch is already ${prior.dispatch.state}`);
      return prior;
    }
    if (dispatch.receipt?.decision === decision) return { dispatch, receipt: dispatch.receipt };
    if (dispatch.state !== "pending") throw new TaskError(4, `Dispatch is already ${dispatch.state}`);

    const approval = this.#decide(dispatch, decision);
    this.#decisions.set(id, approval);
    try {
      return await approval;
    } finally {
      this.#decisions.delete(id);
    }
  }

  #adapter(harness: string): DispatchAdapter {
    const adapter = this.#options.adapters.get(harness);
    if (!adapter) throw new TaskError(3, `No managed dispatch adapter for ${harness}`);
    return adapter;
  }

  async #check(dispatch: Dispatch, requireVacant = true): Promise<void> {
    if (requireVacant) this.#options.store.checkRetry(dispatch);
    const project = await this.#checkAuthority(dispatch);
    const target = await inspectDispatchTarget(project, dispatch.target.ref, dispatch.target.worktree, requireVacant);
    if (JSON.stringify(target) !== JSON.stringify(dispatch.target)) throw new Error("Git starting point changed");
  }

  async #checkAuthority(dispatch: Dispatch): Promise<Project> {
    const { repository, authority } = this.#options;
    const project = repository(dispatch.taskId, dispatch.target.project.id);
    const current = await authority(dispatch.authority.scope, dispatch.role, project.id, dispatch.harness, dispatch.taskId);
    const adapter = this.#adapter(dispatch.harness);
    await adapter.validate();
    if (JSON.stringify(current) !== JSON.stringify(dispatch.authority)
        || JSON.stringify(adapter.tools(current.operations)) !== JSON.stringify(dispatch.tools)) {
      throw new Error("Repository, role, Preset or permission evidence changed");
    }
    return current.project;
  }

  async #checkWorktree(dispatch: Dispatch): Promise<void> {
    const identity = await verifyDispatchWorktree(dispatch.target);
    if (JSON.stringify(identity) !== JSON.stringify(dispatch.worktreeIdentity)) {
      throw new Error("The original dispatch worktree identity is missing or changed");
    }
  }

  async #continuationBlock(dispatch: Dispatch, history: DispatchHistory): Promise<string | undefined> {
    if (dispatch.receipt?.decision !== "approve") return "This dispatch has no approved run";
    if (dispatch.state === "running") return "This run is already active";
    if (history.continueBlocked) return history.continueBlocked;
    if (history.diagnostic) return `Read-only history. ${history.diagnostic}`;
    try {
      await this.#checkWorktree(dispatch);
    } catch (error) {
      return gitDiagnostic(error);
    }
    try {
      await this.#checkAuthority(dispatch);
    } catch (error) {
      return `Original authorization is no longer valid. ${gitDiagnostic(error)}`;
    }
    if (dispatch.stopEvidence === "tool-processes-unconfirmed") return "Old Shell processes could not be confirmed stopped";
    if (dispatch.stopEvidence !== "confirmed") return "The old run and its tool processes could not be confirmed stopped";
  }

  async #nativeHistory(dispatch: Dispatch, cursor?: string): Promise<DispatchHistory> {
    const adapter = this.#adapter(dispatch.harness);
    if (!adapter.history) return { entries: [], diagnostic: "This Harness has no managed native history" };
    try {
      await adapter.validate();
      return await adapter.history(dispatch, this.#directory(dispatch), this.#stop.signal, cursor);
    } catch (error) {
      return { entries: [], diagnostic: gitDiagnostic(error) };
    }
  }

  async #history(dispatch: Dispatch, cursor?: string): Promise<DispatchHistory> {
    const history = await this.#nativeHistory(dispatch, cursor);
    const continueBlocked = cursor === undefined ? await this.#continuationBlock(dispatch, history) : undefined;
    return { ...history, ...(continueBlocked && { continueBlocked }) };
  }

  async continueRun(dispatch: Dispatch, params: Record<string, unknown>,
    repair?: { sequence: number; verifyCheckout: () => Promise<void> }) {
    if (taskId(params.runId) !== dispatch.receipt?.runId) throw new TaskError(4, "Continue must match the approved run ID");
    const requestId = taskId(params.requestId);
    const message = params.message === undefined ? undefined : text(params.message, "New message", 65_536);
    const store = this.#options.store;
    const readPrior = () => {
      const prior = store.continuation(dispatch, requestId, message);
      if (prior && message !== undefined && prior.repairOf !== repair?.sequence) {
        throw new TaskError(4, "This continuation request ID is already bound to a different operation");
      }
      return prior;
    };
    const prior = readPrior();
    if (prior) return { accepted: false, receipt: prior };
    if (message === undefined) throw new TaskError(2, "Enter a new message to continue this run");
    if (dispatch.state === "running") throw new TaskError(4, "This run is already active");
    const history = await this.#history(dispatch);
    if (this.#stop.signal.aborted) throw new TaskError(3, "Lounge daemon is stopping");
    const retry = readPrior();
    if (retry) return { accepted: false, receipt: retry };
    if (history.continueBlocked) throw new TaskError(4, history.continueBlocked);
    if (repair) {
      await repair.verifyCheckout();
      if (this.#stop.signal.aborted) throw new TaskError(3, "Lounge daemon is stopping");
      const retry = readPrior();
      if (retry) return { accepted: false, receipt: retry };
    }
    const receipt = store.continue(dispatch, requestId, message, repair?.sequence);
    const updated = store.show(dispatch.taskId, dispatch.id).dispatch;
    this.#launch(updated, { instructions: message, clientMessageId: receipt.clientMessageId });
    return { accepted: true, receipt };
  }

  async #decide(dispatch: Dispatch, decision: "approve" | "deny") {
    const { store } = this.#options;
    if (decision === "approve") {
      try {
        await this.#check(dispatch);
      } catch (error) {
        if (this.#stop.signal.aborted) throw new TaskError(3, "Lounge daemon is stopping");
        const diagnostic = `Dispatch changed since review. Propose it again. ${gitDiagnostic(error)}`;
        store.stale(dispatch.taskId, dispatch.id, diagnostic);
        throw new TaskError(4, diagnostic);
      }
    }
    if (this.#stop.signal.aborted) throw new TaskError(3, "Lounge daemon is stopping");
    const updated = store.decide(dispatch, decision);
    if (updated.state === "running") this.#launch(updated);
    return { dispatch: updated, receipt: updated.receipt! };
  }

  #directory(dispatch: Dispatch): string {
    return join(this.#options.state, "dispatch", dispatch.id);
  }

  #launch(dispatch: Dispatch, continuation?: DispatchContinuation): void {
    const run = this.#run(dispatch, continuation);
    this.#runs.add(run);
    void run.finally(() => this.#runs.delete(run));
  }

  async #run(dispatch: Dispatch, continuation?: DispatchContinuation): Promise<void> {
    const directory = this.#directory(dispatch);
    const parent = join(this.#options.state, "dispatch");
    const store = this.#options.store;
    const evidence: WorkEvidence = { worktree: dispatch.target.worktree, baseCommit: dispatch.target.commit, checks: [] };
    let finalReport: Extract<DispatchObservation, { type: "report" }> | undefined;
    let diagnostic: string | undefined;
    let failure: DispatchRunError["state"] | undefined;
    let checkoutReady = false;
    try {
      await privateRunDirectory(parent, true);
      await privateRunDirectory(directory, Boolean(continuation));
      if (this.#stop.signal.aborted) return;
      if (continuation) {
        await this.#checkWorktree(dispatch);
        checkoutReady = true;
        await this.#checkAuthority(dispatch);
      } else {
        await createDispatchWorktree(dispatch.target);
        checkoutReady = true;
        await this.#check(dispatch, false);
        store.observe(dispatch, { worktreeIdentity: await verifyDispatchWorktree(dispatch.target) });
      }
      if (this.#stop.signal.aborted) return;
      const adapter = this.#adapter(dispatch.harness);
      await adapter.run(dispatch, directory, (event) => {
        if (event.type === "session") store.observe(dispatch, { sessionPath: event.binding.path, pi: event.binding });
        else if (event.type === "output") store.output(dispatch, event.text, event.replace);
        else if (event.type === "codex") store.observe(dispatch, { codex: event.binding });
        else if (event.type === "stopped") store.observe(dispatch, { stopEvidence: event.evidence });
        else if (event.type === "report") finalReport = { ...event, summary: event.summary.slice(0, 4_000) };
        else if (event.type === "check" && evidence.checks.length < 64) {
          evidence.checks.push({ ...event.check, command: event.check.command.slice(0, 2_000) });
        }
      }, this.#stop.signal, continuation);
    } catch (error) {
      diagnostic = gitDiagnostic(error);
      failure = error instanceof DispatchRunError ? error.state : "failed";
    }
    if (this.#stop.signal.aborted) return;
    if (checkoutReady) {
      try {
        evidence.git = await inspectWorkEvidence(dispatch.target);
      } catch (error) {
        evidence.gitDiagnostic = gitDiagnostic(error);
      }
    }
    if (this.#stop.signal.aborted) return;
    const output = store.show(dispatch.taskId, dispatch.id).output;
    const outcome = failure ?? finalReport?.outcome ?? "complete";
    const summary = (diagnostic ?? finalReport?.summary) || output.trim().slice(-4_000) || "Run completed.";
    const result = store.finish(dispatch, { outcome, summary, evidence, diagnostic });
    if (result) this.#options.resultRecorded(result.taskId, result.projectId);
  }

  async close(): Promise<void> {
    this.#stop.abort();
    await Promise.allSettled(this.#runs);
  }
}
