import { homedir } from "node:os";
import { join } from "node:path";
import { Input, matchesKey } from "@earendil-works/pi-tui";
import { renderApprovalDetailLines, translatePlanCommand, type ApprovalOperation } from "./approval-panel.ts";
import {
  renderActionResultLines, renderKnowledgeDetailLines, renderProjectDetailLines,
  renderResourceDetailLines, renderSystemOverviewLines, type HomeModuleEntry,
} from "./home-formatters.ts";
import { runLoungeTaskJson } from "./lounge-cli.ts";
import type { HomeStatus, ScannedProject } from "./task-protocol.ts";
import { call } from "./task-rpc.ts";
import {
  renderCard, renderFormFields, renderHairline, renderKeyValueRows, renderNoticeBanner,
  renderSectionHeading, renderSelectableList, renderTabBar, translateHomeActionTitle,
  translateHomeFieldLabel, translateState, type SelectableRowItem, type TabItem,
} from "./ui-components.ts";
import { ui } from "./ui-theme.ts";

export type HomeTabId = "projects" | "knowledge" | "resources" | "approvals" | "system";
export type HomeSubMode = "scan-input" | "add-path" | "init";

export type HomeActionField = [name: string, label: string, defaultValue: string];
export type HomeActionSpec = { id: string; title: string; fields: HomeActionField[]; read: boolean };
export type HomeRouteState = { tab: HomeTabId; module?: number; itemId?: string; inDetail?: boolean };

type HomeModuleSnapshot = {
  module: number;
  name: string;
  entries: HomeModuleEntry[];
  globalActions: HomeActionSpec[];
  selected?: { entry: HomeModuleEntry; detail: Record<string, unknown>; actions: HomeActionSpec[] };
};

type HomeActionResult =
  | { kind: "approval"; operation: ApprovalOperation; diff: string[]; projectTarget?: { project?: string; approval?: string } | null }
  | { kind: "noop"; diagnostics: string[] }
  | { kind: "result"; code: number; facts: Record<string, unknown>; diagnostics: string[]; unknowns?: string[] };

const TABS: readonly { id: HomeTabId; label: string }[] = [
  { id: "projects", label: "项目库" },
  { id: "knowledge", label: "知识库" },
  { id: "resources", label: "预设与工具" },
  { id: "approvals", label: "变更审批" },
  { id: "system", label: "系统维护" },
];

type ListRow =
  | { kind: "quick"; id: string; title: string; subtitle?: string; badge: string; badgeTone: "accent" | "info" | "ok" | "warn" }
  | { kind: "entry"; module: number; tag?: string; entry: HomeModuleEntry }
  | { kind: "approval"; operation: ApprovalOperation };

type DetailActionItem = {
  id: string;
  title: string;
  badge?: string;
  badgeTone?: "accent" | "ok" | "warn" | "err" | "muted" | "info";
  run: () => void;
};

type OnboardingSubFlow = "scan-input" | "scan-pick" | "add-path" | "add-id";

export type HomePanelOptions = {
  socket: string;
  command: readonly string[];
  readOnly: boolean;
  initialStatus?: HomeStatus;
  initialTab?: HomeTabId;
  initialSubMode?: HomeSubMode;
  initialRoute?: HomeRouteState;
  initialApprovalDigest?: string;
  presetAt?: { id: string; revision: string };
  onRouteChange: (route: HomeRouteState) => void;
  onChanged: (resetScroll?: boolean) => void;
  onWorkspaceChanged: () => void;
  onOpenProjectEnv: (projectId: string) => void;
  onOpenProjectApprovals: (projectTarget?: { project?: string; approval?: string }) => void;
  onBookshelfEditor: (noteId: string, content: string) => void;
  onBookshelfChat: (noteId?: string) => void;
};

/** Unified Home Management Hub combining Projects, Knowledge, Resources, Approvals, and System Maintenance. */
export class HomePanel {
  readonly #socket: string;
  readonly #command: readonly string[];
  readonly #readOnly: boolean;
  readonly #onRouteChange: HomePanelOptions["onRouteChange"];
  readonly #onChanged: HomePanelOptions["onChanged"];
  readonly #onWorkspaceChanged: HomePanelOptions["onWorkspaceChanged"];
  readonly #onOpenProjectEnv: HomePanelOptions["onOpenProjectEnv"];
  readonly #onOpenProjectApprovals: HomePanelOptions["onOpenProjectApprovals"];
  readonly #onBookshelfEditor: HomePanelOptions["onBookshelfEditor"];
  readonly #onBookshelfChat: HomePanelOptions["onBookshelfChat"];
  readonly #fieldInput = new Input({ prompt: "› " });
  readonly #flowInput = new Input({ prompt: "› " });

  #tab: HomeTabId;
  #homeStatus?: HomeStatus;
  #moduleEntries = new Map<number, HomeModuleEntry[]>();
  #globalActions = new Map<number, HomeActionSpec[]>();
  #approvals: ApprovalOperation[] = [];
  #cursor = 0;
  #filter = "";
  #searching = false;

  #detail?: { module: number; entry: HomeModuleEntry; detail: Record<string, unknown>; actions: HomeActionSpec[]; actionCursor: number };
  #approvalDetail?: { operation: ApprovalOperation; diff: string[]; actionCursor: number };
  #form?: { module: number; action: HomeActionSpec; entry?: HomeModuleEntry; values: Record<string, string>; field: number; touched: Set<number> };
  #resultView?: { title: string; code: number; facts: Record<string, unknown>; diagnostics: string[]; unknowns: string[] };

