import { randomUUID } from "node:crypto";
import { Input, matchesKey } from "@earendil-works/pi-tui";
import { NativeRequestPanel } from "./codex/native-request-panel.ts";
import { harnessName } from "./dispatch-protocol.ts";
import type { NativeRequest } from "./codex/native-request-types.ts";
import { call } from "./task-rpc.ts";
import type { Dispatch, DispatchHandoff, DispatchHistory } from "./dispatch-protocol.ts";
import type { Task } from "./task-protocol.ts";
import type { ToolReference, ToolVersion } from "./task-tool-protocol.ts";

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
  #handoff?: DispatchHandoff;
  #handoffOpen = false;
  #handoffField?: "scope" | "role";
  #handoffScope = "";
  #confirmStop = false;
  #continuing = false;
  #continueAttempt?: { message: string; requestId: string };
  #nativeRequests: NativeRequest[] = [];
  #awaitingNative = new Map<string, number>();
  #native?: NativeRequestPanel;
  #output = "";
  #selection = 0;
  #field = -1;
  #harness = "pi";
  #values = { scope: "", role: "minimal-coding", ref: "HEAD", instructions: "" };
  #toolChoices: ToolVersion[] = [];
  #choosingTools = false;
  #busy = false;
  #notice = "";

  constructor(socket: string, task: Task, render: RenderPanel, onlyProject = false) {
    this.#socket = socket;
    this.#task = task;
    this.#onlyProject = onlyProject;
    this.#render = render;
    this.#input.focused = true;
    this.#input.onSubmit = (value) => {
      if (this.#handoffField) void this.#enterHandoff(value);
      else if (this.#continuing) void this.#sendContinuation(value);
      else if (this.#choosingTools) void this.#confirmTools(value);
      else void this.#nextField(value);
    };
  }

  async refresh(): Promise<void> {
    const id = this.#task.id;
    if (this.#detail) {
      await this.#readDetail(this.#detail, "refresh");
    } else {
      const [{ dispatches }, { requests }] = await Promise.all([
        call(this.#socket, "dispatch.list", { id }), call(this.#socket, "codex.requests", { id }),
      ]);
      this.#awaitingNative.clear();
      for (const request of requests) {
        if (request.state === "pending") {
          this.#awaitingNative.set(request.dispatchId, (this.#awaitingNative.get(request.dispatchId) ?? 0) + 1);
        }
      }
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

  async #readDetail(selected: Dispatch, mode: "open" | "refresh"): Promise<void> {
    const params = { id: this.#task.id, dispatch: selected.id };
    const [{ dispatch, output }, native, handoff] = await Promise.all([
      call(this.#socket, "dispatch.show", params),
      selected.harness === "codex" ? call(this.#socket, "codex.requests", params) : undefined,
      selected.receipt?.runId ? call(this.#socket, "dispatch.handoff-show", params) : undefined,
    ]);
    if (mode === "refresh" && this.#detail?.id !== selected.id) return;
    this.#detail = dispatch;
    this.#handoff = handoff?.handoff;
    this.#output = output;
    this.#nativeRequests = native?.requests ?? [];
    this.#native?.update(this.#nativeRequests);
  }

  async #choose(selected: Dispatch): Promise<void> {
    await this.#readDetail(selected, "open");
    this.#history = undefined;
    this.#render("top");
  }

  async #enterHandoff(value: string): Promise<void> {
    const detail = this.#detail;
    if (!detail || this.#busy || !value.trim()) return;
    if (this.#handoffField === "scope") {
      this.#handoffScope = value.trim();
      this.#handoffField = "role";
      this.#input.setValue("minimal-coding");
      this.#render("top");
      return;
    }
    await this.#operate(async () => {
      const { handoff } = await call(this.#socket, "dispatch.handoff-request", {
        id: this.#task.id, dispatch: detail.id, scope: this.#handoffScope, role: value.trim(),
      });
      this.#handoff = handoff;
      this.#handoffField = undefined;
      this.#render("top");
    });
  }

  #openHandoff(): void {
    this.#handoffOpen = true;
    this.#confirmStop = false;
    if (!this.#handoff || this.#handoff.state === "cancelled") {
      this.#handoffField = "scope";
      this.#input.setValue("");
    }
    this.#render("top");
  }

  #handleHandoff(data: string): void {
    if (this.#busy) return;
    if (this.#handoffField) {
      this.#input.handleInput(data);
      return;
    }
    if (data === "n" && this.#handoff?.state === "cancelled") return this.#openHandoff();
    if (data === "s" && this.#detail?.state === "running" && this.#handoff?.state === "waiting" && !this.#handoff.stopRequested) {
      this.#confirmStop = true;
      this.#render("top");
      return;
    }
    const action = this.#confirmStop && matchesKey(data, "enter") ? "dispatch.handoff-stop"
      : this.#confirmStop ? undefined
      : data === "p" ? "dispatch.handoff-preview"
      : data === "x" ? "dispatch.handoff-cancel"
      : data === "t" ? "dispatch.handoff-retry" : undefined;
    if (!action || !this.#detail) return;
    const dispatch = this.#detail.id;
    this.#confirmStop = false;
    void this.#operate(async () => {
      const result = await call(this.#socket, action, { id: this.#task.id, dispatch });
      if ((action === "dispatch.handoff-preview" || action === "dispatch.handoff-retry")
          && result.handoff?.state === "review" && result.dispatch) {
        this.#handoffOpen = false;
        await this.#choose(result.dispatch);
      } else {
        this.#handoff = result.handoff;
        this.#render("top");
      }
    });
  }

  #openNative(detail: Dispatch): void {
    this.#native = new NativeRequestPanel((request, answer) => void this.#operate(async () => {
      try {
        await call(this.#socket, "codex.answer", { id: this.#task.id, dispatch: detail.id, request, answer });
      } finally {
        await this.refresh();
      }
    }));
    this.#native.update(this.#nativeRequests);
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
      if (this.#harness === "pi") {
        const { tools } = await call(this.#socket, "tool.list", { id: this.#task.id });
        if (tools.length) {
          this.#toolChoices = tools;
          this.#choosingTools = true;
          this.#input.setValue("");
          this.#render("top");
          return;
        }
      }
      await this.#propose();
    });
  }

  async #confirmTools(value: string): Promise<void> {
    await this.#operate(async () => {
      const references = value.trim() ? value.trim().split(/[,\s]+/).map((entry) => {
        const reference = /^([a-zA-Z0-9_-]+)@([1-9][0-9]*)$/.exec(entry);
        if (!reference) throw new Error("Enter each tool as TOOL_ID@REVISION");
        return { toolId: reference[1]!, revision: Number(reference[2]) };
      }) : [];
      await this.#propose(references);
    });
  }

  async #propose(toolRevisions?: ToolReference[]): Promise<void> {
    const { dispatch } = await call(this.#socket, "dispatch.propose", {
      id: this.#task.id, project: this.#task.project.id, harness: this.#harness, ...this.#values, toolRevisions,
    });
    this.#choosingTools = false;
    this.#field = -1;
    await this.#choose(dispatch);
  }

  handleInput(data: string): boolean {
    if (this.#native) {
      if (this.#busy) return true;
      const navigation = this.#native.handleInput(data);
      if (navigation === "close") this.#native = undefined;
      if (navigation) this.#render("top");
      return true;
    }
    if (matchesKey(data, "escape")) {
      if (this.#busy) return true;
      if (this.#confirmStop) this.#confirmStop = false;
      else if (this.#handoffOpen) {
        this.#handoffOpen = false;
        this.#handoffField = undefined;
      } else if (this.#continuing) {
        this.#continuing = false;
        this.#continueAttempt = undefined;
      } else if (this.#choosingTools) {
        this.#choosingTools = false;
        this.#input.setValue(this.#values.instructions);
      } else if (this.#field >= 0) this.#field = -1;
      else if (this.#history) this.#history = undefined;
      else if (this.#detail) this.#detail = undefined;
      else return false;
      this.#render("top");
      void this.#operate(() => this.refresh());
      return true;
    }
    if (this.#handoffOpen) this.#handleHandoff(data);
    else if (this.editing) {
      this.#input.handleInput(data);
    } else if (this.#detail) {
      const choice = matchesKey(data, "f8") ? "approve" : matchesKey(data, "f9") ? "deny" : undefined;
      const detail = this.#detail;
      if (data === "a" && this.#nativeRequests.length > 0 && !this.#busy) {
        this.#openNative(detail);
      } else if (data === "w" && detail.receipt?.runId) {
        this.#openHandoff();
      } else if (data === "h" && detail.receipt?.runId) {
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
    return this.#field >= 0 || Boolean(this.#handoffField) || this.#continuing || Boolean(this.#native?.editing);
  }

  editor(width: number): string[] {
    return this.#native?.editor(width) ?? (this.editing ? this.#input.render(width) : []);
  }

  invalidate(): void {
    this.#input.invalidate();
    this.#native?.invalidate();
  }

  body(): string {
    if (this.#choosingTools) {
      return [`Propose Pi dispatch`, `Repository  ${this.#task.project.id}`, "", "Task tool revisions",
        ...this.#toolChoices.map(({ name, toolId, revision }) => `${name}  ${toolId}@${revision}`),
        "", "Enter exact TOOL_ID@REVISION references, separated by commas. Leave blank to share no tools."].join("\n");
    }
    const field = fields[this.#field];
    if (field) {
      const name = this.#harness === "codex" ? "Codex" : "Pi";
      const label = field.name === "scope" ? `Approved ${name} scope`
        : field.name === "instructions" ? `Instructions to ${name}` : field.label;
      return `Propose ${name} dispatch\nRepository  ${this.#task.project.id}\n\n${label}`;
    }
    const detail = this.#detail;
    if (!detail) {
      return ["Task dispatches", "", ...this.#dispatches.map((dispatch, index) => {
        const awaiting = this.#awaitingNative.get(dispatch.id);
        const state = awaiting ? `${awaiting} Codex native ${awaiting === 1 ? "request" : "requests"} awaiting answer` : dispatch.state;
        return `${index === this.#selection ? "›" : " "} ${state} · ${dispatch.target.project.id} · ${dispatch.instructions.split("\n")[0]}`;
      }),
        ...(this.#dispatches.length ? [] : ["No dispatch requests."])].join("\n");
    }

    if (this.#native) return this.#native.body(detail);
    if (this.#handoffOpen) return this.#handoffBody(detail);
    const { target, authority, receipt, codex } = detail;
    const shares = detail.toolRevisions ?? [];
    const nativeTools = detail.tools.filter((name) => !shares.some(({ agentName }) => agentName === name));
    const nativePending = this.#nativeRequests.filter(({ state }) => state === "pending").length;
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
      `${name} dispatch · ${detail.state}`, ...(detail.state === "pending" ? ["Lounge dispatch confirmation"] : []),
      ...(this.#nativeRequests.length ? [`Codex native requests · ${nativePending} awaiting answer`] : []),
      `Task  ${detail.taskId}`, `Repository  ${target.project.id} · ${target.project.path}`,
      ...(detail.retryOf ? [`Replaces dispatch  ${detail.retryOf}`] : []),
      `Starting point  ${target.resolvedRef || target.ref} · ${target.commit}`, `Worktree  ${target.worktree}`,
      `Role  ${detail.role}`, `Preset  ${authority.preset.id} · ${authority.preset.revision}`,
      `Approved scope  ${authority.scope}`, `Device grant  ${authority.grant}`,
      `Operations  ${authority.operations.join(", ")} · Tools  ${nativeTools.join(", ")}`,
      ...shares.flatMap(({ name, toolId, revision, sourceHash }) => [
        `Shared task tool  ${name} @${revision}`, `Tool revision  ${toolId}@${revision}`, `Tool source  ${sourceHash}`,
      ]),
      detail.handoffId ? "Handoff brief" : "Instructions", detail.instructions, `Digest  ${detail.digest}`, ...(receipt ? [`Receipt  ${receipt.id}`] : []),
      ...(receipt?.runId ? [`Run  ${receipt.runId}`] : []), ...(detail.diagnostic ? [detail.diagnostic] : []),
      ...(detail.pi ? [`Pi session  ${detail.pi.sessionId}`, `Model  ${detail.pi.provider}/${detail.pi.model}`] : []),
      ...(codex ? [
        `Codex thread  ${codex.threadId}`, `Codex session  ${codex.sessionId}`,
        ...(codex.turnId ? [`Codex turn  ${codex.turnId} · ${codex.turnStatus}`] : []),
        `Native permissions  ${codex.sandbox} · ${codex.approvalPolicy === "never" ? "no escalation prompts" : "sandbox refusals and user input"}`,
        `Model  ${codex.modelProvider}/${codex.model}`,
      ] : []),
      ...(this.#output ? ["", `${name} output`, this.#output] : []),
    ].join("\n");
  }

  #handoffBody(detail: Dispatch): string {
    const handoff = this.#handoff;
    const sourceName = harnessName(detail.harness);
    const recipient = this.#handoffRecipient(detail);
    const lines = [`Hand ${sourceName}'s worktree to ${recipient}`, `Worktree  ${detail.target.worktree}`, `${sourceName} dispatch  ${detail.id}`, ""];
    if (this.#handoffField) return [...lines, this.#handoffField === "scope" ? `Approved writable ${recipient} scope` : `Approved ${recipient} role`].join("\n");
    if (!handoff) return lines.join("\n");
    const { target, state, stopRequested, brief, diagnostic, recovery, dispatchId } = handoff;
    const progress = state === "waiting" && detail.state === "running"
      ? stopRequested ? `Waiting for ${sourceName} and its tools to stop` : `Waiting for the current ${sourceName} turn to finish`
      : diagnostic ?? state;
    return [...lines, `Recipient  ${recipient} · ${target.role} · ${target.scope}`, `Handoff  ${progress}`,
      ...(dispatchId ? [`${recipient} dispatch  ${dispatchId}`] : []), ...(recovery ? [recovery] : []),
      ...(this.#confirmStop ? ["", `Stop the active ${sourceName} turn and wait for its tools to exit?`] : []),
      ...(brief ? ["", "Handoff brief", brief.summary.goal, ...brief.summary.decisions, ...brief.summary.checks,
        ...brief.summary.openQuestions, brief.summary.nextStep, `Brief digest  ${brief.digest}`] : []),
    ].join("\n");
  }

  #handoffRecipient(detail: Dispatch): string {
    return harnessName(detail.harness === "codex" ? "pi" : "codex");
  }

  help(): string {
    if (this.#notice) return this.#notice;
    if (this.#busy) return "Contacting the Lounge daemon…";
    if (this.#native) return this.#native.help();
    if (this.#handoffOpen) {
      if (this.#handoffField) return "Enter Continue · Esc Cancel";
      if (this.#confirmStop) return "Enter Confirm stop · Esc Keep waiting";
      const handoff = this.#handoff;
      if (handoff?.state === "cancelled") return "n New handoff · Esc Dispatch";
      if (handoff?.state === "transferred") {
        return handoff.canRetryTarget ? "t Retry target dispatch · Esc Dispatch" : "Esc Dispatch";
      }
      return [this.#detail?.state === "running" ? handoff?.stopRequested ? "" : `s Stop ${harnessName(this.#detail.harness)} turn` : "p Preview handoff",
        handoff?.sourceId === handoff?.writerId ? "x Cancel handoff" : "", "Esc Dispatch"].filter(Boolean).join(" · ");
    }
    if (this.#continuing) return "Enter Continue with new input · Esc Cancel";
    if (this.#choosingTools) return "Enter Preview dispatch · Esc Instructions";
    if (this.#field >= 0) return "Enter Continue · Esc Cancel";
    if (this.#detail?.state === "pending") return "F8 Approve · F9 Deny · PgUp/PgDn Review · Esc Dispatches";
    if (this.#history) return [
      "h Latest history", this.#detail ? `w ${this.#handoffRecipient(this.#detail)} handoff` : "", this.#history.nextCursor ? "o Older" : "", this.#history.continueBlocked ? "" : "r Continue",
      this.#nativeRequests.length ? "a Review native requests" : "",
      "PgUp/PgDn Scroll", "Esc Dispatch",
    ].filter(Boolean).join(" · ");
    if (this.#detail) return [
      this.#nativeRequests.length ? "a Review native requests" : "",
      this.#detail.receipt?.runId ? "h History" : "",
      this.#detail.receipt?.runId ? `w ${this.#handoffRecipient(this.#detail)} handoff` : "",
      this.#detail.receipt?.runId && this.#detail.state !== "running" ? "r Continue" : "",
      "PgUp/PgDn Scroll", "End Latest output", "Esc Dispatches",
    ].filter(Boolean).join(" · ");
    return "n New Pi dispatch · c New Codex dispatch · ↑/↓ Choose · Enter Review · Esc Return";
  }
}
