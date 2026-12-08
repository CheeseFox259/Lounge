import { createHash, randomUUID } from "node:crypto";
import type { DatabaseSync } from "node:sqlite";
import { boundDiagnostic, maskSecrets } from "./agent-mailbox.ts";
import { harnessName } from "./dispatch-protocol.ts";
import { TaskError } from "./task-protocol.ts";
import type {
  Dispatch, DispatchBootIdentity, DispatchContinuationReceipt, DispatchEvent, DispatchHandoff, DispatchProposal, DispatchReceipt, DispatchState,
} from "./dispatch-protocol.ts";
import {
  computeEvidenceDigest,
  type AgentSemanticResult, type ExecutionDriftFlag, type ExecutionReceipt, type OrchestrationEvent,
  type ResultDelivery, type WorkEvidence, type WorkOutcome, type WorkResult,
} from "./orchestration-protocol.ts";

const OUTPUT_LIMIT = 128 * 1024;

export const LEGAL_DISPATCH_TRANSITIONS: Record<DispatchState, readonly DispatchState[]> = {
  pending: ["running", "denied", "stale"],
  running: ["complete", "blocked", "failed", "interrupted", "unknown"],
  complete: ["running"],
  blocked: ["running"],
  failed: ["running"],
  interrupted: ["running"],
  unknown: ["running"],
  denied: [],
  stale: [],
};

export function assertLegalDispatchTransition(from: DispatchState, to: DispatchState): void {
  if (from === to) return;
  const allowed = LEGAL_DISPATCH_TRANSITIONS[from];
  if (!allowed.includes(to)) {
    throw new TaskError(4, `Illegal dispatch state transition: ${from} -> ${to}`);
  }
}

type AppendDispatchEvent = (id: string, event: DispatchEvent | OrchestrationEvent) => void;

type DispatchRow = { record: string; output: string };
type ResultRow = { record: string };
type Settlement = {
  outcome: WorkOutcome;
  summary: string;
  evidence: WorkEvidence;
  diagnostic?: string;
  source?: WorkResult["source"]["kind"];
  reportedOutcome?: WorkOutcome;
  reportedSummary?: string;
  correlationId?: string;
};
const decode = (row: DispatchRow) => JSON.parse(row.record) as Dispatch;

export class DispatchStore {
  readonly #db: DatabaseSync;
  readonly #transaction: <T>(run: () => T) => T;
  readonly #append: AppendDispatchEvent;

  readonly #resultRecorded: (result: WorkResult) => void;
  readonly #onLifecycle?: (dispatch: Dispatch) => void;

