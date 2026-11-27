import { lstatSync, readFileSync, realpathSync } from "node:fs";
import { resolve, relative, sep } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const READ_ONLY_TOOLS = new Set(["read", "grep", "find", "ls"]);
const REFUSAL = { block: true, reason: "Path is outside the supplied Reviewer scope." };

export default function reviewerScope(pi: ExtensionAPI) {
  const tools = process.env.LOUNGE_REVIEWER_TOOLS?.split(",") ?? [];
  const model = process.env.LOUNGE_REVIEWER_MODEL;
  const requestPath = process.env.LOUNGE_REVIEWER_REQUEST;
  const root = realpathSync(process.cwd());
  let ready = false;
  let submitted = false;

  pi.on("tool_call", (event) => {
    if (!ready || !submitted || !tools.includes(event.toolName)) {
      return { block: true, reason: "Tool is outside the Reviewer allowlist." };
    }
    const input = "path" in event.input ? event.input.path ?? "." : ".";
    if (typeof input !== "string" || !input || /^[~@/]|^file:\/\/|[\\\u0000-\u001F\u00A0\u2000-\u200A\u202F\u205F\u3000]/u.test(input)
      || input.split("/").includes("..")) {
      return REFUSAL;
    }
    const target = resolve(root, input);
    try {
      const canonical = realpathSync(target);
      const offset = relative(root, canonical);
      if (offset === ".." || offset.startsWith(`..${sep}`) || canonical !== target) return REFUSAL;
      const stat = lstatSync(target);
      if (event.toolName === "read" ? !stat.isFile() : !(stat.isFile() || stat.isDirectory())) return REFUSAL;
    } catch {
      return REFUSAL;
    }
  });

  pi.on("session_start", (event, ctx) => {
    const activeModel = `${ctx.model?.provider}/${ctx.model?.id}`;
    ready = false;
    if (event.reason !== "startup" || ctx.sessionManager.getEntries().some((entry) => entry.type === "message")
      || activeModel !== model || !requestPath || !tools.length || !tools.every((tool) => READ_ONLY_TOOLS.has(tool))) {
      return;
    }
    pi.setActiveTools(tools);
    const activeTools = pi.getActiveTools();
    ready = JSON.stringify(activeTools) === JSON.stringify(tools);
    if (ready) process.stderr.write(`LOUNGE_REVIEWER ${JSON.stringify({ model: activeModel, activeTools })}\n`);
  });

  pi.on("input", (event, ctx) => {
    if (!ready || submitted || !requestPath || event.text !== "Start the scoped review."
      || `${ctx.model?.provider}/${ctx.model?.id}` !== model) {
      return { action: "handled" };
    }
    submitted = true;
    return { action: "transform", text: readFileSync(requestPath, "utf8") };
  });
}