  #subFlow?: OnboardingSubFlow;
  #scanCandidates: (ScannedProject & { selected: boolean; alreadyRegistered: boolean })[] = [];
  #scanCursor = 0;
  #pendingPath = "";

  #loading = false;
  #submitting = false;
  #applying = false;
  #loadToken = 0;
  #initialApprovalDigest?: string;
  #error = "";
  #notice = "";

  get #busy(): boolean { return this.#loading || this.#submitting || this.#applying; }

  constructor(options: HomePanelOptions) {
    this.#socket = options.socket;
    this.#command = options.command;
    this.#readOnly = options.readOnly;
    this.#homeStatus = options.initialStatus;
    this.#onRouteChange = options.onRouteChange;
    this.#onChanged = options.onChanged;
    this.#onWorkspaceChanged = options.onWorkspaceChanged;
    this.#onOpenProjectEnv = options.onOpenProjectEnv;
    this.#onOpenProjectApprovals = options.onOpenProjectApprovals;
    this.#onBookshelfEditor = options.onBookshelfEditor;
    this.#onBookshelfChat = options.onBookshelfChat;

    const legacyModuleTab = options.initialRoute?.module === 5 ? "knowledge"
      : options.initialRoute?.module === 2 || options.initialRoute?.module === 3 ? "resources"
      : options.initialRoute?.module === 4 || options.initialRoute?.module === 6 ? "system"
      : options.initialRoute?.module === 1 ? "projects" : undefined;
    this.#tab = options.presetAt ? "resources" : (options.initialTab ?? options.initialRoute?.tab ?? legacyModuleTab ?? "projects");
    this.#initialApprovalDigest = options.initialApprovalDigest;

    this.#fieldInput.focused = true;
    this.#flowInput.focused = true;
    this.#flowInput.onSubmit = (val) => void this.#submitSubFlowInput(val.trim());

    if (options.initialSubMode && !this.#readOnly) {
      if (options.initialSubMode === "scan-input") this.#enterSubFlow("scan-input");
      else if (options.initialSubMode === "add-path") this.#enterSubFlow("add-path");
    }
    void this.#bootstrap(options.initialRoute, options.presetAt, options.initialSubMode === "init");
  }

  async #bootstrap(route?: HomeRouteState, presetAt?: { id: string; revision: string }, autoInit = false): Promise<void> {
    const bootToken = this.#loadToken;
    await Promise.all([this.#refreshHomeStatus(), this.#refreshApprovalCount()]);
    if (this.#loadToken !== bootToken) {
      this.#onChanged(false);
      return;
    }
    if (autoInit && !this.#readOnly && this.#homeStatus && !this.#homeStatus.initialized) {
      await this.#runInitHome();
    }
    if (presetAt) {
      await this.loadTab("resources", presetAt.id, 2);
      return;
    }
    if (this.#loadToken !== bootToken) {
      this.#onChanged(false);
      return;
    }
    const openItem = route?.tab === this.#tab && route?.inDetail ? route.itemId : undefined;
    await this.loadTab(this.#tab, openItem, route?.module);
  }

  async #refreshHomeStatus(): Promise<void> {
    try {
      const { status } = await call(this.#socket, "home.status");
      this.#homeStatus = status;
    } catch { /* fallback cleanly */ }
  }

  async #refreshApprovalCount(): Promise<void> {
    try {
      const { operations } = await runLoungeTaskJson<{ operations: ApprovalOperation[] }>(this.#command, ["approval-list", "--resources-only"]);
      this.#approvals = [...operations].sort((a, b) => Number(b.state === "awaiting") - Number(a.state === "awaiting"));
    } catch { /* ignore count error on init */ }
  }

  #saveRoute(): void {
    this.#onRouteChange({
      tab: this.#tab,
      module: this.#detail?.module,
      itemId: this.#detail?.entry.id,
      inDetail: Boolean(this.#detail),
    });
  }

