import { randomUUID } from "node:crypto";
import { join } from "node:path";
import { mkdir } from "node:fs/promises";
import {
  createAgentSession, createBashToolDefinition, createEditToolDefinition, createExtensionRuntime,
  createReadToolDefinition, createWriteToolDefinition, SessionManager, SettingsManager,
  type BashOperations, type ResourceLoader, type ToolDefinition,
} from "@earendil-works/pi-coding-agent";
import { contentText } from "@earendil-works/pi-ai";
import { obj, str } from "@earendil-works/pi-schema";
import { renderAvailableSkillsXml, resolveEffectiveEnvironment } from "./context/effective-env.ts";
import { buildSystemPrompt } from "./context/prompt-builder.ts";
import { resolvePiRunModel } from "./pi-models.ts";
import { WorktreeSandbox } from "./dispatch-sandbox.ts";
import { piModelBinding, readPiDispatchSession, verifyPiModel } from "./dispatch-pi-history.ts";
import type { Dispatch, DispatchContinuation, DispatchToolRevision } from "./dispatch-protocol.ts";
import type { PiWorkerEvent, PiWorkerReply } from "./dispatch-pi.ts";
import type { ToolInvocation } from "./task-tool-protocol.ts";

process.umask(0o077);
const stop = new AbortController();
process.on("disconnect", () => stop.abort(new Error("Lounge daemon disconnected")));
let shellStarted = false;

function send(event: PiWorkerEvent): void {
  if (process.connected) process.send?.(event);
}

const pendingTools = new Map<string, (reply: PiWorkerReply) => void>();

function invokeTaskTool(name: string, callId: string, input: unknown, signal?: AbortSignal): Promise<ToolInvocation> {
  const active = signal ? AbortSignal.any([signal, stop.signal]) : stop.signal;
  active.throwIfAborted();
  if (!process.connected) throw new Error("Lounge daemon disconnected");
  const requestId = randomUUID();
  return new Promise((resolve, reject) => {
    const cleanup = () => {
      pendingTools.delete(requestId);
      active.removeEventListener("abort", abort);
    };
    const abort = () => {
      cleanup();
      reject(active.reason);
    };
    active.addEventListener("abort", abort, { once: true });
    pendingTools.set(requestId, (reply) => {
      cleanup();
      if ("error" in reply) reject(new Error(reply.error));
      else resolve(reply.invocation);
    });
    process.send?.({ type: "task-tool", requestId, name, callId, input }, undefined, {}, (error) => {
      if (!error) return;
      cleanup();
      reject(error);
    });
  });
}

function approvedTaskTool({ agentName, name, revision, description, inputSchema }: DispatchToolRevision): ToolDefinition {
  return headless({
    name: agentName,
    label: `${name} @${revision}`,
    description: `${name} @${revision}: ${description}\nInput JSON schema: ${JSON.stringify(inputSchema)}`,
    parameters: obj({ input: str({ description: "JSON-encoded input matching the tool's schema" }) }),
    async execute(callId, { input }, signal) {
      let value: unknown;
      try { value = JSON.parse(input); }
      catch { throw new Error("Task tool input must be valid JSON"); }
      const invocation = await invokeTaskTool(agentName, callId, value, signal);
      const { id, status, output, diagnostic } = invocation;
      const details = { invocationId: id, status, output, diagnostic };
      return { content: [{ type: "text", text: JSON.stringify(details) }], details };
    },
  });
}

function headless<Params extends ToolDefinition["parameters"], Details, State>(
  tool: ToolDefinition<Params, Details, State>,
): ToolDefinition {
  const { renderCall, renderResult, ...definition } = tool;
  return { ...definition, executionMode: "sequential" };
}

function report(text: string): { outcome: "complete" | "blocked"; summary: string } {
  try {
    const parsed = JSON.parse(text) as { outcome?: unknown; summary?: unknown } | null;
    if ((parsed?.outcome === "complete" || parsed?.outcome === "blocked")
        && typeof parsed.summary === "string" && parsed.summary.trim()) {
      return { outcome: parsed.outcome, summary: parsed.summary };
    }
  } catch {
    // Ordinary final answers also form a work report.
  }
  return { outcome: "complete", summary: text };
}

