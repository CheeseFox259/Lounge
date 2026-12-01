import { randomUUID } from "node:crypto";
import { Input, matchesKey } from "@earendil-works/pi-tui";
import { call } from "./task-rpc.ts";
import type { Dispatch, DispatchHistory } from "./dispatch-protocol.ts";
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
  #history?: DispatchHistory;
  #continuing = false;
  #continueAttempt?: { message: string; requestId: string };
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
    this.#input.onSubmit = (value) => {
      if (this.#continuing) void this.#sendContinuation(value);
      else void this.#nextField(value);
    };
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
    this.#history = undefined;
    this.#render("top");
  }

  async #readHistory(older = false): Promise<void> {
    const dispatch = this.#detail!;
    const cursor = older ? this.#history?.nextCursor : undefined;
    if (older && !cursor) return;
    const page = await call(this.#socket, "dispatch.history", { id: this.#task.id, dispatch: dispatch.id, cursor });
    this.#history = { ...page, continueBlocked: older ? this.#history?.continueBlocked : page.continueBlocked };
    this.#render("top");
  }

  async #sendContinuation(message: string): Promise<void> {
    const detail = this.#detail;
    const runId = detail?.receipt?.runId;
    if (!detail || !runId || !message.trim() || this.#busy) return;
    await this.#operate(async () => {
      const attempt = this.#continueAttempt?.message === message
        ? this.#continueAttempt : { message, requestId: randomUUID() };
      this.#continueAttempt = attempt;
      await call(this.#socket, "dispatch.continue", { taskId: this.#task.id, dispatchId: detail.id, runId, ...attempt });
      this.#continuing = false;
      this.#continueAttempt = undefined;
      this.#history = undefined;
      this.#input.setValue("");
      await this.refresh();
      this.#render("top");
    });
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
      if (this.#continuing) {
        this.#continuing = false;
        this.#continueAttempt = undefined;
      } else if (this.#field >= 0) this.#field = -1;
      else if (this.#history) this.#history = undefined;
      else if (this.#detail) this.#detail = undefined;
      else return false;
      this.#render("top");
      void this.#operate(() => this.refresh());
      return true;
    }
    if (this.editing) {
      this.#input.handleInput(data);
    } else if (this.#detail) {
      const choice = matchesKey(data, "f8") ? "approve" : matchesKey(data, "f9") ? "deny" : undefined;
      const detail = this.#detail;
      if (data === "h" && detail.receipt?.runId) {
        void this.#operate(() => this.#readHistory());
      } else if (data === "o" && this.#history?.nextCursor) {
        void this.#operate(() => this.#readHistory(true));
      } else if (data === "r" && detail.receipt?.runId && detail.state !== "running") {
        void this.#operate(async () => {
          await this.#readHistory();
          if (this.#history?.continueBlocked) return;
          this.#continuing = true;
          this.#input.setValue("");
          this.#render("top");
        });
      } else if (choice && detail.state === "pending") {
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
    return this.#field >= 0 || this.#continuing;
  }

  editor(width: number): string[] {
    return this.editing ? this.#input.render(width) : [];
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
    if (this.#continuing) return `Continue ${name} run\nRun  ${receipt?.runId}\nWorktree  ${target.worktree}\n\nNew message to ${name}`;
    if (this.#history) {
      const { entries, diagnostic, continueBlocked } = this.#history;
      return [
        `${name} history · ${detail.state}`, `Task  ${detail.taskId}`, `Dispatch  ${detail.id}`, `Run  ${receipt?.runId}`,
        `Repository  ${target.project.id}`, `Worktree  ${target.worktree}`, `Role  ${detail.role}`,
        ...(codex ? [`Codex thread  ${codex.threadId}`, `Codex session  ${codex.sessionId}`] : []),
        ...(detail.pi ? [`Pi session  ${detail.pi.sessionId}`] : []),
        ...(detail.diagnostic ? [detail.diagnostic] : []), ...(diagnostic ? [diagnostic] : []),
        ...(continueBlocked ? [continueBlocked] : []), "",
        ...entries.flatMap(({ status, text }) => [status ?? "", text, ""]),
      ].join("\n");
    }
    return [
      `${name} dispatch · ${detail.state}`, `Task  ${detail.taskId}`, `Repository  ${target.project.id} · ${target.project.path}`,
      ...(detail.retryOf ? [`Replaces dispatch  ${detail.retryOf}`] : []),
      `Starting point  ${target.resolvedRef || target.ref} · ${target.commit}`, `Worktree  ${target.worktree}`,
      `Role  ${detail.role}`, `Preset  ${authority.preset.id} · ${authority.preset.revision}`,
      `Approved scope  ${authority.scope}`, `Device grant  ${authority.grant}`,
      `Operations  ${authority.operations.join(", ")} · Tools  ${detail.tools.join(", ")}`,
      "Instructions", detail.instructions, `Digest  ${detail.digest}`, ...(receipt ? [`Receipt  ${receipt.id}`] : []),
      ...(receipt?.runId ? [`Run  ${receipt.runId}`] : []), ...(detail.diagnostic ? [detail.diagnostic] : []),
      ...(detail.pi ? [`Pi session  ${detail.pi.sessionId}`, `Model  ${detail.pi.provider}/${detail.pi.model}`] : []),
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
    if (this.#continuing) return "Enter Continue with new input · Esc Cancel";
    if (this.#field >= 0) return "Enter Continue · Esc Cancel";
    if (this.#detail?.state === "pending") return "F8 Approve · F9 Deny · PgUp/PgDn Review · Esc Dispatches";
    if (this.#history) return [
      "h Latest history", this.#history.nextCursor ? "o Older" : "", this.#history.continueBlocked ? "" : "r Continue",
      "PgUp/PgDn Scroll", "Esc Dispatch",
    ].filter(Boolean).join(" · ");
    if (this.#detail) return [
      this.#detail.receipt?.runId ? "h History" : "",
      this.#detail.receipt?.runId && this.#detail.state !== "running" ? "r Continue" : "",
      "PgUp/PgDn Scroll", "End Latest output", "Esc Dispatches",
    ].filter(Boolean).join(" · ");
    return "n New Pi dispatch · c New Codex dispatch · ↑/↓ Choose · Enter Review · Esc Return";
  }
}
