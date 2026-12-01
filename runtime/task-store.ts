import { randomUUID } from "node:crypto";
import { closeSync, lstatSync, openSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import type { NativeRequestEvent } from "./codex/native-request-types.ts";
import { TaskToolStore } from "./task-tool-store.ts";
import { DispatchStore } from "./dispatch-store.ts";
import { IntegrationStore } from "./integration-store.ts";
import { DeliveryStore } from "./delivery-store.ts";
import { TaskError, updateMessages } from "./task-protocol.ts";
import type {
  CuckooNotice, HomePlan, MessageReceipt, Project, RepositoryMembership, RepositoryScope, Task, TaskEvent, TaskEventData,
  TaskMessage, TaskSnapshot,
} from "./task-protocol.ts";

type TaskRow = { id: string; project: string; created_at: number };
type EventRow = { seq: number; at: number; payload: string };
type ReceiptRow = { message: string; receipt: string };

function decodeTask(row: TaskRow): Task {
  return { id: row.id, project: JSON.parse(row.project) as Project, createdAt: row.created_at };
}

function prepareDatabase(path: string): void {
  for (const filename of [path, `${path}-wal`, `${path}-shm`, `${path}-journal`]) {
    const info = lstatSync(filename, { throwIfNoEntry: false });
    if (info && (!info.isFile() || info.uid !== process.getuid?.() || info.nlink !== 1 || (info.mode & 0o077))) {
      throw new Error(`Unsafe file in Lounge task Local State: ${filename}`);
    }
    if (!info && filename === path) closeSync(openSync(path, "ax", 0o600));
  }
}

export class TaskStore {
  readonly #db: DatabaseSync;
  readonly dispatches: DispatchStore;
  readonly integration: IntegrationStore;
  readonly delivery: DeliveryStore;
  readonly tools: TaskToolStore;

  constructor(path: string) {
    prepareDatabase(path);
    this.#db = new DatabaseSync(path);
    this.#db.exec(`
      PRAGMA journal_mode = WAL;
      PRAGMA synchronous = FULL;
      PRAGMA foreign_keys = ON;
      CREATE TABLE IF NOT EXISTS task (
        id TEXT PRIMARY KEY, project TEXT NOT NULL, created_at INTEGER NOT NULL
      ) STRICT;
      CREATE TABLE IF NOT EXISTS task_event (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES task(id),
        at INTEGER NOT NULL, payload TEXT NOT NULL
      ) STRICT;
      CREATE INDEX IF NOT EXISTS task_events ON task_event(task_id, seq);
      CREATE INDEX IF NOT EXISTS native_request_events ON task_event(task_id, seq DESC)
        WHERE json_extract(payload, '$.type') = 'codex.request.updated';
      CREATE INDEX IF NOT EXISTS cuckoo_events ON task_event(task_id, seq DESC)
        WHERE json_extract(payload, '$.type') = 'cuckoo.notice';
      CREATE TABLE IF NOT EXISTS task_request (
        task_id TEXT NOT NULL REFERENCES task(id), id TEXT NOT NULL,
        message TEXT NOT NULL, receipt TEXT NOT NULL, PRIMARY KEY(task_id, id)
      ) STRICT;
      CREATE TABLE IF NOT EXISTS task_turn (
        task_id TEXT PRIMARY KEY REFERENCES task(id), assistant_id TEXT NOT NULL
      ) STRICT;
      CREATE TABLE IF NOT EXISTS task_repository (
        task_id TEXT NOT NULL REFERENCES task(id), project_id TEXT NOT NULL, project TEXT NOT NULL,
        PRIMARY KEY(task_id, project_id)
      ) STRICT;
      CREATE TABLE IF NOT EXISTS task_repository_scope (
        scope_id TEXT PRIMARY KEY COLLATE NOCASE, task_id TEXT NOT NULL, project_id TEXT NOT NULL, evidence TEXT NOT NULL,
        FOREIGN KEY(task_id, project_id) REFERENCES task_repository(task_id, project_id)
      ) STRICT;
      INSERT OR IGNORE INTO task_repository(task_id, project_id, project)
        SELECT id, json_extract(project, '$.id'), project FROM task;
    `);
    this.#transaction(() => {
      const pending = this.#db.prepare("SELECT task_id, assistant_id FROM task_turn").all() as
        { task_id: string; assistant_id: string }[];
      for (const row of pending) {
        this.append(row.task_id, { type: "message.settled", messageId: row.assistant_id, status: "interrupted",
          diagnostic: "Daemon stopped during this reply. Send a new message to continue." });
      }
      this.#db.exec("DELETE FROM task_turn");
    });
    this.tools = new TaskToolStore(this.#db, (run) => this.#transaction(run));
    this.integration = new IntegrationStore(this.#db, (run) => this.#transaction(run), (id, event) => this.append(id, event));
    this.delivery = new DeliveryStore(this.#db, (run) => this.#transaction(run), (id, event) => this.append(id, event));
    this.dispatches = new DispatchStore(this.#db, (run) => this.#transaction(run), (id, event) => this.append(id, event),
      (result) => this.integration.enqueueResult(result));
  }

  close(): void {
    this.#db.close();
  }

  #transaction<T>(run: () => T): T {
    this.#db.exec("BEGIN IMMEDIATE");
    try {
      const result = run();
      this.#db.exec("COMMIT");
      return result;
    } catch (error) {
      this.#db.exec("ROLLBACK");
      throw error;
    }
  }

  create(project: Project, id: string): Task {
    return this.#transaction(() => {
      const existing = this.get(id);
      if (existing) {
        if (existing.project.id !== project.id) throw new TaskError(4, "Task already belongs to another project");
        return existing;
      }
      const createdAt = Date.now();
      this.#db.prepare("INSERT INTO task VALUES (?, ?, ?)").run(id, JSON.stringify(project), createdAt);
      this.#db.prepare("INSERT INTO task_repository VALUES (?, ?, ?)").run(id, project.id, JSON.stringify(project));
      this.append(id, { type: "task.opened" });
      return { id, project, createdAt };
    });
  }

  get(id: string): Task | undefined {
    const row = this.#db.prepare("SELECT * FROM task WHERE id = ?").get(id) as TaskRow | undefined;
    return row && decodeTask(row);
  }

  list(): Task[] {
    const rows = this.#db.prepare("SELECT * FROM task ORDER BY created_at DESC, id").all() as TaskRow[];
    return rows.map(decodeTask);
  }

  repositories(id: string): RepositoryMembership[] {
    if (!this.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
    const rows = this.#db.prepare("SELECT project_id, project FROM task_repository WHERE task_id = ? ORDER BY rowid")
      .all(id) as { project_id: string; project: string }[];
    const scopeRows = this.#db.prepare("SELECT project_id, evidence FROM task_repository_scope WHERE task_id = ? ORDER BY scope_id")
      .all(id) as { project_id: string; evidence: string }[];
    const scopes = new Map<string, RepositoryScope[]>();
    for (const row of scopeRows) {
      const entries = scopes.get(row.project_id) ?? [];
      entries.push(JSON.parse(row.evidence) as RepositoryScope);
      scopes.set(row.project_id, entries);
    }
    return rows.map((row) => ({ project: JSON.parse(row.project) as Project, scopes: scopes.get(row.project_id) ?? [] }));
  }

  repository(id: string, projectId: string): RepositoryMembership {
    const repository = this.repositories(id).find(({ project }) => project.id.toLowerCase() === projectId.toLowerCase());
    if (!repository) throw new TaskError(3, `Repository ${projectId} is not part of task ${id}`);
    return repository;
  }

  addRepository(id: string, project: Project): RepositoryMembership {
    if (!this.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
    return this.#transaction(() => {
      const { changes } = this.#db.prepare("INSERT OR IGNORE INTO task_repository VALUES (?, ?, ?)")
        .run(id, project.id, JSON.stringify(project));
      if (changes) this.append(id, { type: "repository.added", projectId: project.id });
      return this.repository(id, project.id);
    });
  }

  repositoryScope(id: string, projectId: string, scopeId: string): RepositoryScope | undefined {
    const row = this.#db.prepare("SELECT task_id, project_id, evidence FROM task_repository_scope WHERE scope_id = ?")
      .get(scopeId) as { task_id: string; project_id: string; evidence: string } | undefined;
    if (!row) return;
    if (row.task_id !== id || row.project_id !== projectId) {
      throw new TaskError(4, `Scope ${scopeId} is already linked to another task or repository`);
    }
    return JSON.parse(row.evidence) as RepositoryScope;
  }

  linkRepositoryScope(id: string, scope: RepositoryScope): void {
    const projectId = this.repository(id, scope.projectId).project.id;
    this.#transaction(() => {
      const previous = this.repositoryScope(id, projectId, scope.id);
      if (JSON.stringify(previous) === JSON.stringify(scope)) return;
      this.#db.prepare(`INSERT INTO task_repository_scope VALUES (?, ?, ?, ?)
        ON CONFLICT(scope_id) DO UPDATE SET scope_id = excluded.scope_id, evidence = excluded.evidence`)
        .run(scope.id, id, projectId, JSON.stringify(scope));
      this.append(id, { type: "repository.scope-linked", projectId, scopeId: scope.id });
    });
  }

  notices(): CuckooNotice[] {
    const rows = this.#db.prepare(`
      WITH notices AS (
        SELECT seq, payload, row_number() OVER (
          PARTITION BY task_id, json_extract(payload, '$.notice.locator.sessionId') ORDER BY seq DESC
        ) AS recent FROM task_event WHERE json_extract(payload, '$.type') = 'cuckoo.notice'
      )
      SELECT payload FROM notices WHERE recent = 1 ORDER BY seq DESC LIMIT 100
    `).all() as { payload: string }[];
    return rows.map(({ payload }) => (JSON.parse(payload) as Extract<TaskEventData, { type: "cuckoo.notice" }>).notice);
  }

  nativeRequests(taskId?: string, dispatchId?: string): (NativeRequestEvent & { taskId: string })[] {
    const filter = taskId === undefined ? "" : "AND task_id = ?";
    const dispatch = dispatchId === undefined ? "" : "AND json_extract(payload, '$.request.dispatchId') = ?";
    const rows = this.#db.prepare(`
      WITH native AS (
        SELECT task_id, seq, payload, row_number() OVER (
          PARTITION BY task_id, json_extract(payload, '$.request.id') ORDER BY seq DESC
        ) AS recent FROM task_event WHERE json_extract(payload, '$.type') = 'codex.request.updated' ${filter} ${dispatch}
      )
      SELECT task_id, payload FROM native WHERE recent = 1 ORDER BY seq DESC
    `).all(...[taskId, dispatchId].filter((value) => value !== undefined)) as { task_id: string; payload: string }[];
    return rows.map(({ task_id, payload }) => ({ ...(JSON.parse(payload) as NativeRequestEvent), taskId: task_id }));
  }

  append(id: string, event: TaskEventData): void {
    this.#db.prepare("INSERT INTO task_event(task_id, at, payload) VALUES (?, ?, ?)")
      .run(id, Date.now(), JSON.stringify(event));
  }

  recordNotice(notice: CuckooNotice): boolean {
    const { taskId } = notice.locator;
    if (this.#db.prepare(`SELECT 1 FROM task_event WHERE task_id = ?
      AND json_extract(payload, '$.type') = 'cuckoo.notice' AND json_extract(payload, '$.notice.id') = ?`)
      .get(taskId, notice.id)) return false;
    this.append(taskId, { type: "cuckoo.notice", notice });
    return true;
  }

  events(id: string, after: number, limit = -1): { events: TaskEvent[]; lastSeq: number } {
    if (!this.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
    const rows = this.#db.prepare("SELECT seq, at, payload FROM task_event WHERE task_id = ? AND seq > ? ORDER BY seq LIMIT ?")
      .all(id, after, limit) as EventRow[];
    const events = rows.map(({ seq, at, payload }) => ({
      ...(JSON.parse(payload) as TaskEventData), seq, at, taskId: id,
    }));
    return { events, lastSeq: events.at(-1)?.seq ?? after };
  }

  snapshot(id: string): TaskSnapshot {
    const task = this.get(id);
    if (!task) throw new TaskError(3, `Unknown Lounge task: ${id}`);
    const { events, lastSeq } = this.events(id, 0);
    const messages = new Map<string, TaskMessage>();
    const homePlans: HomePlan[] = [];
    const resultDeliveries: NonNullable<TaskSnapshot["resultDeliveries"]> = [];
    for (const event of events) {
      if (event.type === "home.plan.previewed") homePlans.push(event.plan);
      else if (event.type === "result.forwarded") resultDeliveries.push(event.delivery);
      else updateMessages(messages, event);
    }
    const results = this.dispatches.results(id).reverse();
    return { task, messages: [...messages.values()], lastSeq, ...(homePlans.length && { homePlans }),
      ...(results.length && { results }), ...(resultDeliveries.length && { resultDeliveries }) };
  }

  accept(id: string, requestId: string, message: string): { receipt: MessageReceipt; accepted: boolean } {
    return this.#transaction(() => {
      const prior = this.#db.prepare("SELECT message, receipt FROM task_request WHERE task_id = ? AND id = ?")
        .get(id, requestId) as ReceiptRow | undefined;
      if (prior) {
        if (prior.message !== message) throw new TaskError(4, "Request ID is already bound to different text");
        return { receipt: JSON.parse(prior.receipt) as MessageReceipt, accepted: false };
      }
      if (this.#db.prepare("SELECT 1 FROM task_turn WHERE task_id = ?").get(id)) {
        throw new TaskError(3, "Wait for the current Lounge reply before sending a new message");
      }
      const receipt = { taskId: id, requestId, messageId: randomUUID(), assistantId: randomUUID() };
      const at = Date.now();
      this.append(id, { type: "message.opened", message: { id: receipt.messageId, role: "user",
        text: message, status: "complete", at } });
      this.append(id, { type: "message.opened", message: { id: receipt.assistantId, role: "assistant",
        text: "", status: "streaming", at } });
      this.#db.prepare("INSERT INTO task_turn VALUES (?, ?)").run(id, receipt.assistantId);
      this.#db.prepare("INSERT INTO task_request VALUES (?, ?, ?, ?)").run(id, requestId, message, JSON.stringify(receipt));
      return { receipt, accepted: true };
    });
  }

  settle(id: string, event: Extract<TaskEventData, { type: "message.settled" }>, notice: CuckooNotice): void {
    this.#transaction(() => {
      this.append(id, event);
      this.append(id, { type: "cuckoo.notice", notice });
      this.#db.prepare("DELETE FROM task_turn WHERE task_id = ? AND assistant_id = ?").run(id, event.messageId);
    });
  }
}
