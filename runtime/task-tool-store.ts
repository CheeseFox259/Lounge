import { createHash, randomBytes, randomUUID } from "node:crypto";
import type { DatabaseSync } from "node:sqlite";
import type { CodemodeDeclaredTool, CodemodeHostCall, CodemodeOutcome } from "@earendil-works/pi-codemode";
import { equal } from "@earendil-works/pi-schema";
import { TaskError } from "./task-protocol.ts";
import type { ToolCaller, ToolCapability, ToolCapabilityReceipt, ToolCatalogEntry, ToolContinuation, ToolDefinition, ToolInvocation,
  ToolReference, ToolVersion } from "./task-tool-protocol.ts";

export type ToolCallLog = Pick<CodemodeHostCall, "id" | "name" | "args"> & {
  outcome?: CodemodeOutcome;
  deliveredAt?: number;
  effect?: boolean;
  capability?: ToolCapabilityReceipt;
};
export type ToolReplay = { seed: number; declarations?: CodemodeDeclaredTool[]; interface?: string; fingerprint?: string;
  capabilities?: ToolCapability[]; calls: ToolCallLog[] };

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
      CREATE TABLE IF NOT EXISTS task_tool_replay (
        task_id TEXT NOT NULL, invocation_id TEXT NOT NULL, value TEXT NOT NULL,
        PRIMARY KEY(task_id, invocation_id),
        FOREIGN KEY(task_id, invocation_id) REFERENCES task_tool_invocation(task_id, id)
      ) STRICT;
      CREATE TABLE IF NOT EXISTS task_tool_continuation (
        task_id TEXT NOT NULL, request_id TEXT NOT NULL, invocation_id TEXT NOT NULL, value TEXT NOT NULL,
        PRIMARY KEY(task_id, request_id),
        FOREIGN KEY(task_id, invocation_id) REFERENCES task_tool_invocation(task_id, id)
      ) STRICT;
      CREATE TABLE IF NOT EXISTS task_tool_capability (
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL, tool_id TEXT NOT NULL, revision INTEGER NOT NULL,
        name TEXT NOT NULL, value TEXT NOT NULL,
        FOREIGN KEY(task_id, tool_id, revision) REFERENCES task_tool_version(task_id, tool_id, revision)
      ) STRICT;
      CREATE INDEX IF NOT EXISTS task_tool_capability_revision ON task_tool_capability(task_id, tool_id, revision, name);
      UPDATE task_tool_invocation SET status = 'interrupted', value = json_set(value,
        '$.status', 'interrupted', '$.finishedAt', unixepoch() * 1000,
        '$.diagnostic', json_object('kind', 'interrupted', 'message', 'Daemon stopped during this invocation.'))
        WHERE status IN ('running', 'waiting');
    `);
  }

  capabilities({ taskId, toolId, revision }: ToolVersion): ToolCapability[] {
    const rows = this.#db.prepare(`SELECT value FROM task_tool_capability
      WHERE rowid IN (SELECT MAX(rowid) FROM task_tool_capability
        WHERE task_id = ? AND tool_id = ? AND revision = ? GROUP BY name)
      ORDER BY name`).all(taskId, toolId, revision) as Stored[];
    return rows.map(({ value }) => JSON.parse(value) as ToolCapability);
  }

  grant(version: ToolVersion, capability: ToolCapability): void {
    this.#transaction(() => {
      const current = this.capabilities(version);
      const sameName = current.find(({ name }) => name === capability.name);
      if (sameName && !sameName.revokedAt) throw new TaskError(4, "Revoke the current capability before replacing it");
      if (!sameName && current.length >= 12) throw new TaskError(4, "This revision has reached its 12 capability names");
      this.#db.prepare("INSERT INTO task_tool_capability VALUES (?, ?, ?, ?, ?, ?)")
        .run(capability.id, version.taskId, version.toolId, version.revision, capability.name, JSON.stringify(capability));
    });
  }

  revoke(version: ToolVersion, name: string): ToolCapability {
    return this.#transaction(() => {
      const capability = this.capabilities(version).find((entry) => entry.name === name);
      if (!capability) throw new TaskError(3, `Unknown capability: ${name}`);
      if (capability.revokedAt) return capability;
      const revoked = { ...capability, revokedAt: Date.now() };
      this.#db.prepare("UPDATE task_tool_capability SET value = ? WHERE id = ?").run(JSON.stringify(revoked), capability.id);
      return revoked;
    });
  }

  list(taskId: string): ToolVersion[] {
    const rows = this.#db.prepare(`SELECT value FROM task_tool_version AS version WHERE task_id = ? AND revision = (
      SELECT MAX(revision) FROM task_tool_version WHERE task_id = version.task_id AND tool_id = version.tool_id
    ) ORDER BY rowid DESC`).all(taskId) as Stored[];
    return rows.map(({ value }) => JSON.parse(value) as ToolVersion);
  }

  catalog(taskId: string): ToolCatalogEntry[] {
    return this.#db.prepare(`SELECT tool_id AS toolId, revision, json_extract(value, '$.name') AS name
      FROM task_tool_version WHERE task_id = ? ORDER BY rowid DESC`).all(taskId) as ToolCatalogEntry[];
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
        return { invocation: this.#showRecovery(invocation), accepted: false };
      }
      const invocation: ToolInvocation = {
        id: randomUUID(), taskId, toolId, revision, sourceHash, hostApiVersion, caller, requestId, input,
        startedAt: Date.now(), status: "running", calls: [],
      };
      this.#db.prepare("INSERT INTO task_tool_invocation VALUES (?, ?, ?, ?, ?, ?, ?, ?)")
        .run(taskId, invocation.id, callerKey, requestId, toolId, revision, invocation.status, JSON.stringify(invocation));
      // A dispatch selecting only a revision does not approve any extra grants.
      const capabilities = caller.kind === "user" || caller.kind === "task-model" ? this.capabilities(version) : [];
      const replay: ToolReplay = { seed: randomBytes(4).readUInt32LE(), capabilities, calls: [] };
      this.#db.prepare("INSERT INTO task_tool_replay VALUES (?, ?, ?)").run(taskId, invocation.id, JSON.stringify(replay));
      return { invocation, accepted: true };
    });
  }

  replay(invocation: ToolInvocation): ToolReplay | undefined {
    const row = this.#db.prepare("SELECT value FROM task_tool_replay WHERE task_id = ? AND invocation_id = ?")
      .get(invocation.taskId, invocation.id) as Stored | undefined;
    return row && JSON.parse(row.value) as ToolReplay;
  }

  checkpoint(invocation: ToolInvocation, replay?: ToolReplay): ToolInvocation {
    return this.#transaction(() => this.write(invocation, replay));
  }

  // Also used inside a transaction that commits a host operation and its answer together.
  write(invocation: ToolInvocation, replay?: ToolReplay): ToolInvocation {
    const { taskId, id, status } = invocation;
    const result = this.#db.prepare(`UPDATE task_tool_invocation SET value = ?, status = ?
      WHERE task_id = ? AND id = ? AND status IN ('running', 'waiting')`)
      .run(JSON.stringify(invocation), status, taskId, id);
    if (!result.changes) throw new TaskError(4, "Task tool invocation is no longer active");
    if (replay) this.#db.prepare("UPDATE task_tool_replay SET value = ? WHERE task_id = ? AND invocation_id = ?")
      .run(JSON.stringify(replay), taskId, id);
    return invocation;
  }

  continue(taskId: string, invocationId: string, requestId: string) {
    return this.#transaction(() => {
      const prior = this.#db.prepare("SELECT value FROM task_tool_continuation WHERE task_id = ? AND request_id = ?")
        .get(taskId, requestId) as Stored | undefined;
      if (prior) {
        const continuation = JSON.parse(prior.value) as ToolContinuation;
        if (continuation.invocationId !== invocationId) {
          throw new TaskError(4, "Continuation request ID is already bound to a different tool invocation");
        }
        return { continuation };
      }
      const [previous] = this.receipts(taskId, invocationId);
      if (previous.status !== "interrupted" || !previous.canContinue) {
        throw new TaskError(4, previous.diagnostic?.message || "Only resumable interrupted tool invocations can continue");
      }
      const invocation: ToolInvocation = { ...previous, status: "running", diagnostic: undefined, finishedAt: undefined,
        canContinue: undefined };
      const continuation = { invocationId, requestId, at: Date.now() };
      this.#db.prepare("INSERT INTO task_tool_continuation VALUES (?, ?, ?, ?)")
        .run(taskId, requestId, invocationId, JSON.stringify(continuation));
      this.#db.prepare("UPDATE task_tool_invocation SET value = ?, status = 'running' WHERE task_id = ? AND id = ?")
        .run(JSON.stringify(invocation), taskId, invocationId);
      return { continuation, invocation };
    });
  }

  receipts(taskId: string, id?: string): ToolInvocation[] {
    const rows = (id === undefined
      ? this.#db.prepare(`SELECT value FROM task_tool_invocation WHERE task_id = ? ORDER BY rowid DESC LIMIT 50`).all(taskId)
      : this.#db.prepare(`SELECT value FROM task_tool_invocation WHERE task_id = ? AND id = ?`).all(taskId, id)) as Stored[];
    if (id !== undefined && !rows.length) throw new TaskError(3, `Unknown task tool invocation: ${id}`);
    return rows.map(({ value }) => this.#showRecovery(JSON.parse(value) as ToolInvocation));
  }

  #showRecovery(invocation: ToolInvocation): ToolInvocation {
    if (invocation.status !== "interrupted") return invocation;
    const replay = this.replay(invocation);
    const unknown = replay?.calls.find((call) => call.effect && call.outcome === undefined);
    if (unknown) return { ...invocation, canContinue: false, diagnostic: { kind: "effect-unknown",
      message: `The outcome of ${unknown.name} call ${unknown.id} is unknown. Inspect task history.` } };
    return { ...invocation, canContinue: invocation.caller.kind !== "dispatch" && Boolean(replay) };
  }
}
