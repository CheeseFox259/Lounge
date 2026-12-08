import type { TaskEvent, TaskMessage, TurnTool } from "./task-protocol.ts";

type MessageRow = { type: "message"; id: string; text: string; continuation: boolean };
type ToolRow = { type: "tool"; id: string; tool: TurnTool };
type DispatchRow = Extract<TaskEvent, { type: "dispatch.updated" }>;
export type TimelineRow = MessageRow | ToolRow | Extract<TaskEvent, {
  type: "home.plan.previewed" | "dispatch.updated" | "codex.request.updated" | "result.recorded" | "result.forwarded" | "context.compacted";
}>;

export class TaskTimeline {
  readonly rows: TimelineRow[];
  readonly #messages = new Map<string, MessageRow>();
  readonly #tools = new Map<string, ToolRow>();
  readonly #dispatches = new Map<string, DispatchRow>();

  constructor(rows: TimelineRow[] = []) {
    this.rows = rows;
    for (const row of rows) {
      if (row.type === "message") this.#messages.set(row.id, row);
      if (row.type === "tool") this.#tools.set(row.id, row);
      if (row.type === "dispatch.updated") this.#dispatches.set(row.dispatchId, row);
    }
  }

  append(event: TaskEvent, messages: Map<string, TaskMessage>): void {
    switch (event.type) {
      case "message.opened": {
        const { id, text } = event.message;
        this.#addMessage(id, text, false);
        break;
      }
      case "message.delta": {
        const previous = this.#messages.get(event.messageId);
        if (previous && this.rows.at(-1) === previous) previous.text += event.delta;
        else this.#addMessage(event.messageId, event.delta, true);
        break;
      }
      case "message.settled": {
        const previous = this.#messages.get(event.messageId);
        if (!previous || event.text === undefined) break;
        const initial = messages.get(event.messageId)?.text ?? "";
        if (initial === event.text) break;
        if (!previous.continuation) previous.text = event.text;
        else if (event.text.startsWith(initial)) previous.text += event.text.slice(initial.length);
        break;
      }
      case "turn.tool": {
        const id = `${event.tool.assistantId}/${event.tool.id}`;
        const existing = this.#tools.get(id);
        if (existing) existing.tool = event.tool;
        else {
          const row: ToolRow = { type: "tool", id, tool: event.tool };
          this.#tools.set(id, row);
          this.rows.push(row);
        }
        break;
      }
      case "dispatch.updated": {
        const previous = this.#dispatches.get(event.dispatchId);
        if (previous?.state === event.state && previous.runId === event.runId) break;
        this.#dispatches.set(event.dispatchId, event);
        this.rows.push(event);
        break;
      }
      case "home.plan.previewed":
      case "codex.request.updated":
      case "result.recorded":
      case "result.forwarded":
      case "context.compacted":
        this.rows.push(event);
    }
  }

  isLast(row: MessageRow): boolean { return this.#messages.get(row.id) === row; }

  dispatches(): DispatchRow[] { return [...this.#dispatches.values()]; }

  #addMessage(id: string, text: string, continuation: boolean): void {
    const row: MessageRow = { type: "message", id, text, continuation };
    this.#messages.set(id, row);
    this.rows.push(row);
  }
}
