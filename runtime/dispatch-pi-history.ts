import { constants } from "node:fs";
import { open, realpath } from "node:fs/promises";
import { basename, join } from "node:path";
import { buildSessionContext, parseSessionEntries } from "@earendil-works/pi-coding-agent";
import type { Dispatch, DispatchHistory } from "./dispatch-protocol.ts";
import type { Api, Model } from "@earendil-works/pi-ai";
import { piModelRevision, resolvePiRunModel } from "./pi-models.ts";

const PAGE_SIZE = 8;
const MAX_SESSION_BYTES = 32 * 1024 * 1024;

export function piModelBinding(model: Model<Api>) {
  return { model: model.id, provider: model.provider, api: model.api,
    endpoint: URL.parse(model.baseUrl)?.origin ?? "", modelRevision: piModelRevision(model) };
}

export function verifyPiModel(dispatch: Dispatch, model: Model<Api>): void {
  const saved = dispatch.pi;
  const binding = piModelBinding(model);
  if (!saved || saved.model !== binding.model || saved.provider !== binding.provider || saved.api !== binding.api
      || (saved.modelRevision ? saved.modelRevision !== binding.modelRevision : saved.endpoint !== model.baseUrl)) {
    throw new Error("Original Pi model or provider configuration changed");
  }
}

export async function readPiDispatchSession(dispatch: Dispatch, directory: string) {
  const path = dispatch.sessionPath;
  const worktree = dispatch.target.worktree;
  if (!path) throw new Error("Pi has no saved session");
  if (!path.endsWith(".jsonl") || join(directory, "sessions", basename(path)) !== path || await realpath(path) !== path) {
    throw new Error("Pi session is outside its original managed history directory");
  }
  const session = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  try {
    const info = await session.stat();
    if (!info.isFile() || info.nlink !== 1 || info.uid !== process.getuid?.() || (info.mode & 0o077)) {
      throw new Error("Pi history is unavailable as a private session file");
    }
    if (info.size > MAX_SESSION_BYTES) throw new Error("Pi history exceeds the managed session size limit");
    const buffer = Buffer.alloc(info.size);
    let count = 0;
    while (count < buffer.length) {
      const { bytesRead } = await session.read({ buffer, offset: count, position: count, length: buffer.length - count });
      if (!bytesRead) break;
      count += bytesRead;
    }
    const [header, ...entries] = parseSessionEntries(buffer.subarray(0, count).toString("utf8"));
    if (header?.type !== "session" || header.cwd !== worktree || !header.id
        || (dispatch.pi && (dispatch.pi.path !== path || dispatch.pi.sessionId !== header.id))) {
      throw new Error("Pi history identity does not match the original dispatch");
    }
    return { path, header, context: buildSessionContext(entries.filter((entry) => entry.type !== "session")) };
  } finally {
    await session.close();
  }
}

export async function piDispatchHistory(dispatch: Dispatch, directory: string, cursor?: string): Promise<DispatchHistory> {
  const { context } = await readPiDispatchSession(dispatch, directory);
  const offset = cursor === undefined ? 0 : Number(cursor);
  if (!Number.isSafeInteger(offset) || offset < 0 || offset > context.messages.length || (cursor !== undefined && String(offset) !== cursor)) {
    throw new Error("Invalid Pi history cursor");
  }
  const end = context.messages.length - offset;
  const start = Math.max(0, end - PAGE_SIZE);
  const entries = context.messages.slice(start, end).map((item, index) => {
    const content = item.role === "bashExecution" ? `${item.command}\n${item.output}`
      : !("content" in item) ? item.summary
      : typeof item.content === "string" ? item.content
      : item.content.flatMap((part) => {
        if (part.type === "text") return [part.text];
        if (part.type === "toolCall") return [`[${part.name}]`];
        return [];
      }).join("\n");
    return { id: String(start + index), status: "stopReason" in item ? item.stopReason : undefined,
      text: `${item.role}\n${content.slice(0, 8192)}` };
  });
  let continueBlocked: string | undefined;
  if (!dispatch.pi) continueBlocked = "Read-only Pi history. No original Pi session and model binding was recorded.";
  else if (offset === 0) {
    try {
      verifyPiModel(dispatch, (await resolvePiRunModel(dispatch, directory, true)).model);
    } catch (error) {
      continueBlocked = error instanceof Error ? error.message : "Could not verify the original Pi model";
    }
  }
  return { entries, ...(start > 0 && { nextCursor: String(offset + entries.length) }),
    ...(continueBlocked && { continueBlocked }),
    ...(!context.messages.length && { diagnostic: "Pi session has no saved messages" }) };
}
