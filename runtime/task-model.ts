import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { Agent, type AgentMessage, type AgentTool } from "@earendil-works/pi-agent-core";
import {
  contentText, createModels, type Api, type AssistantMessage, type Message, type Model, type Provider,
} from "@earendil-works/pi-ai";
import { stream as streamCompletionsApi, streamSimple as streamCompletions } from "@earendil-works/pi-ai/api/openai-completions";
import { builtinProviders } from "@earendil-works/pi-ai/providers/all";
import {
  createCoordinatorSkillReadTool, renderAvailableSkillsXml, resolveEffectiveEnvironment, type SkillRoot,
} from "./context/effective-env.ts";
import { buildSystemPrompt } from "./context/prompt-builder.ts";
import { orchestrationGuidance } from "./orchestration-tools.ts";
import type { CompactionRecord, PendingInput, TaskSnapshot, TurnTool, UsageStats } from "./task-protocol.ts";
import type { LoungeModelsStore } from "./lounge-models.ts";

export function configuredModel() {
  const id = process.env.LOUNGE_MODEL_ID;
  const baseUrl = process.env.LOUNGE_MODEL_BASE_URL;
  if (!id) throw new Error("请输入 /models 添加 Lounge API 模型后再发送消息。");

  if (baseUrl) {
    const apiKey = process.env.LOUNGE_MODEL_API_KEY;
    if (!apiKey) throw new Error("Set LOUNGE_MODEL_API_KEY for the configured Lounge endpoint.");
    const endpoint = new URL(baseUrl);
    if (!["https:", "http:"].includes(endpoint.protocol) || endpoint.username || endpoint.password) {
      throw new Error("LOUNGE_MODEL_BASE_URL must be an HTTP or HTTPS URL without credentials.");
    }
    const model: Model<"openai-completions"> = {
      id, name: id, api: "openai-completions", provider: "lounge-endpoint", baseUrl,
      reasoning: false, input: ["text"], cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
      contextWindow: 32_768, maxTokens: 4_096,
      compat: { supportsDeveloperRole: false, supportsStore: false, supportsUsageInStreaming: false },
    };
    const provider: Provider<"openai-completions"> = {
      id: model.provider, name: "Lounge endpoint",
      auth: { apiKey: { name: "Lounge model API key", resolve: async () => ({ auth: { apiKey } }) } },
      getModels: () => [model], stream: streamCompletionsApi, streamSimple: streamCompletions,
    };
    return { model, provider, streamFn: ((_model, context, options) =>
      streamCompletions(model, context, { ...options, apiKey })) satisfies Agent["streamFunction"] };
  }

  const providerId = process.env.LOUNGE_MODEL_PROVIDER;
  const provider = builtinProviders().find((value) => value.id === providerId);
  if (!provider) throw new Error("Set LOUNGE_MODEL_PROVIDER to a supported Pi provider for this model.");
  const models = createModels();
  models.setProvider(provider);
  const model = models.getModel(provider.id, id);
  if (!model) throw new Error(`Lounge model is unavailable in the Pi catalog: ${provider.id}/${id}`);
  return { model, provider: undefined, streamFn: models.streamSimple.bind(models) };
}

function emptyUsage(): AssistantMessage["usage"] {
  return {
    input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
    cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 },
  };
}

export type ToMessagesOptions = {
  turnTools?: readonly TurnTool[];
  maxToolSummaryChars?: number;
  maxHistoryChars?: number;
};

function messageCharLength(message: Message): number {
  if (typeof message.content === "string") return message.content.length;
  return message.content.reduce((sum, block) => sum + ("text" in block && typeof block.text === "string" ? block.text.length : 0), 0);
}

