import { createHash, randomUUID } from "node:crypto";
import type { DatabaseSync } from "node:sqlite";
import { TaskError } from "./task-protocol.ts";
import type { Dispatch, DispatchContinuationReceipt, DispatchEvent, DispatchProposal, DispatchReceipt } from "./dispatch-protocol.ts";

const OUTPUT_LIMIT = 128 * 1024;

type AppendDispatchEvent = (id: string, event: DispatchEvent) => void;

type DispatchRow = { record: string; output: string };
const decode = (row: DispatchRow) => JSON.parse(row.record) as Dispatch;

export class DispatchStore {
  readonly #db: DatabaseSync;
  readonly #transaction: <T>(run: () => T) => T;
  readonly #append: AppendDispatchEvent;

  constructor(db: DatabaseSync, transaction: <T>(run: () => T) => T, append: AppendDispatchEvent) {
    this.#db = db;
    this.#transaction = transaction;
    this.#append = append;
    db.exec(`
      CREATE TABLE IF NOT EXISTS task_dispatch (
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES task(id),
        state TEXT NOT NULL, record TEXT NOT NULL, output TEXT NOT NULL DEFAULT ''
      ) STRICT;
      CREATE INDEX IF NOT EXISTS task_dispatch_task ON task_dispatch(task_id);
      CREATE TABLE IF NOT EXISTS dispatch_continuation (
        dispatch_id TEXT NOT NULL REFERENCES task_dispatch(id), request_id TEXT NOT NULL,
        message TEXT NOT NULL, receipt TEXT NOT NULL, PRIMARY KEY (dispatch_id, request_id)
      ) STRICT;
    `);
    transaction(() => {
      const rows = db.prepare("SELECT record FROM task_dispatch WHERE state = 'running'").all() as DispatchRow[];
      for (const row of rows) {
        const dispatch = decode(row);
        const state = dispatch.harness === "codex" ? "unknown" : "interrupted";
        this.#update({ ...dispatch, state, diagnostic: "Daemon stopped during this run. Inspect its worktree and history." });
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

  continue(dispatch: Dispatch, requestId: string, message: string): DispatchContinuationReceipt {
    return this.#transaction(() => {
      const current = this.show(dispatch.taskId, dispatch.id).dispatch;
      if (current.state !== dispatch.state || current.continuation?.requestId !== dispatch.continuation?.requestId) {
        throw new TaskError(4, "Run changed since it was reviewed");
      }
      const receipt = { runId: current.receipt!.runId!, requestId, clientMessageId: randomUUID(), at: Date.now() };
      this.#db.prepare("INSERT INTO dispatch_continuation VALUES (?, ?, ?, ?)")
        .run(dispatch.id, requestId, message, JSON.stringify(receipt));
      this.#db.prepare("UPDATE task_dispatch SET output = '' WHERE id = ?").run(dispatch.id);
      this.#update({ ...current, continuation: receipt, state: "running", diagnostic: undefined, stopEvidence: undefined });
      this.#append(dispatch.taskId, { type: "dispatch.output", dispatchId: dispatch.id,
        projectId: dispatch.target.project.id, runId: receipt.runId, text: "", replace: true });
      return receipt;
    });
  }

  propose(id: string, proposal: DispatchProposal): Dispatch {
    const digest = createHash("sha256").update(JSON.stringify({ id, ...proposal })).digest("hex");
    const dispatch: Dispatch = { id, ...proposal, digest, state: "pending", createdAt: Date.now() };
    return this.#transaction(() => {
      this.#db.prepare("INSERT INTO task_dispatch(id, task_id, state, record) VALUES (?, ?, ?, ?)")
        .run(id, proposal.taskId, dispatch.state, JSON.stringify(dispatch));
      this.#changed(dispatch);
      return dispatch;
    });
  }

  list(taskId: string): Dispatch[] {
    return (this.#db.prepare("SELECT record FROM task_dispatch WHERE task_id = ? ORDER BY rowid DESC")
      .all(taskId) as DispatchRow[]).map(decode);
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
      const receipt: DispatchReceipt = { id: randomUUID(), dispatchId: prior.id, digest: prior.digest, decision, at: Date.now(),
        ...(decision === "approve" ? { runId: randomUUID() } : {}) };
      const updated: Dispatch = { ...prior, receipt, state: decision === "approve" ? "running" : "denied" };
      this.#update(updated);
      return updated;
    });
  }

  stale(taskId: string, id: string, diagnostic: string): void {
    this.#transaction(() => {
      const { dispatch } = this.show(taskId, id);
      if (dispatch.state === "pending") this.#update({ ...dispatch, state: "stale", diagnostic });
    });
  }

  observe(dispatch: Dispatch, change: Partial<Pick<Dispatch,
    "sessionPath" | "state" | "diagnostic" | "codex" | "pi" | "stopEvidence" | "worktreeIdentity">>): void {
    this.#transaction(() => {
      const prior = this.show(dispatch.taskId, dispatch.id).dispatch;
      if (prior.state === "running" && prior.receipt?.runId === dispatch.receipt?.runId
          && prior.continuation?.requestId === dispatch.continuation?.requestId) {
        this.#update({ ...prior, ...change });
      }
    });
  }

  output(dispatch: Dispatch, text: string, replace = false): void {
    const runId = dispatch.receipt?.runId;
    if (!runId || (!text && !replace)) return;
    this.#transaction(() => {
      const prior = this.show(dispatch.taskId, dispatch.id);
      if (prior.dispatch.state !== "running" || prior.dispatch.receipt?.runId !== runId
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
    this.#changed(dispatch);
  }

  #changed(dispatch: Dispatch): void {
    this.#append(dispatch.taskId, { type: "dispatch.updated", dispatchId: dispatch.id,
      projectId: dispatch.target.project.id, state: dispatch.state, runId: dispatch.receipt?.runId,
      diagnostic: dispatch.diagnostic, codex: dispatch.codex });
  }
}
