import { spawn } from "node:child_process";
import { homedir } from "node:os";
import { basename, resolve, sep } from "node:path";
import type { Dispatch } from "../dispatch-protocol.ts";
import { TaskError, taskId } from "../task-protocol.ts";
import { buildCodexAppServerArgs, probeCodexManagedCapabilities } from "../adapters/cli-capability-probe.ts";
import { codexJournal } from "./history.ts";
import { initializeCodex } from "./thread.ts";
import { CodexTransport, record } from "./transport.ts";

export type CodexSession = {
  threadId: string;
  sessionId: string;
  cwd: string;
  label: string;
  state: "observed" | "managed" | "unverified";
  diagnostic?: string;
  journal?: string;
  dispatchId?: string;
  repositoryId?: string;
  runId?: string;
  openCommand?: string[];
};

export type CodexHistoryLine = { role: "user" | "assistant"; text: string };
export type CodexSessionRequests = {
  "codex.sessions": { params: { id: string }; result: { sessions: CodexSession[] } };
  "codex.history": { params: { id: string; thread: string }; result: {
    session: CodexSession; history: CodexHistoryLine[]; diagnostic?: string;
  } };
  "codex.attach": { params: { id: string; thread: string }; result: { session: CodexSession } };
};

const nativeId = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}$/;
const sources = ["cli", "exec"];

export function codexNativeState(): string {
  return resolve(process.env.CODEX_HOME || resolve(homedir(), ".codex"));
}

async function readOnly<T>(cwd: string, request: (transport: CodexTransport, home: string) => Promise<T>): Promise<T> {
  const home = codexNativeState();
  const capabilities = await probeCodexManagedCapabilities();
  const child = spawn(capabilities.executable, buildCodexAppServerArgs(capabilities), {
    cwd, env: { ...process.env, CODEX_HOME: home }, stdio: ["pipe", "pipe", "pipe"],
  });
  const transport = new CodexTransport(child);
  try {
    return await request(transport, await initializeCodex(transport, home));
  } catch (error) {
    if (error instanceof TaskError) throw error;
    throw new TaskError(3, `Cannot read local Codex history. ${error instanceof Error ? error.message : ""}`.trim());
  } finally {
    await transport.dispose();
  }
}

async function observe(value: unknown, roots: string[], home: string): Promise<CodexSession | undefined> {
  const row = record(value);
  if (!row || typeof row.id !== "string" || !nativeId.test(row.id)
      || typeof row.cwd !== "string" || !roots.includes(row.cwd) || !sources.includes(String(row.source))
      || row.parentThreadId !== null || row.attachedToThreadId !== null || row.ephemeral !== false) return;
  const label = [row.name, row.preview].find((name): name is string => typeof name === "string" && Boolean(name.trim()));
  const info = { threadId: row.id, sessionId: row.id, cwd: row.cwd, label: label?.slice(0, 180) ?? row.id };
  if (typeof row.sessionId !== "string" || !nativeId.test(row.sessionId)) {
    return { ...info, state: "unverified", diagnostic: "Codex did not confirm the persisted native session identity." };
  }
  const journal = await codexJournal(row.path, home).catch(() => undefined);
  if (!journal || !basename(journal.path).endsWith(`-${row.id}.jsonl`)) {
    return { ...info, sessionId: row.sessionId, state: "unverified",
      diagnostic: "The persisted session journal does not match this thread in the selected Native State." };
  }
  const archived = journal.suffix.startsWith(`archived_sessions${sep}`);
  return { ...info, sessionId: row.sessionId, state: "observed", journal: journal.path,
    ...(!archived && { openCommand: ["codex", "resume", row.id] }),
    diagnostic: archived ? "Saved history is available. Codex archived this thread."
      : "Saved history is available. The original terminal owns any active execution." };
}

function managedSession(dispatch: Dispatch): CodexSession {
  const binding = dispatch.codex!;
  return { threadId: binding.threadId, sessionId: binding.sessionId, cwd: binding.cwd,
    label: dispatch.instructions.slice(0, 180), state: "managed", dispatchId: dispatch.id,
    repositoryId: dispatch.target.project.id, runId: dispatch.receipt?.runId };
}

export async function listCodexSessions(
  roots: string[], dispatches: Dispatch[], isManaged: (threadId: string) => boolean,
): Promise<{ sessions: CodexSession[] }> {
  const managed = dispatches.filter(({ codex }) => codex).map(managedSession);
  if (!roots.length) return { sessions: managed };
  const manual = await readOnly(roots[0]!, async (transport, home) => {
    const response = record(await transport.request("thread/list", {
      cwd: roots, sourceKinds: sources, limit: 50, sortKey: "updated_at", useStateDbOnly: true,
    }, { timeout: 4_000 }));
    if (!Array.isArray(response?.data)) throw new Error("Unexpected Codex thread list");
    return await Promise.all(response.data.map((thread) => observe(thread, roots, home)));
  });
  const sessions = new Map(managed.map((session) => [session.threadId, session]));
  for (const session of manual) if (session && !isManaged(session.threadId)) sessions.set(session.threadId, session);
  return { sessions: [...sessions.values()] };
}

export async function readCodexSession(
  roots: string[], dispatches: Dispatch[], identity: unknown, attach: boolean, includeHistory = true,
): Promise<CodexSessionRequests["codex.history"]["result"]> {
  const thread = taskId(identity);
  const managed = dispatches.find(({ codex }) => codex?.threadId === thread);
  if (managed) return { session: managedSession(managed), history: [] };
  if (!roots.length) throw new TaskError(3, "No registered repository is available for observation");
  return await readOnly(roots[0]!, async (transport, home) => {
    const response = record(await transport.request("thread/read", { threadId: thread, includeTurns: false }, { timeout: 4_000 }));
    const session = await observe(response?.thread, roots, home);
    if (!session || session.threadId !== thread) throw new TaskError(4, "Codex session identity or task repository could not be verified");
    if (attach) {
      throw new TaskError(4, "No verified control interface for this execution. Return to the original Codex terminal.");
    }
    if (session.state === "unverified" || !includeHistory) return { session, history: [] };
    const page = record(await transport.request("thread/turns/list", {
      threadId: thread, limit: 10, sortDirection: "desc", itemsView: "full",
    }, { timeout: 4_000 }));
    if (!Array.isArray(page?.data)) throw new Error("Unexpected Codex history");
    const history: CodexHistoryLine[] = [];
    for (const candidate of page.data.slice().reverse()) {
      const turn = record(candidate);
      if (!Array.isArray(turn?.items)) continue;
      for (const candidate of turn.items) {
        const item = record(candidate);
        if (item?.type === "agentMessage" && typeof item.text === "string") {
          history.push({ role: "assistant", text: item.text });
        } else if (item?.type === "userMessage" && Array.isArray(item.content)) {
          const text = item.content.map(record).filter((part) => part?.type === "text")
            .map((part) => part?.text).filter((text): text is string => typeof text === "string");
          if (text.length) history.push({ role: "user", text: text.join("\n") });
        }
      }
    }
    return { session, history: history.slice(-100).map(({ role, text }) => ({ role, text: text.slice(0, 8_000) })),
      ...(typeof page.nextCursor === "string" && { diagnostic: "Showing the latest ten turns." }) };
  });
}
