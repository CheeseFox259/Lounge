import { homedir } from "node:os";
import { join } from "node:path";
import { Input, matchesKey } from "@earendil-works/pi-tui";
import { ModelPanel } from "./model-panel.ts";
import type { CuckooPreferences, HomeStatus, LoungeSettings } from "./task-protocol.ts";
import { call } from "./task-rpc.ts";
import { DEFAULT_SIDEBAR_WIDTH, MAX_SIDEBAR_WIDTH, MIN_SIDEBAR_WIDTH, normalizeLoungeSettings } from "./lounge-settings.ts";
import {
  renderCard, renderKeyValueRows, renderNoticeBanner, renderSectionHeading,
  renderSelectableList, renderTabBar, type SelectableRowItem, type TabItem,
} from "./ui-components.ts";
import { ui } from "./ui-theme.ts";

export type SettingsTab = "display" | "models" | "cuckoo" | "home";

type SettingField = {
  key: "sidebarWidth";
  label: string;
  min: number;
  max: number;
  description: string;
};

const TABS: readonly { id: SettingsTab; label: string }[] = [
  { id: "display", label: "显示" },
  { id: "models", label: "模型" },
  { id: "cuckoo", label: "提醒" },
  { id: "home", label: "Home" },
];

const DISPLAY_FIELDS: readonly SettingField[] = [
  { key: "sidebarWidth", label: "侧栏宽度", min: MIN_SIDEBAR_WIDTH, max: MAX_SIDEBAR_WIDTH, description: `Tab 导航抽屉宽度，范围 ${MIN_SIDEBAR_WIDTH}–${MAX_SIDEBAR_WIDTH} 列` },
];

const CUCKOO_FIELDS: readonly { key: keyof CuckooPreferences; label: string; description: string }[] = [
  { key: "visible", label: "状态栏角标", description: "在页眉右侧显示后台 Cuckoo 提醒数量" },
  { key: "muted", label: "静音模式", description: "收到后台提醒时不触发终端响铃" },
  { key: "reducedMotion", label: "减少动效", description: "降低动画频率，保持静态清爽阅读体验" },
];

export type SettingsPanelOptions = {
  socket: string;
  taskId?: string;
  initialSettings: LoungeSettings;
  initialCuckoo: CuckooPreferences;
  initialHome?: HomeStatus;
  initialTab?: SettingsTab;
  readOnly: boolean;
  onUpdate: (patch: { settings?: LoungeSettings; cuckoo?: CuckooPreferences; homeChanged?: boolean }) => void;
};

/** Unified Settings Center combining Display, Models, Cuckoo Preferences, and Home Binding. */
export class SettingsPanel {
  readonly #socket: string;
  readonly #readOnly: boolean;
  readonly #onUpdate: SettingsPanelOptions["onUpdate"];
  readonly #input = new Input({ prompt: "› " });
  readonly #models: ModelPanel;

  #tab: SettingsTab;
  #settings: LoungeSettings;
  #cuckoo: CuckooPreferences;
  #home?: HomeStatus;
  #displayCursor = 0;
  #cuckooCursor = 0;
  #homeCursor = 0;
  #editingDisplay = false;
  #editingHomeBind = false;
  #saving = false;
  #notice = "";
  #error = "";

  constructor(options: SettingsPanelOptions) {
    this.#socket = options.socket;
    this.#settings = options.initialSettings;
    this.#cuckoo = options.initialCuckoo;
    this.#home = options.initialHome;
    this.#tab = options.initialTab ?? "display";
    this.#readOnly = options.readOnly;
    this.#onUpdate = options.onUpdate;
    this.#models = new ModelPanel(this.#socket, options.taskId, () => this.#onUpdate({}));
    this.#input.focused = true;
    this.#input.onSubmit = (value) => void this.#submitInput(value.trim());
  }