function formatTurnToolEvidence(tools: readonly TurnTool[], maxChars: number): string {
  if (!tools.length || maxChars <= 0) return "";
  const lines: string[] = [];
  let used = 0;
  for (const tool of tools) {
    const meta = [
      tool.name,
      tool.status,
      tool.target ? `target=${tool.target}` : undefined,
      tool.durationMs !== undefined ? `${tool.durationMs}ms` : undefined,
    ].filter(Boolean).join(" | ");
    const rawOut = tool.output?.trim()
      ? tool.output.trim().slice(0, 400).replace(/\n+/g, " ")
      : "";
    const entry = rawOut ? `- [${meta}] ${rawOut}` : `- [${meta}]`;
    const cost = entry.length + 1;
    if (used + cost > maxChars) {
      lines.push(`- [${tools.length - lines.length} tool entries omitted to fit replay budget]`);
      break;
    }
    lines.push(entry);
    used += cost;
  }
  return lines.length ? `[Turn Tool Evidence]\n${lines.join("\n")}` : "";
}

export function toMessages(
  entries: { id?: string; role: "user" | "assistant"; text: string; status?: string; at?: number }[],
  beforeId: string | undefined,
  model: Model<Api>,
  compaction?: CompactionRecord,
  options: ToMessagesOptions = {},
): Message[] {
  const maxToolSummaryChars = options.maxToolSummaryChars ?? 2_400;
  const maxHistoryChars = options.maxHistoryChars ?? 48_000;
  const toolsByAssistant = new Map<string, TurnTool[]>();
  for (const tool of options.turnTools ?? []) {
    const group = toolsByAssistant.get(tool.assistantId);
    if (group) group.push(tool);
    else toolsByAssistant.set(tool.assistantId, [tool]);
  }

  let start = 0;
  const prefixMessages: Message[] = [];
  if (compaction) {
    const compactedAt = entries.findIndex((m) => m.id === compaction.upToMessageId);
    const beforeAt = beforeId ? entries.findIndex((m) => m.id === beforeId) : entries.length;
    if (compactedAt >= 0 && (beforeAt < 0 || compactedAt < beforeAt)) {
      start = compactedAt + 1;
      prefixMessages.push(
        {
          role: "user",
          content: `[前情对话上下文摘要]\n${compaction.summary}`,
          timestamp: compaction.at,
        },
        {
          role: "assistant",
          content: [{ type: "text", text: "已载入压缩后的上下文摘要，将继续协助处理当前任务。" }],
          api: model.api, provider: model.provider, model: model.id, stopReason: "stop", timestamp: compaction.at,
          usage: emptyUsage(),
        },
      );
    }
  }

  const recentMessages: Message[] = [];
  for (const message of entries.slice(start)) {
    if (beforeId && message.id === beforeId) break;
    const timestamp = message.at ?? Date.now();
    if (message.role === "user") {
      recentMessages.push({ role: "user", content: message.text, timestamp });
      continue;
    }
    const turnTools = message.id ? (toolsByAssistant.get(message.id) ?? []) : [];
    const evidenceBlock = formatTurnToolEvidence(turnTools, maxToolSummaryChars);
    if (!message.status || message.status === "complete" || message.text || evidenceBlock) {
      const baseText = !message.status || message.status === "complete"
        ? message.text
        : `${message.text}${message.text ? "\n" : ""}[Lounge: previous reply ${message.status} before completion.]`;
      const combined = [baseText.trimEnd(), evidenceBlock].filter(Boolean).join("\n\n");
      if (combined) {
        recentMessages.push({
          role: "assistant", content: [{ type: "text", text: combined }],
          api: model.api, provider: model.provider, model: model.id, stopReason: "stop", timestamp,
          usage: emptyUsage(),
        });
      }
    }
  }

  const prefixChars = prefixMessages.reduce((sum, m) => sum + messageCharLength(m), 0);
  const recentBudget = Math.max(2_000, maxHistoryChars - prefixChars);
  let totalRecent = recentMessages.reduce((sum, m) => sum + messageCharLength(m), 0);
  let trimmed = false;
  while (recentMessages.length > 2 && totalRecent > recentBudget) {
    // Drop oldest pair/entry while preserving valid user-first boundary for API alternation.
    const removed = recentMessages.shift()!;
    totalRecent -= messageCharLength(removed);
    if (recentMessages[0]?.role === "assistant" && recentMessages.length > 1) {
      const nextRemoved = recentMessages.shift()!;
      totalRecent -= messageCharLength(nextRemoved);
    }
    trimmed = true;
  }
  if (trimmed && recentMessages[0]?.role === "user") {
    const original = typeof recentMessages[0].content === "string" ? recentMessages[0].content : "";
    recentMessages[0] = {
      ...recentMessages[0],
      content: `[Earlier conversation messages trimmed to context budget]\n${original}`,
    };
  }

  return [...prefixMessages, ...recentMessages];
}

