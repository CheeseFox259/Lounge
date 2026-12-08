import { createHash } from "node:crypto";
import { join } from "node:path";
import type { Dispatch, DispatchTarget } from "./dispatch-protocol.ts";
import { WorktreeSandbox } from "./dispatch-sandbox.ts";
import type { DispatchService } from "./dispatch-service.ts";
import {
  assertCleanUnmergedCheckout, assertStoppedBeforeTransfer, createDispatchWorktree, gitDiagnostic, inspectDispatchTarget,
  inspectWorkEvidence, privateRunDirectory, readGitMergeHead, verifyDispatchWorktree,
} from "./dispatch-worktree.ts";
import { advanceIntegrationRef, combineCommits, integrationGitDirectory, integrationRefIsOccupied, isAncestor,
  readIntegrationRef } from "./integration-git.ts";
import type { IntegrationCheck, IntegrationHead, IntegrationOverview, IntegrationReceipt, IntegrationTarget } from "./integration-protocol.ts";
import { computeEvidenceDigest } from "./orchestration-protocol.ts";
import { TaskError, taskId, type Project } from "./task-protocol.ts";
import type { TaskStore } from "./task-store.ts";

type Options = {
  state: string;
  store: TaskStore;
  dispatches: Pick<DispatchService, "continueRun">;
  readRepository: (id: string, project: string) => Promise<Project>;
  checkAuthority: (dispatch: Dispatch) => Promise<void>;
};

function text(value: unknown, label: string, limit: number): string {
  if (typeof value !== "string" || !value.trim() || value.includes("\0") || Buffer.byteLength(value) > limit) {
    throw new TaskError(2, `${label} must contain text and be at most ${limit} bytes`);
  }
  return value;
}

export async function runIntegrationChecks(checkout: DispatchTarget, checks: string[], signal: AbortSignal,
  record: (checks: IntegrationCheck[]) => void): Promise<boolean> {
  const sandbox = new WorktreeSandbox(checkout.worktree, false, signal);
  const identity = await verifyDispatchWorktree(checkout);
  const results: IntegrationCheck[] = [];
  for (const command of checks) {
    signal.throwIfAborted();
    let exitCode: number | null;
    let diagnostic: string | undefined;
    const chunks: Buffer[] = [];
    let captured = 0;
    try {
      ({ exitCode } = await sandbox.bash.exec(command, checkout.worktree, { timeout: 60, onData: (chunk) => {
        if (captured < 8192) chunks.push(chunk.subarray(0, 8192 - captured));
        captured += chunk.length;
      } }));
    } catch (error) {
      signal.throwIfAborted();
      exitCode = null;
      diagnostic = gitDiagnostic(error);
    }
    const output = Buffer.concat(chunks).toString("utf8") + (captured > 8192 ? "\n[output truncated]" : "");
    results.push({ command, exitCode, output, ...(diagnostic && { diagnostic }) });
    record(results);
    if (exitCode !== 0) return false;
  }
  const evidence = await inspectWorkEvidence(checkout);
  if (!evidence.clean || evidence.headCommit !== checkout.commit ||
      JSON.stringify(await verifyDispatchWorktree(checkout)) !== JSON.stringify(identity)) {
    throw new TaskError(4, "The isolated check worktree or commit changed while checks ran");
  }
  return true;
}

export class IntegrationService {
  readonly #options: Options;
  readonly #stop = new AbortController();
  readonly #running = new Map<string, Promise<void>>();
  readonly #recovery: Promise<void>;

  constructor(options: Options, recover = true) {
    this.#options = options;
    this.#recovery = recover ? this.#recover() : Promise.resolve();
  }

