import { randomUUID } from "node:crypto";
import { Input, matchesKey } from "@earendil-works/pi-tui";
import { NativeRequestPanel } from "./codex/native-request-panel.ts";
import { harnessName } from "./dispatch-protocol.ts";
import type { NativeRequest } from "./codex/native-request-types.ts";
import { call } from "./task-rpc.ts";
import { ModelPicker } from "./model-panel.ts";
import type { Dispatch, DispatchHandoff, DispatchHistory } from "./dispatch-protocol.ts";
import type { SessionLocator, Task } from "./task-protocol.ts";
import type { ToolReference, ToolVersion } from "./task-tool-protocol.ts";
import {
  renderCard, renderKeyValueRows, renderNoticeBanner, renderSectionHeading,
  renderSelectableList, translateState,
} from "./ui-components.ts";
import { ui } from "./ui-theme.ts";

const fields = [
  { name: "scope", label: "已批准的范围" },
  { name: "role", label: "已批准的角色" },
  { name: "ref", label: "Git 起点" },
  { name: "instructions", label: "指令" },
] as const;

type RenderPanel = (scroll?: "top") => void;

function dispatchStatus(state: Dispatch["state"]): string {
  const labels: Record<Dispatch["state"], string> = {
    pending: "待审批", denied: "已拒绝", stale: "已过期", running: "运行中", complete: "已完成",
    blocked: "受阻", failed: "失败", interrupted: "已中断", unknown: "状态未知",
  };
  return labels[state];
}

export class DispatchPanel {
  readonly #socket: string;
  #task: Task;
  #onlyProject: boolean;
  readonly #readOnly: boolean;
  readonly #render: RenderPanel;
  readonly #openTerminal?: (id: string) => void;
  readonly #onTaskUpdate?: (task: Task) => void;
  readonly #input = new Input({ prompt: "› " });
  #dispatches: Dispatch[] = [];
  #detail?: Dispatch;
  #openedDirectly = false;
  #executionMode: "auto" | "worktree" = "auto";
  #continueBlocked?: string;
  #history?: DispatchHistory;
  #handoff?: DispatchHandoff;
  #handoffOpen = false;
  #handoffField?: "scope" | "role";
  #handoffScope = "";
  #terminalHandoff = false;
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
  #model?: string;
  #modelPicker?: ModelPicker;
  #modelDiagnostic?: string;
  #values = { scope: "", role: "minimal-coding", ref: "HEAD", instructions: "" };
  #toolChoices: ToolVersion[] = [];
  #choosingTools = false;
  #busy = false;
  #notice = "";