function extractUsage(reply: AssistantMessage | undefined, model: Model<Api>): UsageStats | undefined {
  const usage = reply?.usage;
  if (!usage) return undefined;
  const totalTokens = usage.totalTokens || (usage.input + usage.output + usage.cacheRead + usage.cacheWrite);
  if (!totalTokens && !usage.input && !usage.output) return undefined;
  return {
    input: usage.input,
    output: usage.output,
    cacheRead: usage.cacheRead,
    cacheWrite: usage.cacheWrite,
    totalTokens,
    contextWindow: model.contextWindow,
  };
}

function toolOutput(result: unknown): string | undefined {
  if (typeof result !== "object" || result === null || !("content" in result) || !Array.isArray(result.content)) return;
  return result.content.flatMap((part: unknown) =>
    part && typeof part === "object" && "type" in part && part.type === "text"
      && "text" in part && typeof part.text === "string" ? [part.text] : []).join("\n").slice(0, 3_000);
}

function toolTarget(input: unknown): string | undefined {
  if (!input || typeof input !== "object") return;
  for (const key of ["path", "project", "projectId", "id", "run", "result"] as const) {
    const value = (input as Record<string, unknown>)[key];
    if (typeof value === "string") return value.slice(0, 240);
  }
}

async function runAgentTurn(params: {
  sessionId: string;
  initialMessages: (model: Model<Api>) => Message[];
  systemPrompt: string;
  text: string;
  tools: AgentTool<any>[];
  registry: LoungeModelsStore;
  selection: string | undefined;
  signal: AbortSignal;
  assistantId?: string;
  delta: (value: string) => void;
  connectSteering?: (send: (input: PendingInput) => void) => void;
  steeringDelivered?: (id: string) => void;
  toolChanged?: (tool: TurnTool) => void;
}): Promise<{ status: "complete"; text: string; model: string; usage?: UsageStats } | { status: "interrupted"; model: string }> {
  const { signal } = params;
  const { model, streamFn } = await params.registry.resolve(params.selection) ?? configuredModel();
  const modelRef = `${model.provider}/${model.id}`;
  if (signal.aborted) return { status: "interrupted", model: modelRef };
  const steering = new Map<AgentMessage, string>();
  const agent = new Agent({
    initialState: { model, messages: params.initialMessages(model), tools: params.tools, systemPrompt: params.systemPrompt },
    streamFn,
    prepareRequest: ({ context }) => {
      if (!signal.aborted && params.steeringDelivered) {
        for (const message of context.messages) {
          const id = steering.get(message);
          if (id) {
            params.steeringDelivered(id);
            steering.delete(message);
          }
        }
      }
    },
    sessionId: params.sessionId,
  });
  let reply: AssistantMessage | undefined;
  const transcript: string[] = [];
  const currentTools = new Map<string, { tool: TurnTool; updated: number }>();
  let firstDelta = true;
  agent.subscribe((event) => {
    if (event.type === "message_update" && event.assistantMessageEvent.type === "text_delta") {
      if (firstDelta && transcript.length) params.delta("\n\n");
      firstDelta = false;
      params.delta(event.assistantMessageEvent.delta);
    } else if (event.type === "message_end" && event.message.role === "assistant") {
      reply = event.message;
      const content = contentText(reply.content);
      if (content) transcript.push(content);
      firstDelta = true;
    } else if (params.toolChanged && params.assistantId && event.type === "tool_execution_start") {
      const tool: TurnTool = { assistantId: params.assistantId, id: event.toolCallId, name: event.toolName,
        at: Date.now(), status: "running", target: toolTarget(event.args) };
      currentTools.set(tool.id, { tool, updated: 0 });
      params.toolChanged(tool);
    } else if (params.toolChanged && (event.type === "tool_execution_update" || event.type === "tool_execution_end")) {
      const current = currentTools.get(event.toolCallId);
      if (!current) return;
      if (event.type === "tool_execution_end") {
        currentTools.delete(event.toolCallId);
        params.toolChanged({ ...current.tool, status: event.isError ? "failed" : "complete", durationMs: event.durationMs,
          output: toolOutput(event.result) || current.tool.output });
      } else if (Date.now() - current.updated >= 250) {
        current.updated = Date.now();
        current.tool = { ...current.tool, output: toolOutput(event.partialResult) };
        params.toolChanged(current.tool);
      }
    }
  });
  const abort = () => agent.abort();
  signal.addEventListener("abort", abort, { once: true });
  try {
    const running = agent.prompt(params.text);
    params.connectSteering?.((input) => {
      const message: Message = { role: "user", content: input.text, timestamp: input.at };
      steering.set(message, input.id);
      agent.steer(message);
    });
    await running;
  } finally {
    signal.removeEventListener("abort", abort);
  }
  if (reply?.stopReason === "aborted" || (signal.aborted && (!reply || reply.stopReason === "toolUse"))) {
    return { status: "interrupted", model: modelRef };
  }
  if (!reply || reply.stopReason === "error") {
    throw new Error("模型未能完成本轮回复，请在「模型设置」检查 Lounge 的供应商、地址和 API Key 后重试。");
  }
  return { status: "complete", text: transcript.join("\n\n"), model: modelRef, usage: extractUsage(reply, model) };
}

