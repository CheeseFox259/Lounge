import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { probeAllHarnesses, probeHarnessCapabilities } from "../runtime/adapters/capability-registry.ts";
import { hostBootUuid, inspectProcessIdentity, verifyOwnedProcess } from "../runtime/adapters/process-tree.ts";
import { assertLegalDispatchTransition } from "../runtime/dispatch-store.ts";
import { assertStoppedBeforeTransfer } from "../runtime/dispatch-worktree.ts";
import { TaskStore } from "../runtime/task-store.ts";

function makeDir() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "lounge-wp06-"));
  fs.chmodSync(dir, 0o700);
  return dir;
}

test("AdapterCapabilityRegistry probes all 5 harnesses without version admission gates", async () => {
  const binDir = makeDir();
  try {
    for (const [name, body] of Object.entries({
      codex: `#!/bin/sh
if [ "$1" = "--version" ]; then echo "codex-arbitrary-dev-999"; exit 0; fi
if [ "$1" = "app-server" ] && [ "$2" = "--help" ]; then echo "--listen -c, --disable"; exit 0; fi
echo "--sandbox --json"
`,
      claude: `#!/bin/sh
if [ "$1" = "--version" ]; then echo "custom-claude-build"; exit 0; fi
echo "--output-format stream-json --permission-mode"
`,
      kimi: `#!/bin/sh
if [ "$1" = "--version" ]; then echo "weird-kimi-output"; exit 0; fi
echo "--skills-dir --print"
`,
      agy: `#!/bin/sh
if [ "$1" = "--version" ]; then echo "agy-nightly"; exit 0; fi
echo "--sandbox --mode plan --print plugin"
`,
    })) {
      fs.writeFileSync(path.join(binDir, name), body, { mode: 0o755 });
    }

    const profiles = await probeAllHarnesses({ pathEnv: binDir, useCache: false });
    assert.equal(profiles.pi.available, true);
    assert.equal(profiles.pi.features.skillsMountable, true);

    assert.equal(profiles.codex.available, true);
    assert.equal(profiles.codex.cliVersion, "codex-arbitrary-dev-999");
    assert.equal(profiles.codex.protocols.managedAppServer, true);
    assert.equal(profiles.codex.sandbox.enforcement, "enforced");

    assert.equal(profiles.claude.available, true);
    assert.equal(profiles.claude.cliVersion, "custom-claude-build");
    assert.equal(profiles.claude.protocols.nativeJsonStream, true);

    assert.equal(profiles.kimi.available, true);
    assert.equal(profiles.kimi.features.skillsMountable, true);

    assert.equal(profiles.antigravity.available, true);
    assert.equal(profiles.antigravity.sandbox.mode, "plan");

    const missing = await probeHarnessCapabilities("codex", { pathEnv: path.join(binDir, "empty"), useCache: false });
    assert.equal(missing.available, false);
    assert.equal(missing.cliVersion, "unknown");
  } finally {
    fs.rmSync(binDir, { recursive: true, force: true });
  }
});

test("process-tree identity detects boot/pgid/startTime mismatches cleanly", async () => {
  const boot = await hostBootUuid();
  assert.ok(boot.length > 0);
  const selfId = await inspectProcessIdentity(process.pid);
  assert.ok(selfId);
  assert.equal(selfId.pid, process.pid);
  assert.equal((await verifyOwnedProcess(selfId)).sameProcess, true);
  assert.deepEqual(await verifyOwnedProcess({ ...selfId, bootUuid: "different-boot" }), {
    alive: false,
    sameProcess: false,
    reason: "boot-uuid-changed",
  });
  assert.deepEqual(await verifyOwnedProcess({ ...selfId, pgid: selfId.pgid + 9999 }), {
    alive: true,
    sameProcess: false,
    reason: "pid-reused",
  });
});

