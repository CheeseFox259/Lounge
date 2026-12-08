import { createHash, randomUUID } from "node:crypto";
import { chmodSync, lstatSync, mkdirSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { TaskError } from "../task-protocol.ts";

export const TASK_STORE_SCHEMA_VERSION = 4;

export type SchemaMigration = {
  version: number;
  name: string;
  checksum: string;
  up: (db: DatabaseSync) => void;
};

export type MigrationOptions = {
  dbPath?: string;
  migrations?: readonly SchemaMigration[];
  targetVersion?: number;
  beforeStep?: (version: number, db: DatabaseSync) => void;
  backupDir?: string;
};

export type MigrationReport = {
  previousVersion: number;
  currentVersion: number;
  appliedVersions: number[];
  backupPath?: string;
};

function migrationChecksum(version: number, name: string, source: string): string {
  return createHash("sha256").update(`${version}:${name}:${source}`).digest("hex");
}

function escapeSqliteString(value: string): string {
  return value.replace(/'/g, "''");
}

function assertPrivateDirectory(dirPath: string): void {
  mkdirSync(dirPath, { recursive: true, mode: 0o700 });
  const info = lstatSync(dirPath);
  if (!info.isDirectory() || info.uid !== process.getuid?.() || (info.mode & 0o077) !== 0) {
    throw new TaskError(4, `Unsafe backup directory in Lounge Local State: ${dirPath}`);
  }
}

function hasColumn(db: DatabaseSync, table: string, column: string): boolean {
  return Boolean(db.prepare(`SELECT 1 FROM pragma_table_info('${table}') WHERE name = ?`).get(column));
}

function createPreMigrationBackup(
  db: DatabaseSync,
  dbPath: string,
  fromVersion: number,
  toVersion: number,
  backupDir?: string,
): string {
  const dir = backupDir ?? join(dirname(dbPath), "backups");
  assertPrivateDirectory(dir);
  const stamp = `${Date.now()}-${randomUUID().slice(0, 8)}`;
  const backupPath = join(dir, `${basename(dbPath)}.pre-v${toVersion}-from-v${fromVersion}-${stamp}.sqlite`);
  const existing = lstatSync(backupPath, { throwIfNoEntry: false });
  if (existing) {
    throw new TaskError(4, `Refusing to overwrite existing backup snapshot: ${backupPath}`);
  }
  db.exec(`VACUUM INTO '${escapeSqliteString(backupPath)}'`);
  chmodSync(backupPath, 0o600);
  const info = lstatSync(backupPath);
  if (!info.isFile() || info.uid !== process.getuid?.() || info.nlink !== 1 || (info.mode & 0o077) !== 0) {
    throw new TaskError(4, `Unsafe backup file permissions at ${backupPath}`);
  }
  return backupPath;
}

const V1_SCHEMA_SQL = `
  CREATE TABLE IF NOT EXISTS task (
    id TEXT PRIMARY KEY, project TEXT NOT NULL, created_at INTEGER NOT NULL,
    auto_approve_sandbox INTEGER NOT NULL DEFAULT 0,
    custom_title TEXT
  ) STRICT;
  CREATE TABLE IF NOT EXISTS task_event (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES task(id),
    at INTEGER NOT NULL, payload TEXT NOT NULL
  ) STRICT;
  CREATE INDEX IF NOT EXISTS task_events ON task_event(task_id, seq);
  CREATE INDEX IF NOT EXISTS native_request_events ON task_event(task_id, seq DESC)
    WHERE json_extract(payload, '$.type') = 'codex.request.updated';
  CREATE INDEX IF NOT EXISTS native_request_identity ON task_event(task_id, json_extract(payload, '$.request.id'), seq DESC)
    WHERE json_extract(payload, '$.type') = 'codex.request.updated';
  CREATE INDEX IF NOT EXISTS cuckoo_events ON task_event(task_id, seq DESC)
    WHERE json_extract(payload, '$.type') = 'cuckoo.notice';
  CREATE TABLE IF NOT EXISTS cuckoo_dismissed (
    task_id TEXT NOT NULL REFERENCES task(id), notice_id TEXT NOT NULL, PRIMARY KEY(task_id, notice_id)
  ) STRICT;
  CREATE TABLE IF NOT EXISTS cuckoo_preferences (
    identity INTEGER PRIMARY KEY CHECK (identity = 1), value TEXT NOT NULL
  ) STRICT;
  CREATE TABLE IF NOT EXISTS task_request (
    task_id TEXT NOT NULL REFERENCES task(id), id TEXT NOT NULL,
    message TEXT NOT NULL, receipt TEXT NOT NULL, PRIMARY KEY(task_id, id)
  ) STRICT;
  CREATE TABLE IF NOT EXISTS task_turn (
    task_id TEXT PRIMARY KEY REFERENCES task(id), assistant_id TEXT NOT NULL
  ) STRICT;
  CREATE TABLE IF NOT EXISTS task_turn_input (
    task_id TEXT NOT NULL REFERENCES task(id), id TEXT NOT NULL, input TEXT NOT NULL, PRIMARY KEY(task_id, id)
  ) STRICT;
  CREATE TABLE IF NOT EXISTS task_model (
    task_id TEXT PRIMARY KEY REFERENCES task(id), model TEXT NOT NULL
  ) STRICT;
  CREATE TABLE IF NOT EXISTS task_repository (
    task_id TEXT NOT NULL REFERENCES task(id), project_id TEXT NOT NULL, project TEXT NOT NULL,
    PRIMARY KEY(task_id, project_id)
  ) STRICT;
  CREATE TABLE IF NOT EXISTS task_repository_scope (
    scope_id TEXT PRIMARY KEY COLLATE NOCASE, task_id TEXT NOT NULL, project_id TEXT NOT NULL, evidence TEXT NOT NULL,
    FOREIGN KEY(task_id, project_id) REFERENCES task_repository(task_id, project_id)
  ) STRICT;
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
  CREATE INDEX IF NOT EXISTS task_tool_capability_revision
    ON task_tool_capability(task_id, tool_id, revision, name);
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
`;

const V2_RELIABILITY_SQL = `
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
  INSERT OR IGNORE INTO dispatch_epoch_fence(dispatch_id, fence_epoch, active_run_id, updated_at)
    SELECT id, COALESCE(json_extract(record, '$.fenceEpoch'), COALESCE(json_extract(record, '$.writeEpoch'), 1)),
      json_extract(record, '$.receipt.runId'), COALESCE(json_extract(record, '$.createdAt'), unixepoch() * 1000)
    FROM task_dispatch;
`;

const V3_MAILBOX_AND_EVENTS_SQL = `
  CREATE TABLE IF NOT EXISTS agent_identity (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES task(id),
    kind TEXT NOT NULL CHECK (kind IN ('coordinator', 'dispatch', 'terminal', 'task-tool')),
    harness TEXT NOT NULL,
    role TEXT NOT NULL,
    project_id TEXT,
    dispatch_id TEXT,
    fence_epoch INTEGER NOT NULL DEFAULT 1,
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL CHECK (state IN ('active', 'waiting', 'stopped', 'revoked')),
    updated_at INTEGER NOT NULL
  ) STRICT;
  CREATE INDEX IF NOT EXISTS agent_identity_task ON agent_identity(task_id, state);
  CREATE TABLE IF NOT EXISTS agent_message (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES task(id),
    idempotency_key TEXT NOT NULL,
    from_agent_id TEXT NOT NULL,
    from_epoch INTEGER NOT NULL DEFAULT 1,
    to_agent_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('help_request', 'peer_note', 'handoff_notice', 'completion', 'escalation')),
    wake_mode TEXT NOT NULL CHECK (wake_mode IN ('queue_only', 'trigger_turn')),
    wait_for TEXT CHECK (wait_for IS NULL OR wait_for IN ('peer_reply', 'supervisor_reply', 'user_input')),
    envelope_raw TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    artifact_refs_json TEXT NOT NULL DEFAULT '[]',
    reply_to_message_id TEXT,
    correlation_id TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    UNIQUE(task_id, idempotency_key)
  ) STRICT;
  CREATE INDEX IF NOT EXISTS agent_message_task ON agent_message(task_id, created_at);
  CREATE TABLE IF NOT EXISTS message_delivery (
    message_id TEXT NOT NULL REFERENCES agent_message(id),
    task_id TEXT NOT NULL REFERENCES task(id),
    recipient_agent_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('pending', 'delivered', 'acknowledged', 'undeliverable', 'fenced')),
    read_ts INTEGER,
    ack_ts INTEGER,
    diagnostic TEXT,
    PRIMARY KEY (message_id, recipient_agent_id)
  ) STRICT;
  CREATE INDEX IF NOT EXISTS message_delivery_inbox ON message_delivery(task_id, recipient_agent_id, state);
  CREATE TABLE IF NOT EXISTS task_wake_policy (
    task_id TEXT PRIMARY KEY REFERENCES task(id),
    policy TEXT NOT NULL CHECK (policy IN ('queue_only', 'trigger_turn')) DEFAULT 'queue_only',
    stopped_flag INTEGER NOT NULL DEFAULT 0,
    consecutive_auto_wakes INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL
  ) STRICT;
  DROP INDEX IF EXISTS task_events;
  CREATE INDEX IF NOT EXISTS idx_task_event_seq ON task_event(task_id, seq);
  CREATE TABLE IF NOT EXISTS task_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES task(id),
    at INTEGER NOT NULL,
    category TEXT NOT NULL,
    event_type TEXT NOT NULL,
    correlation_id TEXT,
    turn_id TEXT,
    dispatch_id TEXT,
    run_id TEXT,
    operation_id TEXT,
    payload_json TEXT NOT NULL
  ) STRICT;
  CREATE INDEX IF NOT EXISTS task_events_corr ON task_events(task_id, seq);
  CREATE INDEX IF NOT EXISTS task_events_trace ON task_events(correlation_id, dispatch_id, run_id);
`;

const V4_EMERGENCE_AND_KNOWLEDGE_SQL = `
  CREATE TABLE IF NOT EXISTS plan_revision (
    task_id TEXT NOT NULL REFERENCES task(id),
    revision INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('direct', 'checklist', 'dag', 'completed', 'abandoned')),
    summary TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (task_id, revision)
  ) STRICT;
  CREATE TABLE IF NOT EXISTS task_checklist (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES task(id),
    revision INTEGER NOT NULL,
    item_order INTEGER NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'in_progress', 'completed', 'skipped', 'blocked')),
    notes TEXT,
    updated_at INTEGER NOT NULL
  ) STRICT;
  CREATE INDEX IF NOT EXISTS task_checklist_task ON task_checklist(task_id, revision, item_order);
  CREATE TABLE IF NOT EXISTS work_item_revision (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES task(id),
    plan_revision INTEGER NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'ready', 'running', 'completed', 'failed', 'blocked', 'skipped')),
    deps_json TEXT NOT NULL DEFAULT '[]',
    owner_agent_id TEXT,
    updated_at INTEGER NOT NULL
  ) STRICT;
  CREATE INDEX IF NOT EXISTS work_item_revision_task ON work_item_revision(task_id, plan_revision, status);
  CREATE TABLE IF NOT EXISTS knowledge_candidate (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES task(id),
    target_scope TEXT NOT NULL CHECK (target_scope IN ('project', 'home')),
    project_id TEXT,
    target_path TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    content_markdown TEXT NOT NULL,
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL CHECK (status IN ('candidate', 'staged_change_plan', 'applied', 'rejected')),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
  ) STRICT;
  CREATE INDEX IF NOT EXISTS knowledge_candidate_task ON knowledge_candidate(task_id, target_scope, status);
`;

export const DEFAULT_TASK_STORE_MIGRATIONS: readonly SchemaMigration[] = [
  {
    version: 1,
    name: "v1_initial_and_legacy_baseline",
    checksum: migrationChecksum(1, "v1_initial_and_legacy_baseline", V1_SCHEMA_SQL),
    up(db: DatabaseSync): void {
      db.exec(V1_SCHEMA_SQL);
      if (!hasColumn(db, "task", "auto_approve_sandbox")) {
        db.exec("ALTER TABLE task ADD COLUMN auto_approve_sandbox INTEGER NOT NULL DEFAULT 0");
      }
      if (!hasColumn(db, "task", "custom_title")) {
        db.exec("ALTER TABLE task ADD COLUMN custom_title TEXT");
      }
      if (hasColumn(db, "task_run_result", "run_id")) {
        db.exec("ALTER TABLE task_run_result RENAME COLUMN run_id TO id");
      }
      db.exec(`
        CREATE INDEX IF NOT EXISTS task_run_result_run
          ON task_run_result(task_id, json_extract(record, '$.runId'));
        INSERT OR IGNORE INTO task_repository(task_id, project_id, project)
          SELECT id, json_extract(project, '$.id'), project FROM task
          WHERE COALESCE(json_extract(project, '$.kind'), '') != 'home';
      `);
    },
  },
  {
    version: 2,
    name: "v2_reliability_and_fencing",
    checksum: migrationChecksum(2, "v2_reliability_and_fencing", V2_RELIABILITY_SQL),
    up(db: DatabaseSync): void {
      db.exec(V2_RELIABILITY_SQL);
    },
  },
  {
    version: 3,
    name: "v3_agent_mailbox_and_event_sourcing",
    checksum: migrationChecksum(3, "v3_agent_mailbox_and_event_sourcing", V3_MAILBOX_AND_EVENTS_SQL),
    up(db: DatabaseSync): void {
      db.exec(V3_MAILBOX_AND_EVENTS_SQL);
    },
  },
  {
    version: 4,
    name: "v4_emergence_and_knowledge",
    checksum: migrationChecksum(4, "v4_emergence_and_knowledge", V4_EMERGENCE_AND_KNOWLEDGE_SQL),
    up(db: DatabaseSync): void {
      db.exec(V4_EMERGENCE_AND_KNOWLEDGE_SQL);
    },
  },
];

function validatedMigrations(migrations: readonly SchemaMigration[]): SchemaMigration[] {
  const ordered = [...migrations].sort((a, b) => a.version - b.version);
  for (let i = 0; i < ordered.length; i += 1) {
    const item = ordered[i]!;
    if (!Number.isSafeInteger(item.version) || item.version !== i + 1) {
      throw new TaskError(4, `Invalid task store migration sequence near version ${item.version}`);
    }
  }
  return ordered;
}

export function runTaskStoreMigrations(db: DatabaseSync, options: MigrationOptions = {}): MigrationReport {
  const ordered = validatedMigrations(options.migrations ?? DEFAULT_TASK_STORE_MIGRATIONS);
  const targetVersion = options.targetVersion ?? (ordered[ordered.length - 1]?.version ?? 0);
  const row = db.prepare("PRAGMA user_version").get() as { user_version: number } | undefined;
  const previousVersion = Number(row?.user_version ?? 0);

  if (!Number.isSafeInteger(previousVersion) || previousVersion < 0) {
    throw new TaskError(4, `Corrupted SQLite user_version in Local State: ${String(row?.user_version)}`);
  }
  if (previousVersion > targetVersion) {
    throw new TaskError(
      4,
      `Local State database schema version (${previousVersion}) is newer than supported version (${targetVersion}); refusing downgrade.`,
    );
  }

  const pending = ordered.filter((m) => m.version > previousVersion && m.version <= targetVersion);
  if (pending.length === 0) {
    return { previousVersion, currentVersion: previousVersion, appliedVersions: [] };
  }

  let backupPath: string | undefined;
  const existingRow = db.prepare(
    "SELECT count(*) AS count FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'",
  ).get() as { count: number } | undefined;
  if ((existingRow?.count ?? 0) > 0 && options.dbPath && options.dbPath !== ":memory:") {
    backupPath = createPreMigrationBackup(db, options.dbPath, previousVersion, targetVersion, options.backupDir);
  }

  const appliedVersions: number[] = [];
  for (const migration of pending) {
    db.exec("BEGIN IMMEDIATE");
    try {
      db.exec(`
        CREATE TABLE IF NOT EXISTS schema_migration (
          version INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          applied_at INTEGER NOT NULL,
          checksum TEXT NOT NULL
        ) STRICT;
      `);
      options.beforeStep?.(migration.version, db);
      migration.up(db);
      const fkViolations = db.prepare("PRAGMA foreign_key_check").all();
      if (fkViolations.length > 0) {
        throw new TaskError(4, `SQLite foreign key integrity check failed during migration v${migration.version}`);
      }
      db.prepare(
        "INSERT OR REPLACE INTO schema_migration(version, name, applied_at, checksum) VALUES (?, ?, ?, ?)",
      ).run(migration.version, migration.name, Date.now(), migration.checksum);
      db.exec(`PRAGMA user_version = ${migration.version}`);
      db.exec("COMMIT");
      appliedVersions.push(migration.version);
    } catch (error) {
      try {
        db.exec("ROLLBACK");
      } catch {
        // Ignore secondary rollback errors when reporting original failure.
      }
      throw error;
    }
  }

  return {
    previousVersion,
    currentVersion: appliedVersions[appliedVersions.length - 1] ?? previousVersion,
    appliedVersions,
    ...(backupPath && { backupPath }),
  };
}

export function exportReadOnlySnapshot(sourcePath: string, destinationPath: string): {
  schemaVersion: number;
  integrityCheck: string;
} {
  const srcInfo = lstatSync(sourcePath);
  if (!srcInfo.isFile() || srcInfo.uid !== process.getuid?.() || srcInfo.nlink !== 1 || (srcInfo.mode & 0o077) !== 0) {
    throw new TaskError(4, `Unsafe source SQLite database: ${sourcePath}`);
  }
  assertPrivateDirectory(dirname(destinationPath));
  if (lstatSync(destinationPath, { throwIfNoEntry: false })) {
    throw new TaskError(4, `Snapshot destination already exists: ${destinationPath}`);
  }

  const db = new DatabaseSync(sourcePath, { readOnly: true });
  try {
    const versionRow = db.prepare("PRAGMA user_version").get() as { user_version: number } | undefined;
    const integrity = db.prepare("PRAGMA quick_check").get() as { quick_check: string } | undefined;
    if (integrity?.quick_check !== "ok") {
      throw new TaskError(4, `Source database failed integrity check: ${String(integrity?.quick_check)}`);
    }
    const fkViolations = db.prepare("PRAGMA foreign_key_check").all();
    if (fkViolations.length > 0) {
      throw new TaskError(4, "Source database failed foreign key integrity check");
    }
    db.exec(`VACUUM INTO '${escapeSqliteString(destinationPath)}'`);
    chmodSync(destinationPath, 0o600);
    const outInfo = lstatSync(destinationPath);
    if (!outInfo.isFile() || outInfo.uid !== process.getuid?.() || outInfo.nlink !== 1 || (outInfo.mode & 0o077) !== 0) {
      throw new TaskError(4, `Unsafe snapshot permissions at ${destinationPath}`);
    }
    return { schemaVersion: Number(versionRow?.user_version ?? 0), integrityCheck: integrity.quick_check };
  } finally {
    db.close();
  }
}
