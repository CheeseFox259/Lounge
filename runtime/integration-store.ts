import type { DatabaseSync } from "node:sqlite";
import type { IntegrationEvent, IntegrationReceipt, IntegrationSource, IntegrationTarget } from "./integration-protocol.ts";
import type { WorkResult } from "./orchestration-protocol.ts";
import { TaskError } from "./task-protocol.ts";

type Row = { record: string };
const targetRow = ({ record }: Row) => JSON.parse(record) as IntegrationTarget;
const receiptRow = ({ record }: Row) => JSON.parse(record) as IntegrationReceipt;

export class IntegrationStore {
  readonly #db: DatabaseSync;
  readonly #transaction: <T>(run: () => T) => T;
  readonly #append: (id: string, event: IntegrationEvent) => void;

  constructor(db: DatabaseSync, transaction: <T>(run: () => T) => T,
    append: (id: string, event: IntegrationEvent) => void) {
    this.#db = db;
    this.#transaction = transaction;
    this.#append = append;
    db.exec(`
      CREATE TABLE IF NOT EXISTS task_integration_target (
        task_id TEXT NOT NULL REFERENCES task(id), project_id TEXT NOT NULL, record TEXT NOT NULL,
        PRIMARY KEY (task_id, project_id)
      ) STRICT;
      CREATE TABLE IF NOT EXISTS task_integration_receipt (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, project_id TEXT NOT NULL,
        request_id TEXT NOT NULL, result_id TEXT NOT NULL, state TEXT NOT NULL, record TEXT NOT NULL,
        UNIQUE (task_id, request_id),
        FOREIGN KEY (task_id, project_id) REFERENCES task_integration_target(task_id, project_id)
      ) STRICT;
      CREATE TABLE IF NOT EXISTS task_integration_request (
        task_id TEXT NOT NULL REFERENCES task(id), request_id TEXT NOT NULL,
        sequence INTEGER NOT NULL REFERENCES task_integration_receipt(sequence), PRIMARY KEY (task_id, request_id)
      ) STRICT;
      CREATE INDEX IF NOT EXISTS task_integration_queue
        ON task_integration_receipt(task_id, project_id, state, sequence);
      CREATE INDEX IF NOT EXISTS task_integration_sources
        ON task_integration_receipt(task_id, result_id, sequence);
    `);
    transaction(() => {
      for (const receipt of (db.prepare(`SELECT record FROM task_integration_receipt
          WHERE state IN ('queued', 'checking')`).all() as Row[]).map(receiptRow)) {
        this.#write({ ...receipt, state: "interrupted",
          diagnostic: "Daemon stopped before the Git update. Submit a new request to run checks again." });
      }
    });
  }

  configure(target: IntegrationTarget): IntegrationTarget {
    return this.#transaction(() => {
      const prior = this.target(target.taskId, target.projectId);
      if (prior) {
        if (JSON.stringify(prior) !== JSON.stringify(target)) {
          throw new TaskError(4, "This task already uses a different integration base or check policy for that repository");
        }
        return prior;
      }
      if (this.targets(target.taskId).some((item) => item.gitDirectory === target.gitDirectory && item.ref === target.ref)) {
        throw new TaskError(4, "This Git repository already has an integration target in the task");
      }
      this.#db.prepare("INSERT INTO task_integration_target VALUES (?, ?, ?)")
        .run(target.taskId, target.projectId, JSON.stringify(target));
      return target;
    });
  }

  targets(taskId: string, project?: string): IntegrationTarget[] {
    const rows = project === undefined
      ? this.#db.prepare("SELECT record FROM task_integration_target WHERE task_id = ? ORDER BY rowid").all(taskId)
      : this.#db.prepare("SELECT record FROM task_integration_target WHERE task_id = ? AND project_id = ?").all(taskId, project);
    return (rows as Row[]).map(targetRow);
  }

  target(taskId: string, project: string): IntegrationTarget | undefined {
    return this.targets(taskId, project)[0];
  }

  receipts(taskId: string, project?: string, limit = -1): IntegrationReceipt[] {
    const rows = project === undefined
      ? this.#db.prepare(`SELECT record FROM task_integration_receipt
          WHERE task_id = ? ORDER BY sequence DESC LIMIT ?`).all(taskId, limit)
      : this.#db.prepare(`SELECT record FROM task_integration_receipt
          WHERE task_id = ? AND project_id = ? ORDER BY sequence DESC LIMIT ?`).all(taskId, project, limit);
    return (rows as Row[]).map(receiptRow);
  }

  request(taskId: string, requestId: string): IntegrationReceipt | undefined {
    const row = this.#db.prepare(`SELECT record FROM task_integration_receipt JOIN task_integration_request USING (sequence)
      WHERE task_integration_request.task_id = ? AND task_integration_request.request_id = ?`)
      .get(taskId, requestId) as Row | undefined;
    return row && receiptRow(row);
  }

  receipt(taskId: string, project: string, sequence: number): IntegrationReceipt | undefined {
    const row = this.#db.prepare(`SELECT record FROM task_integration_receipt
      WHERE task_id = ? AND project_id = ? AND sequence = ?`).get(taskId, project, sequence) as Row | undefined;
    return row && receiptRow(row);
  }

  next(target: IntegrationTarget): IntegrationReceipt | undefined {
    const row = this.#db.prepare(`SELECT record FROM task_integration_receipt
      WHERE task_id = ? AND project_id = ? AND state = 'queued' ORDER BY sequence LIMIT 1`)
      .get(target.taskId, target.projectId) as Row | undefined;
    return row && receiptRow(row);
  }

  advancing(): IntegrationReceipt[] {
    return (this.#db.prepare("SELECT record FROM task_integration_receipt WHERE state = 'advancing'")
      .all() as Row[]).map(receiptRow);
  }

  latestIntegrated(taskId: string, projectId: string): IntegrationReceipt | undefined {
    const row = this.#db.prepare(`SELECT record FROM task_integration_receipt
      WHERE task_id = ? AND project_id = ? AND state = 'integrated' ORDER BY sequence DESC LIMIT 1`)
      .get(taskId, projectId) as Row | undefined;
    return row && receiptRow(row);
  }

  /** Called in the transaction that records the result. */
  enqueueResult(result: WorkResult): IntegrationTarget | undefined {
    if (result.outcome !== "complete" || result.disposition !== "recorded" || !result.evidence.git?.clean ||
      result.evidence.git.headCommit === result.evidence.baseCommit) return;
    if (result.executionReceipt && result.executionReceipt.hostObservedOutcome !== "complete") return;
    const target = this.target(result.taskId, result.projectId);
    if (!target) return;
    this.#enqueue(target, result, `result:${result.id}`);
    return target;
  }

  submit(target: IntegrationTarget, result: WorkResult, requestId: string): IntegrationReceipt {
    return this.#transaction(() => this.#enqueue(target, result, requestId));
  }

  #enqueue(target: IntegrationTarget, result: WorkResult, requestId: string): IntegrationReceipt {
    const { taskId, projectId } = target;
    const prior = this.request(taskId, requestId);
    if (prior) {
      if (prior.target.projectId !== projectId || prior.source.resultId !== result.id) {
        throw new TaskError(4, "Integration request ID is already bound to another repository or result");
      }
      return prior;
    }
    const existing = this.#db.prepare(`SELECT record FROM task_integration_receipt
      WHERE task_id = ? AND result_id = ? AND state IN ('queued','checking','advancing','integrated')
      ORDER BY sequence DESC LIMIT 1`).get(taskId, result.id) as Row | undefined;
    if (existing) {
      const receipt = receiptRow(existing);
      this.#bind(taskId, requestId, receipt.sequence);
      return receipt;
    }
    const git = result.evidence.git;
    if (result.taskId !== taskId || result.projectId !== projectId || result.outcome !== "complete" ||
      result.disposition !== "recorded" || !git?.clean || git.headCommit === result.evidence.baseCommit ||
      (result.executionReceipt && result.executionReceipt.hostObservedOutcome !== "complete")) {
      throw new TaskError(4, "Integration requires a successful result with a distinct clean commit from this repository");
    }
    const source: IntegrationSource = { resultId: result.id, runId: result.runId, dispatchId: result.dispatchId,
      worktree: result.evidence.worktree, commit: git.headCommit };
    const row = this.#db.prepare(`INSERT INTO task_integration_receipt
      (task_id, project_id, request_id, result_id, state, record) VALUES (?, ?, ?, ?, 'queued', '{}')`)
      .run(taskId, projectId, requestId, result.id);
    const repairOf = result.continuation?.repairOf;
    const receipt: IntegrationReceipt = { sequence: Number(row.lastInsertRowid), requestId, target, source,
      state: "queued", at: Date.now(), ...(repairOf !== undefined && { repairOf }) };
    this.#bind(taskId, requestId, receipt.sequence);
    return this.#write(receipt);
  }

  #bind(taskId: string, requestId: string, sequence: number): void {
    this.#db.prepare("INSERT INTO task_integration_request VALUES (?, ?, ?)").run(taskId, requestId, sequence);
  }

  update(receipt: IntegrationReceipt, change: Partial<IntegrationReceipt>): IntegrationReceipt {
    return this.#transaction(() => this.#write({ ...receipt, ...change }));
  }

  #write(receipt: IntegrationReceipt): IntegrationReceipt {
    this.#db.prepare("UPDATE task_integration_receipt SET state = ?, record = ? WHERE sequence = ?")
      .run(receipt.state, JSON.stringify(receipt), receipt.sequence);
    const { requestId, sequence, state, target: { taskId, projectId }, source: { dispatchId, runId } } = receipt;
    this.#append(taskId, { type: "integration.updated", projectId, dispatchId, runId, requestId, sequence, state });
    return receipt;
  }
}
