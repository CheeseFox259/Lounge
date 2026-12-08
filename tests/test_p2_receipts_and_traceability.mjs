import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";

import { boundDiagnostic, maskSecrets } from "../runtime/agent-mailbox.ts";
import { computeEvidenceDigest } from "../runtime/orchestration-protocol.ts";
import { call as rpcCall } from "../runtime/task-rpc.ts";
import { TaskStore } from "../runtime/task-store.ts";

function makeDir() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "lounge-wp09-"));
  fs.chmodSync(dir, 0o700);
  return dir;
}

function makeProposal(taskId, dir) {
  const project = { id: "demo", name: "demo", path: dir, guidance: null, kind: "git", gitRoot: dir };
  return {
    taskId,
    harness: "pi",
    role: "minimal-coding",
    instructions: "Verify receipt anti-drift",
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
}

test("ExecutionReceipt catches semantic-vs-host drift, blocks tampered integration, and indexes correlationId", () => {
  const dir = makeDir();
  try {
    const store = new TaskStore(path.join(dir, "tasks.sqlite"), false);
    const proposal = makeProposal("task-drift", dir);
    store.create(proposal.target.project, "task-drift");

    store.integration.configure({
      taskId: "task-drift",
      projectId: "demo",
      gitDirectory: path.join(dir, ".git"),
      repository: dir,
      baseCommit: "a".repeat(40),
      ref: "refs/heads/main",
      targetBranch: "main",
      mode: "direct",
    });

    const d1 = store.dispatches.decide(store.dispatches.propose("d-drift", proposal), "approve");
    const settled = store.dispatches.finish(d1, {
      outcome: "complete",
      reportedOutcome: "complete",
      reportedSummary: "All tests pass! Token sk-projSecret123456789",
      correlationId: "corr-drift-1",
      summary: "All tests pass! Auth Bearer mySecretJwtToken1234",
      diagnostic: "Note https://alice:hunter2@git.example.com/repo.git",
      evidence: {
        worktree: dir,
        baseCommit: "a".repeat(40),
        git: { headCommit: "b".repeat(40), clean: true },
        checks: [{ command: "AKIAIOSFODNN7EXAMPLE npm test", exitCode: 1 }],
      },
    });

    assert.ok(settled);
    assert.equal(settled.correlationId, "corr-drift-1");
    assert.equal(settled.semanticResult.reportedOutcome, "complete");
    assert.equal(settled.semanticResult.selfReported, true);
    assert.equal(settled.semanticResult.summary.includes("sk-projSecret"), false);
    assert.equal(settled.summary.includes("mySecretJwtToken"), false);
    assert.equal(settled.executionReceipt.hostObservedOutcome, "failed");
    assert.equal(settled.executionReceipt.hasFailingHostCheck, true);
    assert.equal(settled.executionReceipt.hostChecks[0].command.includes("AKIAIOSFODNN7EXAMPLE"), false);
    assert.ok(
      settled.executionReceipt.driftFlags.includes("semantic-claims-complete-with-failing-host-check"),
    );
    assert.equal(settled.executionReceipt.evidenceDigest, computeEvidenceDigest(settled.evidence));

    // Integration MUST reject when hostObservedOutcome != "complete" despite model claiming "complete".
    assert.throws(
      () =>
        store.integration.submit(
          store.integration.target("task-drift", "demo"),
          settled,
          "req-int-drift",
        ),
      /Integration requires a successful result/,
    );
    assert.equal(store.integration.receipts("task-drift", "demo").length, 0);

    // Correlation ID must be searchable in append-only task_events audit table.
    const auditRows = store.auditEvents("task-drift", { correlationId: "corr-drift-1" });
    assert.ok(auditRows.some((row) => row.eventType === "result.recorded"));

    store.close();
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("ExecutionReceipt accepts intermediate failing check followed by passing check & clean git commit", () => {
  const dir = makeDir();
  try {
    const store = new TaskStore(path.join(dir, "tasks.sqlite"), false);
    const proposal = makeProposal("task-pass", dir);
    store.create(proposal.target.project, "task-pass");

    store.integration.configure({
      taskId: "task-pass",
      projectId: "demo",
      gitDirectory: path.join(dir, ".git"),
      repository: dir,
      baseCommit: "a".repeat(40),
      ref: "refs/heads/main",
      targetBranch: "main",
      mode: "direct",
    });

    const d1 = store.dispatches.decide(store.dispatches.propose("d-pass", proposal), "approve");
    const settled = store.dispatches.finish(d1, {
      outcome: "complete",
      reportedOutcome: "complete",
      reportedSummary: "Fixed failing test and re-ran cleanly",
      correlationId: "corr-pass-1",
      summary: "Fixed failing test and committed",
      evidence: {
        worktree: dir,
        baseCommit: "a".repeat(40),
        git: { headCommit: "c".repeat(40), clean: true },
        checks: [
          { command: "npm test", exitCode: 1 },
          { command: "npm test", exitCode: 0 },
        ],
      },
    });

    assert.ok(settled);
    assert.equal(settled.executionReceipt.hostObservedOutcome, "complete");
    assert.equal(settled.executionReceipt.hasFailingHostCheck, true);
    const receipt = store.integration.submit(
      store.integration.target("task-pass", "demo"),
      settled,
      "req-int-pass",
    );
    assert.equal(receipt.state, "queued");
    store.close();
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("task-rpc transmits explicit or generated correlationId and boundDiagnostic caps secret diagnostics", async () => {
  const dir = makeDir();
  const socketPath = path.join(dir, "daemon.sock");
  const observed = [];
  const server = net.createServer((socket) => {
    let raw = "";
    socket.on("data", (chunk) => {
      raw += chunk.toString("utf8");
      if (!raw.includes("\n")) return;
      const line = raw.split("\n", 1)[0];
      observed.push(JSON.parse(line));
      socket.end(JSON.stringify({ result: { tasks: [] }, correlationId: JSON.parse(line).correlationId }) + "\n");
    });
  });

  try {
    await new Promise((resolve) => server.listen(socketPath, resolve));
    await rpcCall(socketPath, "tasks.list", undefined, { correlationId: "corr-rpc-explicit" });
    await rpcCall(socketPath, "tasks.list");

    assert.equal(observed.length, 2);
    assert.equal(observed[0].correlationId, "corr-rpc-explicit");
    assert.ok(typeof observed[1].correlationId === "string" && observed[1].correlationId.length >= 16);

    const longLeaky = "sk-myVerySecretKey99999 " + "x".repeat(3000);
    const bounded = boundDiagnostic(longLeaky, 256);
    assert.ok(bounded.length <= 256);
    assert.equal(bounded.includes("sk-myVerySecretKey99999"), false);
    assert.ok(bounded.includes("[REDACTED_KEY]"));
    assert.ok(bounded.endsWith("... [truncated]"));
    assert.equal(maskSecrets("ghp_1234567890abcdef123456"), "[REDACTED_KEY]");
  } finally {
    await new Promise((resolve) => server.close(resolve));
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
