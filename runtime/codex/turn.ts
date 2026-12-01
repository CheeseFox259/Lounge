import type { CodexTerminalStatus } from "./types.ts";
import { CodexRpcError, record, type CodexTransport } from "./transport.ts";

const EARLY_EVENTS = 512;
const EARLY_BYTES = 1024 * 1024;
const MAX_OUTPUT = 128 * 1024;

type TurnNotice =
  | { type: "turn"; turnId: string; status: "inProgress" | CodexTerminalStatus }
  | { type: "output"; text: string; replace?: boolean };

type BufferedEvent = { method: string; params: Record<string, unknown> };
type TurnResult = { state: CodexTerminalStatus | "unknown"; diagnostic?: string; toolProcessesUnconfirmed?: boolean };

function terminal(status: unknown): status is CodexTerminalStatus {
  return status === "completed" || status === "failed" || status === "interrupted";
}

export async function runCodexTurn(
  transport: CodexTransport, threadId: string, clientMessageId: string, instructions: string,
  observe: (event: TurnNotice) => void,
): Promise<TurnResult> {
  const settlement = Promise.withResolvers<TurnResult>();
  const early: BufferedEvent[] = [];
  const items = new Map<string, string>();
  const commands = new Map<string, "pending" | "declined" | "executed">();
  let earlyBytes = 0;
  let lostEarlyEvents = false;
  let output = "";
  let turnId: string | undefined;
  let settled = false;
  let uncertainCommand = false;

  function finish(result: TurnResult): void {
    if (settled) return;
    settled = true;
    settlement.resolve(result);
  }

  function reduce(method: string, params: Record<string, unknown>): void {
    if (settled) return;
    const turn = record(params.turn);
    const observedId = turn?.id ?? params.turnId;
    if (observedId !== turnId) return;

    if (method === "turn/completed" && terminal(turn?.status)) {
      if (Array.isArray(turn.items)) for (const item of turn.items) reduce("item/completed", { turnId, item });
      observe({ type: "turn", turnId: turnId!, status: turn.status });
      finish({ state: turn.status, toolProcessesUnconfirmed: uncertainCommand
        || [...commands.values()].some((status) => status !== "declined"),
        ...(turn.status === "failed" ? { diagnostic: "Codex reported a failed turn" } : {}) });
    } else if (method === "item/agentMessage/delta" && typeof params.itemId === "string" && typeof params.delta === "string") {
      items.set(params.itemId, ((items.get(params.itemId) ?? "") + params.delta).slice(-MAX_OUTPUT));
      publish();
    } else if (method === "item/completed" || method === "item/started") {
      const item = record(params.item);
      if (item?.type === "commandExecution") {
        if (typeof item.id !== "string" || !item.id) uncertainCommand = true;
        else if (commands.get(item.id) !== "executed") {
          // Approval creates a command item before execution. A declined item
          // clears that candidate only if we never saw a process or output.
          if (typeof item.processId === "string" || typeof item.exitCode === "number"
              || (typeof item.aggregatedOutput === "string" && item.aggregatedOutput.length > 0)
              || (method === "item/completed" && item.status !== "declined")) {
            commands.set(item.id, "executed");
          } else if (method === "item/completed") commands.set(item.id, "declined");
          else if (!commands.has(item.id)) commands.set(item.id, "pending");
        }
      }
      if (method === "item/completed" && item?.type === "agentMessage" && typeof item.id === "string" && typeof item.text === "string") {
        items.set(item.id, item.text.slice(-MAX_OUTPUT));
        publish();
      }
    } else if (method.startsWith("item/commandExecution/")) {
      if (typeof params.itemId === "string" && params.itemId) commands.set(params.itemId, "executed");
      else uncertainCommand = true;
    }
  }

  function publish(): void {
    const next = [...items.values()].join("\n\n").slice(-MAX_OUTPUT);
    if (next === output) return;
    const replace = !next.startsWith(output);
    observe({ type: "output", text: replace ? next : next.slice(output.length), replace });
    output = next;
  }

  const unsubscribe = transport.subscribeNotifications((method, value) => {
    const params = record(value);
    if (!params || params.threadId !== threadId || (![
      "turn/started", "turn/completed", "item/agentMessage/delta", "item/started", "item/completed",
    ].includes(method) && !method.startsWith("item/commandExecution/"))) return;
    if (turnId) return reduce(method, params);
    if (lostEarlyEvents) return;
    earlyBytes += Buffer.byteLength(JSON.stringify(params));
    if (early.length >= EARLY_EVENTS || earlyBytes > EARLY_BYTES) {
      early.length = 0;
      lostEarlyEvents = true;
      return;
    }
    early.push({ method, params });
  });

  const disconnected = transport.closed.then<TurnResult>(() => ({
    state: "unknown", diagnostic: "Codex connection closed before the turn outcome could be verified",
  }));
  try {
    await transport.request("turn/start", {
      threadId, clientUserMessageId: clientMessageId, input: [{ type: "text", text: instructions, text_elements: [] }],
    }, { onReply: (reply) => {
      const turn = record(record(reply)?.turn);
      if (typeof turn?.id !== "string" || !turn.id || (turn.status !== "inProgress" && !terminal(turn.status))) {
        throw new Error("Codex omitted a verifiable turn ID or status");
      }
      turnId = turn.id;
      observe({ type: "turn", turnId, status: terminal(turn.status) ? turn.status : "inProgress" });
      if (lostEarlyEvents) {
        finish({ state: "unknown", diagnostic: "Codex sent too many events before acknowledging the turn" });
        return;
      }
      for (const event of early) reduce(event.method, event.params);
      if (terminal(turn.status)) reduce("turn/completed", { turn });
    } });
    return await Promise.race([settlement.promise, disconnected]);
  } catch (error) {
    return error instanceof CodexRpcError
      ? { state: "failed", diagnostic: "Codex rejected the turn request" }
      : { state: "unknown", diagnostic: error instanceof Error ? error.message : "Codex turn outcome is unknown" };
  } finally {
    unsubscribe();
  }
}
