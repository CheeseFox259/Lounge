import { randomUUID } from "node:crypto";
import { matchesKey } from "@earendil-works/pi-tui";
import { call } from "./task-rpc.ts";
import type { ToolInvocation } from "./task-tool-protocol.ts";

export class TaskToolPanel {
  #rows: ToolInvocation[] = [];
  #selection = 0;
  #notice = "";
  #request?: { invocationId: string; requestId: string };
  #continuing = false;
  #lastRefresh = 0;
  #refreshRequest = 0;

  readonly #socket: string;
  readonly #taskId: string;
  readonly #render: () => void;

  constructor(socket: string, taskId: string, render: () => void) {
    this.#socket = socket;
    this.#taskId = taskId;
    this.#render = render;
  }

  async refresh(force = false): Promise<void> {
    if (!force && Date.now() - this.#lastRefresh < 400) return;
    this.#lastRefresh = Date.now();
    const request = ++this.#refreshRequest;
    const { invocations } = await call(this.#socket, "tool.receipt", { id: this.#taskId });
    if (request !== this.#refreshRequest) return;
    const selected = this.#rows[this.#selection]?.id;
    this.#rows = invocations;
    this.#selection = Math.max(0, this.#rows.findIndex(({ id }) => id === selected));
    this.#render();
  }

  handleInput(data: string): boolean {
    if (matchesKey(data, "escape")) return false;
    const offset = matchesKey(data, "up") ? -1 : matchesKey(data, "down") ? 1 : 0;
    if (offset && this.#rows.length) {
      this.#selection = Math.max(0, Math.min(this.#rows.length - 1, this.#selection + offset));
      this.#notice = "";
    }
    if (data === "r") void this.#resume();
    return true;
  }

  async #resume(): Promise<void> {
    const selected = this.#rows[this.#selection];
    if (!selected?.canContinue || this.#continuing) return;
    if (this.#request?.invocationId !== selected.id) {
      this.#request = { invocationId: selected.id, requestId: randomUUID() };
    }
    this.#continuing = true;
    try {
      await call(this.#socket, "tool.continue", { id: this.#taskId, ...this.#request });
      this.#request = undefined;
      this.#notice = "Continuation accepted";
      await this.refresh(true);
    } catch (error) {
      this.#notice = error instanceof Error ? error.message : "Continuation failed";
    } finally {
      this.#continuing = false;
      this.#render();
    }
  }

  body(): string {
    const selected = this.#rows[this.#selection];
    if (!selected) return "Task tool runs\n\nNo invocations";
    const { id, toolId, revision, caller, status, wait, diagnostic, calls } = selected;
    const waitDetails = wait && [
      `Wait for ${wait.type} after ${wait.cursor}`, wait.dispatch && `Dispatch ${wait.dispatch}`, wait.run && `Run ${wait.run}`,
      wait.resultId && `Result ${wait.resultId}`, wait.outcome && `Outcome ${wait.outcome}`,
    ].filter(Boolean).join("\n");
    return ["Task tool runs", `Invocation ${this.#selection + 1} of ${this.#rows.length}`, `Invocation ${id} · ${status}`,
      `Tool ${toolId}@${revision}`,
      caller.kind === "dispatch" && `Repository ${caller.projectId} · Dispatch ${caller.dispatchId} · Run ${caller.runId}`,
      waitDetails, diagnostic?.message, ...calls.map(({ name, status, diagnostic }, i) =>
        `${i + 1} ${name} · ${status}${diagnostic ? `\n${diagnostic}` : ""}`), this.#notice].filter(Boolean).join("\n");
  }

  help(): string {
    return ["↑/↓ Choose", this.#rows[this.#selection]?.canContinue && "R Continue", "Esc Conversation"].filter(Boolean).join(" · ");
  }
}