export async function replyTo(
  snapshot: TaskSnapshot, messageId: string, text: string, delta: (value: string) => void,
  tools: AgentTool<any>[], registry: LoungeModelsStore, selection: string | undefined,
  turn: { assistantId: string; signal: AbortSignal; connectSteering: (send: (input: PendingInput) => void) => void;
    steeringDelivered: (id: string) => void; toolChanged: (tool: TurnTool) => void; skillRoots?: readonly SkillRoot[] },
): Promise<{ status: "complete"; text: string; usage?: UsageStats } | { status: "interrupted" }> {
  const scopeHint = snapshot.task.project.kind === "home"
    ? "The conversation started in Home mode without a pre-bound repository."
    : `The selected registered project is ${snapshot.task.project.id}.`;
  const localSkillsDir = fileURLToPath(new URL("../skills/local/lounge", import.meta.url));
  const skillRoots: SkillRoot[] = [
    ...(existsSync(localSkillsDir) ? [{ scope: "product" as const, dir: localSkillsDir }] : []),
    ...(turn.skillRoots ?? []),
  ];
  const baseToolNames = tools.map((t) => t.name);
  const effectiveEnv = resolveEffectiveEnvironment({
    harness: "lounge-coordinator",
    declaredTools: baseToolNames,
    allowedTools: baseToolNames,
    skillRoots,
    allowedSkillRoots: skillRoots.map((s) => s.dir),
    loadSkillsIntoRuntime: true,
  });
  const skillRead = createCoordinatorSkillReadTool(effectiveEnv);
  const allTools = skillRead ? [...tools, skillRead] : tools;
  const skillsXml = renderAvailableSkillsXml(effectiveEnv.visible.skills);
  const builtPrompt = buildSystemPrompt({
    identity: "You are Lounge, the user's project coordination assistant. Help the user plan, organize, and reason about this task.",
    environment: `${scopeHint} Loaded coordinator skills: ${effectiveEnv.loaded.skills.map((s) => s.name).join(", ") || "none"}.`,
    guidance: [
      "Use Home tools to read registrations, shared knowledge and Presets or to prepare a Change Plan. "
        + "Use the Home results as data, including any diagnostics. "
        + "Direct the user to review the saved plan in the Home approval screen. "
        + "A preview does not apply any changes. The user applies the plan there.",
      orchestrationGuidance,
      "When a user asks for a new or revised task tool, use lounge_tool_interface for the authoring skill and host API.",
      ...(skillRead ? ["When an <available_skills> entry matches the current task, call skill_read before acting rather than guessing instructions."] : []),
    ],
    ...(skillsXml ? { skillsXml } : {}),
  });
  const result = await runAgentTurn({
    sessionId: snapshot.task.id,
    initialMessages: (model) => toMessages(snapshot.messages, messageId, model, snapshot.compaction, {
      turnTools: snapshot.turnTools,
    }),
    systemPrompt: builtPrompt.systemPrompt,
    text, tools: allTools, registry, selection,
    signal: turn.signal, assistantId: turn.assistantId, delta,
    connectSteering: turn.connectSteering, steeringDelivered: turn.steeringDelivered, toolChanged: turn.toolChanged,
  });
  return result.status === "interrupted" ? { status: "interrupted" } : { status: "complete", text: result.text, usage: result.usage };
}

