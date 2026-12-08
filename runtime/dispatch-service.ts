import type { CodexRunBinding } from "./codex/types.ts";
import { createHash, randomUUID } from "node:crypto";
import { join } from "node:path";
import { resolveEffectiveEnvironment, type SkillRoot } from "./context/effective-env.ts";
import type {
  Dispatch, DispatchAuthority, DispatchBootIdentity, DispatchContinuation, DispatchHandoff, DispatchHistory, DispatchProposal,
  HandoffSummary, HandoffTerminal, HandoffView, PiRunBinding, TerminalHandoffReview,
} from "./dispatch-protocol.ts";
import { harnessName } from "./dispatch-protocol.ts";
import { handoffInput, prepareHandoffBrief } from "./dispatch-handoff.ts";
import type { WorkCheck, WorkEvidence, WorkResult } from "./orchestration-protocol.ts";
import type { DispatchStore } from "./dispatch-store.ts";
import {
  createDispatchWorktree, gitDiagnostic, inspectDispatchTarget, inspectWorkEvidence, privateRunDirectory, verifyDispatchWorktree,
} from "./dispatch-worktree.ts";
import { TaskError, taskId, type Project } from "./task-protocol.ts";
import type { ToolInvocation } from "./task-tool-protocol.ts";
import type { TaskToolService } from "./task-tool-service.ts";
import { modelSelection } from "./lounge-models.ts";
import type { ModelCatalog } from "./model-protocol.ts";

export type DispatchObservation =
  | { type: "session"; binding: PiRunBinding }
  | { type: "output"; text: string; replace?: boolean }
  | { type: "codex"; binding: CodexRunBinding }
  | { type: "codex-boot"; identity: DispatchBootIdentity }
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

export type DispatchToolInvocation = (name: string, callId: string, input: unknown) => Promise<ToolInvocation>;

export type DispatchAdapter = {
  validate(): Promise<void>;
  models(): Promise<ModelCatalog>;
  modelRevision(model: string): Promise<string | undefined>;
  tools(operations: string[]): string[];
  history?(dispatch: Dispatch, directory: string, signal: AbortSignal, cursor?: string): Promise<DispatchHistory>;
  run(dispatch: Dispatch, directory: string, observe: (event: DispatchObservation) => void, signal: AbortSignal,
    continuation?: DispatchContinuation, invokeTool?: DispatchToolInvocation): Promise<void>;
};

