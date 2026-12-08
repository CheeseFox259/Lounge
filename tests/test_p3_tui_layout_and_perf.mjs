import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { visibleWidth } from "../runtime/node_modules/@earendil-works/pi-tui/dist/index.js";

import { buildSystemPrompt } from "../runtime/context/prompt-builder.ts";
import { resolveEffectiveEnvironment } from "../runtime/context/effective-env.ts";
import { KnowledgeSearchIndex } from "../runtime/knowledge-fts.ts";
import { TaskStore } from "../runtime/task-store.ts";
import {
  renderCallout,
  renderCard,
  renderDiffLines,
  renderFormFields,
  renderKeyValueRows,
  renderNoticeBanner,
  renderSectionHeading,
  renderSelectableList,
  renderTabBar,
} from "../runtime/ui-components.ts";

function assertLinesWithinWidth(lines, width, label) {
  for (const line of lines) {
    assert.ok(
      visibleWidth(line) <= width,
      `${label} exceeded width ${width} (got ${visibleWidth(line)}): ${line}`,
    );
  }
}

test("UI components stay strictly within narrow, standard, and wide widths including CJK and ANSI styling", () => {
  const widths = [6, 10, 48, 80, 140];
  for (const width of widths) {
    assertLinesWithinWidth(
      renderTabBar(
        [
          { id: "projects", label: "项目库", badge: "12" },
          { id: "approvals", label: "变更审批", badge: "3" },
          { id: "system", label: "系统维护" },
        ],
        "approvals",
        width,
      ),
      width,
      "renderTabBar",
    );
    assertLinesWithinWidth(
      renderCard({
        title: "Agent Lounge 受管变更计划审查标题特别长测试",
        badgeText: "待审批",
        badgeTone: "warn",
        lines: [
          "https://very-long-url.example.com/some/path/without/spaces/that/must/wrap/cleanly",
          "中文混排 English CJK 文本测试：审批摘要 abcdefghijklmnopqrstuvwxyz123456",
          "",
        ],
        width,
        tone: "accent",
      }),
      width,
      "renderCard",
    );
    assertLinesWithinWidth(
      renderCallout({ title: "Cuckoo Terminal Notice · 后台派遣待确认", lines: ["Dispatch #1 正在等待审批"], width }),
      width,
      "renderCallout",
    );
    assertLinesWithinWidth(
      renderSectionHeading("待审批变更计划", "esc 返回 · enter 详情", width),
      width,
      "renderSectionHeading",
    );
    assertLinesWithinWidth(
      renderKeyValueRows(
        [
          { label: "操作摘要", value: "project add · 非常长的工作树绝对路径 /Users/superhacker/Codefield/Agent_Lounge" },
          { label: "状态", value: "awaiting" },
        ],
        width,
      ),
      width,
      "renderKeyValueRows",
    );
    assertLinesWithinWidth(
      renderSelectableList(
        [
          { title: "审批计划 #1", value: "a1b2c3d4", subtitle: "project add demo", badge: "待审批", badgeTone: "warn", active: true },
          { title: "通知条目 #2", value: "notice-1", badge: "已读" },
        ],
        0,
        width,
      ),
      width,
      "renderSelectableList",
    );
    assertLinesWithinWidth(
      renderFormFields(
        [{ label: "项目路径", value: "/tmp/very/long/project/path", hint: "必须是绝对路径" }],
        0,
        width,
      ),
      width,
      "renderFormFields",
    );
    assertLinesWithinWidth(
      renderDiffLines(["--- a/foo", "+++ b/foo", "@@ -1,1 +1,1 @@", "+新增非常长的一行验证截断宽度表现是否正常"], width),
      width,
      "renderDiffLines",
    );
    assertLinesWithinWidth(
      renderNoticeBanner("注意：本地索引仅用作加速检索，变更必须通过变更审批执行", "warn", width),
      width,
      "renderNoticeBanner",
    );
  }
});

test("Local runtime latency stays responsive for TaskStore snapshot, PromptBuilder, and FTS5 search", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "lounge-wp15-perf-"));
  fs.chmodSync(dir, 0o700);
  try {
    const store = new TaskStore(path.join(dir, "tasks.sqlite"), false);
    const project = { id: "perf", name: "perf", path: dir, guidance: null, kind: "git", gitRoot: dir };
    store.create(project, "perf-task");
    for (let i = 0; i < 40; i += 1) {
      store.accept("perf-task", `req-${i}`, `Message ${i}`, () => "mock-model");
      store.settle(
        "perf-task",
        {
          type: "message.settled",
          messageId: store.snapshot("perf-task").messages.at(-1).id,
          status: "complete",
          text: `Reply ${i}`,
        },
        { id: `n-${i}`, at: Date.now(), title: "done", locator: { taskId: "perf-task" } },
      );
    }

    const tSnap0 = performance.now();
    const snap = store.snapshot("perf-task");
    const snapMs = performance.now() - tSnap0;
    assert.ok(snap.messages.length >= 80);
    assert.ok(snapMs < 250, `Expected snapshot latency <250ms, saw ${snapMs.toFixed(2)}ms`);

    const env = resolveEffectiveEnvironment({
      harness: "lounge-coordinator",
      declaredTools: ["lounge_knowledge_search"],
      allowedTools: ["lounge_knowledge_search"],
      loadSkillsIntoRuntime: false,
    });
    const tPrompt0 = performance.now();
    const prompt = buildSystemPrompt({
      identity: "Coordinator",
      environment: `Loaded ${env.loaded.skills.length} skills`,
      guidance: ["Keep work clean."],
    });
    const promptMs = performance.now() - tPrompt0;
    assert.ok(prompt.prefixDigest.length === 64);
    assert.ok(promptMs < 100, `Expected PromptBuilder latency <100ms, saw ${promptMs.toFixed(2)}ms`);

    const idx = new KnowledgeSearchIndex(":memory:");
    const batch = Array.from({ length: 100 }, (_, i) => ({
      scope: "project",
      projectId: "perf",
      relPath: `docs/note-${i}.md`,
      content: `# 性能索引测试 ${i}\n这是第 ${i} 条用于验证本地 FTS5 响应延迟的基准笔记。`,
      approved: true,
    }));
    idx.upsertDocuments(batch);
    const tSearch0 = performance.now();
    const hits = idx.search("基准笔记 性能索引", { scope: "project", authorizedProjectIds: ["perf"] });
    const searchMs = performance.now() - tSearch0;
    assert.ok(hits.totalMatches > 0);
    assert.ok(searchMs < 100, `Expected 100-doc FTS5 search latency <100ms, saw ${searchMs.toFixed(2)}ms`);

    idx.close();
    store.close();
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
