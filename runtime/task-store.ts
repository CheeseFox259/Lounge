import { TaskTimeline } from "./task-timeline.ts";
import { randomUUID } from "node:crypto";
import { closeSync, lstatSync, openSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { AgentMailboxStore } from "./agent-mailbox.ts";
import { EmergencePlanner } from "./context/emergence-planning.ts";
import { KnowledgeCandidateStore } from "./knowledge-fts.ts";
import type { NativeRequestEvent } from "./codex/native-request-types.ts";
import { TaskToolStore } from "./task-tool-store.ts";
import { DispatchStore } from "./dispatch-store.ts";
import { IntegrationStore } from "./integration-store.ts";
import { DeliveryStore } from "./delivery-store.ts";
import {
  TASK_STORE_SCHEMA_VERSION,
  runTaskStoreMigrations,
  type MigrationOptions,
  type MigrationReport,
} from "./migrations/task-store-migrations.ts";
import { TaskError, updateMessages } from "./task-protocol.ts";
import type {
  CompactionRecord, CuckooNotice, CuckooPreferences, HomePlan, MessageReceipt, Project, RepositoryMembership, RepositoryScope, Task, TaskEvent, TaskEventData,
  PendingInput, TaskMessage, TaskSnapshot, TurnTool,
} from "./task-protocol.ts";

type TaskRow = { id: string; project: string; created_at: number; auto_approve_sandbox?: number; custom_title?: string | null; first_prompt?: string | null };
type EventRow = { seq: number; at: number; payload: string };
type ReceiptRow = { message: string; receipt: string };

function taskTitle(raw?: string | null): string | undefined {
  if (!raw) return undefined;
  const line = raw.replace(/\s+/g, " ").trim();
  if (!line) return undefined;
  return line.length > 42 ? `${line.slice(0, 41)}…` : line;
}

function decodeTask(row: TaskRow): Task {
  const title = taskTitle(row.custom_title) ?? taskTitle(row.first_prompt);
  return {
    id: row.id, project: JSON.parse(row.project) as Project, createdAt: row.created_at,
    ...(title && { title }),
    ...(row.auto_approve_sandbox ? { autoApproveSandbox: true } : {}),
  };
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

export type AuditEventRow = {
  seq: number;
  taskId: string;
  at: number;
  category: string;
  eventType: string;
  correlationId?: string;
  turnId?: string;
  dispatchId?: string;
  runId?: string;
  operationId?: string;
  payload: TaskEventData;
};

function extractEventCorrelation(event: TaskEventData): {
  category: string;
  correlationId?: string;
  turnId?: string;
  dispatchId?: string;
  runId?: string;
  operationId?: string;
} {
  const category = event.type.split(".")[0] ?? "task";
  const record = event as Record<string, unknown>;
  const dispatchId = typeof record.dispatchId === "string"
    ? record.dispatchId
    : typeof (record.result as { dispatchId?: unknown } | undefined)?.dispatchId === "string"
      ? (record.result as { dispatchId: string }).dispatchId
      : undefined;
  const runId = typeof record.runId === "string"
    ? record.runId
    : typeof (record.result as { runId?: unknown } | undefined)?.runId === "string"
      ? (record.result as { runId: string }).runId
      : undefined;
  const turnId = typeof record.messageId === "string"
    ? record.messageId
    : typeof (record.message as { id?: unknown } | undefined)?.id === "string"
      ? (record.message as { id: string }).id
      : undefined;
  const operationId = typeof record.requestId === "string"
    ? record.requestId
    : typeof (record.delivery as { requestId?: unknown } | undefined)?.requestId === "string"
      ? (record.delivery as { requestId: string }).requestId
      : typeof (record.plan as { digest?: unknown } | undefined)?.digest === "string"
        ? (record.plan as { digest: string }).digest
        : undefined;
  const correlationId = (typeof record.correlationId === "string" ? record.correlationId : undefined)
    ?? (typeof (record.result as { correlationId?: unknown } | undefined)?.correlationId === "string"
      ? (record.result as { correlationId: string }).correlationId
      : undefined)
    ?? (typeof record.messageId === "string" ? record.messageId : undefined)
    ?? runId ?? dispatchId ?? operationId;
  return { category, correlationId, turnId, dispatchId, runId, operationId };
}

export class TaskStore {
  readonly #db: DatabaseSync;
  #txDepth = 0;
  readonly migration: MigrationReport;
  readonly dispatches: DispatchStore;
  readonly integration: IntegrationStore;
  readonly delivery: DeliveryStore;
  readonly tools: TaskToolStore;
  readonly mailbox: AgentMailboxStore;
  readonly candidates: KnowledgeCandidateStore;
  readonly planner: EmergencePlanner;

  constructor(path: string, recover = true, migrationOptions: Omit<MigrationOptions, "dbPath"> = {}) {
    if (path !== ":memory:") prepareDatabase(path);
    this.#db = new DatabaseSync(path);
    try {
      this.#db.exec(`
        PRAGMA journal_mode = WAL;
        PRAGMA synchronous = FULL;
        PRAGMA foreign_keys = ON;
      `);
      this.migration = runTaskStoreMigrations(this.#db, { dbPath: path, ...migrationOptions });
      if (recover) this.#transaction(() => {
        const pending = this.#db.prepare("SELECT task_id, assistant_id FROM task_turn").all() as
          { task_id: string; assistant_id: string }[];
        for (const row of pending) {
          this.append(row.task_id, { type: "message.settled", messageId: row.assistant_id, status: "interrupted",
            diagnostic: "Daemon stopped during this reply. Send a new message to continue." });
          this.#settleTurnTools(row.task_id, row.assistant_id);
        }
        for (const { task_id } of this.#db.prepare("SELECT DISTINCT task_id FROM task_turn_input").all() as { task_id: string }[]) {
          for (const input of this.pendingInputs(task_id)) {
            if (input.state === "pending") this.#saveInput(task_id, { ...input, state: "paused" });
          }
        }
        this.#db.exec("DELETE FROM task_turn");
      });
      this.tools = new TaskToolStore(this.#db, (run) => this.#transaction(run));
      this.candidates = new KnowledgeCandidateStore(this.#db, (run) => this.#transaction(run));
      this.planner = new EmergencePlanner(this.#db, (run) => this.#transaction(run));
      this.integration = new IntegrationStore(this.#db, (run) => this.#transaction(run), (id, event) => this.append(id, event));
      this.delivery = new DeliveryStore(this.#db, (run) => this.#transaction(run), (id, event) => this.append(id, event));
      this.mailbox = new AgentMailboxStore({
        db: this.#db,
        transaction: (run) => this.#transaction(run),
        recoveredAfterRestart: recover,
        verifyArtifactRef: (taskId, ref, projectId) => {
          const result = this.dispatches.result(taskId, ref);
          if (result) return !projectId || result.projectId === projectId;
          const matchingDispatch = this.dispatches.list(taskId).find((d) => d.id === ref || d.receipt?.runId === ref);
          if (matchingDispatch) return !projectId || matchingDispatch.target.project.id === projectId;
          return false;
        },
        onMailboxEvent: (taskId, info) => {
          const payload = info.payload as { messageId: string; fromAgentId: string; toAgentId: string; deliveryState: string };
          this.append(taskId, {
            type: "agent.message",
            messageId: payload.messageId,
            fromAgentId: payload.fromAgentId,
            toAgentId: payload.toAgentId,
            deliveryState: payload.deliveryState,
          });
        },
      });
      this.dispatches = new DispatchStore(
        this.#db,
        (run) => this.#transaction(run),
        (id, event) => this.append(id, event),
        (result) => this.integration.enqueueResult(result),
        recover,
        (dispatch) => {
          const identityId = `dispatch:${dispatch.id}`;
          const state = dispatch.writeRevokedAt !== undefined
            ? "revoked"
            : dispatch.state === "running"
              ? "active"
              : dispatch.state === "pending"
                ? "waiting"
                : "stopped";
          const epoch = dispatch.fenceEpoch ?? 1;
          const existing = this.mailbox.getIdentity(dispatch.taskId, identityId);
          if (existing && epoch > existing.fenceEpoch) {
            this.mailbox.fenceAgentEpoch(dispatch.taskId, identityId, epoch);
          }
          this.mailbox.registerIdentity({
            id: identityId,
            taskId: dispatch.taskId,
            kind: "dispatch",
            harness: dispatch.harness,
            role: dispatch.role,
            projectId: dispatch.target.project.id,
            dispatchId: dispatch.id,
            fenceEpoch: epoch,
            capabilities: dispatch.harness === "pi" ? ["dynamic_messaging"] : [],
            state,
          });
        },
      );
      if (recover) {
        for (const task of this.list()) {
          if (this.#db.prepare("SELECT 1 FROM agent_identity WHERE id = ?").get(`coordinator:${task.id}`)) {
            this.mailbox.markStopped(task.id, true);
          }
        }
      }
    } catch (error) {
      this.#db.close();
      throw error;
    }
  }

  schemaVersion(): number {
    const row = this.#db.prepare("PRAGMA user_version").get() as { user_version: number } | undefined;
    return Number(row?.user_version ?? TASK_STORE_SCHEMA_VERSION);
  }

  close(): void {
    this.#db.close();
  }

  #transaction<T>(run: () => T): T {
    if (this.#txDepth > 0) {
      this.#txDepth += 1;
      try {
        return run();
      } finally {
        this.#txDepth -= 1;
      }
    }
    this.#db.exec("BEGIN IMMEDIATE");
    this.#txDepth = 1;
    try {
      const result = run();
      this.#db.exec("COMMIT");
      return result;
    } catch (error) {
      this.#db.exec("ROLLBACK");
      throw error;
    } finally {
      this.#txDepth = 0;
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
      this.#db.prepare("INSERT INTO task(id, project, created_at) VALUES (?, ?, ?)").run(id, JSON.stringify(project), createdAt);
      if (project.kind !== "home") {
        this.#db.prepare("INSERT INTO task_repository VALUES (?, ?, ?)").run(id, project.id, JSON.stringify(project));
      }
      this.append(id, { type: "task.opened" });
      this.mailbox.registerIdentity({
        id: `coordinator:${id}`,
        taskId: id,
        kind: "coordinator",
        harness: "lounge-coordinator",
        role: "coordinator",
        projectId: project.kind === "home" ? undefined : project.id,
        fenceEpoch: 1,
        capabilities: ["run.status", "dispatch.request", "agent.send", "agent.inbox", "agent.ack"],
        state: "active",
      });
      return { id, project, createdAt };
    });
  }

  get(id: string): Task | undefined {
    const row = this.#db.prepare(`
      SELECT t.id, t.project, t.created_at, t.auto_approve_sandbox, t.custom_title,
        (SELECT json_extract(e.payload, '$.message.text')
         FROM task_event e
         WHERE e.task_id = t.id
           AND json_extract(e.payload, '$.type') = 'message.opened'
           AND json_extract(e.payload, '$.message.role') = 'user'
         ORDER BY e.seq ASC LIMIT 1) AS first_prompt
      FROM task t WHERE t.id = ?
    `).get(id) as TaskRow | undefined;
    return row && decodeTask(row);
  }

  list(): Task[] {
    const rows = this.#db.prepare(`
      SELECT t.id, t.project, t.created_at, t.auto_approve_sandbox, t.custom_title,
        (SELECT json_extract(e.payload, '$.message.text')
         FROM task_event e
         WHERE e.task_id = t.id
           AND json_extract(e.payload, '$.type') = 'message.opened'
           AND json_extract(e.payload, '$.message.role') = 'user'
         ORDER BY e.seq ASC LIMIT 1) AS first_prompt
      FROM task t
      ORDER BY t.created_at DESC, t.id
    `).all() as TaskRow[];
    return rows.map(decodeTask);
  }

  rename(id: string, title: string): Task {
    return this.#transaction(() => {
      const existing = this.get(id);
      if (!existing) throw new TaskError(3, `Unknown Lounge task: ${id}`);
      const clean = title.replace(/\s+/g, " ").trim().slice(0, 120);
      this.#db.prepare("UPDATE task SET custom_title = ? WHERE id = ?").run(clean || null, id);
      return this.get(id)!;
    });
  }

  fork(sourceId: string, newId: string): Task {
    return this.#transaction(() => {
      const source = this.get(sourceId);
      if (!source) throw new TaskError(3, `Unknown Lounge task: ${sourceId}`);
      if (this.get(newId)) throw new TaskError(4, `Task ID already exists: ${newId}`);
      if (this.#db.prepare("SELECT 1 FROM task_turn WHERE task_id = ?").get(sourceId)) {
        throw new TaskError(3, "请等待当前回复结束后再分叉对话");
      }
      const snapshot = this.snapshot(sourceId);
      const createdAt = Date.now();
      const baseTitle = source.title ?? source.id.slice(0, 8);
      const forkTitle = `分叉 · ${baseTitle}`.slice(0, 120);
      this.#db.prepare("INSERT INTO task(id, project, created_at, auto_approve_sandbox, custom_title) VALUES (?, ?, ?, 0, ?)")
        .run(newId, JSON.stringify(source.project), createdAt, forkTitle);
      const repos = this.#db.prepare("SELECT project_id, project FROM task_repository WHERE task_id = ? ORDER BY rowid")
        .all(sourceId) as { project_id: string; project: string }[];
      for (const repo of repos) {
        this.#db.prepare("INSERT OR IGNORE INTO task_repository VALUES (?, ?, ?)").run(newId, repo.project_id, repo.project);
      }
      const model = this.model(sourceId);
      if (model) this.selectModel(newId, model);
      this.append(newId, { type: "task.opened" });
      for (const msg of snapshot.messages) {
        if (msg.status === "streaming") continue;
        const clonedId = randomUUID();
        this.append(newId, { type: "message.opened", message: { ...msg, id: clonedId } });
        if (snapshot.compaction && msg.id === snapshot.compaction.upToMessageId) {
          this.append(newId, {
            type: "context.compacted",
            compaction: { ...snapshot.compaction, id: randomUUID(), upToMessageId: clonedId },
          });
        }
      }
      return this.get(newId)!;
    });
  }

  setAutoApproveSandbox(id: string, enabled: boolean): Task {
    return this.#transaction(() => {
      const existing = this.get(id);
      if (!existing) throw new TaskError(3, `Unknown Lounge task: ${id}`);
      this.#db.prepare("UPDATE task SET auto_approve_sandbox = ? WHERE id = ?").run(enabled ? 1 : 0, id);
      return { ...existing, ...(enabled ? { autoApproveSandbox: true } : { autoApproveSandbox: undefined }) };
    });
  }

  taskMemberships(): { taskId: string; projectId: string }[] {
    return this.#db.prepare("SELECT task_id AS taskId, project_id AS projectId FROM task_repository")
      .all() as { taskId: string; projectId: string }[];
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
        SELECT task_id, seq, payload, row_number() OVER (
          PARTITION BY task_id, json_extract(payload, '$.notice.locator.sessionId'),
            json_extract(payload, '$.notice.locator.nativeRequestId') ORDER BY seq DESC
        ) AS recent FROM task_event WHERE json_extract(payload, '$.type') = 'cuckoo.notice'
      )
      SELECT payload FROM notices WHERE recent = 1 AND (
        json_extract(payload, '$.notice.locator.nativeRequestId') IS NULL OR 'pending' = (
          SELECT json_extract(request.payload, '$.request.state') FROM task_event AS request
          WHERE request.task_id = notices.task_id AND json_extract(request.payload, '$.type') = 'codex.request.updated'
            AND json_extract(request.payload, '$.request.id') = json_extract(notices.payload, '$.notice.locator.nativeRequestId')
          ORDER BY request.seq DESC LIMIT 1
        )
      ) AND NOT EXISTS (
        SELECT 1 FROM cuckoo_dismissed
        WHERE cuckoo_dismissed.task_id = notices.task_id AND notice_id = json_extract(payload, '$.notice.id')
      ) ORDER BY CASE json_extract(payload, '$.notice.reason')
        WHEN 'approval' THEN 0 WHEN 'question' THEN 1 WHEN 'failure' THEN 2 ELSE 3 END, seq DESC LIMIT 100
    `).all() as { payload: string }[];
    return rows.map(({ payload }) => (JSON.parse(payload) as Extract<TaskEventData, { type: "cuckoo.notice" }>).notice);
  }

  cuckooPreferences(patch?: Partial<CuckooPreferences>): CuckooPreferences {
    const row = this.#db.prepare("SELECT value FROM cuckoo_preferences WHERE identity = 1").get() as { value: string } | undefined;
    const value: CuckooPreferences = { muted: true, reducedMotion: false, visible: true,
      ...row && JSON.parse(row.value), ...patch };
    if (patch) {
      this.#db.prepare("INSERT INTO cuckoo_preferences VALUES (1, ?) ON CONFLICT(identity) DO UPDATE SET value=excluded.value")
        .run(JSON.stringify(value));
    }
    return value;
  }

  dismissNotice(task: string, id: string): boolean {
    if (!this.#db.prepare(`SELECT 1 FROM task_event WHERE task_id = ?
      AND json_extract(payload, '$.type') = 'cuckoo.notice' AND json_extract(payload, '$.notice.id') = ?`).get(task, id)) return false;
    this.#db.prepare("INSERT OR IGNORE INTO cuckoo_dismissed VALUES (?, ?)").run(task, id);
    return true;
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
    const at = Date.now();
    this.#db.prepare("INSERT INTO task_event(task_id, at, payload) VALUES (?, ?, ?)")
      .run(id, at, JSON.stringify(event));
    const trace = extractEventCorrelation(event);
    this.#db.prepare(`
      INSERT INTO task_events(
        task_id, at, category, event_type, correlation_id, turn_id, dispatch_id, run_id, operation_id, payload_json
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    `).run(
      id,
      at,
      trace.category,
      event.type,
      trace.correlationId ?? null,
      trace.turnId ?? null,
      trace.dispatchId ?? null,
      trace.runId ?? null,
      trace.operationId ?? null,
      JSON.stringify(event),
    );
  }

  auditEvents(id: string, options: {
    after?: number;
    correlationId?: string;
    dispatchId?: string;
    limit?: number;
  } = {}): AuditEventRow[] {
    if (!this.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
    const clauses = ["task_id = ?", "seq > ?"];
    const args: Array<string | number> = [id, options.after ?? 0];
    if (options.correlationId) {
      clauses.push("correlation_id = ?");
      args.push(options.correlationId);
    }
    if (options.dispatchId) {
      clauses.push("dispatch_id = ?");
      args.push(options.dispatchId);
    }
    args.push(Math.max(1, Math.min(500, options.limit ?? 100)));
    const rows = this.#db.prepare(`
      SELECT seq, task_id, at, category, event_type, correlation_id, turn_id, dispatch_id, run_id, operation_id, payload_json
      FROM task_events WHERE ${clauses.join(" AND ")} ORDER BY seq ASC LIMIT ?
    `).all(...args) as Array<{
      seq: number; task_id: string; at: number; category: string; event_type: string;
      correlation_id: string | null; turn_id: string | null; dispatch_id: string | null;
      run_id: string | null; operation_id: string | null; payload_json: string;
    }>;
    return rows.map((row) => ({
      seq: row.seq,
      taskId: row.task_id,
      at: row.at,
      category: row.category,
      eventType: row.event_type,
      ...(row.correlation_id && { correlationId: row.correlation_id }),
      ...(row.turn_id && { turnId: row.turn_id }),
      ...(row.dispatch_id && { dispatchId: row.dispatch_id }),
      ...(row.run_id && { runId: row.run_id }),
      ...(row.operation_id && { operationId: row.operation_id }),
      payload: JSON.parse(row.payload_json) as TaskEventData,
    }));
  }

  recordNotice(notice: CuckooNotice): boolean {
    const { taskId } = notice.locator;
    if (this.#db.prepare(`SELECT 1 FROM task_event WHERE task_id = ?
      AND json_extract(payload, '$.type') = 'cuckoo.notice' AND json_extract(payload, '$.notice.id') = ?`)
      .get(taskId, notice.id)) return false;
    this.append(taskId, { type: "cuckoo.notice", notice });
    return true;
  }

  recordNativeRequest(id: string, event: NativeRequestEvent, notice: CuckooNotice): void {
    this.#transaction(() => {
      this.append(id, event);
      this.recordNotice(notice);
    });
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

  snapshot(id: string, withTimeline = false): TaskSnapshot {
    const task = this.get(id);
    if (!task) throw new TaskError(3, `Unknown Lounge task: ${id}`);
    const { events, lastSeq } = this.events(id, 0);
    const messages = new Map<string, TaskMessage>();
    const homePlans: HomePlan[] = [];
    const resultDeliveries: NonNullable<TaskSnapshot["resultDeliveries"]> = [];
    let compaction: CompactionRecord | undefined;
    const timeline = withTimeline ? new TaskTimeline() : undefined;
    for (const event of events) {
      timeline?.append(event, messages);
      if (event.type === "home.plan.previewed") homePlans.push(event.plan);
      else if (event.type === "result.forwarded") resultDeliveries.push(event.delivery);
      else if (event.type === "context.compacted") compaction = event.compaction;
      else updateMessages(messages, event);
    }
    const results = this.dispatches.results(id).reverse();
    const turnTools = this.#turnTools(id);
    const pendingInput = this.pendingInputs(id);
    return { task, messages: [...messages.values()], lastSeq, ...(timeline && { timeline: timeline.rows }),
      ...(homePlans.length && { homePlans }),
      ...(compaction && { compaction }),
      ...(pendingInput.length && { pendingInput }),
      ...(turnTools.length && { turnTools }),
      ...(results.length && { results }), ...(resultDeliveries.length && { resultDeliveries }) };
  }

  compactionInput(id: string): {
    snapshot: TaskSnapshot;
    messages: TaskMessage[];
    priorSummary?: string;
    upToMessageId: string;
  } {
    const snapshot = this.snapshot(id);
    if (this.#db.prepare("SELECT 1 FROM task_turn WHERE task_id = ?").get(id)) {
      throw new TaskError(3, "请等待当前回复结束后再压缩上下文");
    }
    const prior = snapshot.compaction;
    const startIndex = prior
      ? (() => {
        const idx = snapshot.messages.findIndex((m) => m.id === prior.upToMessageId);
        return idx >= 0 ? idx + 1 : 0;
      })()
      : 0;
    const candidates = snapshot.messages.slice(startIndex).filter((m) => m.status !== "streaming");
    const last = candidates.at(-1);
    if (!last) {
      throw new TaskError(3, prior ? "压缩后暂无新的对话消息可压缩" : "当前对话暂无可压缩的消息");
    }
    return { snapshot, messages: candidates, priorSummary: prior?.summary, upToMessageId: last.id };
  }

  recordCompaction(id: string, compaction: CompactionRecord): void {
    this.#transaction(() => {
      if (!this.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
      if (this.#db.prepare("SELECT 1 FROM task_turn WHERE task_id = ?").get(id)) {
        throw new TaskError(3, "回复进行中无法保存压缩记录");
      }
      this.append(id, { type: "context.compacted", compaction });
    });
  }

  model(id: string): string | undefined {
    if (!this.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
    return (this.#db.prepare("SELECT model FROM task_model WHERE task_id = ?").get(id) as { model: string } | undefined)?.model;
  }

  selectModel(id: string, model: string): void {
    this.#db.prepare(`INSERT INTO task_model VALUES (?, ?) ON CONFLICT(task_id) DO UPDATE SET model=excluded.model`).run(id, model);
  }

  pendingInputs(id: string): PendingInput[] {
    const rows = this.#db.prepare(`SELECT input FROM task_turn_input WHERE task_id = ?
      AND json_extract(input, '$.state') IN ('pending', 'paused') ORDER BY rowid`).all(id) as { input: string }[];
    return rows.map(({ input }) => JSON.parse(input) as PendingInput);
  }

  #input(id: string, requestId: string): PendingInput | undefined {
    const row = this.#db.prepare("SELECT input FROM task_turn_input WHERE task_id = ? AND id = ?")
      .get(id, requestId) as { input: string } | undefined;
    return row && JSON.parse(row.input) as PendingInput;
  }

  #saveInput(id: string, input: PendingInput): PendingInput {
    this.#db.prepare(`INSERT INTO task_turn_input VALUES (?, ?, ?) ON CONFLICT(task_id, id)
      DO UPDATE SET input=excluded.input`).run(id, input.id, JSON.stringify(input));
    this.append(id, { type: "turn.input", input });
    return input;
  }

  #turnTools(id: string, assistantId?: string): TurnTool[] {
    const rows = this.#db.prepare(`SELECT payload FROM task_event WHERE task_id = ?
      AND json_extract(payload, '$.type') = 'turn.tool'
      AND (? IS NULL OR json_extract(payload, '$.tool.assistantId') = ?) ORDER BY seq`)
      .all(id, assistantId ?? null, assistantId ?? null) as { payload: string }[];
    const tools = new Map<string, TurnTool>();
    for (const { payload } of rows) {
      const { tool } = JSON.parse(payload) as { tool: TurnTool };
      tools.set(`${tool.assistantId}/${tool.id}`, tool);
    }
    return [...tools.values()];
  }

  #settleTurnTools(id: string, assistantId: string): void {
    for (const tool of this.#turnTools(id, assistantId)) {
      if (tool.status === "running") this.append(id, { type: "turn.tool", tool: { ...tool, status: "interrupted" } });
    }
  }

  addInput(id: string, input: PendingInput, active: boolean): { input: PendingInput; accepted: boolean } {
    return this.#transaction(() => {
      const prior = this.#input(id, input.id);
      if (prior) {
        if (prior.text !== input.text || prior.mode !== input.mode || prior.assistantId !== input.assistantId) {
          throw new TaskError(4, "待发消息 ID 已绑定到其他内容或回合");
        }
        return { input: prior, accepted: false };
      }
      return { input: this.#saveInput(id, active ? input : { ...input, state: "paused" }), accepted: true };
    });
  }

  retrieveInput(id: string, requestId: string): PendingInput {
    return this.#transaction(() => {
      const item = this.#input(id, requestId);
      if (!item || item.state === "delivered") throw new TaskError(3, "该待发消息已经送达或不存在");
      if (item.mode === "steer" && item.state === "pending") throw new TaskError(3, "当前转向正在等待送达");
      if (item.state === "retrieved") return item;
      return this.#saveInput(id, { ...item, state: "retrieved" });
    });
  }

  deliverSteering(id: string, requestId: string): void {
    this.#transaction(() => {
      const input = this.#input(id, requestId);
      if (input?.state !== "pending" || input.mode !== "steer") return;
      this.#saveInput(id, { ...input, state: "delivered", at: Date.now() });
      this.append(id, { type: "message.opened", message: {
        id: randomUUID(), role: "user", status: "complete", text: input.text, at: Date.now(), steering: true,
      } });
    });
  }

  accept(id: string, requestId: string, message: string, selectModel: () => string | undefined, queuedId?: string):
    { receipt: MessageReceipt; accepted: boolean; model?: string } {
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
      const model = selectModel();
      if (queuedId) {
        const input = this.#input(id, queuedId);
        if (input?.state !== "pending" || input.mode !== "next") throw new TaskError(3, "后续消息已暂停或取回");
        this.#saveInput(id, { ...input, state: "delivered", at: Date.now() });
      }
      const receipt = { taskId: id, requestId, messageId: randomUUID(), assistantId: randomUUID() };
      const at = Date.now();
      this.append(id, { type: "message.opened", message: { id: receipt.messageId, role: "user",
        text: message, status: "complete", at } });
      this.append(id, { type: "message.opened", message: { id: receipt.assistantId, role: "assistant",
        text: "", status: "streaming", at, ...(model && { model }) } });
      this.#db.prepare("INSERT INTO task_turn VALUES (?, ?)").run(id, receipt.assistantId);
      this.#db.prepare("INSERT INTO task_request VALUES (?, ?, ?, ?)").run(id, requestId, message, JSON.stringify(receipt));
      this.mailbox.recordUserTurnAccepted(id);
      this.mailbox.registerIdentity({
        id: `coordinator:${id}`,
        taskId: id,
        kind: "coordinator",
        harness: "lounge-coordinator",
        role: "coordinator",
        fenceEpoch: 1,
        capabilities: ["run.status", "dispatch.request", "agent.send", "agent.inbox", "agent.ack"],
        state: "active",
      });
      return { receipt, accepted: true, model };
    });
  }

  settle(id: string, event: Extract<TaskEventData, { type: "message.settled" }>, notice: CuckooNotice): void {
    this.#transaction(() => {
      this.#settleTurnTools(id, event.messageId);
      this.append(id, event);
      this.append(id, { type: "cuckoo.notice", notice });
      this.#db.prepare("DELETE FROM task_turn WHERE task_id = ? AND assistant_id = ?").run(id, event.messageId);
      for (const input of this.pendingInputs(id)) {
        if (input.state === "pending" && (event.status !== "complete" || input.mode === "steer")) {
          this.#saveInput(id, { ...input, state: "paused" });
        }
      }
    });
  }
}