  async request(method: string, params: Record<string, unknown>): Promise<unknown> {
    const { store } = this.#options;
    const id = taskId(params.id);
    if (!store.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
    await this.#recovery;
    this.#requireRunning();
    const project = params.project === undefined && method === "integration.list"
      ? undefined : text(params.project, "Repository", 128);
    if (method === "integration.list") {
      if (project) store.repository(id, project);
      const targets = store.integration.targets(id, project);
      const current = await Promise.all(targets.map((target) => this.#head(target)));
      return { targets, current, receipts: store.integration.receipts(id, project) };
    }
    if (!project) throw new TaskError(2, "Choose a repository");
    store.repository(id, project);
    if (method === "integration.configure") {
      if (!Array.isArray(params.checks) || params.checks.length < 1 || params.checks.length > 16) {
        throw new TaskError(2, "Supply between 1 and 16 integration check commands");
      }
      const checks = params.checks.map((check) => text(check, "Integration check", 4000));
      const base = text(params.base, "Integration base", 255);
      const trusted = await this.#options.readRepository(id, project);
      const baseTarget = await inspectDispatchTarget(trusted, base, "", false);
      const gitDirectory = await integrationGitDirectory(trusted);
      const hash = createHash("sha256").update(this.#options.state).update("\0").update(id).digest("hex");
      const ref = `refs/heads/lounge/integration/${hash}`;
      const target = { taskId: id, projectId: trusted.id, repository: trusted.gitRoot!, gitDirectory, ref,
        baseCommit: baseTarget.commit, checks };
      this.#requireRunning();
      return { target: store.integration.configure(target) };
    }
    if (method === "integration.submit") {
      const target = store.integration.target(id, project);
      if (!target) throw new TaskError(4, "Configure this task's repository integration first");
      const resultId = taskId(params.result);
      const requestId = taskId(params.requestId);
      const result = store.dispatches.result(id, resultId);
      if (!result) throw new TaskError(3, `Unknown work result: ${resultId}`);
      const receipt = store.integration.submit(target, result, requestId);
      this.wake(id, target.projectId);
      return { receipt };
    }
    if (method === "integration.repair") return this.#repair(id, project, params.sequence, taskId(params.requestId));
    throw new TaskError(2, "Unknown integration request");
  }

  async overview(taskId: string, projectId: string): Promise<IntegrationOverview | undefined> {
    await this.#recovery;
    const { integration } = this.#options.store;
    const target = integration.target(taskId, projectId);
    if (!target) return;
    const current = await this.#head(target);
    const receipts = integration.receipts(taskId, projectId, 5).map(({
      sequence, state, source, candidateCommit, candidateWorktree, previousCommit, observedCommit, conflictPaths,
      repairOf, diagnostic, sourceChecks, candidateChecks,
    }) => ({ sequence, state, source, candidateCommit, candidateWorktree, previousCommit, observedCommit, conflictPaths,
      repairOf, diagnostic, sourceCheckExits: sourceChecks?.map(({ exitCode }) => exitCode),
      candidateCheckExits: candidateChecks?.map(({ exitCode }) => exitCode) }));
    return { ref: target.ref, current, receipts };
  }

  async #head(target: IntegrationTarget): Promise<IntegrationHead> {
    try {
      await this.#repository(target);
      return { projectId: target.projectId, commit: await readIntegrationRef(target) ?? target.baseCommit };
    } catch (error) {
      return { projectId: target.projectId, diagnostic: gitDiagnostic(error) };
    }
  }

  #repair(id: string, project: string, sequence: unknown, requestId: string) {
    if (typeof sequence !== "number" || !Number.isSafeInteger(sequence) || sequence < 1) {
      throw new TaskError(2, "Choose an integration receipt number");
    }
    const { store, dispatches, checkAuthority } = this.#options;
    const conflict = store.integration.receipt(id, project, sequence);
    if (conflict?.state !== "conflict") throw new TaskError(4, "Choose a saved Git conflict for this repository");
    const { target, source } = conflict;
    const previous = conflict.previousCommit ?? target.baseCommit;
    const { dispatch } = store.dispatches.show(id, source.dispatchId);
    if (dispatch.target.project.id !== project || dispatch.target.worktree !== source.worktree) {
      throw new TaskError(4, "The original dispatch does not match this conflict");
    }
    const message = [
      `Repair Integration #${sequence} in this approved checkout.`,
      `Source commit: ${source.commit}`,
      `Conflicting target commit: ${previous}`,
      `Conflict paths: ${JSON.stringify(conflict.conflictPaths)}`,
      "Preserve both contributions. Resolve the prepared Git merge in the listed files and report what changed.",
      "The operator reviews, stages, and commits the resolution. If the merge is already committed, review that resolution and report it.",
      "Lounge runs independent checks on the repair commit and on the combination with the then-current integration target.",
    ].join("\n");
    return dispatches.continueRun(dispatch, { runId: source.runId, requestId, message }, { sequence, verifyCheckout: async () => {
      await this.#repository(target);
      await checkAuthority(dispatch);
      const evidence = await inspectWorkEvidence(dispatch.target);
      if (!await isAncestor(target.repository, source.commit, evidence.headCommit)) {
        throw new TaskError(4, "The repair checkout must preserve the original source commit");
      }
      const merging = await readGitMergeHead(source.worktree);
      if (merging === previous || (merging === undefined && await isAncestor(target.repository, previous, evidence.headCommit))) return;
      throw new TaskError(4, `Prepare the recorded merge with ${previous} in the original dispatch worktree before requesting repair`);
    } });
  }

  wake(taskId: string, projectId: string): void {
    const target = this.#options.store.integration.target(taskId, projectId);
    if (!target || this.#stop.signal.aborted) return;
    const key = `${target.gitDirectory}\0${target.ref}`;
    if (this.#running.has(key)) return;
    const run = this.#drain(target, key).catch((error) => {
      console.error("Unable to run the Lounge integration queue", error);
    });
    this.#running.set(key, run);
  }

  async close(): Promise<void> {
    this.#stop.abort();
    await Promise.allSettled([this.#recovery, ...this.#running.values()]);
  }

  async #recover(): Promise<void> {
    const { integration } = this.#options.store;
    for (const receipt of integration.advancing()) {
      let observedCommit: string | null;
      try {
        await this.#repository(receipt.target);
        observedCommit = await readIntegrationRef(receipt.target);
      } catch (error) {
        integration.update(receipt, { state: "interrupted", diagnostic: `Could not verify the Git update: ${gitDiagnostic(error)}` });
        continue;
      }
      if (observedCommit === receipt.candidateCommit) {
        integration.update(receipt, { state: "integrated", observedCommit });
      } else {
        integration.update(receipt, observedCommit === receipt.previousCommit
          ? { state: "interrupted", observedCommit, diagnostic: "Stopped before advancing the Git reference. Submit a new request to retry." }
          : { state: "target-moved", observedCommit, diagnostic: "Git reference changed before the interrupted update could be verified." });
      }
    }
  }

  async #drain(target: IntegrationTarget, key: string): Promise<void> {
    const { integration } = this.#options.store;
    try {
      await this.#recovery;
      while (!this.#stop.signal.aborted) {
        const next = integration.next(target);
        if (!next) return;
        await this.#integrate(next);
      }
    } finally {
      this.#running.delete(key);
    }
  }

  async #repository(target: IntegrationTarget): Promise<Project> {
    const project = await this.#options.readRepository(target.taskId, target.projectId);
    if (project.gitRoot !== target.repository || await integrationGitDirectory(project) !== target.gitDirectory) {
      throw new TaskError(4, "The configured integration repository moved or changed");
    }
    return project;
  }

  async #verifySource(receipt: IntegrationReceipt): Promise<void> {
    const { store, checkAuthority } = this.#options;
    const { target, source } = receipt;
    const { dispatch } = store.dispatches.show(target.taskId, source.dispatchId);
    assertStoppedBeforeTransfer(dispatch);
    if (dispatch.receipt?.decision !== "approve" || dispatch.receipt.runId !== source.runId ||
        dispatch.target.project.id !== target.projectId || dispatch.target.worktree !== source.worktree) {
      throw new TaskError(4, "The recorded dispatch attempt is unavailable or still running");
    }
    const recordedResult = store.dispatches.result(target.taskId, source.resultId);
    if (recordedResult?.executionReceipt) {
      if (recordedResult.executionReceipt.evidenceDigest !== computeEvidenceDigest(recordedResult.evidence)) {
        throw new TaskError(4, "Recorded execution receipt failed evidence digest integrity check");
      }
      if (recordedResult.executionReceipt.hostObservedOutcome !== "complete") {
        throw new TaskError(4, "Recorded execution receipt did not pass host verification checks");
      }
    }
    await checkAuthority(dispatch);
    const { identity, evidence } = await assertCleanUnmergedCheckout(dispatch.target);
    if (JSON.stringify(identity) !== JSON.stringify(dispatch.worktreeIdentity) ||
        evidence.headCommit !== source.commit) {
      throw new TaskError(4, "The original dispatch worktree or commit changed after settlement");
    }
    if (!await isAncestor(target.repository, dispatch.target.commit, source.commit) ||
        !await isAncestor(target.repository, target.baseCommit, source.commit)) {
      throw new TaskError(4, "The source commit no longer descends from the approved dispatch and integration starting points");
    }
    if (receipt.repairOf !== undefined) {
      const conflict = store.integration.receipt(target.taskId, target.projectId, receipt.repairOf);
      if (conflict?.state !== "conflict" || conflict.source.dispatchId !== source.dispatchId ||
          conflict.source.runId !== source.runId || !await isAncestor(target.repository, conflict.source.commit, source.commit) ||
          !await isAncestor(target.repository, conflict.previousCommit ?? target.baseCommit, source.commit)) {
        throw new TaskError(4, "The repair commit must preserve both commits from the recorded conflict");
      }
    }
  }

