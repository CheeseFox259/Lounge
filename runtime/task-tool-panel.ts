import { randomUUID } from "node:crypto";
import { matchesKey } from "@earendil-works/pi-tui";
import { call } from "./task-rpc.ts";
import type { ToolCapabilityTarget, ToolCapabilityView, ToolCatalogEntry, ToolInvocation, ToolReference } from "./task-tool-protocol.ts";

function reference({ toolId, revision }: ToolReference): string {
  return `${toolId}@${revision}`;
}

function location(target: ToolCapabilityTarget): string {
  return target.kind === "service" ? target.url : target.path;
}

export class TaskToolPanel {
  #rows: ToolInvocation[] = [];
  #selection = 0;
  #tools: ToolCatalogEntry[] = [];
  #toolSelection = 0;
  #capabilityPage = false;
  #capabilities?: { key: string; rows: ToolCapabilityView[] };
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
    const [{ invocations }, { revisions }] = await Promise.all([
      call(this.#socket, "tool.receipt", { id: this.#taskId }), call(this.#socket, "tool.catalog", { id: this.#taskId }),
    ]);
    if (request !== this.#refreshRequest) return;
    const selected = this.#rows[this.#selection]?.id;
    this.#rows = invocations;
    this.#selection = Math.max(0, this.#rows.findIndex(({ id }) => id === selected));
    const selectedTool = this.#tools[this.#toolSelection];
    this.#tools = revisions;
    this.#toolSelection = Math.max(0, this.#tools.findIndex((tool) => selectedTool && reference(tool) === reference(selectedTool)));
    const tool = this.#selectedTool();
    if (tool) {
      const { toolId, revision } = tool;
      const { capabilities } = await call(this.#socket, "tool.capabilities", { id: this.#taskId, toolId, revision });
      if (request !== this.#refreshRequest) return;
      this.#capabilities = { key: reference(tool), rows: capabilities };
    }
    this.#render();
  }

  handleInput(data: string): boolean {
    if (matchesKey(data, "escape")) return false;
    const offset = matchesKey(data, "up") ? -1 : matchesKey(data, "down") ? 1 : 0;
    if (data === "c") {
      if (!this.#capabilityPage) {
        const tool = this.#selectedTool();
        if (tool) this.#toolSelection = Math.max(0, this.#tools.findIndex((row) => reference(row) === reference(tool)));
      }
      this.#capabilityPage = !this.#capabilityPage;
      void this.refresh(true).catch((error) => this.#showError(error));
    }
    if (offset) {
      if (this.#capabilityPage && this.#tools.length) {
        this.#toolSelection = Math.max(0, Math.min(this.#tools.length - 1, this.#toolSelection + offset));
      } else if (this.#rows.length) {
        this.#selection = Math.max(0, Math.min(this.#rows.length - 1, this.#selection + offset));
      }
      this.#notice = "";
      void this.refresh(true).catch((error) => this.#showError(error));
    }
    if (data === "r" && !this.#capabilityPage) void this.#resume();
    return true;
  }

  #showError(error: unknown): void {
    this.#notice = error instanceof Error ? error.message : "Tool refresh failed";
    this.#render();
  }

  #selectedTool(): ToolReference | undefined {
    return this.#capabilityPage ? this.#tools[this.#toolSelection] : this.#rows[this.#selection] ?? this.#tools[0];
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
    const tool = this.#selectedTool();
    const rows = tool && this.#capabilities?.key === reference(tool) ? this.#capabilities.rows : undefined;
    const capabilityDetails = rows?.length ? rows.map(({ capability, state, diagnostic }) =>
      `${capability.name} · ${capability.target.kind} · ${state}\n${location(capability.target)} · ${capability.projectId}/${capability.scopeId}`
        + (diagnostic ? `\n${diagnostic}` : ""))
      : [rows ? "Default orchestration · Run status, event waits, results, dispatch proposals" : "Reading tool capabilities…"];
    if (this.#capabilityPage) {
      const name = this.#tools[this.#toolSelection]?.name;
      return tool ? ["Task tool capabilities", `Revision ${this.#toolSelection + 1} of ${this.#tools.length}`, name,
        `Tool ${reference(tool)}`, ...capabilityDetails, this.#notice].filter(Boolean).join("\n") : "Task tool capabilities\n\nNo tools";
    }
    const selected = this.#rows[this.#selection];
    if (!selected) return ["Task tool runs", "No invocations", tool && `Tool ${reference(tool)}`,
      ...(tool ? capabilityDetails : []), this.#notice].filter(Boolean).join("\n");
    const { id, toolId, revision, caller, status, wait, diagnostic, calls } = selected;
    const waitDetails = wait && [
      `Wait for ${wait.type} after ${wait.cursor}`, wait.dispatch && `Dispatch ${wait.dispatch}`, wait.run && `Run ${wait.run}`,
      wait.resultId && `Result ${wait.resultId}`, wait.outcome && `Outcome ${wait.outcome}`,
    ].filter(Boolean).join("\n");
    return ["Task tool runs", `Invocation ${this.#selection + 1} of ${this.#rows.length}`, `Invocation ${id} · ${status}`,
      `Tool ${toolId}@${revision}`,
      caller.kind === "dispatch" && `Repository ${caller.projectId} · Dispatch ${caller.dispatchId} · Run ${caller.runId}`,
      waitDetails, diagnostic?.message, ...calls.map(({ name, status, diagnostic, capability }, i) =>
        [`${i + 1} ${name} · ${status}${capability ? ` · ${capability.name}` : ""}`,
          capability && `${capability.projectId}/${capability.scopeId} · ${location(capability.target)} · ${capability.id}`, diagnostic]
          .filter(Boolean).join("\n")),
      "Current capabilities", ...capabilityDetails, this.#notice].filter(Boolean).join("\n");
  }

  help(): string {
    return ["↑/↓ Choose", this.#capabilityPage ? "C Runs" : "C Capabilities",
      !this.#capabilityPage && this.#rows[this.#selection]?.canContinue && "R Continue", "Esc Conversation"].filter(Boolean).join(" · ");
  }
}