async function run(dispatch: Dispatch, directory: string, continuation?: DispatchContinuation): Promise<void> {
  const worktree = dispatch.target.worktree;
  const sandbox = new WorktreeSandbox(worktree, dispatch.authority.operations.includes("write"), stop.signal);
  const guide = dispatch.target.project.guidance;
  const guidance = guide ? await sandbox.readFile(join(worktree, guide)) : undefined;
  if (guidance && guidance.length > 65_536) throw new Error("Registered project guidance exceeds 64 KiB");

  const { model, modelRuntime } = await resolvePiRunModel(dispatch, directory, false);
  const configuration = piModelBinding(model);
  const settingsManager = SettingsManager.inMemory({ compaction: { enabled: false }, retry: { enabled: false } });
  const effectiveEnv = resolveEffectiveEnvironment({
    harness: "pi",
    role: dispatch.role,
    declaredTools: dispatch.tools,
    allowedTools: dispatch.tools,
    skillRoots: dispatch.skillRoots ?? [],
    allowedSkillRoots: [worktree, ...(dispatch.allowedSkillRoots ?? [])],
    instructions: [dispatch.authority.roleInstructions],
    loadSkillsIntoRuntime: true,
  });
  const skillsXml = renderAvailableSkillsXml(effectiveEnv.visible.skills);
  const builtPrompt = buildSystemPrompt({
    identity: dispatch.authority.roleInstructions,
    environment: [
      `Approved repository: ${dispatch.target.project.id}`,
      `Worktree: ${worktree}`,
      `Starting commit: ${dispatch.target.commit}`,
      `Capabilities enforcement: tools=${effectiveEnv.capabilityEnforcement.tools}, skills=${effectiveEnv.capabilityEnforcement.skills}, loadedSkills=${effectiveEnv.loaded.skills.map((s) => s.name).join(", ") || "none"}`,
    ].join("\n"),
    guidance: [
      "Use the provided tools within this worktree. Report the changes and validation you performed.",
      'If the work is blocked, end with a JSON object containing "outcome": "blocked" and a "summary" of what is needed.',
    ],
    ...(skillsXml ? { skillsXml } : {}),
  });
  const extensions = { extensions: [], errors: [], runtime: createExtensionRuntime() };
  const resourceLoader: ResourceLoader = {
    getExtensions: () => extensions,
    getSkills: () => ({ skills: effectiveEnv.loaded.skills, diagnostics: effectiveEnv.loaded.rawDiagnostics }),
    getPrompts: () => ({ prompts: [], diagnostics: [] }),
    getThemes: () => ({ themes: [], diagnostics: [] }),
    getAgentsFiles: () => ({
      agentsFiles: guide && guidance ? [{ path: join(worktree, guide), content: guidance.toString("utf8") }] : [],
    }),
    getSystemPrompt: () => builtPrompt.systemPrompt,
    getSystemPromptSource: () => undefined,
    getAppendSystemPrompt: () => [],
    getAppendSystemPromptSources: () => [],
    extendResources: () => {},
    reload: async () => {},
  };

  const history = join(directory, "sessions");
  let sessionManager: SessionManager;
  if (continuation) {
    verifyPiModel(dispatch, model);
    const saved = dispatch.pi!;
    const { path, context } = await readPiDispatchSession(dispatch, directory);
    if (context.model && (context.model.provider !== saved.provider || context.model.modelId !== saved.model)) {
      throw new Error("Pi history recorded a different model than the approved run");
    }
    sessionManager = SessionManager.open(path);
    if (sessionManager.getSessionId() !== saved.sessionId || sessionManager.getCwd() !== worktree) {
      throw new Error("Pi reopened a different session identity");
    }
  } else {
    await mkdir(history, { mode: 0o700 });
    sessionManager = SessionManager.create(worktree, history);
  }
  const bash: BashOperations = {
    async exec(command, cwd, options) {
      shellStarted = true;
      let exitCode: number | null = null;
      try {
        const result = await sandbox.bash.exec(command, cwd, options);
        exitCode = result.exitCode;
        return result;
      } finally {
        send({ type: "check", check: { command: command.slice(0, 2_000), exitCode } });
      }
    },
  };
  const customTools = [
    headless(createReadToolDefinition(worktree, { operations: sandbox.read, autoResizeImages: false })),
    headless(createEditToolDefinition(worktree, { operations: sandbox.edit })),
    headless(createWriteToolDefinition(worktree, { operations: sandbox.write })),
    headless(createBashToolDefinition(worktree, { operations: bash, exposeSessionEnvironment: false })),
    ...(dispatch.toolRevisions ?? []).map(approvedTaskTool),
  ].filter((tool) => dispatch.tools.includes(tool.name));
  const { session } = await createAgentSession({
    cwd: worktree, agentDir: directory, model, modelRuntime, thinkingLevel: "off", settingsManager,
    resourceLoader, sessionManager, tools: dispatch.tools, customTools,
  });
  const abort = () => { void session.abort(); };
  stop.signal.addEventListener("abort", abort, { once: true });
  try {
    stop.signal.throwIfAborted();
    if (session.getActiveToolNames().sort().join(",") !== [...dispatch.tools].sort().join(",")) {
      throw new Error("Pi tool configuration differed from the approved tools");
    }
    const filename = sessionManager.getSessionFile();
    if (filename) send({ type: "session", binding: { path: filename, sessionId: sessionManager.getSessionId(), ...configuration } });
    session.subscribe((event) => {
      if (event.type === "message_update" && event.assistantMessageEvent.type === "text_delta") {
        send({ type: "output", text: event.assistantMessageEvent.delta });
      } else if (event.type === "tool_execution_end") {
        send({ type: "output", text: `\n[${event.toolName} ${event.isError ? "failed" : "finished"}]\n` });
      }
    });
    await session.prompt(continuation?.instructions ?? dispatch.instructions, { expandPromptTemplates: false });
    await session.agent.waitForIdle();
    const last = session.agent.state.messages.at(-1);
    if (last?.role !== "assistant" || !["stop", "length"].includes(last.stopReason)) {
      throw new Error("Pi 未能完成此回合，请在 Pi 中检查模型配置与认证");
    }
    if (last.stopReason === "length") throw new Error("Pi reached its output limit");
    send({ type: "report", ...report(contentText(last.content)) });
  } finally {
    stop.signal.removeEventListener("abort", abort);
    session.dispose();
    await modelRuntime.settleCredentialWrites();
  }
}

process.once("message", async ({ dispatch, directory, continuation }:
  { dispatch: Dispatch; directory: string; continuation?: DispatchContinuation }) => {
  process.on("message", (message: { type: "stop" } | PiWorkerReply) => {
    if (message.type === "stop") stop.abort(new Error("Lounge daemon is stopping"));
    if (message.type === "task-tool-result") pendingTools.get(message.requestId)?.(message);
  });
  try {
    await run(dispatch, directory, continuation);
    send({ type: "done", shellStarted });
  } catch (error) {
    send({ type: "done", shellStarted, diagnostic: error instanceof Error ? error.message.slice(0, 1000) : "Pi execution failed" });
    process.exitCode = 1;
  } finally {
    if (process.connected) process.disconnect();
  }
});