  constructor(db: DatabaseSync, transaction: <T>(run: () => T) => T, append: AppendDispatchEvent,
    resultRecorded: (result: WorkResult) => void, recover = true, onLifecycle?: (dispatch: Dispatch) => void) {
    this.#resultRecorded = resultRecorded;
    this.#onLifecycle = onLifecycle;
    this.#db = db;
    this.#transaction = transaction;
    this.#append = append;
    db.exec(`
      CREATE TABLE IF NOT EXISTS task_dispatch (
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES task(id),
        state TEXT NOT NULL, record TEXT NOT NULL, output TEXT NOT NULL DEFAULT ''
      ) STRICT;
      CREATE INDEX IF NOT EXISTS task_dispatch_task ON task_dispatch(task_id);
      CREATE TABLE IF NOT EXISTS task_run_result (
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES task(id), record TEXT NOT NULL
      ) STRICT;
      CREATE INDEX IF NOT EXISTS task_run_result_task ON task_run_result(task_id);
      CREATE TABLE IF NOT EXISTS task_result_delivery (
        task_id TEXT NOT NULL REFERENCES task(id), request_id TEXT NOT NULL, record TEXT NOT NULL,
        PRIMARY KEY(task_id, request_id)
      ) STRICT;
      CREATE TABLE IF NOT EXISTS dispatch_handoff (
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES task(id),
        source_id TEXT NOT NULL REFERENCES task_dispatch(id), record TEXT NOT NULL
      ) STRICT;
      CREATE INDEX IF NOT EXISTS dispatch_handoff_source ON dispatch_handoff(task_id, source_id);
      CREATE TABLE IF NOT EXISTS dispatch_continuation (
        dispatch_id TEXT NOT NULL REFERENCES task_dispatch(id), request_id TEXT NOT NULL,
        message TEXT NOT NULL, receipt TEXT NOT NULL, PRIMARY KEY (dispatch_id, request_id)
      ) STRICT;
      CREATE TABLE IF NOT EXISTS mutation_receipts (
        op TEXT NOT NULL,
        scope_key TEXT NOT NULL,
        payload_hash TEXT NOT NULL,
        result_json TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        PRIMARY KEY (op, scope_key)
      ) STRICT;
      CREATE TABLE IF NOT EXISTS dispatch_epoch_fence (
        dispatch_id TEXT PRIMARY KEY REFERENCES task_dispatch(id),
        fence_epoch INTEGER NOT NULL DEFAULT 1,
        active_run_id TEXT,
        updated_at INTEGER NOT NULL
      ) STRICT;
    `);
    transaction(() => {
      // The initial settlement keeps its run ID as the result ID. Continued turns have their own ID.
      if (db.prepare("SELECT 1 FROM pragma_table_info('task_run_result') WHERE name = 'run_id'").get()) {
        db.exec("ALTER TABLE task_run_result RENAME COLUMN run_id TO id");
      }
      db.exec(`CREATE INDEX IF NOT EXISTS task_run_result_run
        ON task_run_result(task_id, json_extract(record, '$.runId'))`);
      if (!recover) return;
      const rows = db.prepare("SELECT record FROM task_dispatch WHERE state = 'running'").all() as DispatchRow[];
      for (const row of rows) {
        const dispatch = decode(row);
        const state = dispatch.harness === "codex" ? "unknown" : "interrupted";
        const summary = "Daemon stopped during this run. Inspect its worktree and history.";
        this.#finish(dispatch, { outcome: state, summary, diagnostic: summary, source: "daemon-recovery",
          evidence: { worktree: dispatch.target.worktree, baseCommit: dispatch.target.commit, checks: [] } });
      }
    });
  }

  continuation(dispatch: Dispatch, requestId: string, message?: string): DispatchContinuationReceipt | undefined {
    const prior = this.#db.prepare("SELECT message, receipt FROM dispatch_continuation WHERE dispatch_id = ? AND request_id = ?")
      .get(dispatch.id, requestId) as { message: string; receipt: string } | undefined;
    if (!prior) return;
    if (message !== undefined && prior.message !== message) {
      throw new TaskError(4, "This continuation request ID is already bound to different input");
    }
    return JSON.parse(prior.receipt) as DispatchContinuationReceipt;
  }

  recordIdempotentMutation<T>(op: string, scopeKey: string, payload: unknown, applyFn: () => T): {
    replayed: boolean;
    result: T;
  } {
    const payloadHash = createHash("sha256").update(JSON.stringify(payload)).digest("hex");
    return this.#transaction(() => {
      const existing = this.#db.prepare(
        "SELECT payload_hash, result_json FROM mutation_receipts WHERE op = ? AND scope_key = ?",
      ).get(op, scopeKey) as { payload_hash: string; result_json: string } | undefined;
      if (existing) {
        if (existing.payload_hash !== payloadHash) {
          throw new TaskError(4, `Conflicting mutation payload for ${op}:${scopeKey}`);
        }
        return { replayed: true, result: JSON.parse(existing.result_json) as T };
      }
      const result = applyFn();
      this.#db.prepare(
        "INSERT INTO mutation_receipts(op, scope_key, payload_hash, result_json, created_at) VALUES (?, ?, ?, ?, ?)",
      ).run(op, scopeKey, payloadHash, JSON.stringify(result), Date.now());
      return { replayed: false, result };
    });
  }

  activeFenceEpoch(dispatchId: string): { fenceEpoch: number; activeRunId?: string } {
    const row = this.#db.prepare("SELECT fence_epoch, active_run_id FROM dispatch_epoch_fence WHERE dispatch_id = ?")
      .get(dispatchId) as { fence_epoch: number; active_run_id: string | null } | undefined;
    return { fenceEpoch: row?.fence_epoch ?? 1, ...(row?.active_run_id ? { activeRunId: row.active_run_id } : {}) };
  }

  #syncFence(dispatchId: string, fenceEpoch: number, activeRunId?: string): void {
    this.#db.prepare(`INSERT INTO dispatch_epoch_fence(dispatch_id, fence_epoch, active_run_id, updated_at)
      VALUES (?, ?, ?, ?)
      ON CONFLICT(dispatch_id) DO UPDATE SET fence_epoch = excluded.fence_epoch,
        active_run_id = COALESCE(excluded.active_run_id, dispatch_epoch_fence.active_run_id),
        updated_at = excluded.updated_at`).run(dispatchId, fenceEpoch, activeRunId ?? null, Date.now());
  }

  continue(dispatch: Dispatch, requestId: string, message: string, repairOf?: number): DispatchContinuationReceipt {
    return this.#transaction(() => {
      const current = this.show(dispatch.taskId, dispatch.id).dispatch;
      const ownership = this.continuationOwnership(current);
      if (ownership) throw new TaskError(4, ownership);
      if (current.state !== dispatch.state || current.continuation?.requestId !== dispatch.continuation?.requestId) {
        throw new TaskError(4, "Run changed since it was reviewed");
      }
      assertLegalDispatchTransition(current.state, "running");
      const nextEpoch = (current.fenceEpoch ?? this.activeFenceEpoch(dispatch.id).fenceEpoch) + 1;
      const receipt = { runId: current.receipt!.runId!, requestId, clientMessageId: randomUUID(), at: Date.now(),
        ...(repairOf !== undefined && { repairOf }) };
      this.#db.prepare("INSERT INTO dispatch_continuation VALUES (?, ?, ?, ?)")
        .run(dispatch.id, requestId, message, JSON.stringify(receipt));
      this.#db.prepare("UPDATE task_dispatch SET output = '' WHERE id = ?").run(dispatch.id);
      this.#syncFence(dispatch.id, nextEpoch, receipt.runId);
      this.#update({ ...current, continuation: receipt, state: "running", fenceEpoch: nextEpoch,
        diagnostic: undefined, stopEvidence: undefined, codexBoot: undefined });
      this.#append(dispatch.taskId, { type: "dispatch.output", dispatchId: dispatch.id,
        projectId: dispatch.target.project.id, runId: receipt.runId, text: "", replace: true });
      return receipt;
    });
  }

  propose(id: string, proposal: DispatchProposal, record?: (dispatch: Dispatch) => void): Dispatch {
    return this.#transaction(() => {
      const dispatch = this.#propose(id, proposal);
      record?.(dispatch);
      return dispatch;
    });
  }

  #propose(id: string, proposal: DispatchProposal): Dispatch {
    const digest = createHash("sha256").update(JSON.stringify({ id, ...proposal })).digest("hex");
    const dispatch: Dispatch = { id, ...proposal, digest, state: "pending", fenceEpoch: 1, createdAt: Date.now() };
    this.#db.prepare("INSERT INTO task_dispatch(id, task_id, state, record) VALUES (?, ?, ?, ?)")
      .run(id, proposal.taskId, dispatch.state, JSON.stringify(dispatch));
    this.#syncFence(id, 1);
    this.#onLifecycle?.(dispatch);
    this.#changed(dispatch);
    return dispatch;
  }

  handoff(taskId: string, sourceId: string): DispatchHandoff | undefined {
    const row = this.#db.prepare(`SELECT record FROM dispatch_handoff WHERE task_id = ? AND source_id = ?
      ORDER BY rowid DESC LIMIT 1`).get(taskId, sourceId) as ResultRow | undefined;
    return row && JSON.parse(row.record) as DispatchHandoff;
  }

  #handoffById(taskId: string, id: string): DispatchHandoff | undefined {
    const row = this.#db.prepare("SELECT record FROM dispatch_handoff WHERE task_id = ? AND id = ?")
      .get(taskId, id) as ResultRow | undefined;
    return row && JSON.parse(row.record) as DispatchHandoff;
  }

  startHandoff(handoff: DispatchHandoff): DispatchHandoff {
    return this.#transaction(() => {
      const previous = this.handoff(handoff.taskId, handoff.sourceId);
      if (previous && previous.state !== "cancelled") {
        if (JSON.stringify(previous.target) !== JSON.stringify(handoff.target)) {
          throw new TaskError(4, "An existing handoff must be cancelled before changing its recipient");
        }
        return previous;
      }
      this.#db.prepare("INSERT INTO dispatch_handoff VALUES (?, ?, ?, ?)")
        .run(handoff.id, handoff.taskId, handoff.sourceId, JSON.stringify(handoff));
      this.#handoffChanged(handoff);
      return handoff;
    });
  }

  updateHandoff(previous: DispatchHandoff, change: Partial<DispatchHandoff>, proposal?: DispatchProposal): DispatchHandoff {
    return this.#transaction(() => {
      if (JSON.stringify(this.#handoffById(previous.taskId, previous.id)) !== JSON.stringify(previous)) {
        throw new TaskError(4, "Handoff changed. Review its current state.");
      }
      if (proposal && previous.dispatchId) throw new TaskError(4, "Handoff already has a dispatch to review");
      const updated = { ...previous, ...change };
      if (previous.dispatchId && previous.dispatchId !== updated.dispatchId) {
        const { dispatch } = this.show(previous.taskId, previous.dispatchId);
        if (dispatch.state === "pending") this.#stale(dispatch, "Handoff no longer refers to this approval");
      }
      if (proposal) {
        updated.dispatchId = randomUUID();
        this.#propose(updated.dispatchId, proposal);
      }
      this.#saveHandoff(updated);
      return updated;
    });
  }

  #saveHandoff(handoff: DispatchHandoff): void {
    this.#db.prepare("UPDATE dispatch_handoff SET record = ? WHERE id = ?")
      .run(JSON.stringify(handoff), handoff.id);
    this.#handoffChanged(handoff);
  }

  #handoffChanged(handoff: DispatchHandoff): void {
    this.#append(handoff.taskId, { type: "dispatch.handoff", dispatchId: handoff.sourceId,
      projectId: handoff.projectId, handoffId: handoff.id, state: handoff.state });
  }

  continuationOwnership(dispatch: Dispatch): string | undefined {
    if (dispatch.writeRevokedAt !== undefined) return "This worktree's write authority already transferred to the recipient";
    const handoff = this.handoff(dispatch.taskId, dispatch.id)
      ?? (dispatch.handoffId && this.#handoffById(dispatch.taskId, dispatch.handoffId));
    if (handoff && handoff.writerId === dispatch.id && ["waiting", "review", "blocked"].includes(handoff.state)) {
      return "A handoff is stopping new turns on this worktree. Review or cancel the handoff.";
    }
  }

  assertHandoffApproval(dispatch: Dispatch): Dispatch {
    const handoff = this.#handoffById(dispatch.taskId, dispatch.handoffId!);
    if (!handoff || handoff.state !== "review" || handoff.dispatchId !== dispatch.id) {
      throw new TaskError(4, "This handoff approval is no longer current");
    }
    const { dispatch: writer } = this.show(dispatch.taskId, handoff.writerId);
    const epoch = writer.writeEpoch ?? 1;
    if (writer.state === "running" || writer.stopEvidence !== "confirmed" || writer.writeRevokedAt !== undefined
        || dispatch.writeEpoch !== epoch + 1 || writer.target.worktree !== dispatch.target.worktree
        || !writer.worktreeIdentity || writer.target.project.id !== dispatch.target.project.id) {
      throw new TaskError(4, "The current writer or its stop evidence changed before transfer");
    }
    return writer;
  }

  transferToTerminal(handoff: DispatchHandoff, reviewedWriter: Dispatch): DispatchHandoff {
    return this.#transaction(() => {
      const { dispatch: writer } = this.show(handoff.taskId, handoff.writerId);
      if (JSON.stringify(this.#handoffById(handoff.taskId, handoff.id)) !== JSON.stringify(handoff)
          || JSON.stringify(writer) !== JSON.stringify(reviewedWriter) || handoff.state !== "review"
          || !handoff.target.terminal || !handoff.terminalId || !handoff.terminalReview || handoff.dispatchId
          || writer.state === "running" || writer.stopEvidence !== "confirmed" || writer.writeRevokedAt !== undefined
          || !writer.worktreeIdentity || handoff.terminalEpoch !== (writer.writeEpoch ?? 1) + 1
          || handoff.terminalReview.cwd !== writer.target.worktree) {
        throw new TaskError(4, "The handoff or current writer changed before transfer. Review it again.");
      }
      const transferred: DispatchHandoff = { ...handoff, state: "transferred" };
      this.#update({ ...writer, writeRevokedAt: Date.now() });
      this.#saveHandoff(transferred);
      return transferred;
    });
  }

  list(taskId: string): Dispatch[] {
    return (this.#db.prepare("SELECT record FROM task_dispatch WHERE task_id = ? ORDER BY rowid DESC")
      .all(taskId) as DispatchRow[]).map(decode);
  }

  ownsCodexThread(codexHome: string, threadId: string): boolean {
    return Boolean(this.#db.prepare(`SELECT 1 FROM task_dispatch
      WHERE json_extract(record, '$.codex.codexHome') = ? AND json_extract(record, '$.codex.threadId') = ?`)
      .get(codexHome, threadId));
  }

  show(taskId: string, id: string): { dispatch: Dispatch; output: string } {
    const row = this.#db.prepare("SELECT record, output FROM task_dispatch WHERE task_id = ? AND id = ?")
      .get(taskId, id) as DispatchRow | undefined;
    if (!row) throw new TaskError(3, `Unknown dispatch: ${id}`);
    return { dispatch: decode(row), output: row.output };
  }

  decide(dispatch: Dispatch, decision: DispatchReceipt["decision"]): Dispatch {
    return this.#transaction(() => {
      const prior = this.show(dispatch.taskId, dispatch.id).dispatch;
      if (prior.receipt?.decision === decision) return prior;
      if (prior.state !== "pending") throw new TaskError(4, `Dispatch is already ${prior.state}`);
      const nextState = decision === "approve" ? "running" : "denied";
      assertLegalDispatchTransition(prior.state, nextState);
      if (decision === "approve") this.checkRetry(prior);
      const fenceEpoch = prior.fenceEpoch ?? this.activeFenceEpoch(prior.id).fenceEpoch;
      const receipt: DispatchReceipt = { id: randomUUID(), dispatchId: prior.id, digest: prior.digest, decision, at: Date.now(),
        ...(decision === "approve" ? { runId: randomUUID() } : {}) };
      const updated: Dispatch = { ...prior, receipt, state: nextState, fenceEpoch };
      if (decision === "approve") this.#syncFence(prior.id, fenceEpoch, receipt.runId);
      if (prior.handoffId) {
        const writer = this.assertHandoffApproval(prior);
        const handoff = this.#handoffById(prior.taskId, prior.handoffId)!;
        if (decision === "approve") {
          this.#update({ ...writer, writeRevokedAt: receipt.at });
          updated.worktreeIdentity = writer.worktreeIdentity;
          this.#saveHandoff({ ...handoff, state: "transferred", writerId: prior.id, diagnostic: undefined, recovery: undefined });
        } else {
          this.#saveHandoff({ ...handoff, state: "blocked", dispatchId: undefined,
            diagnostic: `${harnessName(prior.harness)} dispatch was denied`, recovery: "Preview again or cancel the handoff" });
        }
      }
      this.#update(updated);
      return updated;
    });
  }

  stale(taskId: string, id: string, diagnostic: string): void {
    this.#transaction(() => {
      const { dispatch } = this.show(taskId, id);
      if (dispatch.state !== "pending") return;
      this.#stale(dispatch, diagnostic);
      const handoff = dispatch.handoffId && this.#handoffById(taskId, dispatch.handoffId);
      if (handoff && handoff.state === "review" && handoff.dispatchId === dispatch.id) {
        this.#saveHandoff({ ...handoff, state: "blocked", dispatchId: undefined, diagnostic,
          recovery: `Preview the handoff again after checking the worktree and ${harnessName(dispatch.harness)} scope` });
      }
    });
  }

  #stale(dispatch: Dispatch, diagnostic: string): void {
    this.#update({ ...dispatch, state: "stale", diagnostic });
  }

  observe(dispatch: Dispatch, change: Partial<Pick<Dispatch,
    "sessionPath" | "state" | "diagnostic" | "codex" | "codexBoot" | "pi" | "stopEvidence" | "worktreeIdentity">>): void {
    this.#transaction(() => {
      const prior = this.show(dispatch.taskId, dispatch.id).dispatch;
      const currentEpoch = this.activeFenceEpoch(dispatch.id).fenceEpoch;
      if (dispatch.fenceEpoch !== undefined && dispatch.fenceEpoch !== currentEpoch) return;
      if (prior.state === "running" && prior.receipt?.runId === dispatch.receipt?.runId
          && prior.writeEpoch === dispatch.writeEpoch && prior.writeRevokedAt === undefined
          && prior.continuation?.requestId === dispatch.continuation?.requestId) {
        if (change.state) assertLegalDispatchTransition(prior.state, change.state);
        this.#update({ ...prior, ...change });
      }
    });
  }

  confirmRebootedCodex(boot: DispatchBootIdentity): void {
    this.#transaction(() => {
      const rows = this.#db.prepare(`SELECT record FROM task_dispatch WHERE state != 'running'
        AND json_extract(record, '$.harness') = 'codex'
        AND json_extract(record, '$.codexBoot.host') = ?
        AND json_extract(record, '$.codexBoot.session') != ?
        AND json_extract(record, '$.stopEvidence') IS NOT 'confirmed'
        AND json_extract(record, '$.writeRevokedAt') IS NULL`).all(boot.host, boot.session) as DispatchRow[];
      for (const row of rows) this.#update({ ...decode(row), stopEvidence: "confirmed" });
    });
  }

  checkRetry(dispatch: Pick<Dispatch, "taskId" | "target" | "retryOf">): void {
    if (!dispatch.retryOf) return;
    const previous = this.show(dispatch.taskId, dispatch.retryOf).dispatch;
    if (previous.receipt?.decision !== "approve" || previous.target.project.id !== dispatch.target.project.id) {
      throw new TaskError(4, "A new attempt must replace an approved dispatch in the same repository");
    }
    if (this.#hasSuccessor(previous)) throw new TaskError(4, "This dispatch already has an approved replacement");
  }

  currentResultId(taskId: string, dispatchId: string, runId: string): string {
    const { dispatch } = this.show(taskId, dispatchId);
    if (dispatch.receipt?.runId !== runId || this.#hasSuccessor(dispatch)) {
      throw new TaskError(4, "The selected work attempt is no longer current");
    }
    return dispatch.continuation?.clientMessageId ?? runId;
  }

  #hasSuccessor(dispatch: Dispatch): boolean {
    return Boolean(this.#db.prepare(`SELECT 1 FROM task_dispatch WHERE task_id = ?
      AND json_extract(record, '$.retryOf') = ? AND json_extract(record, '$.receipt.decision') = 'approve'`)
      .get(dispatch.taskId, dispatch.id));
  }

  finish(dispatch: Dispatch, settlement: Settlement): WorkResult | undefined {
    return this.#transaction(() => this.#finish(dispatch, settlement));
  }

  #finish(dispatch: Dispatch, settlement: Settlement): WorkResult | undefined {
    const previous = this.show(dispatch.taskId, dispatch.id).dispatch;
    const runId = previous.receipt?.runId;
    if (!runId || runId !== dispatch.receipt?.runId) return;
    const currentEpoch = this.activeFenceEpoch(dispatch.id).fenceEpoch;
    if (dispatch.fenceEpoch !== undefined && dispatch.fenceEpoch !== currentEpoch) return;
    const id = dispatch.continuation?.clientMessageId ?? runId;
    const prior = this.result(dispatch.taskId, id);
    if (prior) return prior;
    if (previous.state !== "running" || previous.continuation?.requestId !== dispatch.continuation?.requestId) return;
    assertLegalDispatchTransition(previous.state, settlement.outcome);
    const sanitizedEvidence: WorkEvidence = {
      worktree: settlement.evidence.worktree,
      baseCommit: settlement.evidence.baseCommit,
      ...(settlement.evidence.git && { git: settlement.evidence.git }),
      ...(settlement.evidence.gitDiagnostic && {
        gitDiagnostic: boundDiagnostic(settlement.evidence.gitDiagnostic, 1_024),
      }),
      checks: settlement.evidence.checks.map(({ command, exitCode }) => ({
        command: maskSecrets(command),
        exitCode,
      })),
    };
    const evidenceDigest = computeEvidenceDigest(sanitizedEvidence);
    const hasFailingHostCheck = sanitizedEvidence.checks.some((check) => check.exitCode !== null && check.exitCode !== 0);
    const latestCheckFailed = sanitizedEvidence.checks.length > 0 &&
      sanitizedEvidence.checks.at(-1)!.exitCode !== null && sanitizedEvidence.checks.at(-1)!.exitCode !== 0;
    const boundedSummary = boundDiagnostic(settlement.summary, 4_000);
    const boundedDiagnostic = settlement.diagnostic ? boundDiagnostic(settlement.diagnostic, 2_048) : undefined;
    const semanticResult: AgentSemanticResult = {
      reportedOutcome: settlement.reportedOutcome ?? (settlement.source === "daemon-recovery" ? undefined : settlement.outcome),
      summary: boundDiagnostic(settlement.reportedSummary ?? boundedSummary, 4_000),
      selfReported: settlement.reportedOutcome !== undefined || settlement.source !== "daemon-recovery",
    };
    const driftFlags: ExecutionDriftFlag[] = [];
    if ((semanticResult.reportedOutcome ?? settlement.outcome) === "complete" && hasFailingHostCheck) {
      driftFlags.push("semantic-claims-complete-with-failing-host-check");
    }
    if (!sanitizedEvidence.git && sanitizedEvidence.gitDiagnostic) {
      driftFlags.push("git-evidence-missing");
    }
    if (sanitizedEvidence.git && !sanitizedEvidence.git.clean) {
      driftFlags.push("git-uncommitted-drift");
    }
    if (
      (previous.stopEvidence && previous.stopEvidence !== "confirmed") ||
      (boundedDiagnostic?.toLowerCase().includes("unconfirmed") ?? false)
    ) {
      driftFlags.push("unconfirmed-stop-processes");
    }
    const hostObservedOutcome: WorkOutcome = settlement.outcome !== "complete"
      ? settlement.outcome
      : latestCheckFailed
        ? "failed"
        : !sanitizedEvidence.git && sanitizedEvidence.gitDiagnostic
          ? "unknown"
          : "complete";
    const correlationId = settlement.correlationId ?? dispatch.continuation?.requestId ?? runId;
    const executionReceipt: ExecutionReceipt = {
      schemaVersion: 2,
      taskId: previous.taskId,
      dispatchId: previous.id,
      runId,
      correlationId,
      fenceEpoch: currentEpoch,
      hostObservedOutcome,
      hostChecks: sanitizedEvidence.checks,
      hasFailingHostCheck,
      ...(sanitizedEvidence.git && { git: sanitizedEvidence.git }),
      ...(sanitizedEvidence.gitDiagnostic && { gitDiagnostic: sanitizedEvidence.gitDiagnostic }),
      evidenceDigest,
      driftFlags,
    };
    const result: WorkResult = {
      id, runId, taskId: previous.taskId, projectId: previous.target.project.id, dispatchId: previous.id, correlationId,
      ...(previous.continuation && { continuation: previous.continuation }),
      outcome: settlement.outcome, disposition: this.#hasSuccessor(previous) ? "late" : "recorded", at: Date.now(),
      source: { kind: settlement.source ?? "managed-adapter", harness: previous.harness, sessionPath: previous.sessionPath,
        ...(previous.codex && { codex: previous.codex }) },
      summary: boundedSummary, evidence: sanitizedEvidence, semanticResult, executionReceipt,
    };
    this.#db.prepare("INSERT INTO task_run_result VALUES (?, ?, ?)").run(id, dispatch.taskId, JSON.stringify(result));
    this.#update({ ...previous, state: settlement.outcome, diagnostic: boundedDiagnostic });
    this.#append(dispatch.taskId, { type: "result.recorded", result, dispatchId: result.dispatchId,
      projectId: result.projectId, runId });
    this.#resultRecorded(result);
    return result;
  }

  results(taskId: string, run?: string): WorkResult[] {
    const rows = run === undefined
      ? this.#db.prepare("SELECT record FROM task_run_result WHERE task_id = ? ORDER BY rowid DESC").all(taskId)
      : this.#db.prepare(`SELECT record FROM task_run_result WHERE task_id = ?
          AND (json_extract(record, '$.runId') = ? OR id = ?) ORDER BY rowid DESC`).all(taskId, run, run);
    return (rows as ResultRow[]).map(({ record }) => JSON.parse(record) as WorkResult);
  }

  result(taskId: string, id: string): WorkResult | undefined {
    const row = this.#db.prepare("SELECT record FROM task_run_result WHERE task_id = ? AND id = ?")
      .get(taskId, id) as ResultRow | undefined;
    return row && JSON.parse(row.record) as WorkResult;
  }

  forward(taskId: string, resultId: string, requestId: string, note?: string, record?: (delivery: ResultDelivery) => void): ResultDelivery {
    return this.#transaction(() => {
      const prior = this.#db.prepare("SELECT record FROM task_result_delivery WHERE task_id = ? AND request_id = ?")
        .get(taskId, requestId) as ResultRow | undefined;
      if (prior) {
        const delivery = JSON.parse(prior.record) as ResultDelivery;
        if (delivery.resultId !== resultId || delivery.note !== note) {
          throw new TaskError(4, "Result delivery request ID is already bound to different content");
        }
        record?.(delivery);
        return delivery;
      }
      const result = this.result(taskId, resultId);
      if (!result) throw new TaskError(3, `Unknown work result: ${resultId}`);
      const delivery: ResultDelivery = { requestId, resultId, note, at: Date.now() };
      this.#db.prepare("INSERT INTO task_result_delivery VALUES (?, ?, ?)").run(taskId, requestId, JSON.stringify(delivery));
      const { dispatchId, projectId, runId } = result;
      this.#append(taskId, { type: "result.forwarded", delivery, dispatchId, projectId, runId });
      record?.(delivery);
      return delivery;
    });
  }

  output(dispatch: Dispatch, text: string, replace = false): void {
    const runId = dispatch.receipt?.runId;
    if (!runId || (!text && !replace)) return;
    this.#transaction(() => {
      const prior = this.show(dispatch.taskId, dispatch.id);
      const currentEpoch = this.activeFenceEpoch(dispatch.id).fenceEpoch;
      if (dispatch.fenceEpoch !== undefined && dispatch.fenceEpoch !== currentEpoch) return;
      if (prior.dispatch.state !== "running" || prior.dispatch.receipt?.runId !== runId
          || prior.dispatch.writeEpoch !== dispatch.writeEpoch || prior.dispatch.writeRevokedAt !== undefined
          || prior.dispatch.continuation?.requestId !== dispatch.continuation?.requestId) return;
      this.#db.prepare("UPDATE task_dispatch SET output = ? WHERE id = ?")
        .run(((replace ? "" : prior.output) + text).slice(-OUTPUT_LIMIT), dispatch.id);
      this.#append(dispatch.taskId, { type: "dispatch.output", dispatchId: dispatch.id,
        projectId: dispatch.target.project.id, runId, text, ...(replace ? { replace } : {}) });
    });
  }

  #update(dispatch: Dispatch): void {
    this.#db.prepare("UPDATE task_dispatch SET state = ?, record = ? WHERE id = ?")
      .run(dispatch.state, JSON.stringify(dispatch), dispatch.id);
    this.#onLifecycle?.(dispatch);
    this.#changed(dispatch);
  }

  #changed(dispatch: Dispatch): void {
    this.#append(dispatch.taskId, { type: "dispatch.updated", dispatchId: dispatch.id,
      projectId: dispatch.target.project.id, state: dispatch.state, runId: dispatch.receipt?.runId,
      diagnostic: dispatch.diagnostic, codex: dispatch.codex });
  }
}
