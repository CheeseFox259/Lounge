import { matchesKey } from "@earendil-works/pi-tui";
import { SLASH_COMMANDS, type SlashCommand } from "./slash-commands.ts";
import type { CompactionRecord, HomeStatus, Task, UsageStats } from "./task-protocol.ts";
import {
  renderCard, renderKeyValueRows, renderSectionHeading, renderSelectableList, renderTabBar,
  type SelectableRowItem,
} from "./ui-components.ts";
import { ui } from "./ui-theme.ts";

export type InfoPanelTab = "help" | "status";

export type SessionStatusSnapshot = {
  task?: Task;
  readOnly: boolean;
  model?: string;
  head?: string;
  repositories: readonly string[];
  messageCount: number;
  toolCount: number;
  dispatchCount: number;
  pendingInputCount: number;
  latestUsage?: UsageStats;
  cumulativeTokens: { input: number; output: number; cacheRead: number; cacheWrite: number; total: number };
  compaction?: CompactionRecord;
  homeStatus?: HomeStatus;
  projectCount: number;
  taskCount: number;
};

export type WorkspaceInfoPanelOptions = {
  initialTab: InfoPanelTab;
  readStatus: () => SessionStatusSnapshot;
  onSelectCommand: (command: SlashCommand) => void;
  onChanged: () => void;
};

function formatCount(n: number): string {
  return n >= 1_000 ? `${(n / 1_000).toFixed(n >= 10_000 ? 0 : 1)}k` : String(n);
}

function progressBar(ratio: number, width = 16): string {
  const clamped = Math.max(0, Math.min(1, ratio));
  const filled = Math.round(clamped * width);
  const bar = `${"█".repeat(filled)}${"░".repeat(Math.max(0, width - filled))}`;
  const pct = Math.round(clamped * 100);
  const paint = pct >= 85 ? ui.err : pct >= 60 ? ui.warn : ui.accent;
  return `${paint(bar)} ${pct}%`;
}

/** Interactive Help / Hotkeys & Session Context Status panel modeled after Pi and Claude Code. */
export class WorkspaceInfoPanel {
  readonly #readStatus: () => SessionStatusSnapshot;
  readonly #onSelectCommand: (command: SlashCommand) => void;
  readonly #onChanged: () => void;

  #tab: InfoPanelTab;
  #cursor = 0;

  constructor(options: WorkspaceInfoPanelOptions) {
    this.#tab = options.initialTab;
    this.#readStatus = options.readStatus;
    this.#onSelectCommand = options.onSelectCommand;
    this.#onChanged = options.onChanged;
  }

  headingTitle(): string {
    return this.#tab === "help" ? "命令与快捷键" : "会话与上下文状态";
  }

  help(): string {
    return this.#tab === "help"
      ? "↑↓/jk 选择 · Enter 填入/执行 · ←→/1-2 切页 · Esc 返回"
      : "←→/1-2 切页 · Esc 返回";
  }

