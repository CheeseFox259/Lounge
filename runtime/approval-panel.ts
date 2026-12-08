import { matchesKey } from "@earendil-works/pi-tui";
import { runLoungeTaskJson } from "./lounge-cli.ts";
import {
  renderCard, renderDiffLines, renderHairline, renderKeyValueRows,
  renderNoticeBanner, renderSectionHeading, renderSelectableList, translateState,
} from "./ui-components.ts";
import { ui } from "./ui-theme.ts";

export type ChangePlanStep = {
  owner: string;
  path: string;
  before: unknown;
  after: unknown;
  rollback?: unknown;
};

export type ChangePlanBody = {
  scope?: string;
  intent: Record<string, unknown>;
  expiresAt?: string | number;
  preconditions?: Array<{ kind: string; path?: string; name?: string; expected?: unknown }>;
  steps: ChangePlanStep[];
  permissions?: unknown[];
  externalEffects?: unknown[];
};

export type ApprovalOperation = {
  digest: string;
  command: string;
  state: string;
  expiresAt?: string | number;
  plan: ChangePlanBody;
  customArgv?: string[];
};

export type ApprovalPanelOptions = {
  command: readonly string[];
  readOnly: boolean;
  project?: string;
  initialDigest?: string;
  initialOperation?: { operation: ApprovalOperation; diff: string[] };
  onChanged: (resetScroll?: boolean) => void;
  onExit: (applied?: boolean) => void;
};

const CONDITION_LABELS: Record<string, string> = {
  "project-directory": "项目身份目录",
  file: "工作区文件",
  "absolute-file": "本机参考文件",
  dependency: "运行依赖",
  "markdown-index": "知识库索引",
};

const COMMAND_LABELS: Record<string, string> = {
  "project add": "登记新项目",
  "project update": "更新项目登记",
  "project remove": "移除项目登记",
  "project grant": "授予项目设备权限",
  "project revoke": "撤销项目设备权限",
  "bookshelf add": "新增共享知识笔记",
  "bookshelf update": "更新共享知识笔记",
  "bookshelf remove": "删除共享知识笔记",
  "preset create": "创建预设草稿",
  "preset save": "保存预设",
  "preset install": "准备预设版本",
  "preset use": "为任务启用预设",
  "preset rollback": "回退预设版本",
  "capability add": "注册扩展工具能力",
  "capability install": "准备扩展工具",
  "capability use": "为任务获取工具权限",
  "capability release": "释放任务工具占用",
  "door scope": "绑定项目任务范围",
  "door handoff": "生成跨端任务交接",
  "door restore": "恢复任务环境",
  "maintain install": "安装工作台资源",
  "maintain rollback": "回退工作台资源",
  "upgrade": "升级 Lounge 运行产物",
  "uninstall": "卸载产品托管入口",
};

export function translatePlanCommand(command: string): string {
  return COMMAND_LABELS[command] ?? command;
}

function summarizeIntent(operation: ApprovalOperation): string {
  const intent = operation.plan.intent ?? {};
  const detailKeys = Object.entries(intent)
    .filter(([key, value]) => key !== "command" && value !== undefined && value !== null && value !== "")
    .slice(0, 4)
    .map(([key, value]) => {
      const label = key === "project" ? "项目" : key === "task" ? "任务" : key === "harness" ? "Harness"
        : key === "name" || key === "id" ? "对象" : key === "path" ? "路径" : key;
      const text = typeof value === "string" || typeof value === "number" ? String(value) : JSON.stringify(value);
      return `${label}=${text}`;
    });
  return detailKeys.length ? `${translatePlanCommand(operation.command)} · ${detailKeys.join(" / ")}`
    : translatePlanCommand(operation.command);
}

function formatExpiry(raw: unknown): string {
  if (typeof raw === "number" && Number.isFinite(raw)) {
    return new Date(raw * 1000).toLocaleString();
  }
  return typeof raw === "string" && raw !== "not applicable" ? raw : "永久有效";
}

function summarizeExpected(expected: unknown): string {
  if (expected === null) return "此前不存在";
  if (typeof expected === "string") return expected;
  if (typeof expected === "object" && expected) {
    const obj = expected as Record<string, unknown>;
    if ("exists" in obj) return obj.exists ? "目标已存在" : "目标尚不存在";
    if ("digest" in obj && typeof obj.digest === "string") return `内容指纹 ${obj.digest.slice(0, 12)}`;
  }
  return "已校验基线状态";
}

