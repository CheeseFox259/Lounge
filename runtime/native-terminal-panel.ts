import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { Input, matchesKey } from "@earendil-works/pi-tui";
import type { ModelCatalog } from "./model-protocol.ts";
import { call } from "./task-rpc.ts";
import {
  renderCard, renderKeyValueRows, renderNoticeBanner, renderSectionHeading,
  renderSelectableList, translateState,
} from "./ui-components.ts";
import { ui } from "./ui-theme.ts";

const exec = promisify(execFile);
const HARNESSES = ["pi", "codex", "claude", "kimi"] as const;
type Harness = (typeof HARNESSES)[number];
const labels: Record<Harness, string> = { pi: "Pi", codex: "Codex", claude: "Claude Code", kimi: "Kimi Code" };
const status: Record<NativeTerminal["status"], string> = {
  running: "运行中", exited: "已退出", failed: "异常退出", stopped: "已停止",
};

export type ManagedTerminalScope = { task: string; role?: string; harness: string };
export type NativeTerminal = {
  id: string; project: string | null; harness: Harness; status: "running" | "exited" | "failed" | "stopped";
  cwd: string; taskId?: string; scope?: string; nativeState?: string; resumeCommand?: string; canResume?: boolean;
};
type TerminalReview = {
  digest: string; task: string; role: string; operations: string[]; preset: { id: string; revision: string };
  cwd: string; harness: Harness; nativeState: string; model?: string; prompt?: string;
};

export function nativeTerminalLabel(terminal: NativeTerminal): string {
  const resume = terminal.canResume && terminal.status !== "running" ? " · 可续作" : "";
  return `${labels[terminal.harness]} · ${status[terminal.status]}${resume} · ${terminal.id.slice(0, 8)}`;
}

export async function fetchTerminalCatalog(
  command: readonly string[],
  project?: string,
  launchers = false,
  options: { workspace?: boolean; scope?: string; taskId?: string } = {},
): Promise<{ terminals: NativeTerminal[]; harnesses: Harness[] }> {
  const [program, ...prefix] = command;
  const args = [
    ...prefix, "task", "terminal-list",
    ...(options.workspace && !project ? ["--workspace"] : []),
    ...(project ? [`--project=${project}`] : []),
    ...(options.scope ? [`--scope=${options.scope}`] : []),
    ...(options.taskId ? [`--task-id=${options.taskId}`] : []),
    ...(launchers ? ["--launchers"] : []),
    "--json",
  ];
  const output = await exec(program!, args, { timeout: 15_000, maxBuffer: 2 * 1024 * 1024 });
  const parsed = JSON.parse(output.stdout) as { facts: { terminals: NativeTerminal[]; launchers?: string[] } };
  return {
    terminals: parsed.facts.terminals,
    harnesses: (parsed.facts.launchers ?? []).filter((value): value is Harness => (HARNESSES as readonly string[]).includes(value)),
  };
}

export async function listWorkspaceTerminals(command: readonly string[], project?: string): Promise<NativeTerminal[]> {
  return (await fetchTerminalCatalog(command, project, false, { workspace: !project })).terminals;
}

export class NativeTerminalPanel {
  readonly #socket: string;
  readonly #command: readonly string[];
  readonly #project?: string;
  readonly #changed: () => void;
  readonly #open: (id: string) => void;
  readonly #prompt = new Input({ prompt: "起始指令 › " });
  #terminals: NativeTerminal[] = [];
  #harnesses: Harness[] = [];
  #selection = 0;
  #selectedTerminalAction?: { terminal: NativeTerminal; cursor: number };
  #harness?: Harness;
  #review?: TerminalReview;
  #confirmation?: TerminalReview;
  #scope?: ManagedTerminalScope;
  #task?: string;
  #catalog?: ModelCatalog;
  #model = 0;
  #stopping?: string;
  #busy = false;
  #error = "";

  constructor(
    socket: string, command: readonly string[], project: string | undefined, changed: () => void,
    open: (id: string) => void, selected?: string, scope?: ManagedTerminalScope, task?: string,
  ) {
    this.#socket = socket;
    this.#command = command;
    this.#project = project;
    this.#changed = changed;
    this.#open = open;
    this.#scope = scope;
    this.#task = task;
    if (selected) this.#selection = Math.max(0, this.#terminals.findIndex(({ id }) => id === selected));
    this.#prompt.focused = true;
    this.#prompt.onSubmit = () => void (this.#scope ? this.#previewLaunch() : this.#launch());
  }

  get #lastRow(): number { return Math.max(0, this.#terminals.length + this.#harnesses.length - 1); }

