import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { Input, matchesKey } from "@earendil-works/pi-tui";
import { renderApprovalDetailLines, type ApprovalOperation } from "./approval-panel.ts";
import {
  renderCard, renderFormFields, renderHairline, renderKeyValueRows,
  renderNoticeBanner, renderSectionHeading, renderSelectableList, translateState,
} from "./ui-components.ts";
import { ui } from "./ui-theme.ts";

const exec = promisify(execFile);

export type EnvironmentScope = {
  task: string;
  role: string;
  harness: string;
  operations: string[];
  environment: null | {
    preset: { id: string; revision: string };
    recovery: string;
    runtime?: string;
    model?: string;
    effectiveEnvironment?: {
      declaredSkills?: string[];
      loadedSkills?: string[];
      blocked?: Array<{ name: string; reason: string }>;
      enforcement?: Record<string, string>;
    };
  };
};

type Preparation = { ready: boolean; steps: { id: string; label: string; state: "EXISTS" | "NEEDED" | "PENDING" }[] };
type Plan = {
  digest: string; approvable: boolean; intent: { command: string } & Record<string, unknown>;
  steps: { owner?: string; target: string; path?: string; before?: unknown; after?: unknown }[];
  preconditions: Array<{ kind?: string; path?: string; name?: string; expected?: unknown }>;
  permissions: string[]; externalEffects: unknown[]; scope?: string; expiresAt?: string | number;
};
type Operation = "prepare" | "release" | "restore" | "handoff";
type Form = { kind: "new" | "handoff"; fields: { label: string; input: Input }[]; active: number };
const steps: Record<string, string> = {
  registration: "项目登记", grant: "设备授权", scope: "任务范围", install: "安装 Preset", environment: "生成环境回执",
};

type EnvAction = { id: string; title: string; badge?: string; badgeTone?: "accent" | "ok" | "warn" | "info" | "muted"; run: () => void };

export class ProjectEnvironmentPanel {
  readonly #command: readonly string[];
  readonly #project: string;
  readonly #readOnly: boolean;
  readonly #render: (resetScroll?: boolean) => void;
  readonly #launch: (scope: EnvironmentScope) => void;
  #scope?: EnvironmentScope;
  #newScope?: string;
  #options: string[] = [];
  #allowFallback = false;
  #preparation?: Preparation;
  #review?: { plan: Plan; kind: Operation; options: string[]; handoff?: Record<string, unknown>; actionCursor: number };
  #form?: Form;
  #actionCursor = 0;
  #busy = false;
  #notice = "";

  constructor(
    command: readonly string[], project: string, scope: EnvironmentScope | undefined, readOnly: boolean,
    render: (resetScroll?: boolean) => void, launch: (scope: EnvironmentScope) => void,
  ) {
    this.#command = command;
    this.#project = project;
    this.#scope = scope;
    this.#readOnly = readOnly;
    this.#render = render;
    this.#launch = launch;
  }

