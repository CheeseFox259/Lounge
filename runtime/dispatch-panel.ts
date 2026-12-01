import { Input, matchesKey } from "@earendil-works/pi-tui";
import { call } from "./task-rpc.ts";
import type { Dispatch } from "./dispatch-protocol.ts";
import type { Task } from "./task-protocol.ts";

const fields = [
  { name: "scope", label: "Approved scope" },
  { name: "role", label: "Approved role" },
  { name: "ref", label: "Git starting point" },
  { name: "instructions", label: "Instructions" },
] as const;

type RenderPanel = (scroll?: "top") => void;

export class DispatchPanel {
  readonly #socket: string;
  readonly #task: Task;
  readonly #onlyProject: boolean;
  readonly #render: RenderPanel;
  readonly #input = new Input({ prompt: "› " });
  #dispatches: Dispatch[] = [];
  #detail?: Dispatch;
  #output = "";
  #selection = 0;
  #field = -1;
  #harness = "pi";
  #values = { scope: "", role: "minimal-coding", ref: "HEAD", instructions: "" };
  #busy = false;
  #notice = "";

  constructor(socket: string, task: Task, render: RenderPanel, onlyProject = false) {
    this.#socket = socket;
    this.#task = task;
    this.#onlyProject = onlyProject;
    this.#render = render;
    this.#input.focused = true;
    this.#input.onSubmit = (value) => void this.#nextField(value);
  }

