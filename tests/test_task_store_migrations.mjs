import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";

import {
  DEFAULT_TASK_STORE_MIGRATIONS,
  exportReadOnlySnapshot,
  runTaskStoreMigrations,
  TASK_STORE_SCHEMA_VERSION,
} from "../runtime/migrations/task-store-migrations.ts";
import { TaskStore } from "../runtime/task-store.ts";

function makeTempState() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "lounge-migrate-"), {});
  fs.chmodSync(dir, 0o700);
  return dir;
}

test("fresh TaskStore initializes current PRAGMA user_version and creates no unnecessary backups", () => {
  const dir = makeTempState();
  try {
    const dbPath = path.join(dir, "tasks.sqlite");
    const store = new TaskStore(dbPath, false);
    assert.equal(store.schemaVersion(), TASK_STORE_SCHEMA_VERSION);
    assert.equal(store.migration.previousVersion, 0);
    assert.equal(store.migration.currentVersion, TASK_STORE_SCHEMA_VERSION);
    assert.deepEqual(
      store.migration.appliedVersions,
      Array.from({ length: TASK_STORE_SCHEMA_VERSION }, (_, idx) => idx + 1),
    );
    assert.equal(store.migration.backupPath, undefined);
    assert.equal(fs.existsSync(path.join(dir, "backups")), false);
    store.create({ id: "proj-1", kind: "git", name: "proj-1", path: dir }, "t-1");
    store.close();

    // Re-opening current schema is idempotent and runs zero migrations/backups.
    const reopened = new TaskStore(dbPath, false);
    assert.equal(reopened.migration.appliedVersions.length, 0);
    assert.equal(reopened.migration.backupPath, undefined);
    assert.equal(reopened.get("t-1")?.project.id, "proj-1");
    reopened.close();
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("legacy unversioned DB takes pre-migration backup via VACUUM INTO and upgrades losslessly", () => {
  const dir = makeTempState();
  try {
    const dbPath = path.join(dir, "tasks.sqlite");
    const legacy = new DatabaseSync(dbPath);
    legacy.exec(`
      CREATE TABLE task (
        id TEXT PRIMARY KEY,
        project TEXT NOT NULL,
        created_at INTEGER NOT NULL
      ) STRICT;
      CREATE TABLE task_run_result (
        run_id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES task(id),
        record TEXT NOT NULL
      ) STRICT;
    `);
    legacy.prepare("INSERT INTO task(id, project, created_at) VALUES (?, ?, ?)").run(
      "legacy-t",
      JSON.stringify({ id: "demo", kind: "git", name: "demo", path: dir }),
      12345,
    );
    legacy.prepare("INSERT INTO task_run_result(run_id, task_id, record) VALUES (?, ?, ?)").run(
      "run-1",
      "legacy-t",
      JSON.stringify({ id: "run-1", runId: "run-1", dispatchId: "d-1", projectId: "demo", outcome: "complete", summary: "ok" }),
    );
    legacy.close();
    fs.chmodSync(dbPath, 0o600);

    const store = new TaskStore(dbPath, false);
    assert.equal(store.schemaVersion(), TASK_STORE_SCHEMA_VERSION);
    assert.equal(store.migration.previousVersion, 0);
    assert.ok(store.migration.backupPath && fs.existsSync(store.migration.backupPath));
    const stat = fs.lstatSync(store.migration.backupPath);
    assert.equal(stat.mode & 0o077, 0);

    // Existing row + renamed run_id column + task_repository backfill all intact.
    assert.equal(store.get("legacy-t")?.project.id, "demo");
    assert.equal(store.repositories("legacy-t").length, 1);
    assert.equal(store.dispatches.result("legacy-t", "run-1")?.outcome, "complete");
    store.close();

    // Backup snapshot retains exact pre-migration schema & data.
    const backupDb = new DatabaseSync(store.migration.backupPath, { readOnly: true });
    const cols = backupDb.prepare("SELECT name FROM pragma_table_info('task')").all();
    assert.equal(cols.some((c) => c.name === "custom_title"), false);
    backupDb.close();
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("mid-migration failure rolls back cleanly and preserves pre-migration backup and data", () => {
  const dir = makeTempState();
  try {
    const dbPath = path.join(dir, "tasks.sqlite");
    const store = new TaskStore(dbPath, false);
    store.create({ id: "proj-keep", kind: "git", name: "proj-keep", path: dir }, "t-keep");
    store.close();

    const nextVersion = TASK_STORE_SCHEMA_VERSION + 1;
    const nextFail = {
      version: nextVersion,
      name: "next_simulated_crash",
      checksum: "test-next-checksum",
      up(db) {
        db.exec("CREATE TABLE should_rollback (id TEXT PRIMARY KEY) STRICT;");
        throw new Error("Simulated disk/crash during next migration");
      },
    };
    assert.throws(
      () =>
        new TaskStore(dbPath, false, {
          migrations: [...DEFAULT_TASK_STORE_MIGRATIONS, nextFail],
        }),
      /Simulated disk\/crash during next migration/,
    );

    // Schema stays cleanly at current version without leaked partial table, data intact, backup created.
    const check = new DatabaseSync(dbPath, { readOnly: true });
    assert.equal(Number(check.prepare("PRAGMA user_version").get().user_version), TASK_STORE_SCHEMA_VERSION);
    assert.equal(
      check.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='should_rollback'").get(),
      undefined,
    );
    assert.equal(check.prepare("SELECT id FROM task WHERE id='t-keep'").get()?.id, "t-keep");
    check.close();
    const backups = fs.readdirSync(path.join(dir, "backups"));
    assert.equal(backups.length, 1);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("foreign key violations during migration abort and roll back cleanly", () => {
  const dir = makeTempState();
  try {
    const dbPath = path.join(dir, "tasks.sqlite");
    const store = new TaskStore(dbPath, false);
    store.close();

    const db = new DatabaseSync(dbPath);
    db.exec("PRAGMA foreign_keys = ON;");
    const badMigration = {
      version: TASK_STORE_SCHEMA_VERSION + 1,
      name: "next_fk_violation",
      checksum: "test-fk-checksum",
      up(txDb) {
        txDb.exec("PRAGMA ignore_check_constraints = OFF;");
        txDb.exec("INSERT INTO task_model(task_id, model) VALUES ('missing-task', 'x');");
      },
    };
    assert.throws(() => {
      runTaskStoreMigrations(db, {
        dbPath,
        migrations: [...DEFAULT_TASK_STORE_MIGRATIONS, badMigration],
      });
    }, /FOREIGN KEY/);
    assert.equal(Number(db.prepare("PRAGMA user_version").get().user_version), TASK_STORE_SCHEMA_VERSION);
    db.close();
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("downgrade protection rejects newer schema user_version without mutating database", () => {
  const dir = makeTempState();
  try {
    const dbPath = path.join(dir, "tasks.sqlite");
    const future = new DatabaseSync(dbPath);
    future.exec("CREATE TABLE task (id TEXT PRIMARY KEY, project TEXT NOT NULL, created_at INTEGER NOT NULL) STRICT;");
    future.exec("PRAGMA user_version = 999;");
    future.close();
    fs.chmodSync(dbPath, 0o600);

    assert.throws(
      () => new TaskStore(dbPath, false),
      new RegExp(`newer than supported version \\(${TASK_STORE_SCHEMA_VERSION}\\); refusing downgrade`),
    );
    const ro = new DatabaseSync(dbPath, { readOnly: true });
    assert.equal(Number(ro.prepare("PRAGMA user_version").get().user_version), 999);
    ro.close();
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("exportReadOnlySnapshot produces a 0o600 verified copy without mutating source DB", () => {
  const dir = makeTempState();
  try {
    const dbPath = path.join(dir, "tasks.sqlite");
    const store = new TaskStore(dbPath, false);
    store.create({ id: "proj-ro", kind: "git", name: "proj-ro", path: dir }, "t-ro");
    store.close();

    const exportPath = path.join(dir, "exports", "snapshot.sqlite");
    const report = exportReadOnlySnapshot(dbPath, exportPath);
    assert.equal(report.schemaVersion, TASK_STORE_SCHEMA_VERSION);
    assert.equal(report.integrityCheck, "ok");
    assert.equal(fs.lstatSync(exportPath).mode & 0o077, 0);

    const exported = new DatabaseSync(exportPath, { readOnly: true });
    assert.equal(exported.prepare("SELECT id FROM task WHERE id='t-ro'").get()?.id, "t-ro");
    exported.close();

    assert.throws(() => exportReadOnlySnapshot(dbPath, exportPath), /already exists/);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
