import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { emergenceModelTools } from "../runtime/context/emergence-planning.ts";
import {
  formatWithContextBudget,
  knowledgeModelTools,
  KnowledgeSearchIndex,
  normalizeCjkForFTS,
} from "../runtime/knowledge-fts.ts";
import { TaskStore } from "../runtime/task-store.ts";

function makeDir() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "lounge-wp10-"));
  fs.chmodSync(dir, 0o700);
  return dir;
}

test("KnowledgeSearchIndex is rebuildable from disk, enforces scope/project isolation, CJK bigrams, and redacts secrets", () => {
  const dir = makeDir();
  try {
    const homeDir = path.join(dir, "home");
    const stateDir = path.join(dir, "state");
    const projA = path.join(dir, "proj-a");
    const projB = path.join(dir, "proj-b");
    fs.mkdirSync(path.join(homeDir, "knowledge"), { recursive: true, mode: 0o700 });
    fs.mkdirSync(path.join(projA, "docs"), { recursive: true, mode: 0o700 });
    fs.mkdirSync(path.join(projB, "docs"), { recursive: true, mode: 0o700 });

    fs.writeFileSync(
      path.join(homeDir, "knowledge", "shared.md"),
      "# 跨仓库交接协议\n交接前必须确认进程停止，绝不携带 sk-secretKeyValue123456。\n",
    );
    fs.writeFileSync(
      path.join(projA, "docs", "alpha.md"),
      "# 跨仓库交接协议\nAlpha private note Bearer tokenSecretAlpha999\n",
    );
    fs.writeFileSync(
      path.join(projB, "docs", "beta.md"),
      "# ADR-0004 Dispatch Confirmation\nRequire human approval on every dispatch.\n",
    );

    const dbPath = path.join(stateDir, "knowledge-index.sqlite");
    const index1 = new KnowledgeSearchIndex(dbPath);
    index1.indexHomeRoot(homeDir);
    index1.indexProjectRoot("proj-a", projA);
    index1.indexProjectRoot("proj-b", projB);

    // Search scoped to home + proj-b must NOT leak proj-a's matching document.
    const hitsB = index1.search("跨仓库交接", { scope: "all", authorizedProjectIds: ["proj-b"] });
    assert.equal(hitsB.totalMatches, 1);
    assert.equal(hitsB.hits[0].scope, "home");
    assert.equal(hitsB.hits[0].relPath, "knowledge/shared.md");
    assert.equal(hitsB.redacted, true);
    assert.equal(hitsB.text.includes("sk-secretKeyValue123456"), false);
    assert.ok(hitsB.text.includes("[REDACTED_KEY]"));

    const adrHit = index1.search("ADR-0004", { scope: "project", authorizedProjectIds: ["proj-b"] });
    assert.equal(adrHit.totalMatches, 1);
    assert.equal(adrHit.hits[0].projectId, "proj-b");

    // Empty authorized project list fails closed for project scope.
    const emptyProj = index1.search("ADR-0004", { scope: "project", authorizedProjectIds: [] });
    assert.equal(emptyProj.totalMatches, 0);
    index1.close();

    // Wipe derived SQLite file completely and verify lossless rebuild from Markdown files.
    fs.rmSync(dbPath, { force: true });
    const index2 = new KnowledgeSearchIndex(dbPath);
    index2.indexHomeRoot(homeDir);
    index2.indexProjectRoot("proj-b", projB);
    const rebuilt = index2.search("跨仓库交接", { scope: "all", authorizedProjectIds: ["proj-b"] });
    assert.equal(rebuilt.totalMatches, 1);
    assert.equal(normalizeCjkForFTS("跨仓库").includes("跨仓"), true);
    index2.close();

    // Verify ContextBudget sheds cleanly across full -> facts -> index.
    const shed = formatWithContextBudget(
      [
        {
          docId: "1",
          scope: "project",
          projectId: "proj-b",
          relPath: "docs/a.md",
          title: "Doc A",
          snippet: "A".repeat(400),
          score: 1,
          sourceSha256: "abc",
        },
        {
          docId: "2",
          scope: "project",
          projectId: "proj-b",
          relPath: "docs/b.md",
          title: "Doc B",
          snippet: "B".repeat(400),
          score: 2,
          sourceSha256: "def",
        },
      ],
      { maxChars: 600 },
    );
    assert.equal(shed.mode, "facts");
    assert.ok(shed.text.length <= 600);
    const shedIndex = formatWithContextBudget(shed.hits, { maxChars: 260 });
    assert.equal(shedIndex.mode, "index");
    assert.ok(shedIndex.text.length <= 260);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("KnowledgeCandidate staging never auto-writes files and EmergencePlanner allows free escalation/de-escalation", async () => {
  const dir = makeDir();
  try {
    const store = new TaskStore(path.join(dir, "tasks.sqlite"), false);
    const homeDir = path.join(dir, "home");
    const stateDir = path.join(dir, "state");
    const projDir = path.join(dir, "proj");
    fs.mkdirSync(path.join(homeDir, "knowledge"), { recursive: true, mode: 0o700 });
    fs.mkdirSync(path.join(projDir, "docs"), { recursive: true, mode: 0o700 });
    fs.writeFileSync(path.join(homeDir, "knowledge", "guide.md"), "# Guide\nHome shared note.\n");

    const project = { id: "demo", name: "demo", path: projDir, guidance: null, kind: "git", gitRoot: projDir };
    store.create(project, "task-emerge");

    // 1. Default state is lightweight direct mode with revision 0 (zero unnecessary plan rows).
    const initial = store.planner.getState("task-emerge");
    assert.equal(initial.mode, "direct");
    assert.equal(initial.revision, 0);
    assert.equal(initial.checklist.length, 0);
    assert.equal(initial.workItems.length, 0);

    // 2. Emergent escalation: lightweight checklist -> DAG with json_each(deps) readiness.
    const checked = store.planner.setChecklist(
      "task-emerge",
      [{ id: "c1", title: "Inspect module", status: "in_progress" }],
      { summary: "Quick checklist", expectedRevision: 0 },
    );
    assert.equal(checked.mode, "checklist");
    assert.equal(checked.revision, 1);

    // Optimistic CAS rejects stale expectedRevision.
    assert.throws(
      () => store.planner.setChecklist("task-emerge", [], { expectedRevision: 0 }),
      /Concurrent plan revision conflict/,
    );

    // Cycle detection rejects A <-> B cycles.
    assert.throws(
      () =>
        store.planner.setWorkItems(
          "task-emerge",
          [
            { id: "a", title: "A", deps: ["b"] },
            { id: "b", title: "B", deps: ["a"] },
          ],
          { expectedRevision: 1 },
        ),
      /Cyclic dependency/,
    );

    const dag = store.planner.setWorkItems(
      "task-emerge",
      [
        { id: "w1", title: "Build schema", deps: [] },
        { id: "w2", title: "Wire RPC", deps: ["w1"] },
        { id: "w3", title: "Run verification", deps: ["w2"] },
      ],
      { summary: "Escalate to DAG", expectedRevision: 1 },
    );
    assert.equal(dag.mode, "dag");
    assert.equal(dag.workItems.find((i) => i.id === "w1").status, "ready");
    assert.equal(dag.workItems.find((i) => i.id === "w2").status, "pending");
    assert.equal(dag.workItems.find((i) => i.id === "w3").status, "pending");

    const afterW1 = store.planner.updateWorkItemStatus("task-emerge", "w1", "completed");
    assert.equal(afterW1.workItems.find((i) => i.id === "w2").status, "ready");
    assert.equal(afterW1.workItems.find((i) => i.id === "w3").status, "pending");

    // 3. Free de-escalation back to direct without any phase policy lockout.
    const simplified = store.planner.deescalateToDirect("task-emerge");
    assert.equal(simplified.mode, "direct");
    assert.equal(simplified.checklist.length, 0);

    // 4. Coordinator tools have zero forbidden substring and stage KnowledgeCandidate safely.
    const tools = [
      ...knowledgeModelTools({ store, home: homeDir, state: stateDir, taskId: "task-emerge" }),
      ...emergenceModelTools(store.planner, "task-emerge"),
    ];
    assert.equal(JSON.stringify(tools.map((t) => ({ name: t.name, description: t.description, parameters: t.parameters })))
      .toLowerCase().includes("shell"), false);

    const proposeTool = tools.find((t) => t.name === "lounge_knowledge_propose");
    assert.throws(
      () =>
        store.candidates.stageCandidate({
          taskId: "task-emerge",
          targetScope: "home",
          targetPath: "knowledge/new-note.md",
          title: "Missing evidence",
          summary: "Should reject",
          contentMarkdown: "# No ref",
          evidenceRefs: [],
        }),
      /at least one verified evidence reference/,
    );

    const stagedRes = await proposeTool.execute("call-1", {
      targetScope: "home",
      targetPath: "knowledge/new-note.md",
      title: "Verified lesson",
      summary: "Redacted summary sk-secretKey12345678",
      contentMarkdown: "# Verified lesson\nUse migration backups.",
      evidenceRefs: ["result:run-1"],
    });
    assert.equal(stagedRes.details.candidate.status, "candidate");
    assert.equal(stagedRes.details.candidate.summary.includes("sk-secretKey12345678"), false);
    assert.equal(fs.existsSync(path.join(homeDir, "knowledge", "new-note.md")), false);

    const searchTool = tools.find((t) => t.name === "lounge_knowledge_search");
    const searchRes = await searchTool.execute("call-2", { query: "Home shared note", scope: "home" });
    assert.equal(searchRes.details.totalMatches, 1);

    store.close();
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