  async #workspace(project: Project, target: IntegrationTarget, commit: string, worktree: string): Promise<DispatchTarget> {
    const checkout = { project, ref: target.ref, resolvedRef: target.ref, commit, worktree };
    this.#requireRunning();
    await createDispatchWorktree(checkout);
    return checkout;
  }

  async #integrate(initial: IntegrationReceipt): Promise<void> {
    const { state, store } = this.#options;
    const { target, source, sequence } = initial;
    let receipt = initial;
    const save = (change: Partial<IntegrationReceipt>) => { receipt = store.integration.update(receipt, change); };
    save({ state: "checking" });
    try {
      const project = await this.#repository(target);
      await this.#verifySource(receipt);
      const previousCommit = await readIntegrationRef(target);
      save({ previousCommit });
      if (await integrationRefIsOccupied(target)) throw new TaskError(4, "The integration branch is checked out in a worktree");
      const priorTip = previousCommit ?? target.baseCommit;
      if (!await isAncestor(target.repository, target.baseCommit, priorTip)) {
        throw new TaskError(4, "The integration branch no longer descends from the configured base");
      }
      const parent = join(state, "integration");
      await privateRunDirectory(parent, true);
      const directory = join(parent, String(sequence));
      await privateRunDirectory(directory);
      const sourceCheckWorktree = join(directory, "source");
      save({ sourceCheckWorktree });
      const sourceCheckout = await this.#workspace(project, target, source.commit, sourceCheckWorktree);
      const signal = this.#stop.signal;
      if (!await runIntegrationChecks(sourceCheckout, target.checks, signal, (sourceChecks) => save({ sourceChecks }))) {
        save({ state: "check-failed", diagnostic: "Checks failed for the original result commit" });
        return;
      }
      const combination = await combineCommits(target.repository, priorTip, source.commit);
      if ("conflictPaths" in combination) {
        save({ ...combination, state: "conflict", diagnostic: "Git reported merge conflicts in the combined result" });
        return;
      }
      const candidateCommit = combination.commit;
      const candidateWorktree = join(directory, "candidate");
      save({ candidateCommit, candidateWorktree });
      const checkout = await this.#workspace(project, target, candidateCommit, candidateWorktree);
      if (!await runIntegrationChecks(checkout, target.checks, signal, (candidateChecks) => save({ candidateChecks }))) {
        save({ state: "check-failed", diagnostic: "Checks failed for the combined candidate commit" });
        return;
      }
      await this.#repository(target);
      await this.#verifySource(receipt);
      if (await integrationRefIsOccupied(target)) throw new TaskError(4, "The integration branch is checked out in a worktree");
      const observedCommit = await readIntegrationRef(target);
      if (observedCommit !== previousCommit) {
        save({ state: "target-moved", observedCommit, diagnostic: "The integration branch moved during checks" });
        return;
      }
      this.#requireRunning();
      save({ state: "advancing" });
      try {
        await advanceIntegrationRef(target, previousCommit, candidateCommit);
      } catch (error) {
        let current: string | null;
        try {
          current = await readIntegrationRef(target);
        } catch (failure) {
          save({ state: "interrupted", diagnostic: `Could not verify the Git update: ${gitDiagnostic(failure)}` });
          return;
        }
        if (current === candidateCommit) {
          save({ state: "integrated", observedCommit: current });
          return;
        }
        if (current !== previousCommit) {
          save({ state: "target-moved", observedCommit: current, diagnostic: `Git rejected the reference update: ${gitDiagnostic(error)}` });
          return;
        }
        throw error;
      }
      save({ state: "integrated", observedCommit: candidateCommit });
    } catch (error) {
      save({ state: this.#stop.signal.aborted ? "interrupted" : "blocked", diagnostic: gitDiagnostic(error) });
    }
  }

  #requireRunning(): void {
    if (this.#stop.signal.aborted) throw new TaskError(3, "Lounge daemon is stopping");
  }
}
