import { isAbsolute, relative, sep } from "node:path";
import { realpath, stat } from "node:fs/promises";
import type { DispatchHistory } from "../dispatch-protocol.ts";
import { CodexRpcError, record, type CodexTransport } from "./transport.ts";
import type { CodexRunBinding } from "./types.ts";

export async function codexJournal(pathValue: unknown, codexHome: string): Promise<{ path: string; suffix: string }> {
  if (typeof pathValue !== "string" || !isAbsolute(pathValue)) throw new Error("Codex has no persisted history for this thread");
  const path = await realpath(pathValue);
  const suffix = relative(codexHome, path);
  if (path !== pathValue || !path.endsWith(".jsonl") || isAbsolute(suffix)
      || !["sessions", "archived_sessions"].includes(suffix.split(sep)[0]!)
      || !(await stat(path)).isFile()) {
    throw new Error("Codex history is outside its original Native State location");
  }
  return { path, suffix };
}

export async function verifyCodexHistoryThread(value: unknown, binding: CodexRunBinding): Promise<string> {
  const thread = record(record(value)?.thread);
  if (!thread || thread.id !== binding.threadId || thread.sessionId !== binding.sessionId
      || thread.cwd !== binding.cwd || thread.cliVersion !== binding.cliVersion
      || thread.ephemeral !== false || thread.parentThreadId !== null || thread.modelProvider !== binding.modelProvider) {
    throw new Error("Codex history identity does not match the original dispatch");
  }
  const { path, suffix } = await codexJournal(thread.path, binding.codexHome);
  if (binding.historyPath && binding.historyPath !== path && !suffix.startsWith(`archived_sessions${sep}`)) {
    throw new Error("Codex history is outside its original Native State location");
  }
  return suffix;
}

export async function readCodexHistory(
  transport: CodexTransport, binding: CodexRunBinding, cursor?: string,
): Promise<DispatchHistory> {
  let thread: unknown;
  try {
    thread = await transport.request("thread/read", { threadId: binding.threadId, includeTurns: false });
  } catch (error) {
    if (error instanceof CodexRpcError && !binding.turnId) {
      return { entries: [], continueBlocked: "Codex thread is empty or has no persisted turns" };
    }
    throw error;
  }
  const path = await verifyCodexHistoryThread(thread, binding);
  const page = record(await transport.request("thread/turns/list", {
    threadId: binding.threadId, cursor, limit: 4, sortDirection: "desc", itemsView: "full",
  }));
  if (!Array.isArray(page?.data) || !(page.nextCursor === null || typeof page.nextCursor === "string")) {
    throw new Error("Codex did not return a valid history page");
  }
  const entries = page.data.map((value) => {
    const turn = record(value);
    if (typeof turn?.id !== "string" || typeof turn.status !== "string" || !Array.isArray(turn.items)) {
      throw new Error("Codex returned a history turn without its identity or items");
    }
    const text = turn.items.flatMap((value) => {
      const item = record(value);
      if (item?.type === "agentMessage" && typeof item.text === "string") return [`assistant\n${item.text}`];
      if (item?.type === "userMessage" && Array.isArray(item.content)) {
        return [`user\n${item.content.map((value) => {
          const part = record(value);
          return part?.type === "text" && typeof part.text === "string" ? part.text : "";
        }).join("\n")}`];
      }
      if (item?.type === "commandExecution" && typeof item.command === "string") return [`Shell\n${item.command}`];
      return [];
    }).join("\n\n").slice(0, 28_000);
    return { id: turn.id, status: turn.status, text };
  });
  const archived = path.startsWith(`archived_sessions${sep}`);
  return { entries, ...(page.nextCursor && { nextCursor: page.nextCursor }),
    ...(archived && { continueBlocked: "Read-only Codex history. This thread is archived." }),
    ...(!entries.length && !cursor && { continueBlocked: "Codex thread is empty and has no persisted turns" }) };
}