/** Summarize older turns into a durable compaction checkpoint without touching repositories. */
export async function compactConversation(params: {
  sessionId: string;
  messages: { role: "user" | "assistant"; text: string; status?: string }[];
  priorSummary?: string;
  instructions?: string;
  registry: LoungeModelsStore;
  selection: string | undefined;
  signal: AbortSignal;
}): Promise<{ summary: string; model: string; usage?: UsageStats }> {
  const transcript = params.messages.map((m) =>
    `${m.role === "user" ? "用户" : "Lounge"}: ${m.text.slice(0, 4_000)}`).join("\n\n");
  const promptParts = [
    params.priorSummary ? `已有前置摘要：\n${params.priorSummary}\n` : "",
    `请压缩以下新增对话记录（共 ${params.messages.length} 条）：\n${transcript}`,
    params.instructions ? `\n用户额外保留要求：${params.instructions}` : "",
  ].filter(Boolean);
  const outcome = await runAgentTurn({
    sessionId: `compact-${params.sessionId}`,
    initialMessages: () => [],
    systemPrompt: "你是对话上下文压缩助手。请将给定的对话历史提炼成结构清晰、精炼准确的中文工作摘要（也可保留原代码、文件路径、命令与关键英文术语）。"
      + "必须包含：1) 核心目标与当前进度；2) 已做决定与约束；3) 涉及文件/仓库/命令；4) 待办与未决问题。不要编造未出现的信息。",
    text: promptParts.join("\n"),
    tools: [],
    registry: params.registry,
    selection: params.selection,
    signal: params.signal,
    delta: () => {},
  });
  if (outcome.status === "interrupted" || !outcome.text.trim()) {
    throw new Error("上下文压缩已中断或未返回有效摘要");
  }
  return { summary: outcome.text.trim(), model: outcome.model, usage: outcome.usage };
}

/** Run an ephemeral stateless Q&A turn for --read-only sessions with zero side effects or tools. */
export async function askReadOnly(
  qaId: string,
  history: { role: "user" | "assistant"; text: string }[],
  text: string,
  contextHint: string,
  registry: LoungeModelsStore,
  selection: string | undefined,
  signal: AbortSignal,
  delta: (value: string) => void,
): Promise<{ status: "complete"; text: string; model: string; usage?: UsageStats } | { status: "interrupted"; model: string }> {
  const built = buildSystemPrompt({
    identity: "You are Lounge running in ephemeral in-memory read-only Q&A mode (--read-only).",
    environment: "No tools are active and no changes will be written to SQLite, Home, repositories, or native CLIs.",
    guidance: ["Answer the user's question directly and concisely based on the provided conversation history and context."],
    dynamicContext: contextHint ? [contextHint] : [],
  });
  return runAgentTurn({
    sessionId: `readonly-${qaId}`,
    initialMessages: (model) => toMessages(history, undefined, model),
    systemPrompt: built.systemPrompt,
    text, tools: [], registry, selection, signal, delta,
  });
}
