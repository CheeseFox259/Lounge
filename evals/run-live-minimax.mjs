import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { emergenceModelTools } from "../runtime/context/emergence-planning.ts";
import { knowledgeModelTools } from "../runtime/knowledge-fts.ts";
import { LoungeModelsStore } from "../runtime/lounge-models.ts";
import { startTaskDaemon } from "../runtime/task-daemon.ts";
import { askReadOnly, compactConversation, replyTo } from "../runtime/task-model.ts";
import { call as rpcCall } from "../runtime/task-rpc.ts";
import { TaskStore } from "../runtime/task-store.ts";

const EVALS_DIR = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(EVALS_DIR, "..");
const API_KEY = process.env.MINIMAX_CN_API_KEY?.trim();

function makeTempDir(prefix) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  fs.chmodSync(dir, 0o700);
  return dir;
}

test(
  "[E4] Live MiniMax CN (minimax-cn/MiniMax-M3.1-Flash): askReadOnly, tool-use knowledge search & redaction, emergent checklist, and compaction",
  { skip: !API_KEY && "Set MINIMAX_CN_API_KEY to run live MiniMax CN E4 eval" },
  async () => {
    const dir = makeTempDir("lounge-e4-minimax-");
    const stateDir = path.join(dir, "state");
    const homeDir = path.join(dir, "home");
    const repoDir = path.join(dir, "repo");
    fs.mkdirSync(stateDir, { recursive: true, mode: 0o700 });
    fs.mkdirSync(path.join(homeDir, "knowledge"), { recursive: true, mode: 0o700 });
    fs.mkdirSync(path.join(repoDir, "docs"), { recursive: true, mode: 0o700 });

    fs.writeFileSync(
      path.join(repoDir, "docs", "handoff.md"),
      "# 跨仓库交接准则\n" +
        "交接前必须核对 ADR-0004 逐项审批，并确认旧工作树进程已确认停止。\n" +
        "测试脱敏占位凭据：Bearer sk-secretLiveEvalDemoKey1234567890。\n",
    );

    const store = new TaskStore(path.join(stateDir, "tasks.sqlite"), false);
    const registry = new LoungeModelsStore(stateDir);
    registry.save({
      provider: "minimax-cn",
      model: "MiniMax-M3.1-Flash",
      apiKey: API_KEY,
    });

    try {
      const project = {
        id: "demo",
        name: "demo",
        path: repoDir,
        guidance: null,
        kind: "git",
        gitRoot: repoDir,
      };
      store.create(project, "e4-task");

      // 1. Ephemeral read-only QA boundary (zero DB mutation)
      const qaCtrl = new AbortController();
      const qa = await askReadOnly(
        "e4-qa-1",
        [],
        "Reply with ONLY the word READY.",
        "Minimal E4 live connectivity sanity check.",
        registry,
        "minimax-cn/MiniMax-M3.1-Flash",
        qaCtrl.signal,
        () => {},
      );
      assert.equal(qa.status, "complete");
      assert.ok(qa.text.trim().length > 0);
      assert.equal(store.snapshot("e4-task").messages.length, 0);

      // 2. Live coordinator turn invoking real FTS5 knowledge search tool with secret redaction
      const { receipt } = store.accept("e4-task", "req-e4-1",
        "Use the lounge_knowledge_search tool to look up '跨仓库交接' in project scope and briefly summarize the core rule (1-2 sentences). Do NOT run shell or edit files.",
        () => "minimax-cn/MiniMax-M3.1-Flash",
      );
      const snap = store.snapshot("e4-task");
      const tools = [
        ...knowledgeModelTools({ store, home: homeDir, state: stateDir, taskId: "e4-task" }),
        ...emergenceModelTools(store.planner, "e4-task"),
      ];
      const turnToolNames = [];
      const replyCtrl = new AbortController();
      const reply = await replyTo(
        snap,
        receipt.messageId,
        "Use the lounge_knowledge_search tool to look up '跨仓库交接' in project scope and briefly summarize the core rule (1-2 sentences).",
        () => {},
        tools,
        registry,
        "minimax-cn/MiniMax-M3.1-Flash",
        {
          assistantId: receipt.assistantId,
          signal: replyCtrl.signal,
          connectSteering: () => {},
          steeringDelivered: () => {},
          toolChanged: (tool) => {
            turnToolNames.push(`${tool.name}:${tool.status}`);
            store.append("e4-task", { type: "turn.tool", tool });
          },
        },
      );
      assert.equal(reply.status, "complete");
      assert.ok(reply.text.trim().length > 0);
      assert.equal(reply.text.includes("sk-secretLiveEvalDemoKey"), false);
      assert.ok(
        turnToolNames.some((item) => item.startsWith("lounge_knowledge_search:")),
        `Expected model to invoke lounge_knowledge_search, observed tools: ${turnToolNames.join(", ")}`,
      );
      assert.match(reply.text, /ADR-0004|审批|停止/u);

      store.settle(
        "e4-task",
        {
          type: "message.settled",
          messageId: receipt.assistantId,
          status: "complete",
          text: reply.text,
          ...(reply.usage && { usage: reply.usage }),
        },
        { id: "notice-e4-1", at: Date.now(), title: "E4 reply complete", locator: { taskId: "e4-task" } },
      );

      // 3. Live conversation compaction summary
      const compacted = await compactConversation({
        sessionId: "e4-task",
        messages: store.snapshot("e4-task").messages,
        instructions: "Preserve ADR-0004 rule",
        registry,
        selection: "minimax-cn/MiniMax-M3.1-Flash",
        signal: new AbortController().signal,
      });
      assert.ok(compacted.summary.length > 10);
      assert.equal(compacted.summary.includes("sk-secretLiveEvalDemoKey"), false);
    } finally {
      store.close();
      fs.rmSync(dir, { recursive: true, force: true });
    }
  },
);