  handleInput(data: string): boolean {
    if (matchesKey(data, "escape")) return false;
    if (data === "1" || (matchesKey(data, "left") && this.#tab === "status")) {
      this.#tab = "help";
      this.#onChanged();
      return true;
    }
    if (data === "2" || (matchesKey(data, "right") && this.#tab === "help")) {
      this.#tab = "status";
      this.#onChanged();
      return true;
    }
    if (this.#tab !== "help") return true;

    const lower = data.length === 1 ? data.toLowerCase() : "";
    if (matchesKey(data, "up") || lower === "k") {
      this.#cursor = Math.max(0, this.#cursor - 1);
      this.#onChanged();
      return true;
    }
    if (matchesKey(data, "down") || lower === "j") {
      this.#cursor = Math.min(SLASH_COMMANDS.length - 1, this.#cursor + 1);
      this.#onChanged();
      return true;
    }
    if (matchesKey(data, "enter")) {
      const selected = SLASH_COMMANDS[this.#cursor];
      if (selected) this.#onSelectCommand(selected);
      return false;
    }
    return true;
  }

  renderLines(width: number): string[] {
    const inner = Math.max(20, width - 4);
    const tabs = renderTabBar([
      { id: "help", label: "命令与快捷键", badge: String(SLASH_COMMANDS.length) },
      { id: "status", label: "会话与用量" },
    ], this.#tab, width);

    if (this.#tab === "status") {
      const status = this.#readStatus();
      const { latestUsage, cumulativeTokens, compaction, task, homeStatus } = status;
      const contextRatio = latestUsage?.contextWindow && latestUsage.contextWindow > 0
        ? latestUsage.totalTokens / latestUsage.contextWindow
        : undefined;
      return [
        ...tabs,
        "",
        ...renderCard({
          title: "当前会话",
          badgeText: status.readOnly ? "只读问答" : task ? "活跃会话" : "空白首页",
          badgeTone: status.readOnly ? "info" : task ? "ok" : "muted",
          tone: "accent",
          width,
          lines: renderKeyValueRows([
            { label: "会话 ID", value: task?.id ?? (status.readOnly ? "ephemeral-read-only" : "未创建（发消息后自动创建）") },
            ...(task?.title ? [{ label: "会话标题", value: task.title }] : []),
            { label: "关联仓库", value: status.repositories.length ? `${status.repositories.join(", ")}${status.head ? ` · ${status.head}` : ""}` : "Home 自由对话" },
            { label: "当前模型", value: status.model ?? "未选择（输入 /models 配置）", tone: status.model ? "accent" : "warn" },
            { label: "对话统计", value: `${status.messageCount} 条消息 · ${status.toolCount} 次工具 · ${status.dispatchCount} 项派遣${status.pendingInputCount ? ` · ${status.pendingInputCount} 待发` : ""}` },
            ...(compaction ? [{ label: "压缩检查点", value: `已折叠 ${compaction.compactedCount} 条消息${compaction.model ? ` (${compaction.model})` : ""}`, tone: "info" as const }] : []),
          ], inner),
        }),
        "",
        ...renderCard({
          title: "上下文与 Token 用量",
          width,
          lines: renderKeyValueRows([
            {
              label: "上下文窗口",
              value: contextRatio !== undefined
                ? `${progressBar(contextRatio)} (${formatCount(latestUsage!.totalTokens)} / ${formatCount(latestUsage!.contextWindow!)})`
                : latestUsage ? `${formatCount(latestUsage.totalTokens)} tokens（窗口上限未知）` : "暂无用量记录",
            },
            {
              label: "最近一轮",
              value: latestUsage
                ? `↑${formatCount(latestUsage.input)} ↓${formatCount(latestUsage.output)} · 缓存读 ${formatCount(latestUsage.cacheRead)} / 写 ${formatCount(latestUsage.cacheWrite)}`
                : "—",
            },
            {
              label: "会话累计",
              value: cumulativeTokens.total > 0
                ? `合计 ${formatCount(cumulativeTokens.total)} (↑${formatCount(cumulativeTokens.input)} ↓${formatCount(cumulativeTokens.output)})`
                : "0",
            },
          ], inner),
        }),
        "",
        ...renderCard({
          title: "Home 与工作区",
          badgeText: homeStatus?.initialized ? "就绪" : "待初始化",
          badgeTone: homeStatus?.initialized ? "ok" : "warn",
          width,
          lines: renderKeyValueRows([
            { label: "Home 目录", value: homeStatus?.home ?? "尚未读取" },
            { label: "全局规模", value: `${status.projectCount} 个已登记项目 · ${status.taskCount} 个历史会话` },
          ], inner),
        }),
      ];
    }

    const items: SelectableRowItem[] = SLASH_COMMANDS.map((cmd) => ({
      title: cmd.usage ?? cmd.name,
      value: cmd.description,
      subtitle: `${cmd.category}${cmd.aliases?.length ? ` · 别名 ${cmd.aliases.join(" / ")}` : ""}`,
      badge: cmd.readOnlySafe ? "通用" : undefined,
      badgeTone: "muted",
    }));

    return [
      ...tabs,
      "",
      ...renderSectionHeading("可用 / 命令", "输入 / 后按 Tab 补全", width),
      ...renderSelectableList(items, this.#cursor, width, 16),
      "",
      ...renderCard({
        title: "常用快捷键",
        tone: "accent",
        width,
        lines: renderKeyValueRows([
          { label: "发送 / 转向", value: "Enter 发送（回复中 Enter 提交转向 · Shift+Enter 换行）" },
          { label: "排队 / 取回", value: "Alt+Enter 或 Ctrl+Enter 或 /queue 排队 · Ctrl+E 取回" },
          { label: "中断 / 补全", value: "Esc 中断回复（非空草稿双击） · Tab 补全 / 命令或打开导航抽屉" },
          { label: "提醒 / 返回", value: "Ctrl+] 打开 Cuckoo 提醒 · Ctrl+B 返回跳转前页面 · End 回最新" },
        ], inner),
      }),
    ];
  }
}