/** Shared structured Change Plan & Diff renderer used across ApprovalPanel and Home Hub. */
export function renderApprovalDetailLines(operation: ApprovalOperation, diff: readonly string[], width: number): string[] {
  const { plan } = operation;
  const st = translateState(operation.state);
  const lines: string[] = [];

  lines.push(...renderCard({
    title: translatePlanCommand(operation.command),
    badgeText: st.label,
    badgeTone: st.tone,
    tone: operation.state === "awaiting" ? "accent" : "dim",
    width,
    lines: renderKeyValueRows([
      { label: "变更意图", value: summarizeIntent(operation) },
      { label: "作用域", value: plan.scope ?? "Home" },
      { label: "计划指纹", value: operation.digest, tone: "muted" },
      { label: "有效期", value: formatExpiry(operation.expiresAt ?? plan.expiresAt), tone: "muted" },
    ], Math.max(20, width - 6)),
  }));

  if (plan.preconditions?.length) {
    lines.push("");
    lines.push(...renderCard({
      title: "前置基线校验",
      badgeText: `${plan.preconditions.length} 项`,
      badgeTone: "info",
      width,
      lines: plan.preconditions.map((cond) => {
        const kindLabel = CONDITION_LABELS[cond.kind] ?? cond.kind;
        const target = cond.path ?? cond.name ?? "";
        const exp = "expected" in cond ? ` · ${summarizeExpected(cond.expected)}` : "";
        return `${ui.ok("✓")} ${ui.muted(kindLabel)}  ${target}${ui.dim(exp)}`;
      }),
    }));
  }

  lines.push("");
  lines.push(...renderCard({
    title: "将变更的文件与状态",
    badgeText: `${plan.steps.length} 步`,
    badgeTone: "muted",
    width,
    lines: plan.steps.length
      ? plan.steps.map((step) => {
        const tag = step.before === null ? ui.ok("[新增]") : step.after === null ? ui.err("[删除]") : ui.warn("[修改]");
        const owner = step.owner === "home" ? "Home" : "本机状态";
        return `${tag} ${ui.muted(owner)}  ${step.path}`;
      })
      : [ui.muted("无直接文件写入步骤")],
  }));

  lines.push("");
  lines.push(...renderCard({
    title: "文件改动预览 (Diff)",
    width,
    lines: renderDiffLines(diff, Math.max(20, width - 6)),
  }));

  return lines;
}

/** TS-native review and apply workflow for saved Home and project Change Plans. */
export class ApprovalPanel {
  readonly #command: readonly string[];
  readonly #readOnly: boolean;
  readonly #project?: string;
  readonly #onChanged: (resetScroll?: boolean) => void;
  readonly #onExit: (applied?: boolean) => void;
  #operations: ApprovalOperation[] = [];
  #cursor = 0;
  #detailAction = 0;
  #current?: { operation: ApprovalOperation; diff: string[] };
  #direct = false;
  #applied = false;
  #busy = false;
  #applying = false;
  #closed = false;
  #error = "";
  #notice = "";

  constructor(options: ApprovalPanelOptions) {
    this.#command = options.command;
    this.#readOnly = options.readOnly;
    this.#project = options.project;
    this.#onChanged = options.onChanged;
    this.#onExit = options.onExit;
    if (options.initialOperation) {
      this.#current = options.initialOperation;
      this.#direct = true;
    } else if (options.initialDigest) {
      this.#direct = true;
      void this.openDigest(options.initialDigest);
    } else {
      void this.refresh();
    }
  }

  async refresh(): Promise<void> {
    await this.#work(async () => {
      const args = ["approval-list", ...(this.#project ? [`--project=${this.#project}`] : ["--resources-only"])];
      const { operations } = await runLoungeTaskJson<{ operations: ApprovalOperation[] }>(this.#command, args);
      this.#operations = [...operations].sort((a, b) => Number(b.state === "awaiting") - Number(a.state === "awaiting"));
      this.#cursor = Math.max(0, Math.min(this.#operations.length - 1, this.#cursor));
    });
  }

  async openDigest(digest: string): Promise<void> {
    await this.#work(async () => {
      const args = ["approval-show", digest, ...(this.#project ? [`--project=${this.#project}`] : [])];
      this.#current = await runLoungeTaskJson<{ operation: ApprovalOperation; diff: string[] }>(this.#command, args);
      this.#detailAction = 0;
    });
  }

  async #apply(): Promise<void> {
    if (this.#readOnly) {
      this.#notice = "只读模式下不可应用变更计划";
      return;
    }
    const current = this.#current;
    if (!current || current.operation.state !== "awaiting") return;
    this.#applying = true;
    try {
      await this.#work(async () => {
        if (current.operation.customArgv) {
          const res = await runLoungeTaskJson<{ code?: number; diagnostics?: string[] }>(this.#command, [
            "home-action", current.operation.command.replace(" ", "-"),
            `--apply=${current.operation.digest}`,
          ]);
          const ok = (res.code ?? 0) === 0;
          current.operation = { ...current.operation, state: ok ? "completed" : "failed" };
          this.#notice = res.diagnostics?.join("; ") || `${translatePlanCommand(current.operation.command)} ${ok ? "已完成" : "失败"}`;
        } else {
          const args = ["approval-apply", current.operation.digest, ...(this.#project ? [`--project=${this.#project}`] : [])];
          const applied = await runLoungeTaskJson<{
            operation: ApprovalOperation;
            diff: string[];
            code: number;
            diagnostics: string[];
            rebootRequired: boolean;
          }>(this.#command, args);
          this.#current = { operation: applied.operation, diff: applied.diff };
          this.#operations = this.#operations.map((op) => op.digest === applied.operation.digest ? applied.operation : op);
          this.#notice = applied.diagnostics.join("; ") || `${translatePlanCommand(applied.operation.command)} 已应用`;
          if (applied.code) this.#notice = `${applied.code}: ${this.#notice}`;
          if (applied.rebootRequired) this.#notice = `${this.#notice} · 请重启生效`;
        }
        this.#applied = true;
      });
    } finally {
      this.#applying = false;
    }
  }

