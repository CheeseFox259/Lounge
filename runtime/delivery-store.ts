import type { DatabaseSync } from "node:sqlite";
import type { DeliveryEvent, DeliveryReceipt, DeliveryTarget } from "./delivery-protocol.ts";
import { TaskError } from "./task-protocol.ts";

type Row = { record: string };
const receiptRow = ({ record }: Row) => JSON.parse(record) as DeliveryReceipt;

export class DeliveryStore {
  readonly #db: DatabaseSync;
  readonly #transaction: <T>(run: () => T) => T;
  readonly #append: (id: string, event: DeliveryEvent) => void;

  constructor(db: DatabaseSync, transaction: <T>(run: () => T) => T, append: (id: string, event: DeliveryEvent) => void) {
    this.#db = db;
    this.#transaction = transaction;
    this.#append = append;
    db.exec(`
      CREATE TABLE IF NOT EXISTS task_delivery_target (
        task_id TEXT NOT NULL, project_id TEXT NOT NULL, record TEXT NOT NULL,
        PRIMARY KEY(task_id, project_id),
        FOREIGN KEY(task_id, project_id) REFERENCES task_repository(task_id, project_id)
      ) STRICT;
      CREATE TABLE IF NOT EXISTS task_delivery_receipt (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, project_id TEXT NOT NULL,
        request_id TEXT NOT NULL, state TEXT NOT NULL, record TEXT NOT NULL,
        UNIQUE(task_id, request_id),
        FOREIGN KEY(task_id, project_id) REFERENCES task_repository(task_id, project_id)
      ) STRICT;
      CREATE INDEX IF NOT EXISTS task_delivery_receipts_for_project
        ON task_delivery_receipt(task_id, project_id, sequence DESC);
    `);
    transaction(() => {
      for (const receipt of this.#unfinished("checking")) {
        this.#write({ ...receipt, state: "interrupted", diagnostic: "Daemon stopped before delivery. Submit a new request to retry." });
      }
    });
  }

  target(taskId: string, projectId: string): DeliveryTarget | undefined {
    const row = this.#db.prepare("SELECT record FROM task_delivery_target WHERE task_id = ? AND project_id = ?")
      .get(taskId, projectId) as Row | undefined;
    return row && JSON.parse(row.record) as DeliveryTarget;
  }

  authorize(target: DeliveryTarget): DeliveryTarget {
    const { taskId, projectId, ref, repository, gitDirectory } = target;
    return this.#transaction(() => {
      const current = this.target(taskId, projectId);
      if (current?.ref === ref && current.repository === repository && current.gitDirectory === gitDirectory) return current;
      this.#checkAdvancing(taskId, projectId);
      this.#db.prepare(`INSERT INTO task_delivery_target VALUES (?, ?, ?)
        ON CONFLICT(task_id, project_id) DO UPDATE SET record = excluded.record`)
        .run(taskId, projectId, JSON.stringify(target));
      this.#append(taskId, { type: "delivery.updated", projectId });
      return target;
    });
  }

  revoke(taskId: string, projectId: string): boolean {
    return this.#transaction(() => {
      this.#checkAdvancing(taskId, projectId);
      const changes = this.#db.prepare("DELETE FROM task_delivery_target WHERE task_id = ? AND project_id = ?")
        .run(taskId, projectId).changes;
      if (changes) this.#append(taskId, { type: "delivery.updated", projectId });
      return Boolean(changes);
    });
  }

  #checkAdvancing(taskId: string, projectId: string): void {
    if (this.#db.prepare(`SELECT 1 FROM task_delivery_receipt
        WHERE task_id = ? AND project_id = ? AND state = 'advancing'`).get(taskId, projectId)) {
      throw new TaskError(4, "A Git reference update is in progress. Review its receipt before changing delivery authorization.");
    }
  }

  request(taskId: string, requestId: string): DeliveryReceipt | undefined {
    const row = this.#db.prepare("SELECT record FROM task_delivery_receipt WHERE task_id = ? AND request_id = ?")
      .get(taskId, requestId) as Row | undefined;
    return row && receiptRow(row);
  }

  receipts(taskId: string, projectId?: string, limit = -1): DeliveryReceipt[] {
    const rows = projectId === undefined
      ? this.#db.prepare("SELECT record FROM task_delivery_receipt WHERE task_id = ? ORDER BY sequence DESC LIMIT ?")
        .all(taskId, limit)
      : this.#db.prepare(`SELECT record FROM task_delivery_receipt
          WHERE task_id = ? AND project_id = ? ORDER BY sequence DESC LIMIT ?`).all(taskId, projectId, limit);
    return (rows as Row[]).map(receiptRow);
  }

  begin(receipt: DeliveryReceipt): void {
    this.#transaction(() => {
      const { requestId, taskId, projectId, state } = receipt;
      this.#db.prepare(`INSERT INTO task_delivery_receipt(task_id, project_id, request_id, state, record) VALUES (?, ?, ?, ?, ?)`)
        .run(taskId, projectId, requestId, state, JSON.stringify(receipt));
      this.#append(taskId, { type: "delivery.updated", projectId, requestId, state });
    });
  }

  update(receipt: DeliveryReceipt, change: Partial<DeliveryReceipt>): DeliveryReceipt {
    return this.#transaction(() => this.#write({ ...receipt, ...change }));
  }

  advancing(): DeliveryReceipt[] {
    return this.#unfinished("advancing");
  }

  #unfinished(state: "checking" | "advancing"): DeliveryReceipt[] {
    return (this.#db.prepare("SELECT record FROM task_delivery_receipt WHERE state = ?").all(state) as Row[]).map(receiptRow);
  }

  #write(receipt: DeliveryReceipt): DeliveryReceipt {
    const { taskId, projectId, requestId, state } = receipt;
    this.#db.prepare("UPDATE task_delivery_receipt SET state = ?, record = ? WHERE task_id = ? AND request_id = ?")
      .run(state, JSON.stringify(receipt), taskId, requestId);
    this.#append(taskId, { type: "delivery.updated", projectId, requestId, state });
    return receipt;
  }
}
