import {
  createAssistantMessageEventStream,
  getCurrentSystemPrompt,
  getCurrentTools,
} from "@earendil-works/pi-ai";
import type { AssistantMessage } from "@earendil-works/pi-ai";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export default function (pi: ExtensionAPI) {
  pi.registerProvider("lounge-fixture", {
    baseUrl: "http://127.0.0.1:9/",
    apiKey: "offline-fixture",
    api: "openai-completions",
    models: [{
      id: "offline",
      name: "Offline fixture",
      reasoning: false,
      input: ["text"],
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
      contextWindow: 100_000,
      maxTokens: 4096,
    }],
    streamSimple(model, { messages }) {
      const tools = (getCurrentTools(messages) ?? []).map(
        ({ name, description, parameters }) => ({ name, description, parameters }),
      );
      const lastMessage = messages.at(-1);
      if (lastMessage?.role === "user") {
        const capture = {
          provider: model.provider,
          model: model.id,
          roles: messages.map(({ role }) => role),
          systemPrompt: getCurrentSystemPrompt(messages) ?? "",
          registered: pi.getAllTools().map(({ name }) => name),
          active: pi.getActiveTools(),
          tools,
          toolProjectionBytes: Buffer.byteLength(JSON.stringify(tools)),
        };
        process.stderr.write(`LOUNGE_FIXTURE ${JSON.stringify(capture)}\n`);
      }

      const stream = createAssistantMessageEventStream();
      const message: AssistantMessage = {
        role: "assistant",
        content: [],
        api: model.api,
        provider: model.provider,
        model: model.id,
        timestamp: Date.now(),
        stopReason: "stop",
        usage: {
          input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
          cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 },
        },
      };
      stream.push({ type: "start", partial: message });
      const readPath = process.env.LOUNGE_FIXTURE_READ;
      const pdfSelected = tools.some(({ name }) => name === "lounge_pdf_text");
      const commands: string[] = JSON.parse(process.env.LOUNGE_FIXTURE_COMMANDS ?? "[]");
      const commandIndex = messages.filter((entry) => entry.role === "toolResult" && entry.toolName === "bash").length;
      const command = commands[commandIndex];
      if (command || (lastMessage?.role === "user" && (pdfSelected || readPath))) {
        const call = command ? {
          type: "toolCall" as const, id: `lounge-fixture-bash-${commandIndex}`,
          name: "bash", arguments: { command },
        } : {
          type: "toolCall" as const, id: pdfSelected ? "lounge-fixture-pdf" : "lounge-fixture-read",
          name: pdfSelected ? "lounge_pdf_text" : "read",
          arguments: { path: pdfSelected ? process.env.LOUNGE_FIXTURE_PDF ?? "sample.pdf" : readPath },
        };
        message.content.push(call);
        message.stopReason = "toolUse";
        stream.push({ type: "toolcall_start", contentIndex: 0, partial: message });
        stream.push({ type: "toolcall_end", contentIndex: 0, toolCall: call, partial: message });
      } else {
        const answer = "End of offline fixture.";
        message.content.push({ type: "text", text: answer });
        stream.push({ type: "text_start", contentIndex: 0, partial: message });
        stream.push({ type: "text_end", contentIndex: 0, content: answer, partial: message });
      }
      stream.push({ type: "done", reason: message.stopReason, message });
      stream.end();
      return stream;
    },
  });
}