  async #work(run: () => Promise<void>): Promise<void> {
    if (this.#busy) return;
    this.#busy = true;
    this.#error = "";
    this.#onChanged(false);
    try {
      await run();
    } catch (error) {
      this.#error = error instanceof Error ? error.message : "操作失败";
    } finally {
      this.#busy = false;
      if (!this.#closed) this.#onChanged(false);
    }
  }

  #closeBack(): boolean {
    if (this.#current && !this.#direct) {
      this.#current = undefined;
      this.#notice = "";
      this.#error = "";
      void this.refresh();
      return true;
    }
    this.#closed = true;
    this.#onExit(this.#applied);
    return false;
  }

  handleInput(data: string): boolean {
    if (this.#applying) return true;
    if (matchesKey(data, "escape")) return this.#closeBack();
    if (this.#busy) return true;
    const lower = data.length === 1 ? data.toLowerCase() : "";
    if (!this.#current) {
      if (matchesKey(data, "up")) this.#cursor = Math.max(0, this.#cursor - 1);
      else if (matchesKey(data, "down")) this.#cursor = Math.min(Math.max(0, this.#operations.length - 1), this.#cursor + 1);
      else if (matchesKey(data, "enter") && this.#operations[this.#cursor]) {
        void this.openDigest(this.#operations[this.#cursor]!.digest);
      }
    } else {
      const canApply = this.#current.operation.state === "awaiting" && !this.#readOnly;
      if (canApply && (matchesKey(data, "up") || matchesKey(data, "down"))) {
        this.#detailAction = this.#detailAction === 0 ? 1 : 0;
      } else if (matchesKey(data, "enter")) {
        if (canApply && this.#detailAction === 0) void this.#apply();
        else return this.#closeBack();
      } else if (canApply && (lower === "y" || lower === "a")) {
        void this.#apply();
      }
    }
    this.#onChanged(false);
    return true;
  }

  renderLines(width: number): string[] {
    const title = this.#project ? `项目「${this.#project}」变更审批` : "Home 变更计划审批";
    const lines: string[] = [
      ...renderSectionHeading(title, this.#operations.length ? `${this.#operations.length} 项记录` : undefined, width),
      "",
    ];
    if (this.#notice) lines.push(...renderNoticeBanner(this.#notice, "ok", width), "");
    if (this.#error) lines.push(...renderNoticeBanner(this.#error, "err", width), "");

    if (!this.#current) {
      if (!this.#operations.length) {
        lines.push(...renderCard({
          title: "暂无待审变更计划",
          width,
          lines: ["所有项目和 Home 资源变更均已处理，暂无等待批准的计划。"],
        }));
      } else {
        lines.push(...renderSelectableList(
          this.#operations.map((op) => {
            const st = translateState(op.state);
            return {
              title: summarizeIntent(op),
              subtitle: `指纹 ${op.digest.slice(0, 12)} · ${op.plan.steps.length} 个变更步骤`,
              badge: st.label,
              badgeTone: st.tone,
            };
          }),
          this.#cursor,
          width,
          10,
        ));
      }
    } else {
      const canApply = this.#current.operation.state === "awaiting" && !this.#readOnly;
      const choices = canApply
        ? [{ title: "确认并应用此变更计划", badge: "写入变更", badgeTone: "accent" as const }, { title: "暂不应用，返回列表" }]
        : [{ title: "返回列表" }];
      lines.push(...renderSelectableList(choices, canApply ? this.#detailAction : 0, width, 4), "");
      lines.push(...renderApprovalDetailLines(this.#current.operation, this.#current.diff, width));
    }

    if (this.#busy) lines.push("", `  ${ui.info("正在处理变更计划…")}`);
    return lines;
  }

  body(width = 88): string {
    return this.renderLines(width).join("\n");
  }

  help(): string {
    if (this.#busy) return "正在处理变更计划…";
    if (!this.#current) return "↑↓ 选择计划 · Enter 审阅 Diff · Esc 返回";
    const canApply = this.#current.operation.state === "awaiting" && !this.#readOnly;
    return canApply ? "PgUp/PgDn 滚动预览 · ↑↓ 选择操作 · Enter 确认执行 · Esc 返回" : "PgUp/PgDn 滚动 · Enter / Esc 返回";
  }
}