  async #request<T>(...args: string[]): Promise<T> {
    const [program, ...prefix] = this.#command;
    const output = await exec(program!, [...prefix, "task", ...args, "--json"], { timeout: 15_000, maxBuffer: 4 * 1024 * 1024 })
      .catch((error: unknown) => {
        if (typeof error === "object" && error && "stdout" in error && typeof error.stdout === "string" && error.stdout.trim()) {
          return { stdout: error.stdout, failed: true };
        }
        throw error;
      });
    const value = JSON.parse(output.stdout) as { facts: T; diagnostics: string[] };
    if ("failed" in output) throw new Error(value.diagnostics.join("\n") || "环境操作失败");
    return value.facts;
  }

  async #work(run: () => Promise<void>): Promise<void> {
    if (this.#busy) return;
    this.#busy = true;
    this.#notice = "";
    this.#render();
    try {
      await run();
    } catch (error) {
      this.#notice = error instanceof Error ? error.message : "无法读取项目环境";
    } finally {
      this.#busy = false;
      this.#render(true);
    }
  }

  get #task(): string | undefined { return this.#newScope ?? this.#scope?.task; }
  get #preparationOptions(): string[] { return [...this.#options, ...(this.#allowFallback ? ["--allow-fallback"] : [])]; }

  async #check(): Promise<void> {
    if (!this.#scope?.environment && this.#task) {
      this.#preparation = (await this.#request<{ preparation: Preparation }>("environment-operation", this.#project,
        "check", this.#task, ...this.#preparationOptions)).preparation;
    }
  }

  refresh(): Promise<void> {
    return this.#work(async () => {
      const { tasks } = await this.#request<{ tasks: EnvironmentScope[] }>("project-environment", this.#project);
      this.#scope = tasks.find(({ task }) => task === this.#task);
      await this.#check();
    });
  }

  #openForm(kind: Form["kind"]): void {
    const entries: [string, string][] = kind === "new" ? [
      ["范围 ID", ""], ["Harness", "codex"], ["预设", "minimal-coding"], ["允许操作", "read"],
      ["原生回退", "no"],
    ] : [
      ["摘要文件", ""], ["接收 CLI", "codex"], ["源前端", "cli"], ["接收前端", "cli"],
    ];
    const fields = entries.map(([label, value]) => {
      const input = new Input({ prompt: `${label} › ` });
      input.setValue(value);
      input.handleInput("\x05");
      return { label, input };
    });
    this.#form = { kind, fields, active: 0 };
  }

  #submitForm(form: Form): void {
    const values = form.fields.map(({ input }) => input.getValue().trim());
    if (values.some((value) => !value)) {
      this.#notice = "请填写所有字段";
      return;
    }
    if (form.kind === "new") {
      const [task, harness, preset, operations, fallback] = values;
      if (fallback !== "yes" && fallback !== "no") {
        this.#notice = "原生配置回退选项为 yes 或 no";
        return;
      }
      this.#preparation = undefined;
      this.#scope = undefined;
      this.#newScope = task;
      this.#options = [`--harness=${harness}`, `--preset=${preset}`, `--operations=${operations}`];
      this.#allowFallback = fallback === "yes";
      this.#form = undefined;
      void this.refresh();
    } else {
      const [path, to, sourceFrontend, targetFrontend] = values;
      void this.#preview("handoff", [`--summary=${path}`, `--to=${to}`,
        `--from-frontend=${sourceFrontend}`, `--to-frontend=${targetFrontend}`]);
    }
  }

  async #preview(kind: Operation, options: string[] = []): Promise<void> {
    if (!this.#task || this.#readOnly) return;
    await this.#work(async () => {
      const { plan, handoff } = await this.#request<{ plan?: Plan; handoff?: Record<string, unknown> }>("environment-operation",
        this.#project, kind, this.#task!, ...this.#preparationOptions, ...options);
      if (!plan?.approvable) throw new Error("当前操作无需应用变更，可刷新环境状态");
      this.#form = undefined;
      this.#review = { plan, kind, options, handoff, actionCursor: 0 };
    });
  }

  async #apply(): Promise<void> {
    const review = this.#review;
    if (!review || !this.#task || this.#readOnly) return;
    await this.#work(async () => {
      this.#review = undefined;
      try {
        await this.#request("environment-operation", this.#project, review.kind, this.#task!, ...this.#preparationOptions,
          ...review.options, `--approve=${review.plan.digest}`);
      } catch (error) {
        throw new Error(`应用失败。请刷新并重新审阅。\n${error instanceof Error ? error.message : ""}`);
      }
      const { tasks } = await this.#request<{ tasks: EnvironmentScope[] }>("project-environment", this.#project);
      this.#scope = tasks.find(({ task }) => task === this.#task);
      await this.#check();
      this.#notice = review.kind === "handoff" ? "已生成跨端交接记录" : "已应用审阅的变更计划";
    });
  }

  #actions(): EnvAction[] {
    const receipt = this.#scope?.environment;
    const actions: EnvAction[] = [];
    if (!this.#readOnly) {
      actions.push({ id: "new", title: "新建环境准备向导", badge: "四步环境", badgeTone: "accent", run: () => this.#openForm("new") });
      if (this.#preparation && !receipt) {
        actions.push({ id: "prepare", title: "预览下一步并生成变更计划", badge: "推进准备", badgeTone: "info", run: () => void this.#preview("prepare") });
        actions.push({
          id: "fallback",
          title: `${this.#allowFallback ? "关闭" : "允许"}原生配置回退`,
          badge: this.#allowFallback ? "当前：允许" : "当前：关闭",
          badgeTone: this.#allowFallback ? "warn" : "muted",
          run: () => { this.#allowFallback = !this.#allowFallback; void this.refresh(); },
        });
      }
      if (receipt && receipt.recovery !== "released" && this.#scope) {
        actions.push({ id: "launch", title: "启动当前范围的受管沙箱终端", badge: "sandbox-exec", badgeTone: "ok", run: () => this.#launch(this.#scope!) });
        actions.push({ id: "release", title: "释放当前环境占用", badge: "预览释放", badgeTone: "warn", run: () => void this.#preview("release") });
      }
      if (receipt?.recovery === "released") {
        actions.push({ id: "restore", title: "从已释放状态精确恢复环境", badge: "预览恢复", badgeTone: "accent", run: () => void this.#preview("restore") });
      }
      if (this.#scope) {
        actions.push({ id: "handoff", title: "生成 Door Handoff 跨端交接", badge: "交接", badgeTone: "info", run: () => this.#openForm("handoff") });
      }
    }
    actions.push({ id: "refresh", title: "刷新当前环境与前置步骤状态", run: () => void this.refresh() });
    actions.push({ id: "back", title: "返回项目工作台", run: () => {} });
    return actions;
  }

  handleInput(data: string): boolean {
    if (this.#busy) return true;
    const key = data.length === 1 ? data.toLowerCase() : "";
    if (this.#review) {
      if (matchesKey(data, "escape")) { this.#review = undefined; return true; }
      if (matchesKey(data, "up") || matchesKey(data, "down")) {
        this.#review.actionCursor = this.#review.actionCursor === 0 ? 1 : 0;
      } else if (matchesKey(data, "enter")) {
        if (this.#review.actionCursor === 0) void this.#apply();
        else this.#review = undefined;
      } else if (key === "a") void this.#apply();
      return true;
    }
    if (this.#form) {
      const form = this.#form;
      if (matchesKey(data, "escape")) this.#form = undefined;
      else if (matchesKey(data, "enter")) this.#submitForm(form);
      else if (matchesKey(data, "tab") || matchesKey(data, "shift+tab")) {
        form.active = (form.active + (matchesKey(data, "tab") ? 1 : form.fields.length - 1)) % form.fields.length;
      } else form.fields[form.active]?.input.handleInput(data);
      return true;
    }
    if (matchesKey(data, "escape")) return false;
    const actions = this.#actions();
    if (matchesKey(data, "up")) this.#actionCursor = Math.max(0, this.#actionCursor - 1);
    else if (matchesKey(data, "down")) this.#actionCursor = Math.min(actions.length - 1, this.#actionCursor + 1);
    else if (matchesKey(data, "enter")) {
      const picked = actions[this.#actionCursor];
      if (!picked || picked.id === "back") return false;
      picked.run();
    }
    return true;
  }

  editor(width: number): readonly string[] {
    const form = this.#form;
    if (!form) return [];
    const { input } = form.fields[form.active]!;
    input.focused = true;
    return input.render(width);
  }

  renderLines(width: number): string[] {
    const inner = Math.max(20, width - 6);
    const lines: string[] = [
      ...renderSectionHeading(`项目「${this.#project}」环境与范围`, this.#task ?? "环境准备", width),
      "",
    ];
    if (this.#notice) lines.push(...renderNoticeBanner(this.#notice, "info", width), "");

    if (this.#review) {
      const { plan, handoff, actionCursor } = this.#review;
      const op: ApprovalOperation = {
        digest: plan.digest,
        command: plan.intent.command,
        state: "awaiting",
        expiresAt: plan.expiresAt,
        plan: {
          scope: plan.scope ?? `project:${this.#project}`,
          intent: plan.intent,
          expiresAt: plan.expiresAt,
          preconditions: plan.preconditions.map((p) => ({
            kind: p.kind ?? "file",
            path: p.path,
            name: p.name,
            expected: p.expected,
          })),
          steps: plan.steps.map((s) => ({
            owner: s.owner ?? "local-state",
            path: s.path ?? s.target,
            before: s.before ?? "exists",
            after: s.after ?? "updated",
          })),
          permissions: plan.permissions,
          externalEffects: plan.externalEffects,
        },
      };
      lines.push(...renderSelectableList([
        { title: "确认并应用此环境变更摘要", badge: "写入", badgeTone: "accent" },
        { title: "取消，返回环境工作台" },
      ], actionCursor, width, 4));
      lines.push("", renderHairline(width), "");
      lines.push(...renderApprovalDetailLines(op, [], width));
      if (handoff) {
        lines.push("", ...renderCard({
          title: "交接摘要信息",
          width,
          lines: renderKeyValueRows(
            Object.entries(handoff).map(([k, v]) => ({ label: k, value: typeof v === "string" ? v : JSON.stringify(v) })),
            inner,
          ),
        }));
      }
      return lines;
    }

    if (this.#form) {
      lines.push(...renderCard({
        title: this.#form.kind === "new" ? "新建四步环境准备" : "发起跨端交接 (Door Handoff)",
        tone: "accent",
        width,
        lines: renderFormFields(
          this.#form.fields.map(({ label, input }) => ({ label, value: input.getValue() })),
          this.#form.active,
          inner,
        ),
      }));
      return lines;
    }

    const receipt = this.#scope?.environment;
    const summaryRows = [
      ...(this.#scope ? [
        { label: "Harness / 角色", value: `${this.#scope.harness} · ${this.#scope.role}` },
        { label: "授权操作", value: this.#scope.operations.join(", ") || "无" },
      ] : [{ label: "任务范围", value: this.#task ?? "尚未选择范围", tone: "muted" as const }]),
      ...(receipt ? [
        { label: "环境状态", value: receipt.recovery === "released" ? "已释放" : "准备完成", tone: (receipt.recovery === "released" ? "muted" : "ok") as "muted" | "ok" },
        { label: "绑定预设", value: `${receipt.preset.id} · ${receipt.preset.revision.slice(0, 12)}` },
        ...(receipt.effectiveEnvironment ? [
          {
            label: "有效技能",
            value: `已加载 ${(receipt.effectiveEnvironment.loadedSkills?.length ?? 0)} / 声明 ${(receipt.effectiveEnvironment.declaredSkills?.length ?? 0)}`,
          },
          ...(receipt.effectiveEnvironment.enforcement ? [{
            label: "能力强制",
            value: Object.entries(receipt.effectiveEnvironment.enforcement).map(([k, v]) => `${k}=${v}`).join(", "),
            tone: "info" as const,
          }] : []),
          ...(receipt.effectiveEnvironment.blocked?.length ? [{
            label: "拦截项",
            value: receipt.effectiveEnvironment.blocked.map((b) => `${b.name}(${b.reason})`).join("; "),
            tone: "warn" as const,
          }] : []),
        ] : [{ label: "能力强制", value: "受控环境边界（如未接入动态技能则仅保留静态范围）", tone: "muted" as const }]),
      ] : []),
    ];
    lines.push(...renderCard({
      title: "当前范围与回执状态",
      badgeText: receipt ? (receipt.recovery === "released" ? "已释放" : "已就绪") : "待准备",
      badgeTone: receipt ? (receipt.recovery === "released" ? "muted" : "ok") : "warn",
      tone: "accent",
      width,
      lines: renderKeyValueRows(summaryRows, inner),
    }), "");

    if (!receipt && this.#preparation) {
      lines.push(...renderCard({
        title: "前置环境检查步骤",
        badgeText: this.#allowFallback ? "允许原生配置回退" : "严格预设隔离",
        badgeTone: this.#allowFallback ? "warn" : "info",
        width,
        lines: this.#preparation.steps.map(({ id, state, label }) => {
          const st = translateState(state);
          const mark = state === "EXISTS" ? ui.ok("✓") : state === "NEEDED" ? ui.warn("○") : ui.dim("·");
          return `${mark} ${steps[id] ?? label}  ${ui.muted(`[${st.label}]`)}`;
        }),
      }), "");
    }

    const actions = this.#actions();
    this.#actionCursor = Math.max(0, Math.min(actions.length - 1, this.#actionCursor));
    lines.push(`  ${ui.title("环境操作")}`);
    lines.push(...renderSelectableList(actions, this.#actionCursor, width, 8));
    if (this.#busy) lines.push("", `  ${ui.info("正在与 Lounge 服务同步项目环境…")}`);
    return lines;
  }

  body(width = 88): string {
    return this.renderLines(width).join("\n");
  }

  help(): string {
    if (this.#busy) return "正在读取项目环境…";
    if (this.#review) return "PgUp/PgDn 滚动 · ↑↓ 选择 · Enter 确认执行 · Esc 返回";
    if (this.#form) return "Tab 切换字段 · Enter 提交预览 · Esc 取消";
    return "↑↓ 选择操作 · Enter 执行 · Esc 返回";
  }
}
