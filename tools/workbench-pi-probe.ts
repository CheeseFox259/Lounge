import { createAssistantMessageEventStream, getCurrentSystemPrompt } from "@earendil-works/pi-ai";
import type { AssistantMessage } from "@earendil-works/pi-ai";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export default function (pi: ExtensionAPI) {
  if (process.env.LOUNGE_WORKBENCH_RUNTIME === "1") {
    pi.on("session_start", () => {
      const binding = { node: process.execPath, nodeVersion: process.version, cli: process.argv[1] };
      process.stderr.write(`LOUNGE_RUNTIME ${JSON.stringify(binding)}\n`);
    });
    return;
  }

  pi.registerProvider("lounge-workbench", {
    baseUrl: "http://127.0.0.1:9/",
    apiKey: "offline-fixture",
    api: "openai-completions",
    models: ["offline", "minimax-m3.1-flash-preview"].map((id) => ({
      id, name: "Workbench offline probe", reasoning: false,
      input: ["text"], cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
      contextWindow: 100_000, maxTokens: 4096,
    })),
    streamSimple(model, { messages }) {
      const stream = createAssistantMessageEventStream();
      const message: AssistantMessage = {
        role: "assistant", content: [], api: model.api, provider: model.provider,
        model: model.id, timestamp: Date.now(), stopReason: "stop",
        usage: {
          input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
          cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 },
        },
      };
      stream.push({ type: "start", partial: message });
      if (messages.at(-1)?.role === "user") {
        const paths: string[] = process.env.LOUNGE_WORKBENCH_SKILLS
          ? JSON.parse(process.env.LOUNGE_WORKBENCH_SKILLS) : [process.env.LOUNGE_WORKBENCH_SKILL!];
        const prompt = getCurrentSystemPrompt(messages) ?? "";
        const locations = [...prompt.matchAll(/<location>([^<]*)<\/location>/g)].map((match) => match[1]);
        const evidence = {
          locations, tools: pi.getActiveTools(),
          ...(process.env.LOUNGE_WORKBENCH_MODEL_CONTRAST ? { model: model.id, prompt } : {}),
        };
        process.stderr.write(`LOUNGE_WORKBENCH ${JSON.stringify(evidence)}\n`);
        for (const [index, path] of paths.entries()) {
          const call = { type: "toolCall" as const, id: `lounge-verified-skill-${index}`, name: "read", arguments: { path } };
          message.content.push(call);
          message.stopReason = "toolUse";
          stream.push({ type: "toolcall_start", contentIndex: index, partial: message });
          stream.push({ type: "toolcall_end", contentIndex: index, toolCall: call, partial: message });
        }
      } else {
        message.content.push({ type: "text", text: "Read the explicitly selected Workbench skill." });
        stream.push({ type: "text_start", contentIndex: 0, partial: message });
        stream.push({ type: "text_end", contentIndex: 0, content: "Read the explicitly selected Workbench skill.", partial: message });
      }
      stream.push({ type: "done", reason: message.stopReason, message });
      stream.end();
      return stream;
    },
  });
}
