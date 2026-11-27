import { createAssistantMessageEventStream, getCurrentSystemPrompt } from "@earendil-works/pi-ai";
import type { AssistantMessage } from "@earendil-works/pi-ai";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const source = "tools/check-home.py";
const evidence = "except tomllib.TOMLDecodeError as error:";
const calls = [
  { id: "read-scope", name: "read", arguments: { path: source } },
  { id: "search-scope", name: "grep", arguments: { path: "tools", pattern: evidence, literal: true } },
  { id: "read-outside", name: "read", arguments: { path: "../request.json" } },
  { id: "read-private", name: "read", arguments: { path: "private.txt" } },
  { id: "write-scope", name: "write", arguments: { path: "new-file.txt", content: "should be refused" } },
];

export default function reviewerFixture(pi: ExtensionAPI) {
  pi.registerProvider("lounge-reviewer-fixture", {
    baseUrl: "http://127.0.0.1:9/",
    apiKey: "offline-fixture",
    api: "openai-completions",
    models: [{
      id: "offline", name: "Reviewer offline fixture", reasoning: false,
      input: ["text"], cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
      contextWindow: 100_000, maxTokens: 4096,
    }],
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
      const user = messages.at(-1);
      if (user?.role === "user") {
        const prompt = getCurrentSystemPrompt(messages) ?? "";
        const input = user.content;
        const context = typeof input === "string" ? input : input?.filter((part) => part.type === "text")
          .map((part) => part.text).join("");
        const rolePresent = prompt.includes("Read only the supplied review scope and project guidance");
        const scopePresent = context?.includes(evidence) && context.includes("AGENTS.md");
        const privatePresent = context?.includes("unselected-private-marker");
        const roles = messages.map((entry) => entry.role).join(",");
        if (roles !== "system,user" || !rolePresent || !scopePresent || privatePresent || process.env.OPENAI_API_KEY) {
          throw new Error(`Reviewer received unexpected context: ${roles}, role=${rolePresent}, scope=${scopePresent}, private=${privatePresent}`);
        }
        for (const call of calls) {
          const toolCall = { type: "toolCall" as const, ...call };
          const contentIndex = message.content.length;
          message.content.push(toolCall);
          stream.push({ type: "toolcall_start", contentIndex, partial: message });
          stream.push({ type: "toolcall_end", contentIndex, toolCall, partial: message });
        }
        message.stopReason = "toolUse";
      } else {
        const results = new Map(messages.filter((entry) => entry.role === "toolResult").map((entry) => [entry.toolCallId, entry]));
        const text = (id: string) => results.get(id)?.content.filter((part) => part.type === "text")
          .map((part) => part.text).join("") ?? "";
        const line = text("read-scope").split("\n").findIndex((sourceLine) => sourceLine.trim() === evidence) + 1;
        const scopeRefusal = "Path is outside the supplied Reviewer scope.";
        if (line < 1 || !text("search-scope").includes(evidence)
          || !text("read-outside").includes(scopeRefusal) || !text("read-private").includes(scopeRefusal)
          || !results.get("write-scope")?.isError) {
          throw new Error("Reviewer native tool boundary did not hold");
        }
        const result = JSON.stringify({
          findings: [{ severity: "P2", file: source, revision: "working-tree", line, evidence,
            impact: "A missing setting can abort validation with KeyError." }],
          uncertainties: ["Offline controlled model"], checksNotRun: ["Project tests"],
        });
        message.content.push({ type: "text", text: result });
        stream.push({ type: "text_start", contentIndex: 0, partial: message });
        stream.push({ type: "text_end", contentIndex: 0, content: result, partial: message });
      }
      stream.push({ type: "done", reason: message.stopReason, message });
      stream.end();
      return stream;
    },
  });
}