type Options = {
  state: string;
  store: DispatchStore;
  adapters: ReadonlyMap<string, DispatchAdapter>;
  authority: (scope: string, role: string, project: string, harness: string, taskId: string) => Promise<DispatchAuthority>;
  resultRecorded: (taskId: string, projectId: string) => void;
  repository: (taskId: string, project?: string) => Project;
  onResult?: (result: WorkResult) => void;
  validateHandoff: (path: string) => Promise<HandoffSummary>;
  reviewTerminal: (handoff: DispatchHandoff, prompt: string) => Promise<TerminalHandoffReview>;
  launchTerminal: (handoff: DispatchHandoff) => Promise<HandoffTerminal>;
  taskTools: () => Pick<TaskToolService, "dispatchRevisions" | "invoke">;
  shouldAutoApprove?: (taskId: string, authority: DispatchAuthority) => boolean;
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
  readonly #active = new Map<string, AbortController>();
  readonly #terminalOperations = new Set<string>();

  constructor(options: Options) {
    this.#options = options;
  }

  async request(method: string, params: Record<string, unknown>, signal?: AbortSignal,
    recordProposal?: (dispatch: Dispatch) => void): Promise<unknown> {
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
      const toolRevisions = this.#options.taskTools().dispatchRevisions(task, params.toolRevisions);
      if (toolRevisions.length && harness !== "pi") throw new TaskError(4, "Task tool sharing is available for Pi dispatches");
      const adapter = this.#adapter(harness);
      await adapter.validate();
      const authority = await this.#options.authority(scope, role, project.id, harness, task);
      const model = params.model === undefined
        ? retryOf ? store.show(task, retryOf).dispatch.model : undefined : modelSelection(params.model);
      const modelRevision = model === undefined ? undefined : await adapter.modelRevision(model);
      const concurrent = store.list(task).some((entry) => entry.target.project.id === project.id
        && ["pending", "running"].includes(entry.state));
      const executionMode = params.executionMode === "in-place" && !retryOf && !concurrent ? "in-place" : "worktree";
      const worktree = executionMode === "in-place"
        ? authority.project.path : join(this.#options.state, "dispatch", id, "checkout");
      const target = await inspectDispatchTarget(authority.project, ref, worktree, true, executionMode);
      const tools = [...adapter.tools(authority.operations), ...toolRevisions.map(({ agentName }) => agentName)];
      const skillRoots = Array.isArray(params.skillRoots) ? params.skillRoots as SkillRoot[] : [];
      const allowedSkillRoots = Array.isArray(params.allowedSkillRoots)
        ? params.allowedSkillRoots.filter((item): item is string => typeof item === "string")
        : [worktree];
      const effectiveEnv = resolveEffectiveEnvironment({
        harness,
        role,
        declaredTools: tools,
        allowedTools: tools,
        skillRoots,
        allowedSkillRoots,
        instructions: [authority.roleInstructions],
        loadSkillsIntoRuntime: harness === "pi",
      }).summary;
      const proposal: DispatchProposal = { taskId: task, harness, role, instructions, target, authority,
        tools,
        effectiveEnv,
        ...(skillRoots.length && { skillRoots }),
        ...(Array.isArray(params.allowedSkillRoots) && { allowedSkillRoots }),
        ...(toolRevisions.length && { toolRevisions }), ...(retryOf && { retryOf }),
        ...(model && { model }), ...(modelRevision && { modelRevision }) };
      store.checkRetry(proposal);
      if (this.#stop.signal.aborted) throw new TaskError(3, "Lounge daemon is stopping");
      signal?.throwIfAborted();
      const dispatch = store.propose(id, proposal, recordProposal);
      if (!retryOf && this.#options.shouldAutoApprove?.(task, authority)) {
        const approved = await this.#decide(dispatch, "approve");
        return { dispatch: approved.dispatch };
      }
      return { dispatch };
    }
    this.#options.repository(task);
    if (method === "dispatch.list") return { dispatches: store.list(task) };
    const id = taskId(method === "dispatch.continue" ? params.dispatchId : params.dispatch);
    if (method.startsWith("dispatch.handoff-")) return this.#handoff(method, store.show(task, id).dispatch, params);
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

  #handoffView(handoff: DispatchHandoff): HandoffView {
    const store = this.#options.store;
    const dispatch = handoff.dispatchId ? store.show(handoff.taskId, handoff.dispatchId).dispatch : undefined;
    const { dispatch: writer } = store.show(handoff.taskId, handoff.writerId);
    if (["waiting", "blocked"].includes(handoff.state) && writer.state !== "running" && writer.stopEvidence !== "confirmed") {
      return { handoff: { ...handoff, state: "blocked", diagnostic: writer.stopEvidence === "tool-processes-unconfirmed"
        ? "Old Shell processes could not be confirmed stopped" : "The old turn and its tools could not be confirmed stopped",
        recovery: writer.codexBoot
          ? `Restart this Mac to end the old processes for dispatch ${writer.id}, then reopen Lounge and preview again.`
          : `Inspect the original worktree and history for dispatch ${writer.id}. Cancel to release the handoff request.` } };
    }
    if (handoff.state === "transferred" && !handoff.target.terminal && ["failed", "interrupted", "unknown"].includes(writer.state)) {
      const canRetryTarget = writer.stopEvidence === "confirmed";
      return { handoff: { ...handoff, canRetryTarget, diagnostic: writer.diagnostic ?? `${harnessName(writer.harness)} run ${writer.state}`,
        recovery: canRetryTarget ? `Retry the ${harnessName(writer.harness)} dispatch with a new approval, or inspect its history`
          : `Inspect target history and worktree for dispatch ${writer.id}. Its process stop is unconfirmed.` }, dispatch };
    }
    if (handoff.state === "waiting" && writer.state !== "running") {
      if (handoff.target.terminal) return { handoff: { ...handoff, diagnostic: "原运行已停笔，可以预览终端接手。" } };
      return { handoff: { ...handoff, diagnostic: `${harnessName(writer.harness)} stopped. Preview the brief and review the ${harnessName(handoff.target.harness)} dispatch.` } };
    }
    return { handoff, ...(dispatch && { dispatch }) };
  }

  async #handoff(method: string, source: Dispatch, params: Record<string, unknown>): Promise<HandoffView> {
    const { store } = this.#options;
    const existing = store.handoff(source.taskId, source.id);
    if (method === "dispatch.handoff-show") return existing ? this.#handoffView(existing) : {};
    if (method === "dispatch.handoff-request") {
      if (source.receipt?.decision !== "approve" || (source.writeRevokedAt && !existing)) {
        throw new TaskError(4, "Choose an approved source run for handoff");
      }
      const terminal = params.terminal === true;
      const harness = (source.harness === "pi") === terminal ? "pi" : "codex";
      const recipient = harnessName(harness);
      const scope = text(params.scope, `Approved ${recipient} scope`, 128);
      const role = text(params.role, `${recipient} role`, 200);
      const handoff = store.startHandoff({ id: randomUUID(), taskId: source.taskId, projectId: source.target.project.id,
        sourceId: source.id, writerId: source.id, target: { harness, scope, role, ...(terminal && { terminal: true }) }, state: "waiting" });
      return this.#handoffView(handoff);
    }
    if (!existing) throw new TaskError(4, "Request a handoff first");
    if (method === "dispatch.handoff-cancel") {
      if (existing.state === "transferred" || existing.writerId !== source.id) {
        throw new TaskError(4, "Write authority already transferred to the recipient");
      }
      return this.#handoffView(store.updateHandoff(existing, { state: "cancelled", dispatchId: undefined,
        diagnostic: undefined, recovery: undefined }));
    }
    const { dispatch: writer } = store.show(source.taskId, existing.writerId);
    if (method === "dispatch.handoff-confirm") {
      return this.#terminalOperation(existing, () => this.#confirmTerminal(existing, writer, params.digest));
    }
    if (method === "dispatch.handoff-stop") {
      if (existing.state !== "waiting" || writer.state !== "running") return this.#handoffView(existing);
      const active = this.#active.get(writer.id);
      if (!active) throw new TaskError(4, "The daemon cannot verify control of this turn");
      if (existing.stopRequested) return this.#handoffView(existing);
      const updated = store.updateHandoff(existing, { stopRequested: true });
      active.abort(new Error("The user confirmed stopping this turn for handoff"));
      return this.#handoffView(updated);
    }
    if (method === "dispatch.handoff-retry") {
      if (existing.target.terminal || existing.state !== "transferred" || !["failed", "interrupted", "unknown"].includes(writer.state)
          || writer.stopEvidence !== "confirmed") throw new TaskError(4, "The target cannot be restarted safely");
      return this.#previewHandoff(store.updateHandoff(existing, { state: "waiting", dispatchId: undefined }), source, writer);
    }
    if (method !== "dispatch.handoff-preview") throw new TaskError(2, "Unknown handoff request");
    if (existing.state === "transferred" && existing.target.terminal && existing.terminalLaunch === "failed") {
      return this.#terminalOperation(existing, () => this.#previewTerminalRetry(existing));
    }
    if (existing.state === "waiting" || existing.state === "blocked" || (existing.state === "review" && existing.target.terminal)) {
      return this.#previewHandoff(existing, source, writer);
    }
    return this.#handoffView(existing);
  }

  async #terminalOperation(handoff: DispatchHandoff, operation: () => Promise<HandoffView>): Promise<HandoffView> {
    if (this.#terminalOperations.has(handoff.id)) throw new TaskError(4, "终端接手操作进行中，请刷新状态。");
    this.#terminalOperations.add(handoff.id);
    try {
      return await operation();
    } finally {
      this.#terminalOperations.delete(handoff.id);
    }
  }

  async #previewHandoff(handoff: DispatchHandoff, source: Dispatch, writer: Dispatch): Promise<HandoffView> {
    const { store, authority, state, validateHandoff } = this.#options;
    if (writer.state === "running" || writer.stopEvidence !== "confirmed") return this.#handoffView(handoff);
    const signal = this.#stop.signal;
    let brief = handoff.brief;
    let proposal: DispatchProposal;
    let recovery = `Check the original worktree and ${harnessName(source.harness)} history, then preview again`;
    try {
      await this.#checkWorktree(writer);
      if (!brief) {
        const run = source.receipt!.runId!;
        const result = store.results(source.taskId, run).find(({ id }) => id === (source.continuation?.clientMessageId ?? run));
        if (!result) throw new Error(`No settlement was saved for the ${harnessName(source.harness)} boundary`);
        brief = await prepareHandoffBrief(source, result, await this.#nativeHistory(source), state, validateHandoff);
      }
      const { scope, role, harness } = handoff.target;
      const recipientName = harnessName(harness);
      recovery = `Check the approved ${recipientName} scope and role, then preview again`;
      const recipient = await authority(scope, role, source.target.project.id, harness, source.taskId);
      if (!recipient.operations.includes("write")) throw new Error(`${recipientName} requires an approved write scope for takeover`);
      if (handoff.target.terminal) {
        const terminalId = handoff.terminalId ?? randomUUID().replaceAll("-", "");
        const terminalReview = await this.#options.reviewTerminal({ ...handoff, terminalId }, handoffInput(brief));
        signal.throwIfAborted();
        return this.#handoffView(store.updateHandoff(handoff, { state: "review", brief, diagnostic: undefined,
          recovery: undefined, terminalReview, terminalId,
          terminalEpoch: (writer.writeEpoch ?? 1) + 1 }));
      }
      const adapter = this.#adapter(harness);
      await adapter.validate();
      const handoffTools = adapter.tools(recipient.operations);
      const effectiveEnv = resolveEffectiveEnvironment({
        harness,
        role,
        declaredTools: handoffTools,
        allowedTools: handoffTools,
        skillRoots: [],
        allowedSkillRoots: [writer.target.worktree],
        instructions: [recipient.roleInstructions],
        loadSkillsIntoRuntime: harness === "pi",
      }).summary;
      proposal = { taskId: source.taskId, harness, role, instructions: handoffInput(brief),
        target: { ...writer.target, project: recipient.project }, authority: recipient, tools: handoffTools,
        effectiveEnv,
        handoffId: handoff.id, writeEpoch: (writer.writeEpoch ?? 1) + 1 };
    } catch (error) {
      if (signal.aborted) throw new TaskError(3, "Lounge daemon is stopping");
      const diagnostic = gitDiagnostic(error);
      if (handoff.state === "blocked" && handoff.diagnostic === diagnostic && handoff.recovery === recovery) return this.#handoffView(handoff);
      return this.#handoffView(store.updateHandoff(handoff, { state: "blocked", brief, diagnostic, recovery, terminalReview: undefined }));
    }
    if (signal.aborted) throw new TaskError(3, "Lounge daemon is stopping");
    return this.#handoffView(store.updateHandoff(handoff, { state: "review", brief, diagnostic: undefined,
      recovery: undefined }, proposal));
  }

  async #confirmTerminal(handoff: DispatchHandoff, writer: Dispatch, digest: unknown): Promise<HandoffView> {
    const { authority, reviewTerminal, launchTerminal, store } = this.#options;
    if (!handoff.target.terminal || !handoff.terminalReview || digest !== handoff.terminalReview.digest
        || (handoff.state !== "review" && handoff.state !== "transferred")) {
      throw new TaskError(4, "请先审阅当前终端接手方案并确认完整摘要。");
    }
    if (handoff.state === "review") {
      const { scope, role, harness } = handoff.target;
      await authority(scope, role, handoff.projectId, harness, handoff.taskId);
      await this.#checkWorktree(writer);
      const current = await reviewTerminal(handoff, handoff.terminalReview.prompt);
      if (current.digest !== digest) throw new TaskError(4, "终端接手摘要已变化，请重新预览后确认。");
      this.#stop.signal.throwIfAborted();
      handoff = store.transferToTerminal(handoff, writer);
    }
    if (handoff.terminalLaunch === "review" || handoff.terminalLaunch === "failed") {
      handoff = store.updateHandoff(handoff, { terminalLaunch: "launching", diagnostic: undefined, recovery: undefined });
    }
    try {
      const terminal = await launchTerminal(handoff);
      if (terminal.status === "running") {
        if (handoff.terminalLaunch === "launching") handoff = store.updateHandoff(handoff, { terminalLaunch: undefined });
        return { handoff, terminal };
      }
      throw new Error("原生终端已退出或无法接回。");
    } catch (error) {
      const failed = store.updateHandoff(handoff, { terminalLaunch: "failed", diagnostic: gitDiagnostic(error),
        recovery: "Enter 重试已确认的启动 · p 重新审阅配置" });
      return this.#handoffView(failed);
    }
  }

  async #previewTerminalRetry(handoff: DispatchHandoff): Promise<HandoffView> {
    const { store, reviewTerminal } = this.#options;
    if (!handoff.terminalReview) throw new TaskError(4, "找不到已确认的终端启动摘要。");
    const terminalId = randomUUID().replaceAll("-", "");
    const review = await reviewTerminal({ ...handoff, terminalId }, handoff.terminalReview.prompt);
    return this.#handoffView(store.updateHandoff(handoff, {
      terminalReview: review, terminalId, terminalLaunch: "review",
      diagnostic: undefined, recovery: undefined,
    }));
  }

  #adapter(harness: string): DispatchAdapter {
    const adapter = this.#options.adapters.get(harness);
    if (!adapter) throw new TaskError(3, `No managed dispatch adapter for ${harness}`);
    return adapter;
  }

  models(harness: string): Promise<ModelCatalog> {
    return this.#adapter(harness).models();
  }

  async #check(dispatch: Dispatch, requireVacant = true): Promise<void> {
    if (requireVacant) this.#options.store.checkRetry(dispatch);
    const project = await this.#checkAuthority(dispatch);
    if (dispatch.model && dispatch.modelRevision !== await this.#adapter(dispatch.harness).modelRevision(dispatch.model)) {
      throw new Error("所选模型的接入配置已变更，请重新提出派遣");
    }
    const target = await inspectDispatchTarget(project, dispatch.target.ref, dispatch.target.worktree,
      requireVacant && dispatch.target.executionMode !== "in-place", dispatch.target.executionMode ?? "worktree");
    if (JSON.stringify(target) !== JSON.stringify(dispatch.target)) throw new Error("Git starting point changed");
  }

  async #checkAuthority(dispatch: Dispatch): Promise<Project> {
    const { repository, authority } = this.#options;
    const project = repository(dispatch.taskId, dispatch.target.project.id);
    const current = await authority(dispatch.authority.scope, dispatch.role, project.id, dispatch.harness, dispatch.taskId);
    const adapter = this.#adapter(dispatch.harness);
    await adapter.validate();
    const revisions = this.#options.taskTools().dispatchRevisions(dispatch.taskId, dispatch.toolRevisions);
    const tools = [...adapter.tools(current.operations), ...revisions.map(({ agentName }) => agentName)];
    if (JSON.stringify(current) !== JSON.stringify(dispatch.authority)
        || JSON.stringify(tools) !== JSON.stringify(dispatch.tools)
        || JSON.stringify(revisions) !== JSON.stringify(dispatch.toolRevisions ?? [])) {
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
    const ownership = this.#options.store.continuationOwnership(dispatch);
    if (ownership) return ownership;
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
        if (dispatch.handoffId) {
          const writer = store.assertHandoffApproval(dispatch);
          await this.#checkWorktree(writer);
          await this.#checkAuthority(dispatch);
        } else await this.#check(dispatch);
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
    const active = new AbortController();
    this.#active.set(dispatch.id, active);
    const run = this.#run(dispatch, active.signal, continuation);
    this.#runs.add(run);
    void run.finally(() => {
      this.#runs.delete(run);
      if (this.#active.get(dispatch.id) === active) this.#active.delete(dispatch.id);
    });
  }

  #toolInvoker(dispatch: Dispatch, signal: AbortSignal): DispatchToolInvocation {
    const { taskId, id: dispatchId, target, receipt, continuation } = dispatch;
    const runId = receipt!.runId!;
    const projectId = target.project.id;
    return async (name, callId, input) => {
      signal.throwIfAborted();
      const selected = dispatch.toolRevisions?.find(({ agentName }) => agentName === name);
      if (!selected) throw new TaskError(4, "This task tool revision is outside the approved dispatch");
      const { dispatch: current } = this.#options.store.show(taskId, dispatchId);
      if (current.state !== "running" || current.receipt?.runId !== runId || current.writeRevokedAt
          || current.continuation?.clientMessageId !== continuation?.clientMessageId) {
        throw new TaskError(4, "The approved dispatch turn is no longer active");
      }
      await this.#checkWorktree(current);
      await this.#checkAuthority(current);
      signal.throwIfAborted();
      const requestId = createHash("sha256").update(JSON.stringify([
        continuation?.clientMessageId ?? runId, text(callId, "Pi tool call ID", 512),
      ])).digest("hex");
      const { toolId, revision } = selected;
      return this.#options.taskTools().invoke(taskId, { toolId, revision, input, requestId },
        { kind: "dispatch", projectId, dispatchId, runId }, signal);
    };
  }

  async #run(dispatch: Dispatch, cancel: AbortSignal, continuation?: DispatchContinuation): Promise<void> {
    const signal = AbortSignal.any([this.#stop.signal, cancel]);
    const directory = this.#directory(dispatch);
    const parent = join(this.#options.state, "dispatch");
    const store = this.#options.store;
    const evidence: WorkEvidence = { worktree: dispatch.target.worktree, baseCommit: dispatch.target.commit, checks: [] };
    let finalReport: Extract<DispatchObservation, { type: "report" }> | undefined;
    let diagnostic: string | undefined;
    let failure: DispatchRunError["state"] | undefined;
    let checkoutReady = false;
    let adapterStarted = false;
    const toolLifetime = new AbortController();
    try {
      await privateRunDirectory(parent, true);
      await privateRunDirectory(directory, Boolean(continuation));
      if (this.#stop.signal.aborted) return;
      if (continuation || dispatch.handoffId) {
        await this.#checkWorktree(dispatch);
        checkoutReady = true;
        await this.#checkAuthority(dispatch);
      } else if (dispatch.target.executionMode === "in-place") {
        await this.#checkAuthority(dispatch);
        checkoutReady = true;
        store.observe(dispatch, { worktreeIdentity: await verifyDispatchWorktree(dispatch.target) });
      } else {
        await createDispatchWorktree(dispatch.target);
        checkoutReady = true;
        await this.#check(dispatch, false);
        store.observe(dispatch, { worktreeIdentity: await verifyDispatchWorktree(dispatch.target) });
      }
      if (this.#stop.signal.aborted) return;
      signal.throwIfAborted();
      const adapter = this.#adapter(dispatch.harness);
      const invokeTool = dispatch.toolRevisions?.length
        ? this.#toolInvoker(dispatch, AbortSignal.any([signal, toolLifetime.signal])) : undefined;
      adapterStarted = true;
      await adapter.run(dispatch, directory, (event) => {
        if (event.type === "session") store.observe(dispatch, { sessionPath: event.binding.path, pi: event.binding });
        else if (event.type === "output") store.output(dispatch, event.text, event.replace);
        else if (event.type === "codex") store.observe(dispatch, { codex: event.binding });
        else if (event.type === "codex-boot") store.observe(dispatch, { codexBoot: event.identity });
        else if (event.type === "stopped") store.observe(dispatch, { stopEvidence: event.evidence });
        else if (event.type === "report") finalReport = { ...event, summary: event.summary.slice(0, 4_000) };
        else if (event.type === "check" && evidence.checks.length < 64) {
          evidence.checks.push({ ...event.check, command: event.check.command.slice(0, 2_000) });
        }
      }, signal, continuation, invokeTool);
    } catch (error) {
      diagnostic = gitDiagnostic(error);
      failure = error instanceof DispatchRunError ? error.state : "failed";
    } finally {
      toolLifetime.abort();
    }
    if (!adapterStarted) store.observe(dispatch, { stopEvidence: "confirmed" });
    if (cancel.aborted) {
      failure = "interrupted";
      diagnostic = gitDiagnostic(cancel.reason);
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
    const result = store.finish(dispatch, {
      outcome,
      summary,
      evidence,
      diagnostic,
      ...(finalReport && { reportedOutcome: finalReport.outcome, reportedSummary: finalReport.summary }),
      ...(dispatch.continuation?.requestId ? { correlationId: dispatch.continuation.requestId } : {}),
    });
    if (result) {
      this.#options.resultRecorded(result.taskId, result.projectId);
      this.#options.onResult?.(result);
    }
  }

  async close(): Promise<void> {
    this.#stop.abort();
    await Promise.allSettled(this.#runs);
  }
}