  async #request<T>(...args: string[]): Promise<T> {
    const [program, ...prefix] = this.#command;
    const output = await exec(program!, [...prefix, "task", ...args, "--json"], { timeout: 15_000, maxBuffer: 2 * 1024 * 1024 })
      .catch((error: unknown) => {
        if (typeof error === "object" && error && "stdout" in error && typeof error.stdout === "string" && error.stdout.trim()) {
          return { stdout: error.stdout, failed: true };
        }
        throw error;
      });
    const parsed = JSON.parse(output.stdout) as { facts: T; diagnostics: string[] };
    if ("failed" in output) throw new Error(parsed.diagnostics.join("\n") || "沙箱终端操作失败");
    return parsed.facts;
  }

  async #work(run: () => Promise<void>): Promise<void> {
    if (this.#busy) return;
    this.#busy = true;
    this.#error = "";
    this.#changed();
    try { await run(); } catch (error) {
      this.#error = error instanceof Error ? error.message : "无法操作沙箱全自动终端";
    } finally {
      this.#busy = false;
      this.#changed();
    }
  }

  refresh(): Promise<void> {
    return this.#work(async () => {
      const { terminals, harnesses } = await fetchTerminalCatalog(this.#command, this.#project, true, {
        scope: this.#scope?.task,
        taskId: this.#task,
      });
      this.#terminals = terminals;
      this.#harnesses = harnesses;
      this.#selection = Math.min(this.#selection, this.#lastRow);
    });
  }

  #launchOptions(): string[] {
    const model = this.#catalog?.models[this.#model - 1]?.id;
    const prompt = this.#prompt.getValue().trim();
    return [
      ...(this.#project ? [`--project=${this.#project}`] : []),
      ...(this.#task ? [`--task-id=${this.#task}`] : []),
      ...(model ? [`--model=${model}`] : []),
      ...(prompt ? [`--prompt=${prompt}`] : []),
    ];
  }

  async #previewLaunch(): Promise<void> {
    if (!this.#scope || !this.#harness) return;
    const { task } = this.#scope;
    const harness = this.#harness;
    await this.#work(async () => {
      this.#confirmation = (await this.#request<{ review: TerminalReview }>("terminal-preview", harness,
        `--scope=${task}`, ...this.#launchOptions())).review;
    });
  }

  async #launch(): Promise<void> {
    const harness = this.#harness;
    const confirmation = this.#confirmation;
    if (!harness || (this.#scope && !confirmation)) return;
    await this.#work(async () => {
      this.#confirmation = undefined;
      const managed = this.#scope && confirmation ? [`--scope=${this.#scope.task}`, `--review=${confirmation.digest}`] : [];
      const { terminal } = await this.#request<{ terminal: NativeTerminal }>("terminal-start", harness,
        ...managed, ...this.#launchOptions());
      this.#terminals.unshift(terminal);
      this.#selection = 0;
      this.#harness = undefined;
      if (terminal.status === "running") this.#open(terminal.id);
      else this.#error = `原生进程${status[terminal.status]}。请检查 CLI 配置。`;
    });
  }

  async #reviewLaunch(harness: Harness): Promise<void> {
    await this.#work(async () => {
      this.#review = this.#scope ? (await this.#request<{ review: TerminalReview }>("terminal-preview", harness,
        `--scope=${this.#scope.task}`,
        ...(this.#project ? [`--project=${this.#project}`] : []),
        ...(this.#task ? [`--task-id=${this.#task}`] : []))).review : undefined;
      this.#harness = harness;
      this.#model = 0;
      this.#catalog = undefined;
      this.#prompt.setValue("");
    });
  }

  async #resume(terminal: NativeTerminal): Promise<void> {
    await this.#work(async () => {
      const { terminal: next } = await this.#request<{ terminal: NativeTerminal }>("terminal-resume", terminal.id,
        ...(this.#project ? [`--project=${this.#project}`] : []));
      this.#terminals.unshift(next);
      this.#selection = 0;
      if (next.status === "running") this.#open(next.id);
      else this.#error = "未能续作原生历史，请检查原生 CLI。";
    });
  }

  async #stop(identity: string): Promise<void> {
    await this.#work(async () => {
      this.#stopping = undefined;
      const { terminal } = await this.#request<{ terminal: NativeTerminal }>("terminal-stop", identity);
      this.#terminals = this.#terminals.map((entry) => entry.id === identity ? terminal : entry);
    });
  }

  async #remove(identity: string): Promise<void> {
    await this.#work(async () => {
      await this.#request<{ removed: string }>("terminal-remove", identity);
      this.#terminals = this.#terminals.filter((entry) => entry.id !== identity);
      this.#selection = Math.min(this.#selection, this.#lastRow);
    });
  }

  #terminalMenuActions(terminal: NativeTerminal): { id: "open" | "resume" | "stop" | "remove" | "back"; title: string; badge?: string }[] {
    const out: { id: "open" | "resume" | "stop" | "remove" | "back"; title: string; badge?: string }[] = [];
    if (terminal.status === "running") {
      out.push({ id: "open", title: "接回当前运行中的沙箱终端", badge: "进入" });
      out.push({ id: "stop", title: "停止当前运行中的终端" });
    } else {
      if (terminal.canResume) out.push({ id: "resume", title: "从上次退出对话续作 (Resume)", badge: "自动恢复" });
      out.push({ id: "remove", title: "清理该历史终端记录" });
    }
    out.push({ id: "back", title: "返回终端列表" });
    return out;
  }

  handleInput(data: string): boolean {
    if (this.#busy) return true;
    if (this.#stopping) {
      if (matchesKey(data, "escape")) this.#stopping = undefined;
      else if (matchesKey(data, "enter")) void this.#stop(this.#stopping);
    } else if (this.#confirmation) {
      if (matchesKey(data, "escape")) this.#confirmation = undefined;
      else if (matchesKey(data, "enter")) void this.#launch();
    } else if (this.#selectedTerminalAction) {
      const { terminal, cursor } = this.#selectedTerminalAction;
      const items = this.#terminalMenuActions(terminal);
      if (matchesKey(data, "escape")) this.#selectedTerminalAction = undefined;
      else if (matchesKey(data, "up")) this.#selectedTerminalAction.cursor = Math.max(0, cursor - 1);
      else if (matchesKey(data, "down")) this.#selectedTerminalAction.cursor = Math.min(items.length - 1, cursor + 1);
      else if (matchesKey(data, "enter")) {
        const picked = items[cursor];
        this.#selectedTerminalAction = undefined;
        if (picked?.id === "open") this.#open(terminal.id);
        else if (picked?.id === "resume") void this.#resume(terminal);
        else if (picked?.id === "stop") this.#stopping = terminal.id;
        else if (picked?.id === "remove") void this.#remove(terminal.id);
      }
    } else if (matchesKey(data, "escape")) {
      if (!this.#harness) return false;
      this.#harness = undefined;
      this.#error = "";
    } else if (this.#harness) {
      const harness = this.#harness;
      if (matchesKey(data, "ctrl+l")) {
        void this.#work(async () => {
          this.#catalog = await call(this.#socket, "model.catalog", { harness, ...(this.#scope && { managed: true }) });
          this.#model = 0;
        });
      } else if (matchesKey(data, "up") || matchesKey(data, "down")) {
        this.#model = Math.max(0, Math.min(this.#catalog?.models.length ?? 0,
          this.#model + (matchesKey(data, "up") ? -1 : 1)));
      } else if (harness !== "kimi") this.#prompt.handleInput(data);
      else if (matchesKey(data, "enter")) void this.#launch();
    } else if (matchesKey(data, "up") || matchesKey(data, "down")) {
      this.#selection = Math.max(0, Math.min(this.#lastRow, this.#selection + (matchesKey(data, "up") ? -1 : 1)));
    } else if (matchesKey(data, "enter")) {
      const terminal = this.#terminals[this.#selection];
      if (terminal?.status === "running") this.#open(terminal.id);
      else if (terminal) this.#selectedTerminalAction = { terminal, cursor: 0 };
      else {
        const harness = this.#harnesses[this.#selection - this.#terminals.length];
        if (harness) void this.#reviewLaunch(harness);
      }
    }
    this.#changed();
    return true;
  }

  renderLines(width: number): string[] {
    const scopeTitle = this.#project ? `项目「${this.#project}」沙箱全自动终端` : "Home 沙箱全自动终端";
    const inner = Math.max(20, width - 6);
    const lines: string[] = [
      ...renderSectionHeading(scopeTitle, this.#scope ? `范围 ${this.#scope.task}` : "sandbox-exec 隔离", width),
      "",
    ];
    if (this.#error) lines.push(...renderNoticeBanner(this.#error, "err", width), "");

    if (this.#stopping) {
      lines.push(...renderCard({
        title: "确认停止运行中的沙箱终端",
        badgeText: this.#stopping.slice(0, 8),
        badgeTone: "warn",
        tone: "accent",
        width,
        lines: ["停止后将终止底层原生终端进程，按 Enter 确认，或 Esc 取消。"],
      }));
      return lines;
    }

    if (this.#selectedTerminalAction) {
      const { terminal, cursor } = this.#selectedTerminalAction;
      const st = translateState(terminal.status);
      lines.push(...renderCard({
        title: `${labels[terminal.harness]} 终端记录`,
        badgeText: st.label,
        badgeTone: st.tone,
        tone: "accent",
        width,
        lines: [
          ...renderKeyValueRows([
            { label: "终端 ID", value: terminal.id.slice(0, 12) },
            { label: "工作目录", value: terminal.cwd },
            ...(terminal.resumeCommand ? [{ label: "恢复命令", value: terminal.resumeCommand, tone: "info" as const }] : []),
          ], inner),
          "",
          ...renderSelectableList(
            this.#terminalMenuActions(terminal).map((a) => ({ title: a.title, badge: a.badge, badgeTone: "accent" })),
            cursor,
            inner,
            5,
          ),
        ],
      }));
      return lines;
    }

    if (this.#harness) {
      const harnessName = labels[this.#harness];
      const review = this.#confirmation ?? this.#review;
      if (review) {
        lines.push(...renderCard({
          title: `启动受管 ${harnessName}`,
          badgeText: this.#confirmation ? "待确认" : "预检",
          badgeTone: this.#confirmation ? "warn" : "info",
          tone: "accent",
          width,
          lines: renderKeyValueRows([
            { label: "角色 / 权限", value: `${review.role} · ${review.operations.join(", ")}` },
            { label: "工作目录", value: review.cwd },
            { label: "绑定 Preset", value: `${review.preset.id} · ${review.preset.revision.slice(0, 12)}` },
            ...(this.#confirmation ? [
              { label: "模型", value: this.#confirmation.model ?? "沿用 CLI 默认" },
              { label: "Native State", value: this.#confirmation.nativeState },
              { label: "起始指令", value: this.#confirmation.prompt ?? "无" },
            ] : []),
          ], inner),
        }), "");
      }
      if (!this.#confirmation) {
        const models = [{ id: "", label: "沿用 CLI 默认模型" }, ...(this.#catalog?.models ?? [])];
        lines.push(...renderCard({
          title: `选择 ${harnessName} 运行模型`,
          badgeText: this.#catalog ? `${models.length - 1} 个可选` : "Ctrl+L 加载目录",
          width,
          lines: [
            ...renderSelectableList(
              models.map(({ id, label }) => ({ title: id ? `${label} · ${id}` : label })),
              this.#model,
              inner,
              7,
            ),
            ...(this.#catalog?.diagnostic ? ["", ui.warn(this.#catalog.diagnostic)] : []),
          ],
        }));
      }
      return lines;
    }

    if (!this.#terminals.length && !this.#harnesses.length) {
      lines.push(...renderCard({
        title: "未检测到沙箱 CLI",
        width,
        lines: ["未检测到可执行 CLI（pi / codex / claude / kimi）。"],
      }));
      return lines;
    }

    const listItems = [
      ...this.#terminals.map((t) => {
        const st = translateState(t.status);
        return {
          title: `${labels[t.harness]} 会话 · ${t.id.slice(0, 8)}`,
          subtitle: t.resumeCommand ? `可恢复：${t.resumeCommand}` : t.cwd,
          badge: st.label,
          badgeTone: st.tone,
          active: t.status === "running",
        };
      }),
      ...this.#harnesses.map((h) => ({
        title: `＋ 新建 ${labels[h]} 沙箱全自动终端`,
        subtitle: "自动隔离运行并捕获退出后的会话恢复指令",
        badge: "sandbox-exec",
        badgeTone: "accent" as const,
      })),
    ];

    lines.push(...renderSelectableList(listItems, this.#selection, width, 10));
    if (this.#busy) lines.push("", `  ${ui.info("正在准备或联系沙箱终端…")}`);
    return lines;
  }

  body(width = 88): string {
    return this.renderLines(width).join("\n");
  }

  editor(width: number): string[] {
    return this.#harness && this.#harness !== "kimi" && !this.#confirmation ? this.#prompt.render(width) : [];
  }

  get help(): string {
    if (this.#busy) return "正在处理终端操作…";
    if (this.#stopping) return "Enter 确认停止 · Esc 取消";
    if (this.#confirmation) return "Enter 确认启动 · Esc 返回编辑";
    if (this.#selectedTerminalAction) return "↑↓ 选择操作 · Enter 执行 · Esc 返回";
    if (this.#harness) return `Ctrl+L 加载模型目录 · ↑↓ 选模型 · Enter ${this.#scope ? "预览" : "启动"} · Esc 返回`;
    return "↑↓ 选择终端或启动器 · Enter 打开/操作 · Esc 返回";
  }
}