  async refresh(): Promise<void> {
    const id = this.#task.id;
    if (this.#detail) {
      const prior = this.#detail;
      const { dispatch, output } = await call(this.#socket, "dispatch.show", { id, dispatch: prior.id });
      if (this.#detail?.id === prior.id) {
        this.#detail = dispatch;
        this.#output = output;
      }
    } else {
      const { dispatches } = await call(this.#socket, "dispatch.list", { id });
      const selected = this.#dispatches[this.#selection]?.id;
      this.#dispatches = this.#onlyProject
        ? dispatches.filter((dispatch) => dispatch.target.project.id === this.#task.project.id) : dispatches;
      this.#selection = Math.max(0, this.#dispatches.findIndex((dispatch) => dispatch.id === selected));
    }
  }

  async #operate(action: () => Promise<void>): Promise<void> {
    if (this.#busy) return;
    this.#busy = true;
    this.#notice = "";
    try {
      await action();
    } catch (error) {
      this.#notice = error instanceof Error ? error.message : "Dispatch action failed";
    } finally {
      this.#busy = false;
      this.#render();
    }
  }

  async #choose(selected: Dispatch): Promise<void> {
    const { dispatch, output } = await call(this.#socket, "dispatch.show", { id: this.#task.id, dispatch: selected.id });
    this.#detail = dispatch;
    this.#output = output;
    this.#render("top");
  }

  async #nextField(value: string): Promise<void> {
    const field = fields[this.#field];
    if (!field || this.#busy) return;
    if (!value.trim()) {
      this.#notice = `Enter ${field.label.toLowerCase()}`;
      this.#render();
      return;
    }
    this.#notice = "";
    this.#values[field.name] = value;
    const next = fields[this.#field + 1];
    if (next) {
      this.#field++;
      this.#input.setValue(this.#values[next.name]);
      this.#render();
      return;
    }
    await this.#operate(async () => {
      const { dispatch } = await call(this.#socket, "dispatch.propose", {
        id: this.#task.id, project: this.#task.project.id, harness: this.#harness, ...this.#values,
      });
      this.#field = -1;
      await this.#choose(dispatch);
    });
  }

  handleInput(data: string): boolean {
    if (matchesKey(data, "escape")) {
      if (this.#busy) return true;
      if (this.#field >= 0) this.#field = -1;
      else if (this.#detail) this.#detail = undefined;
      else return false;
      this.#render("top");
      void this.#operate(() => this.refresh());
      return true;
    }
    if (this.#field >= 0) {
      this.#input.handleInput(data);
    } else if (this.#detail) {
      const choice = matchesKey(data, "f8") ? "approve" : matchesKey(data, "f9") ? "deny" : undefined;
      const detail = this.#detail;
      if (choice && detail.state === "pending") {
        void this.#operate(async () => {
          try {
            await call(this.#socket, "dispatch.decide", {
              id: this.#task.id, dispatch: detail.id, digest: detail.digest, decision: choice,
            });
          } finally {
            await this.refresh();
          }
        });
      }
    } else if (data === "n" || data === "c") {
      this.#harness = data === "c" ? "codex" : "pi";
      this.#values = { scope: "", role: "minimal-coding", ref: "HEAD", instructions: "" };
      this.#field = 0;
      this.#input.setValue("");
      this.#render("top");
    } else if (matchesKey(data, "up") || matchesKey(data, "down")) {
      const offset = matchesKey(data, "up") ? -1 : 1;
      this.#selection = Math.min(Math.max(0, this.#dispatches.length - 1), Math.max(0, this.#selection + offset));
    } else if (matchesKey(data, "enter")) {
      const selected = this.#dispatches[this.#selection];
      if (selected) void this.#operate(() => this.#choose(selected));
    }
    return true;
  }

  get editing(): boolean {
    return this.#field >= 0;
  }

  editor(width: number): string[] {
    return this.#field >= 0 ? this.#input.render(width) : [];
  }

  invalidate(): void {
    this.#input.invalidate();
  }

  body(): string {
    const field = fields[this.#field];
    if (field) {
      const name = this.#harness === "codex" ? "Codex" : "Pi";
      const label = field.name === "scope" ? `Approved ${name} scope`
        : field.name === "instructions" ? `Instructions to ${name}` : field.label;
      return `Propose ${name} dispatch\nRepository  ${this.#task.project.id}\n\n${label}`;
    }
    const detail = this.#detail;
    if (!detail) {
      return ["Task dispatches", "", ...this.#dispatches.map((dispatch, index) =>
        `${index === this.#selection ? "›" : " "} ${dispatch.state} · ${dispatch.target.project.id} · ${dispatch.instructions.split("\n")[0]}`),
        ...(this.#dispatches.length ? [] : ["No dispatch requests."])].join("\n");
    }

    const { target, authority, receipt, codex } = detail;
    const name = detail.harness === "codex" ? "Codex" : "Pi";
    return [
      `${name} dispatch · ${detail.state}`, `Task  ${detail.taskId}`, `Repository  ${target.project.id} · ${target.project.path}`,
      ...(detail.retryOf ? [`Replaces dispatch  ${detail.retryOf}`] : []),
      `Starting point  ${target.resolvedRef || target.ref} · ${target.commit}`, `Worktree  ${target.worktree}`,
      `Role  ${detail.role}`, `Preset  ${authority.preset.id} · ${authority.preset.revision}`,
      `Approved scope  ${authority.scope}`, `Device grant  ${authority.grant}`,
      `Operations  ${authority.operations.join(", ")} · Tools  ${detail.tools.join(", ")}`,
      "Instructions", detail.instructions, `Digest  ${detail.digest}`, ...(receipt ? [`Receipt  ${receipt.id}`] : []),
      ...(receipt?.runId ? [`Run  ${receipt.runId}`] : []), ...(detail.diagnostic ? [detail.diagnostic] : []),
      ...(codex ? [
        `Codex thread  ${codex.threadId}`, `Codex session  ${codex.sessionId}`,
        ...(codex.turnId ? [`Codex turn  ${codex.turnId} · ${codex.turnStatus}`] : []),
        `Native permissions  ${codex.sandbox} · approvals ${codex.approvalPolicy}`,
        `Model  ${codex.modelProvider}/${codex.model}`,
      ] : []),
      ...(this.#output ? ["", `${name} output`, this.#output] : []),
    ].join("\n");
  }

  help(): string {
    if (this.#notice) return this.#notice;
    if (this.#busy) return "Contacting the Lounge daemon…";
    if (this.#field >= 0) return "Enter Continue · Esc Cancel";
    if (this.#detail?.state === "pending") return "F8 Approve · F9 Deny · PgUp/PgDn Review · Esc Dispatches";
    if (this.#detail) return "PgUp/PgDn Scroll · End Latest output · Esc Dispatches";
    return "n New Pi dispatch · c New Codex dispatch · ↑/↓ Choose · Enter Review · Esc Return";
  }
}