  get settings(): LoungeSettings { return this.#settings; }
  get selectedModel(): string | undefined { return this.#models.selection; }

  async refresh(): Promise<void> {
    try {
      const [[{ settings }, { preferences }, { status }]] = await Promise.all([
        Promise.all([
          call(this.#socket, "settings.get"),
          call(this.#socket, "notices"),
          call(this.#socket, "home.status"),
        ]),
        this.#tab === "models" ? this.#models.refresh() : Promise.resolve(),
      ]);
      this.#settings = normalizeLoungeSettings(settings);
      this.#cuckoo = preferences;
      this.#home = status;
      this.#error = "";
    } catch (error) {
      this.#error = error instanceof Error ? error.message : "无法读取 Lounge 设置";
    }
    this.#onUpdate({});
  }

  #switchTab(next: SettingsTab): void {
    if (next === this.#tab) return;
    this.#tab = next;
    this.#notice = "";
    this.#error = "";
    if (next === "models") void this.#models.refresh();
    else this.#onUpdate({});
  }

  async #submitInput(raw: string): Promise<void> {
    if (this.#saving) return;
    if (this.#editingHomeBind) {
      await this.#runHomeBind(raw);
      return;
    }
    if (!this.#editingDisplay) return;
    const field = DISPLAY_FIELDS[this.#displayCursor];
    if (!field) return;
    if (!/^\d+$/.test(raw)) {
      this.#error = `请输入 ${field.min} 到 ${field.max} 之间的整数`;
      this.#onUpdate({});
      return;
    }
    const parsed = Number.parseInt(raw, 10);
    if (parsed < field.min || parsed > field.max) {
      this.#error = `${field.label}必须在 ${field.min} 到 ${field.max} 之间`;
      this.#onUpdate({});
      return;
    }
    await this.#saveDisplayPatch({ [field.key]: parsed });
  }

  async #saveDisplayPatch(patch: Partial<LoungeSettings>, okMessage = "显示设置已保存"): Promise<void> {
    if (this.#readOnly || this.#saving) return;
    this.#saving = true;
    this.#error = "";
    this.#notice = "";
    this.#onUpdate({});
    try {
      const { settings } = await call(this.#socket, "settings.update", patch);
      const normalized = normalizeLoungeSettings(settings);
      this.#settings = normalized;
      this.#editingDisplay = false;
      this.#notice = okMessage;
      this.#onUpdate({ settings: normalized });
    } catch (error) {
      this.#error = error instanceof Error ? error.message : "无法保存 Lounge 设置";
      this.#onUpdate({});
    } finally {
      this.#saving = false;
    }
  }

  async #toggleCuckoo(key: keyof CuckooPreferences): Promise<void> {
    if (this.#readOnly || this.#saving) return;
    this.#saving = true;
    this.#error = "";
    this.#notice = "";
    this.#onUpdate({});
    try {
      const updated = await call(this.#socket, "cuckoo.preferences", { [key]: !this.#cuckoo[key] });
      this.#cuckoo = updated;
      this.#onUpdate({ cuckoo: updated });
    } catch (error) {
      this.#error = error instanceof Error ? error.message : "无法保存 Cuckoo 偏好";
      this.#onUpdate({});
    } finally {
      this.#saving = false;
    }
  }

  async #runHomeInit(): Promise<void> {
    if (this.#readOnly || this.#saving) return;
    this.#saving = true;
    this.#error = "";
    this.#notice = "";
    this.#onUpdate({});
    try {
      const { status, created } = await call(this.#socket, "home.init", {});
      this.#home = status;
      this.#notice = created.length ? `Home Repo 已就绪，创建 ${created.length} 项文件` : "Home Repo 已初始化完成";
      this.#onUpdate({ homeChanged: true });
    } catch (error) {
      this.#error = error instanceof Error ? error.message : "初始化 Home Repo 失败";
      this.#onUpdate({});
    } finally {
      this.#saving = false;
    }
  }

  async #runHomeBind(targetPath: string): Promise<void> {
    if (this.#readOnly || this.#saving) return;
    if (!targetPath) {
      this.#error = "请输入要绑定的本地 Home 目录路径";
      this.#onUpdate({});
      return;
    }
    this.#saving = true;
    this.#error = "";
    this.#notice = "";
    this.#onUpdate({});
    try {
      const { status } = await call(this.#socket, "home.init", { bindHome: targetPath });
      const { settings } = await call(this.#socket, "settings.get");
      const normalized = normalizeLoungeSettings(settings);
      this.#home = status;
      this.#settings = normalized;
      this.#editingHomeBind = false;
      this.#notice = `已绑定 Home 目录至 ${status.home}`;
      this.#onUpdate({ settings: normalized, homeChanged: true });
    } catch (error) {
      this.#error = error instanceof Error ? error.message : "绑定 Home 目录失败";
      this.#onUpdate({});
    } finally {
      this.#saving = false;
    }
  }

  #homeActions(): { id: "init" | "bind" | "clear"; title: string; value: string; badge?: string; badgeTone?: "ok" | "accent" | "muted"; description: string }[] {
    const initialized = Boolean(this.#home?.initialized);
    return [
      {
        id: "init",
        title: "初始化",
        value: this.#home?.home ?? "默认目录",
        badge: initialized ? "就绪" : "待建",
        badgeTone: initialized ? "ok" : "accent",
        description: "初始化或校验当前 Home 目录结构",
      },
      {
        id: "bind",
        title: "绑定目录",
        value: this.#settings.homePath ?? "自动探测",
        badge: "选择",
        badgeTone: "accent",
        description: "手动指定其他本地 Agent_Lounge Home 目录",
      },
      {
        id: "clear",
        title: "清除绑定",
        value: this.#settings.homePath ? "自定义" : "自动",
        badge: "重置",
        badgeTone: "muted",
        description: "清除自定义路径覆盖，恢复自动探测",
      },
    ];
  }

  handleInput(data: string): boolean {
    if (this.#saving) return true;
    if (this.#editingDisplay || this.#editingHomeBind) {
      if (matchesKey(data, "escape")) {
        this.#editingDisplay = false;
        this.#editingHomeBind = false;
        this.#error = "";
        return true;
      }
      if (data === "\x15" || matchesKey(data, "ctrl+u")) {
        this.#input.setValue("");
        return true;
      }
      this.#input.handleInput(data);
      return true;
    }

    if (this.#tab === "models") {
      if (this.#models.inSubflow) {
        this.#models.handleInput(data);
        return true;
      }
      const tabIndex = ["1", "2", "3", "4"].indexOf(data);
      if (tabIndex >= 0) {
        this.#switchTab(TABS[tabIndex]!.id);
        return true;
      }
      if (matchesKey(data, "left") || matchesKey(data, "right")) {
        const idx = TABS.findIndex((t) => t.id === this.#tab);
        const next = Math.max(0, Math.min(TABS.length - 1, idx + (matchesKey(data, "left") ? -1 : 1)));
        this.#switchTab(TABS[next]!.id);
        return true;
      }
      return this.#models.handleInput(data);
    }

    if (matchesKey(data, "escape")) return false;
    const tabIndex = ["1", "2", "3", "4"].indexOf(data);
    if (tabIndex >= 0) {
      this.#switchTab(TABS[tabIndex]!.id);
      return true;
    }
    if (matchesKey(data, "left") || matchesKey(data, "right")) {
      const idx = TABS.findIndex((t) => t.id === this.#tab);
      const next = Math.max(0, Math.min(TABS.length - 1, idx + (matchesKey(data, "left") ? -1 : 1)));
      this.#switchTab(TABS[next]!.id);
      return true;
    }

    if (this.#tab === "display") {
      const total = DISPLAY_FIELDS.length + 1;
      if (matchesKey(data, "up")) this.#displayCursor = Math.max(0, this.#displayCursor - 1);
      else if (matchesKey(data, "down")) this.#displayCursor = Math.min(total - 1, this.#displayCursor + 1);
      else if (matchesKey(data, "enter")) {
        if (this.#readOnly) {
          this.#error = "只读模式下不可修改 Lounge 设置";
          return true;
        }
        if (this.#displayCursor === DISPLAY_FIELDS.length) {
          void this.#saveDisplayPatch({ sidebarWidth: DEFAULT_SIDEBAR_WIDTH }, "已恢复默认侧栏宽度");
          return true;
        }
        const field = DISPLAY_FIELDS[this.#displayCursor]!;
        this.#editingDisplay = true;
        this.#error = "";
        this.#notice = "";
        this.#input.setValue(String(this.#settings[field.key] ?? DEFAULT_SIDEBAR_WIDTH));
      }
      return true;
    }

    if (this.#tab === "cuckoo") {
      if (matchesKey(data, "up")) this.#cuckooCursor = Math.max(0, this.#cuckooCursor - 1);
      else if (matchesKey(data, "down")) this.#cuckooCursor = Math.min(CUCKOO_FIELDS.length - 1, this.#cuckooCursor + 1);
      else if (matchesKey(data, "enter") || data === " ") {
        if (this.#readOnly) {
          this.#error = "只读模式下不可修改 Cuckoo 偏好";
          return true;
        }
        const item = CUCKOO_FIELDS[this.#cuckooCursor];
        if (item) void this.#toggleCuckoo(item.key);
      }
      return true;
    }

    if (this.#tab === "home") {
      const actions = this.#homeActions();
      if (matchesKey(data, "up")) this.#homeCursor = Math.max(0, this.#homeCursor - 1);
      else if (matchesKey(data, "down")) this.#homeCursor = Math.min(actions.length - 1, this.#homeCursor + 1);
      else if (matchesKey(data, "enter")) {
        if (this.#readOnly) {
          this.#error = "只读模式下不可更改 Home 绑定";
          return true;
        }
        const picked = actions[this.#homeCursor];
        if (picked?.id === "init") void this.#runHomeInit();
        else if (picked?.id === "bind") {
          this.#editingHomeBind = true;
          this.#error = "";
          this.#notice = "";
          this.#input.setValue(this.#settings.homePath ?? this.#home?.home ?? join(homedir(), "Codefield/Agent_Lounge"));
        } else if (picked?.id === "clear") {
          void this.#saveDisplayPatch({ homePath: "" }, "已清除自定义 Home 目录绑定");
        }
      }
      return true;
    }

    return true;
  }

  renderLines(width: number): string[] {
    const tabItems: TabItem[] = TABS.map((t) => ({ id: t.id, label: t.label }));
    const lines: string[] = [
      ...renderSectionHeading("设置", this.#readOnly ? "只读" : undefined, width),
      "",
      ...renderTabBar(tabItems, this.#tab, width),
      "",
    ];
    if (this.#notice) lines.push(...renderNoticeBanner(this.#notice, "ok", width), "");
    if (this.#error) lines.push(...renderNoticeBanner(this.#error, "err", width), "");

    let focusedDescription = "";
    if (this.#tab === "display") {
      const sizeNow = `${process.stdout.columns || 80} × ${process.stdout.rows || 24}`;
      lines.push(...renderKeyValueRows([
        { label: "当前视口", value: `${sizeNow} · 全宽自适应`, tone: "info" },
      ], Math.max(20, width - 4)), "");

      const rows: SelectableRowItem[] = [
        ...DISPLAY_FIELDS.map((field) => {
          const sidebarWidth = this.#settings[field.key] ?? DEFAULT_SIDEBAR_WIDTH;
          return {
            title: field.label,
            badge: `${sidebarWidth} 列`,
            badgeTone: "info" as const,
          };
        }),
        {
          title: "恢复默认",
          value: `${DEFAULT_SIDEBAR_WIDTH} 列`,
          badge: "重置",
          badgeTone: "muted" as const,
        },
      ];
      lines.push(...renderSelectableList(rows, this.#displayCursor, width, 6));
      focusedDescription = this.#displayCursor < DISPLAY_FIELDS.length
        ? DISPLAY_FIELDS[this.#displayCursor]!.description
        : `将侧栏抽屉宽度恢复为默认值 ${DEFAULT_SIDEBAR_WIDTH} 列`;
    } else if (this.#tab === "models") {
      lines.push(...this.#models.renderLines(width, true));
    } else if (this.#tab === "cuckoo") {
      const rows: SelectableRowItem[] = CUCKOO_FIELDS.map((item) => {
        const enabled = this.#cuckoo[item.key];
        return {
          title: item.label,
          badge: enabled ? "开启" : "关闭",
          badgeTone: enabled ? "ok" : "muted",
          active: enabled,
        };
      });
      lines.push(...renderSelectableList(rows, this.#cuckooCursor, width, 6));
      focusedDescription = CUCKOO_FIELDS[this.#cuckooCursor]?.description ?? "";
    } else if (this.#tab === "home") {
      lines.push(...renderKeyValueRows([
        { label: "项目数量", value: `${this.#home?.projectCount ?? 0} 个` },
        { label: "当前绑定", value: this.#settings.homePath ?? this.#home?.home ?? "尚未读取", tone: this.#settings.homePath ? "info" : "default" },
      ], Math.max(20, width - 4)), "");
      const actions = this.#homeActions();
      lines.push(...renderSelectableList(
        actions.map((a) => ({ title: a.title, value: a.value, badge: a.badge, badgeTone: a.badgeTone })),
        this.#homeCursor,
        width,
        5,
      ));
      focusedDescription = actions[this.#homeCursor]?.description ?? "";
    }

    if (focusedDescription) {
      lines.push("", `  ${ui.muted(focusedDescription)}`);
    }
    return lines;
  }

  body(width = 88): string {
    return this.renderLines(width).join("\n");
  }

  help(): string {
    if (this.#saving) return "正在保存…";
    if (this.#editingDisplay) {
      const field = DISPLAY_FIELDS[this.#displayCursor];
      return `修改 ${field?.label ?? ""} · Enter 保存 · Esc 取消`;
    }
    if (this.#editingHomeBind) return "输入 Home 路径 · Enter 绑定 · Esc 取消";
    if (this.#tab === "models") return `${this.#models.help()}${this.#models.inSubflow ? "" : " · ←→/1-4 切页"}`;
    if (this.#readOnly) return "←→ / 1-4 切页 · ↑↓ 查看 · Esc 返回";
    if (this.#tab === "cuckoo") return "←→ / 1-4 切页 · ↑↓ 选择 · Enter 切换 · Esc 返回";
    return "←→ / 1-4 切页 · ↑↓ 选择 · Enter 修改 · Esc 返回";
  }

  editor(width: number): readonly string[] {
    if (this.#editingDisplay) {
      const field = DISPLAY_FIELDS[this.#displayCursor];
      return [ui.accent(`${field?.label ?? "数值"} (${field?.min}–${field?.max})`), ...this.#input.render(width)];
    }
    if (this.#editingHomeBind) {
      return [ui.accent("Home 目录路径"), ...this.#input.render(width)];
    }
    if (this.#tab === "models") return this.#models.editor(width);
    return [];
  }

  invalidate(): void {
    this.#input.invalidate();
    this.#models.invalidate();
  }
}