  async loadTab(tab: HomeTabId, openItemId?: string, explicitModule?: number): Promise<void> {
    const token = ++this.#loadToken;
    this.#tab = tab;
    this.#detail = undefined;
    this.#approvalDetail = undefined;
    this.#resultView = undefined;
    this.#loading = true;
    this.#error = "";
    if (!openItemId) this.#saveRoute();
    this.#onChanged(false);
    try {
      if (tab === "projects") {
        await Promise.all([this.#refreshHomeStatus(), this.#fetchModule(1)]);
      } else if (tab === "knowledge") {
        await this.#fetchModule(5);
      } else if (tab === "resources") {
        await Promise.all([this.#fetchModule(2), this.#fetchModule(3)]);
      } else if (tab === "approvals") {
        await this.#refreshApprovalCount();
        if (this.#initialApprovalDigest) {
          const digest = this.#initialApprovalDigest;
          this.#initialApprovalDigest = undefined;
          const match = this.#approvals.find((op) => op.digest === digest && op.state === "awaiting");
          if (match) {
            this.#approvalDetail = {
              ...(await runLoungeTaskJson<{ operation: ApprovalOperation; diff: string[] }>(this.#command, ["approval-show", digest])),
              actionCursor: 0,
            };
            this.#saveRoute();
            return;
          }
        }
      } else if (tab === "system") {
        await Promise.all([this.#fetchModule(6), this.#fetchModule(4)]);
      }
      if (token !== this.#loadToken) return;
      if (openItemId) {
        const mod = explicitModule ?? (tab === "projects" ? 1 : tab === "knowledge" ? 5 : tab === "resources" ? 2 : 4);
        await this.#openModuleDetail(mod, openItemId);
      } else {
        this.#cursor = Math.max(0, Math.min(this.#listRows().length - 1, this.#cursor));
      }
      this.#saveRoute();
    } catch (error) {
      if (token !== this.#loadToken) return;
      this.#error = error instanceof Error ? error.message : "加载 Home 模块失败";
    } finally {
      if (token === this.#loadToken) {
        this.#loading = false;
        this.#onChanged(false);
      }
    }
  }

  async #fetchModule(module: number): Promise<HomeModuleSnapshot> {
    const snap = await runLoungeTaskJson<HomeModuleSnapshot>(this.#command, ["home-module", String(module)]);
    this.#moduleEntries.set(module, snap.entries);
    this.#globalActions.set(module, snap.globalActions);
    return snap;
  }

  async #openModuleDetail(module: number, itemId: string): Promise<void> {
    this.#loading = true;
    this.#onChanged(false);
    try {
      const snap = await runLoungeTaskJson<HomeModuleSnapshot>(this.#command, ["home-module", String(module), `--item=${itemId}`]);
      if (snap.selected) {
        this.#detail = {
          module,
          entry: snap.selected.entry,
          detail: snap.selected.detail,
          actions: snap.selected.actions,
          actionCursor: 0,
        };
        this.#saveRoute();
      }
    } catch (error) {
      this.#error = error instanceof Error ? error.message : "无法读取条目详情";
    } finally {
      this.#loading = false;
      this.#onChanged(true);
    }
  }

  async openApprovalDigest(digest: string): Promise<void> {
    this.#tab = "approvals";
    this.#detail = undefined;
    await this.#work(async () => {
      const shown = await runLoungeTaskJson<{ operation: ApprovalOperation; diff: string[] }>(this.#command, ["approval-show", digest]);
      this.#approvalDetail = { ...shown, actionCursor: 0 };
    }, true);
  }

  async #applyApproval(operation: ApprovalOperation): Promise<void> {
    if (this.#readOnly || operation.state !== "awaiting" || this.#applying) return;
    this.#applying = true;
    try {
      await this.#work(async () => {
        if (operation.customArgv) {
          const res = await runLoungeTaskJson<{ code?: number; diagnostics?: string[] }>(this.#command, [
            "home-action", operation.command.replace(" ", "-"), `--apply=${operation.digest}`,
          ]);
          const ok = (res.code ?? 0) === 0;
          this.#approvalDetail = {
            operation: { ...operation, state: ok ? "completed" : "failed" },
            diff: this.#approvalDetail?.diff ?? [],
            actionCursor: 0,
          };
          this.#notice = res.diagnostics?.join("; ") || `${translatePlanCommand(operation.command)} ${ok ? "已完成" : "失败"}`;
        } else {
          const applied = await runLoungeTaskJson<{
            operation: ApprovalOperation;
            diff: string[];
            code: number;
            diagnostics: string[];
            rebootRequired: boolean;
          }>(this.#command, ["approval-apply", operation.digest]);
          this.#approvalDetail = { operation: applied.operation, diff: applied.diff, actionCursor: 0 };
          this.#notice = applied.diagnostics.join("; ") || `${translatePlanCommand(applied.operation.command)} 已应用`;
          if (applied.rebootRequired) this.#notice += "（产品更新完成，请重启 Agent Lounge）";
        }
        await this.#refreshApprovalCount();
        this.#onWorkspaceChanged();
      });
    } finally {
      this.#applying = false;
    }
  }

  #listRows(): ListRow[] {
    const query = this.#filter.trim().toLowerCase();
    const matches = (text: string) => !query || text.toLowerCase().includes(query);
    const rows: ListRow[] = [];

    if (this.#tab === "projects") {
      if (!this.#readOnly) {
        if (this.#homeStatus && !this.#homeStatus.initialized) {
          rows.push({ kind: "quick", id: "init-home", title: "初始化 Home", subtitle: this.#homeStatus.home, badge: "推荐", badgeTone: "accent" });
        }
        rows.push({ kind: "quick", id: "scan-dir", title: "扫描目录", subtitle: "批量发现本地 Git 仓库", badge: "扫描", badgeTone: "info" });
        rows.push({ kind: "quick", id: "add-project", title: "登记项目", subtitle: "按路径录入单个仓库", badge: "新建", badgeTone: "accent" });
      }
      for (const entry of this.#moduleEntries.get(1) ?? []) {
        if (matches(`${entry.id} ${entry.title} ${entry.subtitle}`)) {
          rows.push({ kind: "entry", module: 1, tag: String(entry.detail.category ?? "项目"), entry });
        }
      }
    } else if (this.#tab === "knowledge") {
      if (!this.#readOnly) {
        rows.push({ kind: "quick", id: "new-note", title: "新建笔记", subtitle: "登记 Markdown 知识文档", badge: "新建", badgeTone: "accent" });
        rows.push({ kind: "quick", id: "chat-note", title: "AI 起草笔记", subtitle: "在对话中协同编写草案", badge: "AI", badgeTone: "info" });
      }
      for (const entry of this.#moduleEntries.get(5) ?? []) {
        if (matches(`${entry.id} ${entry.title} ${entry.subtitle}`)) {
          rows.push({ kind: "entry", module: 5, tag: "笔记", entry });
        }
      }
    } else if (this.#tab === "resources") {
      if (!this.#readOnly) {
        rows.push({ kind: "quick", id: "preset-create", title: "新建预设", badge: "预设", badgeTone: "accent" });
        rows.push({ kind: "quick", id: "preset-import", title: "导入预设", badge: "导入", badgeTone: "info" });
        rows.push({ kind: "quick", id: "capability-add", title: "添加能力", badge: "工具", badgeTone: "info" });
      }
      for (const entry of this.#moduleEntries.get(2) ?? []) {
        if (matches(`${entry.id} ${entry.title} ${entry.subtitle}`)) {
          rows.push({ kind: "entry", module: 2, tag: entry.detail.draft ? "预设草稿" : "预设", entry });
        }
      }
      for (const entry of this.#moduleEntries.get(3) ?? []) {
        if (matches(`${entry.id} ${entry.title} ${entry.subtitle}`)) {
          rows.push({ kind: "entry", module: 3, tag: "扩展工具", entry });
        }
      }
    } else if (this.#tab === "approvals") {
      for (const operation of this.#approvals) {
        if (matches(`${operation.command} ${operation.digest} ${JSON.stringify(operation.plan.intent)}`)) {
          rows.push({ kind: "approval", operation });
        }
      }
    } else if (this.#tab === "system") {
      rows.push({ kind: "quick", id: "doctor", title: "环境诊断", subtitle: "检查 Home 与依赖状态", badge: "诊断", badgeTone: "ok" });
      rows.push({ kind: "quick", id: "live", title: "CLI 探测", subtitle: "检查各 CLI 可用版本", badge: "探测", badgeTone: "info" });
      if (!this.#readOnly) {
        rows.push({ kind: "quick", id: "upgrade", title: "升级产品", badge: "维护", badgeTone: "warn" });
      }
      for (const entry of this.#moduleEntries.get(6) ?? []) {
        if (matches(`${entry.id} ${entry.title}`)) rows.push({ kind: "entry", module: 6, tag: "产品状态", entry });
      }
      for (const entry of this.#moduleEntries.get(4) ?? []) {
        if (matches(`${entry.id} ${entry.title} ${entry.subtitle}`)) rows.push({ kind: "entry", module: 4, tag: "工作台", entry });
      }
    }
    return query ? rows.filter((row) => row.kind !== "quick" || matches(`${row.title} ${row.subtitle ?? ""} ${row.id}`)) : rows;
  }

  #detailActions(): DetailActionItem[] {
    const detail = this.#detail;
    if (!detail) return [];
    const actions: DetailActionItem[] = [];
    if (detail.module === 1) {
      actions.push({
        id: "open-env",
        title: "项目环境",
        badge: "进入",
        badgeTone: "accent",
        run: () => this.#onOpenProjectEnv(detail.entry.id),
      });
    }
    if (detail.module === 5) {
      actions.push({
        id: "editor",
        title: "外部编辑",
        badge: "$EDITOR",
        badgeTone: "accent",
        run: () => {
          if (this.#readOnly) { this.#error = "只读模式下不可修改共享笔记"; return; }
          this.#onBookshelfEditor(detail.entry.id, String(detail.detail.content ?? ""));
        },
      });
      actions.push({
        id: "chat",
        title: "AI 协助",
        badge: "对话",
        badgeTone: "info",
        run: () => this.#onBookshelfChat(detail.entry.id),
      });
    }
    for (const spec of detail.actions) {
      actions.push({
        id: spec.id,
        title: translateHomeActionTitle(spec.id, spec.title),
        badge: spec.read ? "只读" : "生成计划",
        badgeTone: spec.read ? "ok" : "muted",
        run: () => this.#startForm(detail.module, spec, detail.entry),
      });
    }
    actions.push({
      id: "back",
      title: "返回列表",
      run: () => {
        this.#detail = undefined;
        this.#saveRoute();
      },
    });
    return actions;
  }

  #enterSubFlow(mode: OnboardingSubFlow): void {
    this.#subFlow = mode;
    this.#error = "";
    this.#notice = "";
    if (mode === "scan-input") this.#flowInput.setValue(join(homedir(), "Codefield"));
    else this.#flowInput.setValue("");
  }

  async #submitSubFlowInput(raw: string): Promise<void> {
    if (this.#submitting || this.#readOnly) return;
    if (this.#subFlow === "scan-input") {
      if (!raw) { this.#error = "请输入要扫描的项目上级目录路径"; this.#onChanged(false); return; }
      await this.#work(async () => {
        const [{ directory, candidates }] = await Promise.all([
          call(this.#socket, "home.scan", { directory: raw }),
          this.#moduleEntries.has(1) ? Promise.resolve(undefined) : this.#fetchModule(1),
        ]);
        const registered = new Set((this.#moduleEntries.get(1) ?? []).map((e) => e.id));
        this.#scanCandidates = candidates.map((item) => ({
          ...item,
          alreadyRegistered: registered.has(item.id),
          selected: !registered.has(item.id),
        }));
        this.#scanCursor = 0;
        if (!candidates.length) {
          this.#notice = `目录 ${directory} 下未发现新的 Git 仓库`;
          return;
        }
        this.#subFlow = "scan-pick";
        this.#notice = `在 ${directory} 发现 ${candidates.length} 个 Git 仓库`;
      });
    } else if (this.#subFlow === "add-path") {
      if (!raw) { this.#error = "请输入本地项目目录路径"; this.#onChanged(false); return; }
      this.#pendingPath = raw;
      const suggested = raw.split("/").filter(Boolean).pop() ?? "project";
      this.#subFlow = "add-id";
      this.#flowInput.setValue(suggested);
      this.#onChanged(false);
    } else if (this.#subFlow === "add-id") {
      if (!raw) { this.#error = "请输入项目 ID"; this.#onChanged(false); return; }
      await this.#work(async () => {
        ++this.#loadToken;
        this.#loading = false;
        await call(this.#socket, "home.project.edit", { action: "add", project: raw, path: this.#pendingPath });
        this.#subFlow = undefined;
        await Promise.all([this.#refreshHomeStatus(), this.#fetchModule(1)]);
        this.#cursor = Math.max(0, Math.min(this.#listRows().length - 1, this.#cursor));
        this.#saveRoute();
        this.#notice = `已登记项目「${raw}」`;
        this.#onWorkspaceChanged();
      });
    }
  }

  async #runInitHome(): Promise<void> {
    await this.#work(async () => {
      ++this.#loadToken;
      this.#loading = false;
      const { status, created } = await call(this.#socket, "home.init", {});
      this.#homeStatus = status;
      await Promise.all([this.#refreshHomeStatus(), this.#fetchModule(1)]);
      this.#cursor = Math.max(0, Math.min(this.#listRows().length - 1, this.#cursor));
      this.#saveRoute();
      this.#notice = created.length ? `已初始化 Home Repo（创建 ${created.length} 项结构）` : "Home Repo 已完成初始化";
      this.#onWorkspaceChanged();
    });
  }

  async #importScanned(): Promise<void> {
    const selected = this.#scanCandidates.filter((c) => c.selected);
    if (!selected.length) { this.#error = "请至少勾选一个项目（空格勾选）"; return; }
    await this.#work(async () => {
      ++this.#loadToken;
      this.#loading = false;
      let count = 0;
      for (const c of selected) {
        const action = c.alreadyRegistered ? "update" : "add";
        await call(this.#socket, "home.project.edit", {
          action,
          project: c.id,
          name: c.name,
          path: c.path,
          ...(c.guidance ? { guidance: c.guidance } : {}),
        });
        count += 1;
      }
      this.#subFlow = undefined;
      this.#scanCandidates = [];
      await Promise.all([this.#refreshHomeStatus(), this.#fetchModule(1)]);
      this.#cursor = Math.max(0, Math.min(this.#listRows().length - 1, this.#cursor));
      this.#saveRoute();
      this.#notice = `已登记 ${count} 个项目`;
      this.#onWorkspaceChanged();
    });
  }

  #runQuickAction(id: string): void {
    const findGlobal = (module: number, actionId: string) =>
      (this.#globalActions.get(module) ?? []).find((a) => a.id === actionId);

    switch (id) {
      case "init-home": void this.#runInitHome(); break;
      case "scan-dir": this.#enterSubFlow("scan-input"); break;
      case "add-project": this.#enterSubFlow("add-path"); break;
      case "new-note": {
        const spec = findGlobal(5, "bookshelf-add");
        if (spec) this.#startForm(5, spec);
        break;
      }
      case "chat-note": this.#onBookshelfChat(); break;
      case "preset-create": {
        const spec = findGlobal(2, "preset-create");
        if (spec) this.#startForm(2, spec);
        break;
      }
      case "preset-import": {
        const spec = findGlobal(2, "preset-import");
        if (spec) this.#startForm(2, spec);
        break;
      }
      case "capability-add": {
        const spec = findGlobal(3, "capability-add");
        if (spec) this.#startForm(3, spec);
        break;
      }
      case "doctor":
      case "live":
      case "upgrade": {
        const spec = findGlobal(6, id) ?? { id, title: translateHomeActionTitle(id, id), fields: [], read: id !== "upgrade" };
        this.#startForm(6, spec);
        break;
      }
    }
  }

  #startForm(module: number, action: HomeActionSpec, entry?: HomeModuleEntry): void {
    if (!action.read && this.#readOnly) {
      this.#error = "只读模式下不可执行修改操作";
      return;
    }
    if (!action.fields.length) {
      void this.#submitAction(module, action, entry, {});
      return;
    }
    const values: Record<string, string> = {};
    for (const [name, , def] of action.fields) values[name] = def;
    this.#form = { module, action, entry, values, field: 0, touched: new Set<number>() };
    this.#fieldInput.focused = true;
    this.#fieldInput.setValue(action.fields[0]?.[2] ?? "");
  }

  #syncField(nextIndex: number): void {
    if (!this.#form) return;
    const fields = this.#form.action.fields;
    const current = fields[this.#form.field];
    if (current) this.#form.values[current[0]] = this.#fieldInput.getValue();
    this.#form.field = Math.max(0, Math.min(fields.length - 1, nextIndex));
    this.#fieldInput.setValue(this.#form.values[fields[this.#form.field]![0]] ?? "");
  }

  async #submitAction(module: number, action: HomeActionSpec, entry: HomeModuleEntry | undefined, values: Record<string, string>): Promise<void> {
    if (!action.read && this.#readOnly) { this.#error = "只读模式下不可写"; return; }
    await this.#work(async () => {
      const args = [
        "home-action", action.id, `--module=${module}`,
        ...(entry ? [`--item=${entry.id}`] : []),
        `--values=${JSON.stringify(values)}`,
      ];
      const res = await runLoungeTaskJson<HomeActionResult>(this.#command, args, 25_000);
      this.#form = undefined;
      if (res.kind === "approval") {
        if (res.projectTarget?.project) {
          this.#onOpenProjectApprovals(res.projectTarget);
          return;
        }
        await this.#refreshApprovalCount();
        this.#tab = "approvals";
        this.#detail = undefined;
        this.#approvalDetail = { operation: res.operation, diff: res.diff, actionCursor: 0 };
        this.#notice = "已生成变更计划，请审阅 Diff 后确认执行";
        this.#onChanged(true);
        return;
      }
      if (res.kind === "noop") {
        this.#notice = res.diagnostics.join("; ") || "当前状态已满足，无需变更";
        return;
      }
      this.#resultView = {
        title: translateHomeActionTitle(action.id, action.title),
        code: res.code,
        facts: res.facts,
        diagnostics: res.diagnostics,
        unknowns: res.unknowns ?? [],
      };
      this.#notice = res.diagnostics.join("; ") || `${translateHomeActionTitle(action.id, action.title)} 已完成`;
      await this.loadTab(this.#tab, this.#detail?.entry.id, this.#detail?.module);
    });
  }

  async submitDraftUpdate(noteId: string, draftText: string): Promise<void> {
    await this.#submitAction(
      5,
      { id: "bookshelf-update", title: "更新共享知识笔记", fields: [], read: false },
      { id: noteId, title: noteId, subtitle: "", detail: {} },
      { draftText },
    );
  }

  async #work(run: () => Promise<void>, resetScroll = false): Promise<void> {
    if (this.#submitting) return;
    this.#submitting = true;
    this.#error = "";
    this.#onChanged(false);
    try {
      await run();
    } catch (error) {
      this.#error = error instanceof Error ? error.message : "操作失败";
    } finally {
      this.#submitting = false;
      this.#onChanged(resetScroll);
    }
  }

  handleInput(data: string): boolean {
    if (this.#submitting || this.#applying) return true;

    if (this.#subFlow === "scan-pick") {
      if (matchesKey(data, "escape")) { this.#subFlow = undefined; }
      else if (matchesKey(data, "up")) this.#scanCursor = Math.max(0, this.#scanCursor - 1);
      else if (matchesKey(data, "down")) this.#scanCursor = Math.min(Math.max(0, this.#scanCandidates.length - 1), this.#scanCursor + 1);
      else if (data === " ") {
        const item = this.#scanCandidates[this.#scanCursor];
        if (item) item.selected = !item.selected;
      } else if (matchesKey(data, "enter")) void this.#importScanned();
      this.#onChanged(false);
      return true;
    }

    if (this.#subFlow) {
      if (matchesKey(data, "escape")) this.#subFlow = undefined;
      else if (data === "\x15" || matchesKey(data, "ctrl+u")) this.#flowInput.setValue("");
      else this.#flowInput.handleInput(data);
      this.#onChanged(false);
      return true;
    }

    if (this.#form) {
      if (matchesKey(data, "escape")) this.#form = undefined;
      else if (matchesKey(data, "tab") || matchesKey(data, "down")) {
        if (this.#form.field + 1 < this.#form.action.fields.length) this.#syncField(this.#form.field + 1);
      } else if (matchesKey(data, "up")) {
        if (this.#form.field > 0) this.#syncField(this.#form.field - 1);
      } else if (matchesKey(data, "enter")) {
        const cur = this.#form.action.fields[this.#form.field];
        if (cur) this.#form.values[cur[0]] = this.#fieldInput.getValue();
        void this.#submitAction(this.#form.module, this.#form.action, this.#form.entry, this.#form.values);
      } else {
        const idx = this.#form.field;
        if (!this.#form.touched.has(idx)) {
          if (matchesKey(data, "backspace")) this.#form.touched.add(idx);
          else if (data.length > 0 && !data.startsWith("\x1b") && data.charCodeAt(0) >= 32) {
            const defVal = this.#form.action.fields[idx]?.[2] ?? "";
            if (defVal && this.#fieldInput.getValue() === defVal) this.#fieldInput.setValue("");
            this.#form.touched.add(idx);
          }
        }
        this.#fieldInput.handleInput(data);
      }
      this.#onChanged(false);
      return true;
    }

    if (this.#resultView) {
      if (matchesKey(data, "escape") || matchesKey(data, "enter")) this.#resultView = undefined;
      this.#onChanged(false);
      return true;
    }

    if (this.#approvalDetail) {
      const canApply = this.#approvalDetail.operation.state === "awaiting" && !this.#readOnly;
      if (matchesKey(data, "escape")) {
        this.#approvalDetail = undefined;
        void this.loadTab("approvals");
        return true;
      }
      if (canApply && (matchesKey(data, "up") || matchesKey(data, "down"))) {
        this.#approvalDetail.actionCursor = this.#approvalDetail.actionCursor === 0 ? 1 : 0;
      } else if (matchesKey(data, "enter")) {
        if (canApply && this.#approvalDetail.actionCursor === 0) void this.#applyApproval(this.#approvalDetail.operation);
        else {
          this.#approvalDetail = undefined;
          void this.loadTab("approvals");
        }
      }
      this.#onChanged(false);
      return true;
    }

    if (this.#detail) {
      const actions = this.#detailActions();
      if (matchesKey(data, "escape")) {
        this.#detail = undefined;
        this.#saveRoute();
        this.#onChanged(true);
        return true;
      }
      if (matchesKey(data, "up")) this.#detail.actionCursor = Math.max(0, this.#detail.actionCursor - 1);
      else if (matchesKey(data, "down")) this.#detail.actionCursor = Math.min(actions.length - 1, this.#detail.actionCursor + 1);
      else if (matchesKey(data, "enter")) actions[this.#detail.actionCursor]?.run();
      this.#onChanged(false);
      return true;
    }

    if (this.#searching) {
      if (matchesKey(data, "enter")) { this.#searching = false; this.#cursor = 0; }
      else if (matchesKey(data, "escape")) { this.#searching = false; this.#filter = ""; this.#cursor = 0; }
      else if (matchesKey(data, "backspace")) { this.#filter = this.#filter.slice(0, -1); this.#cursor = 0; }
      else if (/^[ -~]$/u.test(data) || [...data].every((c) => c >= " ")) { this.#filter += data; this.#cursor = 0; }
      this.#onChanged(false);
      return true;
    }

    if (matchesKey(data, "escape")) {
      if (this.#filter) { this.#filter = ""; this.#cursor = 0; this.#onChanged(false); return true; }
      return false;
    }

    const tabNum = ["1", "2", "3", "4", "5"].indexOf(data);
    if (tabNum >= 0 && TABS[tabNum]) {
      this.#filter = "";
      this.#cursor = 0;
      void this.loadTab(TABS[tabNum]!.id);
      return true;
    }

    if (matchesKey(data, "left") || matchesKey(data, "right")) {
      const idx = TABS.findIndex((t) => t.id === this.#tab);
      const next = Math.max(0, Math.min(TABS.length - 1, idx + (matchesKey(data, "left") ? -1 : 1)));
      if (TABS[next] && TABS[next]!.id !== this.#tab) {
        this.#filter = "";
        this.#cursor = 0;
        void this.loadTab(TABS[next]!.id);
      }
      return true;
    }

    const rows = this.#listRows();
    if (data === "/") this.#searching = true;
    else if (matchesKey(data, "up")) this.#cursor = Math.max(0, this.#cursor - 1);
    else if (matchesKey(data, "down")) this.#cursor = Math.min(Math.max(0, rows.length - 1), this.#cursor + 1);
    else if (matchesKey(data, "enter")) {
      const row = rows[this.#cursor];
      if (!row) return true;
      if (row.kind === "quick") this.#runQuickAction(row.id);
      else if (row.kind === "entry") void this.#openModuleDetail(row.module, row.entry.id);
      else if (row.kind === "approval") void this.openApprovalDigest(row.operation.digest);
    }
    this.#onChanged(false);
    return true;
  }

  renderLines(width: number): string[] {
    const awaitingCount = this.#approvals.filter((op) => op.state === "awaiting").length;
    const tabItems: TabItem[] = TABS.map((t) => ({
      id: t.id,
      label: t.label,
      badge: t.id === "approvals" && awaitingCount > 0 ? String(awaitingCount) : undefined,
    }));

    const lines: string[] = [
      ...renderSectionHeading("Home 管理台", this.#homeStatus?.home, width),
      "",
      ...renderTabBar(tabItems, this.#tab, width),
      "",
    ];
    if (this.#notice) lines.push(...renderNoticeBanner(this.#notice, "ok", width), "");
    if (this.#error) lines.push(...renderNoticeBanner(this.#error, "err", width), "");

    if (this.#subFlow === "scan-pick") {
      lines.push(...renderCard({
        title: "勾选需要导入的 Git 仓库",
        badgeText: `${this.#scanCandidates.filter((c) => c.selected).length}/${this.#scanCandidates.length}`,
        badgeTone: "accent",
        tone: "accent",
        width,
        lines: renderSelectableList(
          this.#scanCandidates.map((item) => ({
            title: `${item.selected ? "[✓]" : "[ ]"} ${item.id}`,
            subtitle: `${item.path}${item.guidance ? ` · 指导文件 ${item.guidance}` : ""}`,
            badge: item.alreadyRegistered ? "已登记" : "新仓库",
            badgeTone: item.alreadyRegistered ? "muted" : "ok",
            active: item.selected,
          })),
          this.#scanCursor,
          Math.max(20, width - 6),
          10,
        ),
      }));
      return lines;
    }

    if (this.#subFlow === "scan-input" || this.#subFlow === "add-path" || this.#subFlow === "add-id") {
      const title = this.#subFlow === "scan-input" ? "扫描目录"
        : this.#subFlow === "add-path" ? "项目目录"
        : "项目标识";
      lines.push(...renderCard({
        title,
        tone: "accent",
        width,
        lines: [
          this.#subFlow === "scan-input"
            ? "输入上级目录路径，自动发现其中的 Git 仓库。"
            : this.#subFlow === "add-path"
              ? `路径示例：${join(homedir(), "Codefield/my-repo")}`
              : `目录：${this.#pendingPath}`,
        ],
      }));
      return lines;
    }

    if (this.#form) {
      const formTitle = translateHomeActionTitle(this.#form.action.id, this.#form.action.title);
      lines.push(...renderCard({
        title: this.#form.entry ? `${formTitle} · ${this.#form.entry.id}` : formTitle,
        badgeText: this.#form.action.read ? "只读" : "计划",
        badgeTone: "info",
        tone: "accent",
        width,
        lines: renderFormFields(
          this.#form.action.fields.map(([name, label], idx) => ({
            label: translateHomeFieldLabel(name, label),
            value: idx === this.#form!.field ? this.#fieldInput.getValue() : (this.#form!.values[name] ?? ""),
          })),
          this.#form.field,
          Math.max(20, width - 6),
        ),
      }));
      return lines;
    }

    if (this.#resultView) {
      lines.push(...renderActionResultLines(
        this.#resultView.title, this.#resultView.code, this.#resultView.facts,
        this.#resultView.diagnostics, this.#resultView.unknowns, width,
      ));
      return lines;
    }

    if (this.#approvalDetail) {
      const canApply = this.#approvalDetail.operation.state === "awaiting" && !this.#readOnly;
      const choices = canApply
        ? [{ title: "确认并应用此变更计划", badge: "写入", badgeTone: "accent" as const }, { title: "返回审批列表" }]
        : [{ title: "返回审批列表" }];
      lines.push(...renderSelectableList(choices, canApply ? this.#approvalDetail.actionCursor : 0, width, 4), "");
      lines.push(...renderApprovalDetailLines(this.#approvalDetail.operation, this.#approvalDetail.diff, width));
      return lines;
    }

    if (this.#detail) {
      const { module, entry, detail } = this.#detail;
      if (module === 1) lines.push(...renderProjectDetailLines(entry, detail, width));
      else if (module === 5) lines.push(...renderKnowledgeDetailLines(entry.id, String(detail.content ?? ""), width));
      else if (module === 6) lines.push(...renderSystemOverviewLines(detail, width));
      else {
        const cat = module === 2 ? "preset" : module === 3 ? "capability" : "workbench";
        lines.push(...renderResourceDetailLines(cat, entry, detail, width));
      }
      lines.push("", `  ${ui.title("可用操作")}`);
      lines.push(...renderSelectableList(
        this.#detailActions().map((a) => ({ title: a.title, badge: a.badge, badgeTone: a.badgeTone })),
        this.#detail.actionCursor,
        width,
        8,
      ));
      return lines;
    }

    if (this.#tab === "projects" && this.#homeStatus) {
      const initState = this.#homeStatus.initialized ? "已就绪" : "尚未初始化";
      lines.push(...renderCard({
        title: "Home 工作区概览",
        badgeText: initState,
        badgeTone: this.#homeStatus.initialized ? "ok" : "warn",
        width,
        lines: renderKeyValueRows([
          { label: "Home 目录", value: this.#homeStatus.home },
          { label: "已登记项目", value: `${(this.#moduleEntries.get(1) ?? []).length} 个` },
        ], Math.max(20, width - 6)),
      }), "");
    } else if (this.#tab === "system") {
      const sysEntry = (this.#moduleEntries.get(6) ?? [])[0];
      if (sysEntry) {
        lines.push(...renderSystemOverviewLines(sysEntry.detail, width), "");
      }
    }

    if (this.#searching || this.#filter) {
      lines.push(`  ${ui.accent("筛选：")}${this.#filter}${this.#searching ? "_" : ""}`, "");
    }

    const rows = this.#listRows();
    if (!rows.length) {
      lines.push(...renderCard({
        title: this.#tab === "approvals" ? "暂无变更计划" : "当前分类暂无条目",
        width,
        lines: [this.#loading ? "正在加载数据…" : "没有匹配的条目；可按 ←→ 切换其他标签或清除筛选条件。"],
      }));
    } else {
      const items: SelectableRowItem[] = rows.map((row) => {
        if (row.kind === "quick") {
          return { title: row.title, subtitle: row.subtitle, badge: row.badge, badgeTone: row.badgeTone };
        }
        if (row.kind === "approval") {
          const st = translateState(row.operation.state);
          return {
            title: translatePlanCommand(row.operation.command),
            subtitle: `指纹 ${row.operation.digest.slice(0, 12)} · ${row.operation.plan.steps.length} 个变更步骤`,
            badge: st.label,
            badgeTone: st.tone,
            active: row.operation.state === "awaiting",
          };
        }
        return {
          title: row.entry.title,
          subtitle: row.entry.subtitle,
          badge: row.tag,
          badgeTone: row.entry.detail.draft ? "warn" : "muted",
        };
      });
      lines.push(...renderSelectableList(items, this.#cursor, width, 10));
    }
    if (this.#busy) lines.push("", `  ${ui.info("正在处理请求…")}`);
    return lines;
  }

  body(width = 88): string {
    return this.renderLines(width).join("\n");
  }

  editor(width: number): string[] {
    if (this.#subFlow === "scan-input" || this.#subFlow === "add-path" || this.#subFlow === "add-id") {
      return this.#flowInput.render(width);
    }
    return this.#form ? this.#fieldInput.render(width) : [];
  }

  help(): string {
    if (this.#submitting || this.#applying) return "正在加载或执行操作…";
    if (this.#subFlow === "scan-pick") return "↑↓ 移动 · Space 勾选/取消 · Enter 导入选中仓库 · Esc 返回";
    if (this.#subFlow) return "Enter 下一步 · Ctrl+U 清空 · Esc 取消";
    if (this.#form) return "↑↓/Tab 切换字段 · Enter 生成变更计划或执行 · Esc 取消";
    if (this.#resultView) return "PgUp/PgDn 滚动 · Enter / Esc 返回";
    if (this.#loading) return "正在加载或执行操作…";
    if (this.#approvalDetail) {
      const canApply = this.#approvalDetail.operation.state === "awaiting" && !this.#readOnly;
      return canApply ? "PgUp/PgDn 预览 Diff · ↑↓ 选择 · Enter 确认执行 · Esc 返回" : "PgUp/PgDn 滚动 · Enter / Esc 返回";
    }
    if (this.#detail) return "PgUp/PgDn 阅读 · ↑↓ 选择操作 · Enter 执行 · Esc 返回列表";
    if (this.#searching) return "输入关键字筛选 · Enter 完成 · Esc 清除";
    return "←→ / 1-5 切页 · ↑↓ 选择 · / 筛选 · Enter 进入 · Esc 关闭";
  }

  invalidate(): void {
    this.#fieldInput.invalidate();
    this.#flowInput.invalidate();
  }
}