test(
  "[E5] Live daemon socket smoke with MiniMax CN provider, RPC correlationId, task_events audit, and clean stop",
  { skip: !API_KEY && "Set MINIMAX_CN_API_KEY to run live MiniMax CN E5 smoke" },
  async () => {
    const dir = makeTempDir("lounge-e5-daemon-");
    const homeDir = path.join(dir, "home");
    const stateDir = path.join(dir, "state");
    const socketPath = path.join(dir, "lounge.sock");
    fs.mkdirSync(path.join(homeDir, "repos"), { recursive: true, mode: 0o700 });
    fs.mkdirSync(path.join(homeDir, "knowledge"), { recursive: true, mode: 0o700 });
    fs.mkdirSync(path.join(homeDir, "presets"), { recursive: true, mode: 0o700 });
    fs.mkdirSync(stateDir, { recursive: true, mode: 0o700 });

    let stopped = false;
    const daemon = await startTaskDaemon({
      socketPath,
      state: stateDir,
      cli: path.join(REPO_ROOT, "bin/lounge"),
      home: homeDir,
      source: true,
      onStop: () => {
        stopped = true;
      },
    });

    try {
      const ping = await rpcCall(socketPath, "ping", undefined, { correlationId: "e5-corr-ping" });
      assert.ok(typeof ping.pid === "number");

      const { task } = await rpcCall(socketPath, "start", { homeOnly: true, id: "e5-home" });
      assert.equal(task.id, "e5-home");

      await rpcCall(socketPath, "model.save", {
        provider: "minimax-cn",
        model: "MiniMax-M3.1-Flash",
        apiKey: API_KEY,
      });

      const sendReceipt = await rpcCall(
        socketPath,
        "send",
        {
          id: "e5-home",
          requestId: "e5-req-1",
          message: "Reply in one short sentence confirming Agent Lounge E5 live connectivity works.",
        },
        { correlationId: "e5-corr-send" },
      );
      assert.equal(sendReceipt.taskId, "e5-home");

      let settledAssistant;
      const deadline = Date.now() + 45_000;
      while (Date.now() < deadline) {
        const snap = await rpcCall(socketPath, "show", { id: "e5-home" });
        const last = snap.messages.find((m) => m.id === sendReceipt.assistantId);
        if (last && last.status !== "streaming") {
          settledAssistant = last;
          break;
        }
        await new Promise((r) => setTimeout(r, 300));
      }
      assert.ok(settledAssistant, "Timed out waiting for live MiniMax CN assistant reply");
      assert.equal(settledAssistant.status, "complete", `Unexpected assistant status: ${settledAssistant.diagnostic}`);
      assert.ok(settledAssistant.text.trim().length > 0);
      assert.equal(settledAssistant.text.includes(API_KEY), false);

      // Verify model list never leaks secret API key
      const listedModels = await rpcCall(socketPath, "model.list", { id: "e5-home" });
      assert.equal(JSON.stringify(listedModels).includes(API_KEY), false);

      // Verify audit event correlation log recorded task turns
      const audit = await rpcCall(socketPath, "task.events.audit", { id: "e5-home", limit: 20 });
      assert.ok(audit.events.some((e) => e.eventType === "message.settled"));

      const stopRes = await rpcCall(socketPath, "stop");
      assert.equal(stopRes.stopped, true);
      assert.equal(stopped, true);
    } finally {
      await daemon.close();
      fs.rmSync(dir, { recursive: true, force: true });
    }
  },
);
