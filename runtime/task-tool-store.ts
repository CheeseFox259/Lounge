import { createHash, randomUUID } from "node:crypto";
import type { DatabaseSync } from "node:sqlite";
import { equal } from "@earendil-works/pi-schema";
import { TaskError } from "./task-protocol.ts";
import type { ToolCaller, ToolDefinition, ToolInvocation, ToolReference, ToolVersion } from "./task-tool-protocol.ts";

type Stored = { value: string };

export class TaskToolStore {
  readonly #db: DatabaseSync;
  readonly #transaction: <T>(run: () => T) => T;

  constructor(db: DatabaseSync, transaction: <T>(run: () => T) => T) {
    this.#db = db;
    this.#transaction = transaction;
    db.exec(`
      CREATE TABLE IF NOT EXISTS task_tool_version (
        task_id TEXT NOT NULL REFERENCES task(id), tool_id TEXT NOT NULL, revision INTEGER NOT NULL,
        value TEXT NOT NULL, PRIMARY KEY(task_id, tool_id, revision)
      ) STRICT;
      CREATE TABLE IF NOT EXISTS task_tool_invocation (
        task_id TEXT NOT NULL, id TEXT NOT NULL, caller TEXT NOT NULL, request_id TEXT NOT NULL,
        tool_id TEXT NOT NULL, revision INTEGER NOT NULL, status TEXT NOT NULL, value TEXT NOT NULL,
        PRIMARY KEY(task_id, id), UNIQUE(task_id, caller, request_id),
        FOREIGN KEY(task_id, tool_id, revision) REFERENCES task_tool_version(task_id, tool_id, revision)
      ) STRICT;
      UPDATE task_tool_invocation SET status = 'interrupted', value = json_set(value,
        '$.status', 'interrupted', '$.finishedAt', unixepoch() * 1000, '$.diagnostic', json_object(
          'kind', 'interrupted', 'message', 'Daemon stopped during this invocation. The script was not replayed.'))
        WHERE status = 'running';
    `);
  }

  list(taskId: string): ToolVersion[] {
    const rows = this.#db.prepare(`SELECT value FROM task_tool_version AS version WHERE task_id = ? AND revision = (
      SELECT MAX(revision) FROM task_tool_version WHERE task_id = version.task_id AND tool_id = version.tool_id
    ) ORDER BY rowid DESC`).all(taskId) as Stored[];
    return rows.map(({ value }) => JSON.parse(value) as ToolVersion);
  }

  show(taskId: string, toolId: string, revision?: number): ToolVersion {
    const row = (revision === undefined
      ? this.#db.prepare(`SELECT value FROM task_tool_version WHERE task_id = ? AND tool_id = ?
          ORDER BY revision DESC LIMIT 1`).get(taskId, toolId)
      : this.#db.prepare(`SELECT value FROM task_tool_version WHERE task_id = ? AND tool_id = ? AND revision = ?`)
        .get(taskId, toolId, revision)) as Stored | undefined;
    if (!row) throw new TaskError(3, `Unknown task tool revision: ${toolId}${revision === undefined ? "" : `@${revision}`}`);
    return JSON.parse(row.value) as ToolVersion;
  }

  save(taskId: string, definition: ToolDefinition, hostApiVersion: number, base?: ToolReference): ToolVersion {
    return this.#transaction(() => {
      if (base && this.show(taskId, base.toolId).revision !== base.revision) {
        throw new TaskError(4, "Task tool has changed. Read its current revision before updating it.");
      }
      const version: ToolVersion = {
        ...definition, taskId, toolId: base?.toolId ?? randomUUID(), revision: (base?.revision ?? 0) + 1,
        createdAt: Date.now(), sourceHash: createHash("sha256").update(definition.source).digest("hex"), hostApiVersion,
      };
      this.#db.prepare("INSERT INTO task_tool_version VALUES (?, ?, ?, ?)")
        .run(taskId, version.toolId, version.revision, JSON.stringify(version));
      return version;
    });
  }

  begin(version: ToolVersion, caller: ToolCaller, requestId: string, input: unknown) {
    const { taskId, toolId, revision, sourceHash, hostApiVersion } = version;
    const callerKey = JSON.stringify(caller);
    return this.#transaction(() => {
      const existing = this.#db.prepare(`SELECT value FROM task_tool_invocation
        WHERE task_id = ? AND caller = ? AND request_id = ?`).get(taskId, callerKey, requestId) as Stored | undefined;
      if (existing) {
        const invocation = JSON.parse(existing.value) as ToolInvocation;
        if (invocation.toolId !== toolId || invocation.revision !== revision
            || !equal(invocation.input, input)) {
          throw new TaskError(4, "Request ID already identifies a different tool invocation");
        }
        return { invocation, accepted: false };
      }
      const invocation: ToolInvocation = {
        id: randomUUID(), taskId, toolId, revision, sourceHash, hostApiVersion, caller, requestId, input,
        startedAt: Date.now(), status: "running", calls: [],
      };
      this.#db.prepare("INSERT INTO task_tool_invocation VALUES (?, ?, ?, ?, ?, ?, ?, ?)")
        .run(taskId, invocation.id, callerKey, requestId, toolId, revision, invocation.status, JSON.stringify(invocation));
      return { invocation, accepted: true };
    });
  }

  finish(invocation: ToolInvocation): ToolInvocation {
    this.#db.prepare(`UPDATE task_tool_invocation SET value = ?, status = ?
      WHERE task_id = ? AND id = ? AND status = 'running'`)
      .run(JSON.stringify(invocation), invocation.status, invocation.taskId, invocation.id);
    return invocation;
  }

  receipts(taskId: string, id?: string): ToolInvocation[] {
    const rows = (id === undefined
      ? this.#db.prepare(`SELECT value FROM task_tool_invocation WHERE task_id = ? ORDER BY rowid DESC LIMIT 50`).all(taskId)
      : this.#db.prepare(`SELECT value FROM task_tool_invocation WHERE task_id = ? AND id = ?`).all(taskId, id)) as Stored[];
    if (id !== undefined && !rows.length) throw new TaskError(3, `Unknown task tool invocation: ${id}`);
    return rows.map(({ value }) => JSON.parse(value) as ToolInvocation);
  }
}