  constructor(socket: string, task: Task, render: RenderPanel, onlyProject = false, readOnly = false,
    openTerminal?: (id: string) => void, onTaskUpdate?: (task: Task) => void) {
    this.#socket = socket;
    this.#task = task;
    this.#onlyProject = onlyProject;
    this.#readOnly = readOnly;
    this.#openTerminal = openTerminal;
    this.#onTaskUpdate = onTaskUpdate;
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

  async #operate(action: () => Promise<void>, scroll?: "top"): Promise<void> {
    if (this.#busy) return;
    this.#busy = true;
    this.#notice = "";
    try {
      await action();
    } catch (error) {
      this.#notice = error instanceof Error ? error.message : "派遣操作失败";
    } finally {
      this.#busy = false;
      this.#render(scroll);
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
    if (dispatch.state === "running") {
      this.#continueBlocked = "派遣仍在运行中，停笔并结算后才可续聊";
    } else if (dispatch.receipt?.runId) {
      try {
        const probe = await call(this.#socket, "dispatch.history", params);
        this.#continueBlocked = probe.continueBlocked;
      } catch {
        this.#continueBlocked = undefined;
      }
    } else {
      this.#continueBlocked = undefined;
    }
  }

  async open(dispatchId: string, direct = false): Promise<void> {
    const selected = this.#dispatches.find(({ id }) => id === dispatchId);
    if (!selected) throw new Error("找不到该项目的派遣，请刷新项目树");
    this.#openedDirectly = direct;
    await this.#choose(selected);
  }

  async openNativeRequest(locator: SessionLocator): Promise<void> {
    if (!locator.dispatchId || !locator.runId || !locator.codexThreadId || !locator.nativeRequestId
        || locator.sessionId !== locator.codexThreadId) throw new Error("提醒缺少可核对的 Codex 请求身份");
    await this.open(locator.dispatchId);
    const detail = this.#detail;
    const matches = this.#nativeRequests.some((request) => request.state === "pending" && request.id === locator.nativeRequestId
      && request.dispatchId === locator.dispatchId && request.runId === locator.runId && request.threadId === locator.codexThreadId
      && request.connectionId === detail?.codex?.connectionId && request.turnId === detail?.codex?.turnId);
    if (!detail || detail.state !== "running" || detail.taskId !== locator.taskId || detail.receipt?.runId !== locator.runId
        || detail.target.project.id !== locator.repositoryId || detail.codex?.threadId !== locator.codexThreadId || !matches) {
      throw new Error("无法定位待处理的 Codex 请求，请刷新提醒后重试");
    }
    this.#openNative(detail, locator.nativeRequestId);
  }

  async #choose(selected: Dispatch, render = true): Promise<void> {
    await this.#readDetail(selected, "open");
    this.#history = undefined;
    if (render) this.#render("top");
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
      let result = await call(this.#socket, "dispatch.handoff-request", {
        id: this.#task.id, dispatch: detail.id, scope: this.#handoffScope, role: value.trim(), terminal: this.#terminalHandoff,
      });
      this.#handoffField = undefined;
      if (detail.state !== "running" && result.handoff?.state === "waiting") {
        result = await call(this.#socket, "dispatch.handoff-preview", { id: this.#task.id, dispatch: detail.id });
        if (result.handoff?.state === "review" && result.dispatch) {
          this.#handoffOpen = false;
          await this.#choose(result.dispatch);
          return;
        }
      }
      this.#handoff = result.handoff;
      this.#render("top");
    });
  }

  #openHandoff(terminal = this.#handoff?.target.terminal ?? false): void {
    this.#handoffOpen = true;
    this.#confirmStop = false;
    if (!this.#handoff || this.#handoff.state === "cancelled") {
      this.#terminalHandoff = terminal;
      this.#handoffField = "scope";
      this.#input.setValue(terminal ? this.#detail?.authority.scope ?? "" : "");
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
    const handoff = this.#handoff;
    const confirmTerminal = handoff?.target.terminal && handoff.terminalReview
      && ["review", "transferred"].includes(handoff.state) && matchesKey(data, "enter");
    if (confirmTerminal && this.#detail) {
      const { id: dispatch } = this.#detail;
      const digest = handoff.terminalReview!.digest;
      void this.#operate(async () => {
        try {
          const result = await call(this.#socket, "dispatch.handoff-confirm", { id: this.#task.id, dispatch, digest });
          this.#handoff = result.handoff;
          if (result.terminal?.status === "running") this.#openTerminal?.(result.terminal.id);
        } finally {
          await this.refresh();
        }
      }, "top");
      return;
    }
    if (data === "o" && this.#detail?.state === "running" && this.#handoff?.state === "waiting") {
      const dispatch = this.#detail.id;
      this.#confirmStop = false;
      void this.#operate(async () => {
        if (!this.#handoff?.stopRequested) {
          const stopped = await call(this.#socket, "dispatch.handoff-stop", { id: this.#task.id, dispatch });
          this.#handoff = stopped.handoff;
          this.#render("top");
        }
        for (let attempt = 0; attempt < 55; attempt++) {
          const current = await call(this.#socket, "dispatch.show", { id: this.#task.id, dispatch });
          this.#detail = current.dispatch;
          if (current.dispatch.state !== "running") break;
          await new Promise((resolve) => setTimeout(resolve, 150));
        }
        const preview = await call(this.#socket, "dispatch.handoff-preview", { id: this.#task.id, dispatch });
        if (preview.handoff?.state === "review" && preview.dispatch) {
          this.#handoffOpen = false;
          await this.#choose(preview.dispatch);
        } else {
          this.#handoff = preview.handoff;
          this.#render("top");
        }
      });
      return;
    }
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
        await this.#choose(result.dispatch, false);
      } else {
        this.#handoff = result.handoff;
      }
    }, "top");
  }

  #openNative(detail: Dispatch, requestId?: string): void {
    this.#native = new NativeRequestPanel(this.#readOnly ? undefined : (request, answer) => void this.#operate(async () => {
      try {
        await call(this.#socket, "codex.answer", { id: this.#task.id, dispatch: detail.id, request, answer });
      } finally {
        await this.refresh();
      }
    }));
    this.#native.update(this.#nativeRequests);
    if (requestId) this.#native.focus(requestId);
    this.#render("top");
  }

  async #readHistory(older = false): Promise<void> {
    const dispatch = this.#detail!;
    const cursor = older ? this.#history?.nextCursor : undefined;
    if (older && !cursor) return;
    const page = await call(this.#socket, "dispatch.history", { id: this.#task.id, dispatch: dispatch.id, cursor });
    this.#history = { ...page, continueBlocked: older ? this.#history?.continueBlocked : page.continueBlocked };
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
      this.#notice = `请输入${field.label}`;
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
        if (!reference) throw new Error("请用 TOOL_ID@REVISION 指定工具版本");
        return { toolId: reference[1]!, revision: Number(reference[2]) };
      }) : [];
      await this.#propose(references);
    });
  }

  async #propose(toolRevisions?: ToolReference[]): Promise<void> {
    const hasConcurrent = this.#dispatches.some((d) =>
      d.target.project.id === this.#task.project.id && ["pending", "running"].includes(d.state));
    const executionMode = this.#executionMode === "worktree" || hasConcurrent ? "worktree" : "in-place";
    const { dispatch } = await call(this.#socket, "dispatch.propose", {
      id: this.#task.id, project: this.#task.project.id, harness: this.#harness,
      ...this.#values, toolRevisions, model: this.#model, executionMode,
    });
    this.#choosingTools = false;
    this.#field = -1;
    await this.#choose(dispatch);
  }

  handleInput(data: string): boolean {
    const lower = data.length === 1 ? data.toLowerCase() : "";
    if (this.#readOnly && !["h", "o", "j", "k", "f"].includes(lower)
      && !(["escape", "enter", "up", "down"] as const).some((key) => matchesKey(data, key))) return true;
    if (this.#native) {
      if (this.#busy) return true;
      const navigation = this.#native.handleInput(data);
      if (navigation === "close") this.#native = undefined;
      if (navigation) this.#render("top");
      return true;
    }
    if (this.#modelPicker) {
      if (this.#busy) return true;
      const action = this.#modelPicker.input(data);
      if (action) {
        if (action === "select") this.#model = this.#modelPicker.selected?.id || undefined;
        this.#modelPicker = undefined;
        this.#notice = "";
      }
      this.#render("top");
      return true;
    }
    if (this.#field >= 0 && matchesKey(data, "ctrl+w")) {
      this.#executionMode = this.#executionMode === "auto" ? "worktree" : "auto";
      this.#render("top");
      return true;
    }
    if (this.#field >= 0 && matchesKey(data, "ctrl+l")) {
      this.#modelDiagnostic = undefined;
      this.#modelPicker = new ModelPicker([{ id: "", label: "" }], this.#model);
      void this.#operate(async () => {
        const catalog = await call(this.#socket, "model.catalog", { harness: this.#harness, managed: true });
        this.#modelDiagnostic = catalog.diagnostic;
        this.#modelPicker = new ModelPicker([{ id: "", label: "" }, ...catalog.models], this.#model);
      }, "top");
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
      else if (this.#detail) {
        if (this.#openedDirectly) return false;
        this.#detail = undefined;
      } else return false;
      this.#render("top");
      void this.#operate(() => this.refresh());
      return true;
    }
    if (this.#handoffOpen) this.#handleHandoff(lower || data);
    else if (this.editing) {
      this.#input.handleInput(data);
    } else if (this.#detail) {
      const choice = lower === "a" && this.#detail.state === "pending" ? "approve" : lower === "x" ? "deny" : undefined;
      const detail = this.#detail;
      if (!choice && lower === "a" && this.#nativeRequests.length > 0 && !this.#busy) {
        this.#openNative(detail);
      } else if (["w", "t"].includes(lower) && detail.receipt?.runId) {
        this.#openHandoff(lower === "t");
      } else if (lower === "h" && detail.receipt?.runId) {
        void this.#operate(() => this.#readHistory(), "top");
      } else if (lower === "o" && this.#history?.nextCursor) {
        void this.#operate(() => this.#readHistory(true), "top");
      } else if ((lower === "r" || (matchesKey(data, "enter") && !this.#nativeRequests.length))
          && detail.receipt?.runId && detail.state !== "running") {
        void this.#operate(async () => {
          await this.#readHistory();
          this.#continueBlocked = this.#history?.continueBlocked;
          if (this.#history?.continueBlocked) return;
          this.#continuing = true;
          this.#input.setValue("");
        }, "top");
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
    } else if (lower === "b") {
      if (this.#task.autoApproveSandbox) {
        void this.#operate(async () => {
          const { task } = await call(this.#socket, "task.auto-approve", { id: this.#task.id, enabled: false });
          this.#task = { ...this.#task, ...task };
          this.#onTaskUpdate?.(this.#task);
        }, "top");
      } else {
        this.#notice = "根据 ADR-0004，每次派遣必须逐项人工批准";
        this.#render("top");
      }
    } else if (lower === "f") {
      this.#onlyProject = !this.#onlyProject;
      void this.#operate(() => this.refresh(), "top");
    } else if (lower === "n" || lower === "c") {
      this.#harness = lower === "c" ? "codex" : "pi";
      this.#model = undefined;
      this.#executionMode = "auto";
      this.#values = { scope: "", role: "minimal-coding", ref: "HEAD", instructions: "" };
      this.#field = 0;
      this.#input.setValue("");
      this.#render("top");
    } else if (matchesKey(data, "up") || matchesKey(data, "down") || lower === "j" || lower === "k") {
      const up = matchesKey(data, "up") || lower === "k";
      const offset = up ? -1 : 1;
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
    if (this.#modelPicker) return this.#modelPicker.editor(width);
    return this.#native?.editor(width) ?? (this.editing ? this.#input.render(width) : []);
  }

  invalidate(): void {
    this.#input.invalidate();
    this.#native?.invalidate();
  }

  renderLines(width: number): string[] {
    const inner = Math.max(20, width - 6);
    if (this.#modelPicker) {
      return [
        ...renderSectionHeading(`选择 ${harnessName(this.#harness)} 原生模型`, undefined, width),
        "",
        ...(this.#modelDiagnostic ? [...renderNoticeBanner(this.#modelDiagnostic, "warn", width), ""] : []),
        ...renderCard({
          title: "可用模型列表",
          width,
          lines: this.#modelPicker.renderLines(inner),
        }),
      ];
    }
    if (this.#choosingTools) {
      return [
        ...renderSectionHeading("发起 Pi 派遣 · 共享任务工具", this.#task.project.id, width),
        "",
        ...renderCard({
          title: "可用任务工具版本",
          width,
          lines: [
            ...(this.#toolChoices.length
              ? this.#toolChoices.map(({ name, toolId, revision }) => `  ${ui.title(name)}  ${ui.muted(`${toolId}@${revision}`)}`)
              : [ui.muted("暂无可用共享工具")]),
            "",
            ui.dim("在下方用逗号分隔 TOOL_ID@REVISION，或直接回车留空跳过。"),
          ],
        }),
      ];
    }
    const field = fields[this.#field];
    if (field) {
      const name = this.#harness === "codex" ? "Codex" : "Pi";
      const label = field.name === "scope" ? `已批准范围` : field.name === "instructions" ? `${name} 指令` : field.label;
      const modeText = this.#executionMode === "worktree" ? "独立工作树" : "自动模式";
      return [
        ...renderSectionHeading(`发起 ${name} 派遣`, this.#task.project.id, width),
        "",
        ...renderCard({
          title: "派遣参数",
          tone: "accent",
          width,
          lines: renderKeyValueRows([
            { label: "目标仓库", value: this.#task.project.id },
            { label: "模型", value: this.#model ?? "CLI 默认" },
            { label: "执行方式", value: modeText },
            { label: "当前填写", value: field.name === "scope" ? `已批准 ${name} 范围` : label, tone: "accent" },
          ], inner),
        }),
      ];
    }
    const detail = this.#detail;
    if (!detail) {
      const scopeLabel = this.#onlyProject ? this.#task.project.id : "全部仓库";
      const autoLabel = this.#task.autoApproveSandbox ? "逐项审批(清理遗留)" : "逐项审批";
      const lines: string[] = [
        ...renderSectionHeading("任务后台派遣", `${scopeLabel} · ${autoLabel}`, width),
        "",
      ];
      if (!this.#dispatches.length) {
        lines.push(...renderCard({
          title: "暂无派遣请求",
          width,
          lines: ["按 n 发起 Pi 派遣，按 c 发起 Codex 派遣；也可按 f 切换范围，b 开关自动批准。"],
        }));
        return lines;
      }
      lines.push(...renderSelectableList(
        this.#dispatches.map((dispatch) => {
          const awaiting = this.#awaitingNative.get(dispatch.id);
          const stateText = awaiting ? `${awaiting} 条原生请求待答复` : dispatchStatus(dispatch.state);
          const st = translateState(awaiting ? "pending" : dispatch.state);
          return {
            title: `${dispatch.target.project.id} · ${dispatch.instructions.split("\n")[0]}`,
            subtitle: `${harnessName(dispatch.harness)} · ${(dispatch.receipt?.runId ?? dispatch.id).slice(0, 12)}`,
            badge: stateText,
            badgeTone: st.tone,
            active: dispatch.state === "running" || dispatch.state === "pending",
          };
        }),
        this.#selection,
        width,
        10,
      ));
      return lines;
    }

    if (this.#native) return this.#native.body(detail).split("\n");
    if (this.#handoffOpen) return this.#handoffBody(detail).split("\n");
    const { target, authority, receipt, codex } = detail;
    const shares = detail.toolRevisions ?? [];
    const nativeTools = detail.tools.filter((name) => !shares.some(({ agentName }) => agentName === name));
    const nativePending = this.#nativeRequests.filter(({ state }) => state === "pending").length;
    const name = detail.harness === "codex" ? "Codex" : "Pi";
    const st = translateState(detail.state);

    if (this.#history) {
      const { entries, diagnostic, continueBlocked } = this.#history;
      return [
        ...renderSectionHeading(`${name} 会话历史`, `${target.project.id} · ${dispatchStatus(detail.state)}`, width),
        "",
        ...renderCard({
          title: "会话上下文",
          badgeText: st.label,
          badgeTone: st.tone,
          width,
          lines: [
            ...renderKeyValueRows([
              { label: "任务 / 派遣", value: `${detail.taskId.slice(0, 12)} / ${detail.id.slice(0, 12)}` },
              { label: "工作树 / 角色", value: `${target.worktree} · ${detail.role}` },
              ...(codex ? [{ label: "Codex 线程/会话", value: `${codex.threadId} · ${codex.sessionId}` }] : []),
              ...(detail.pi ? [{ label: "Pi 会话", value: detail.pi.sessionId }] : []),
              ...(continueBlocked ? [{ label: "续聊受阻", value: continueBlocked, tone: "warn" as const }] : []),
              ...(this.#continuing ? [{ label: "续聊就绪", value: `请在下方输入发送给 ${name} 的后续指令`, tone: "accent" as const }] : []),
            ], inner),
            ...(detail.diagnostic ? ["", ui.warn(detail.diagnostic)] : []),
            ...(diagnostic ? ["", ui.warn(diagnostic)] : []),
          ],
        }),
        "",
        ...entries.flatMap(({ status, text }) => [
          ...(status ? [ui.muted(`  ${status}`)] : []),
          ...renderCard({ width, lines: [text.trimEnd() || "空消息"] }),
          "",
        ]),
      ];
    }

    const continueNote = this.#continuing
      ? `续聊输入框已就绪：请在下方输入发送给 ${name} 的后续指令`
      : this.#continueBlocked
        ? `续聊受阻：${this.#continueBlocked}`
        : detail.receipt?.runId && !this.#readOnly
          ? `续聊就绪：按 r 或 Enter 向 ${name} 发送后续消息`
          : undefined;
    const lines: string[] = [
      ...renderSectionHeading(`${name} 派遣详情`, target.project.id, width),
      "",
    ];
    if (detail.state === "pending") {
      lines.push(...renderNoticeBanner("Lounge 派遣审批：按 a 批准启动，按 x 拒绝。", "warn", width), "");
    }
    if (this.#nativeRequests.length) {
      lines.push(...renderNoticeBanner(`Codex 原生请求：${nativePending} 条待答复 · a 审阅`, "warn", width), "");
    }
    lines.push(...renderCard({
      title: `${name} · ${target.project.id}`,
      badgeText: st.label,
      badgeTone: st.tone,
      tone: detail.state === "pending" || detail.state === "running" ? "accent" : "dim",
      width,
      lines: renderKeyValueRows([
        { label: "仓库与路径", value: `${target.project.id} · ${target.project.path}` },
        { label: "起点与工作树", value: `${target.resolvedRef || target.ref} · ${target.worktree}` },
        { label: "角色与预设", value: `${detail.role} · ${authority.preset.id} (${authority.preset.revision.slice(0, 12)})` },
        { label: "授权范围", value: `${authority.scope} · ${authority.grant}` },
        { label: "操作与工具", value: `${authority.operations.join(", ")} · ${nativeTools.join(", ") || "默认"}` },
        ...(detail.effectiveEnv ? [{
          label: "有效环境",
          value: `skills=${detail.effectiveEnv.loadedSkills.length}/${detail.effectiveEnv.declaredSkills.length} · tools=${detail.effectiveEnv.enforcement.tools} · blocked=${detail.effectiveEnv.blocked.length}`,
          tone: "muted" as const,
        }] : []),
        ...(detail.retryOf ? [{ label: "替代派遣", value: detail.retryOf }] : []),
        ...shares.flatMap(({ name: toolName, toolId, revision, sourceHash }) => [
          { label: "共享任务工具", value: `${toolName} @${revision}`, tone: "info" as const },
          { label: "工具版本", value: `${toolId}@${revision}` },
          { label: "工具源码", value: sourceHash, tone: "muted" as const },
        ]),
        ...(detail.pi ? [{ label: "Pi 模型/会话", value: `${detail.pi.provider}/${detail.pi.model} · ${detail.pi.sessionId}` }] : []),
        ...(codex ? [
          { label: "Codex 模型", value: `${codex.modelProvider}/${codex.model}` },
          { label: "Codex 线程", value: codex.threadId },
          { label: "原生权限", value: `${codex.sandbox} · ${codex.approvalPolicy === "never" ? "全自动沙盒" : "等待用户"}` },
        ] : [!detail.pi ? { label: "模型", value: detail.model ?? "CLI 原生默认" } : undefined]),
        ...(detail.diagnostic ? [{ label: "诊断提示", value: detail.diagnostic, tone: "warn" as const }] : []),
        ...(receipt ? [{ label: "回执 ID", value: receipt.id, tone: "muted" as const }] : []),
        ...(receipt?.runId ? [{ label: "运行 ID", value: receipt.runId, tone: "muted" as const }] : []),
      ].filter((item): item is NonNullable<typeof item> => Boolean(item)), inner),
    }), "");

    lines.push(...renderCard({
      title: detail.handoffId ? "交接摘要" : "派遣指令",
      width,
      lines: [detail.instructions, "", ui.dim(`摘要指纹 ${detail.digest.slice(0, 16)}`)],
    }));

    if (continueNote) lines.push("", ...renderNoticeBanner(continueNote, "info", width));
    if (this.#output) lines.push("", ...renderCard({ title: `${name} 输出`, width, lines: [this.#output] }));
    return lines;
  }

  body(width = 88): string {
    return this.renderLines(width).join("\n");
  }

  #handoffBody(detail: Dispatch): string {
    const handoff = this.#handoff;
    const sourceName = harnessName(detail.harness);
    const recipient = this.#handoffRecipient(detail);
    const lines = [`将 ${sourceName} 的工作树交给 ${recipient}`, `工作树  ${detail.target.worktree}`, `${sourceName} 派遣  ${detail.id}`, ""];
    if (this.#handoffField) return [...lines, this.#handoffField === "scope" ? `${recipient} 已获写权限的范围` : `${recipient} 已获批准的角色`].join("\n");
    if (!handoff) return lines.join("\n");
    const { target, state, stopRequested, brief, diagnostic, recovery, dispatchId, terminalReview } = handoff;
    const progress = state === "waiting" && detail.state === "running"
      ? stopRequested ? `等待 ${sourceName} 和工具停止` : `等待 ${sourceName} 当前回合结束`
      : diagnostic ?? { waiting: "等待中", review: "待审阅", blocked: "受阻", transferred: "已交接", cancelled: "已取消" }[state];
    return [...lines, `接手方  ${recipient} · ${target.role} · ${target.scope}`, `交接  ${progress}`,
      ...(dispatchId ? [`${recipient} 派遣  ${dispatchId}`] : []), ...(recovery ? [recovery] : []),
      ...(this.#confirmStop ? ["", `停止 ${sourceName} 当前回合并等待工具退出？`] : []),
      ...(brief ? ["", "交接摘要", brief.summary.goal, ...brief.summary.decisions, ...brief.summary.checks,
        ...brief.summary.openQuestions, brief.summary.nextStep, `交接摘要指纹  ${brief.digest}`] : []),
      ...(terminalReview ? ["", "受管终端启动审阅", `权限  ${terminalReview.operations.join(", ")}`,
        `预设  ${terminalReview.preset.id}@${terminalReview.preset.revision}`, `原生状态  ${terminalReview.nativeState}`,
        `模型  ${terminalReview.model ?? "原生默认"}`, `启动摘要  ${terminalReview.digest}`] : []),
    ].join("\n");
  }

  #handoffRecipient(detail: Dispatch): string {
    if (this.#handoff?.target.terminal || (this.#handoffField && this.#terminalHandoff)) return `受管 ${harnessName(detail.harness)} 终端`;
    return harnessName(detail.harness === "codex" ? "pi" : "codex");
  }

  help(): string {
    if (this.#notice) return this.#notice;
    if (this.#busy) return "正在联系 Lounge 服务…";
    if (this.#readOnly) return "只读 · ↑↓ 选择 · Enter 查看 · H 历史 · O 更早历史 · Esc 返回";
    if (this.#modelPicker) return "↑↓ 选择 · / 筛选 · Enter 使用 · Esc 返回";
    if (this.#native) return this.#native.help();
    if (this.#handoffOpen) {
      if (this.#handoffField) return "Enter 继续 · Esc 取消";
      if (this.#confirmStop) return "Enter 确认停止 · Esc 继续等待";
      const handoff = this.#handoff;
      if (handoff?.state === "cancelled") return "n 新建交接 · Esc 派遣详情";
      if (handoff?.state === "transferred") {
        if (handoff.target.terminal) {
          if (handoff.terminalLaunch === "review") return "Enter 确认重新启动 · Esc 派遣详情";
          if (handoff.terminalLaunch === "failed") return "Enter 重试启动 · p 重新审阅 · Esc 派遣详情";
          return "Enter 打开接手终端 · Esc 派遣详情";
        }
        return handoff.canRetryTarget ? "t 重试接手方派遣 · Esc 派遣详情" : "Esc 派遣详情";
      }
      return [handoff?.state === "review" && handoff.target.terminal ? "Enter 确认接手" : "",
        this.#detail?.state === "running"
          ? `${handoff?.stopRequested ? "" : `o 一键停笔并预览 · s 停止 ${harnessName(this.#detail.harness)} 回合`}`
          : "p 预览交接",
        handoff?.sourceId === handoff?.writerId ? "x 取消交接" : "", "Esc 派遣详情"].filter(Boolean).join(" · ");
    }
    if (this.#continuing) return `发送续作消息给 ${harnessName(this.#detail?.harness ?? this.#harness)} · Enter 发送 · Esc 取消`;
    if (this.#choosingTools) return "Ctrl+L 模型 · Enter 预览派遣 · Esc 返回指令";
    if (this.#field >= 0) return "Ctrl+L 模型 · Ctrl+W 原地/工作树 · Enter 继续 · Esc 取消";
    if (this.#detail?.state === "pending") return "a 批准 · x 拒绝 · PgUp/PgDn 滚动 · Esc 派遣列表";
    if (this.#history) return [
      "h 最新历史", this.#detail ? `w 交接给 ${this.#handoffRecipient(this.#detail)}` : "", this.#history.nextCursor ? "o 更早历史" : "", this.#history.continueBlocked ? "" : "r 继续",
      this.#detail ? "t 接手到终端" : "",
      this.#nativeRequests.length ? "a 审阅原生请求" : "",
      "PgUp/PgDn 滚动", "Esc 派遣详情",
    ].filter(Boolean).join(" · ");
    if (this.#detail) return [
      this.#nativeRequests.length ? "a 审阅原生请求" : "",
      this.#detail.receipt?.runId ? "h 历史" : "",
      this.#detail.receipt?.runId ? `w 交接给 ${this.#handoffRecipient(this.#detail)}` : "",
      this.#detail.receipt?.runId ? "t 接手到终端" : "",
      this.#detail.receipt?.runId && this.#detail.state !== "running" && !this.#continueBlocked ? "r/Enter 续聊" : "",
      "PgUp/PgDn 滚动", "End 最新输出", this.#openedDirectly ? "Esc 返回对话" : "Esc 派遣列表",
    ].filter(Boolean).join(" · ");
    return `n 新建 Pi 派遣 · c 新建 Codex 派遣 · Enter 审阅 · b/f 切状态 · Esc`;
  }
}