test("DispatchStore enforces LEGAL_TRANSITIONS, fence_epoch isolation, mutation_receipts, and transfer stop checks", () => {
  assert.throws(() => assertLegalDispatchTransition("denied", "running"), /Illegal dispatch state transition/);
  assert.throws(() => assertLegalDispatchTransition("pending", "complete"), /Illegal dispatch state transition/);
  assert.throws(() => assertStoppedBeforeTransfer({ state: "running" }), /still running/);
  assert.throws(
    () => assertStoppedBeforeTransfer({ state: "complete", stopEvidence: "tool-processes-unconfirmed" }),
    /confirmed stopped/,
  );

  const dir = makeDir();
  try {
    const dbPath = path.join(dir, "tasks.sqlite");
    const store = new TaskStore(dbPath, false);
    const project = { id: "demo", name: "demo", path: dir, guidance: null, kind: "git", gitRoot: dir };
    store.create(project, "task-1");

    const proposal = {
      taskId: "task-1",
      harness: "pi",
      role: "minimal-coding",
      instructions: "Test fencing",
      target: { project, ref: "HEAD", resolvedRef: "refs/heads/main", commit: "a".repeat(40), worktree: dir },
      authority: {
        project,
        scope: "s1",
        grant: "g1",
        preset: { id: "agent-lounge/minimal-coding", revision: "1" },
        roleInstructions: "Work cleanly",
        operations: ["read", "write"],
        conditions: [],
      },
      tools: ["read", "edit", "write"],
    };
    const proposed = store.dispatches.propose("d-1", proposal);
    assert.equal(proposed.fenceEpoch, 1);

    const running = store.dispatches.decide(proposed, "approve");
    assert.equal(running.state, "running");
    assert.equal(running.fenceEpoch, 1);

    const settled = store.dispatches.finish(running, {
      outcome: "complete",
      summary: "Done epoch 1",
      evidence: { worktree: dir, baseCommit: "a".repeat(40), checks: [] },
    });
    assert.equal(settled?.outcome, "complete");

    // Continuation increments fence_epoch -> 2
    const afterSettled = store.dispatches.show("task-1", "d-1").dispatch;
    const cont = store.dispatches.continue(afterSettled, "req-2", "Continue task");
    assert.ok(cont.clientMessageId);
    const epoch2 = store.dispatches.show("task-1", "d-1").dispatch;
    assert.equal(epoch2.fenceEpoch, 2);
    assert.equal(store.dispatches.activeFenceEpoch("d-1").fenceEpoch, 2);

    // Stale epoch 1 observe/output/finish callbacks are cleanly ignored without touching epoch 2!
    store.dispatches.observe(running, { diagnostic: "STALE_EPOCH_1_NOISE" });
    store.dispatches.output(running, "STALE_OUTPUT_1");
    const staleRes = store.dispatches.finish(running, {
      outcome: "failed",
      summary: "Stale failure",
      evidence: { worktree: dir, baseCommit: "a".repeat(40), checks: [] },
    });
    assert.equal(staleRes, undefined);
    const currentAfterStale = store.dispatches.show("task-1", "d-1");
    assert.equal(currentAfterStale.dispatch.state, "running");
    assert.equal(currentAfterStale.dispatch.diagnostic, undefined);
    assert.equal(currentAfterStale.output, "");

    // mutation_receipts deduplication & conflict detection
    const m1 = store.dispatches.recordIdempotentMutation("test.op", "scope-a", { n: 1 }, () => ({ ok: 42 }));
    assert.equal(m1.replayed, false);
    const m2 = store.dispatches.recordIdempotentMutation("test.op", "scope-a", { n: 1 }, () => ({ ok: 99 }));
    assert.equal(m2.replayed, true);
    assert.equal(m2.result.ok, 42);
    assert.throws(
      () => store.dispatches.recordIdempotentMutation("test.op", "scope-a", { n: 2 }, () => ({ ok: 0 })),
      /Conflicting mutation payload/,
    );

    store.close();
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
