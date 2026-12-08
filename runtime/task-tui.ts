import { execFile, spawn, spawnSync } from "node:child_process";
import { promisify } from "node:util";
import { randomUUID } from "node:crypto";
import { mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { readFile, unlink } from "node:fs/promises";
import { homedir, tmpdir } from "node:os";
import { isAbsolute, join, resolve } from "node:path";
import {
  Editor, Input, type OverlayHandle, type OverlayOptions, ProcessTerminal, ScrollView, TuiAltScreen, VStack, decodeKittyPrintable, matchesKey,
  truncateToWidth, visibleWidth, wrapTextWithAnsi, type Component,
} from "@earendil-works/pi-tui";
import { TaskTimeline, type TimelineRow } from "./task-timeline.ts";
import type { CodexSession, CodexSessionRequests } from "./codex/manual-sessions.ts";
import { DispatchPanel } from "./dispatch-panel.ts";
import type { Dispatch } from "./dispatch-protocol.ts";
import { readGitHead } from "./dispatch-worktree.ts";
import { loungeSessionLocator, TaskError, updateMessages, type SessionLocator, type HomePlan, type Project, type RepositoryView, type Task, type TaskMessage } from "./task-protocol.ts";
import type { CuckooNotice, CuckooPreferences, PendingInput, TurnTool } from "./task-protocol.ts";
import { ApprovalPanel, type ApprovalOperation } from "./approval-panel.ts";
import { HomePanel, type HomeRouteState, type HomeSubMode, type HomeTabId } from "./home-panel.ts";
import { listWorkspaceTerminals, nativeTerminalLabel, NativeTerminalPanel, type ManagedTerminalScope, type NativeTerminal } from "./native-terminal-panel.ts";
import { ProjectEnvironmentPanel, type EnvironmentScope } from "./project-environment-panel.ts";
import { ReviewPanel } from "./review-panel.ts";
import { SettingsPanel, type SettingsTab } from "./settings-panel.ts";
import { defaultLoungeSettings, loadLoungeSettings, MIN_SIDEBAR_WIDTH, normalizeLoungeSettings } from "./lounge-settings.ts";
import { setReadOnlyRpc, call } from "./task-rpc.ts";
import { autocompleteSlashDraft, isReadOnlySlashCommand, matchSlashCommands, parseSlashCommand, type SlashCommand } from "./slash-commands.ts";
import { TaskToolPanel } from "./task-tool-panel.ts";
import { TerminalCuckoo } from "./terminal-cuckoo.ts";
import { WorkspaceInfoPanel, type SessionStatusSnapshot } from "./workspace-info-panel.ts";
import type { CompactionRecord, EphemeralQaTurn, HomeStatus, LoungeSettings, UsageStats } from "./task-protocol.ts";
import {
  renderCallout, renderCard, renderHairline, renderKeyValueRows, renderNoticeBanner,
  renderSectionHeading, renderSelectableList, translateState,
} from "./ui-components.ts";
import {
  badge as uiBadge, computeCanvasLayout, padToCanvas, renderMarkdownLines, sanitizeDisplay,
  selectionRow, surfaceLine, tintUserMessage, ui,
} from "./ui-theme.ts";

const exec = promisify(execFile);

type NoticeSelection = { id: string; taskId: string };
type WorkspaceTarget = { project?: string; scope?: string; approval?: string };
type TerminalReturn = { taskId?: string; repositoryId: string };
type ProjectEnvironment = { project: string; grants: { harness: string; operations: string[]; binding: string }[];
  tasks: EnvironmentScope[] };

type CatalogEntry = { task: Task } | { project: Project };
type Page = "catalog" | "conversation" | "project" | "repository-picker" | "dispatch" | "codex" | "tools";
const REPOSITORY_REFRESH_MS = 3_000;
type EphemeralMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  status: "streaming" | "complete" | "failed" | "interrupted";
  model?: string;
  usage?: UsageStats;
  diagnostic?: string;
};

function formatTokens(count: number): string {
  return count >= 1_000 ? `${(count / 1_000).toFixed(count >= 10_000 ? 0 : 1)}k` : String(count);
}

function formatUsage(usage?: UsageStats): string {
  if (!usage || usage.totalTokens <= 0) return "";
  const ctx = usage.contextWindow && usage.contextWindow > 0
    ? ` · 上下文 ${Math.min(100, Math.round((usage.totalTokens / usage.contextWindow) * 100))}%`
    : "";
  return ` · ↑${formatTokens(usage.input)} ↓${formatTokens(usage.output)}${ctx}`;
}

function revealSelection(view: ScrollView, index: number): void {
  const { scrollTop, viewportHeight } = view;
  if (index < scrollTop) view.scrollTo(index, { disableFollow: true });
  if (viewportHeight > 0 && index >= scrollTop + viewportHeight) {
    view.scrollTo(index - viewportHeight + 1, { disableFollow: true });
  }
}

type SendAttempt = { text: string; requestId: string; mode?: PendingInput["mode"]; assistantId?: string };
type ReadingAnchor = { row: number; line: number; column: number };
type ReadingPosition = { scrollTop: number; following: boolean; anchor?: ReadingAnchor };
type RenderedTimeline = { width: number; rows: readonly string[] };

function* wrappedTimeline({ width, rows }: RenderedTimeline) {
  const contentWidth = Math.max(1, width);
  for (const [row, text] of rows.entries()) {
    if (!text) continue;
    const lines = text.split("\n");
    for (const [line, source] of lines.entries()) {
      yield { row, line, wrapped: wrapTextWithAnsi(source.replaceAll("\t", "   "), contentWidth) };
    }
    yield { row, line: lines.length, wrapped: [""] };
  }
}

function readingAnchor(timeline: RenderedTimeline, scrollTop: number): ReadingAnchor | undefined {
  for (const { row, line, wrapped } of wrappedTimeline(timeline)) {
    if (scrollTop < wrapped.length) {
      const column = wrapped.slice(0, scrollTop).reduce((total, text) => total + visibleWidth(text), 0);
      return { row, line, column };
    }
    scrollTop -= wrapped.length;
  }
  return undefined;
}

function readingOffset(timeline: RenderedTimeline, anchor: ReadingAnchor): number {
  let offset = 0;
  for (const { row, line, wrapped } of wrappedTimeline(timeline)) {
    if (row > anchor.row || (row === anchor.row && line > anchor.line)) break;
    if (row === anchor.row && line === anchor.line) {
      let column = anchor.column;
      for (const text of wrapped.slice(0, -1)) {
        column -= visibleWidth(text);
        if (column < 0) break;
        offset++;
      }
      break;
    }
    offset += wrapped.length;
  }
  return offset;
}
type Composer = { input: Editor; name: string; attempt?: SendAttempt; retrieving?: string;
  reading?: ReadingPosition; head?: string; sendError?: string };
type AgentConversation = { dispatch: Dispatch; output: string; runId: string };
type GroupEntry = {
  key: string;
  label: string;
  repositoryId?: string;
  newChat?: true;
  projectEnv?: string;
  collapseProject?: string;
  conversation?: true;
  taskId?: string;
  heading?: true;
  agent?: { dispatchId: string; runId?: string };
  terminal?: NativeTerminal;
};
const conversationKey = (repositoryId: string) => `lounge:${repositoryId}`;
type ViewPosition = {
  page: Page;
  taskId?: string;
  selection: number;
  groupSelection: string;
  activeRepository?: string;
  navigating: boolean;
  repositoryScrollTop: number;
  composer: Composer;
  agent?: AgentConversation;
  terminalPanel?: NativeTerminalPanel;
  settingsPanel?: SettingsPanel;
  environmentPanel?: ProjectEnvironmentPanel;
  homePanel?: HomePanel;
  approvalPanel?: ApprovalPanel;
  reviewPanel?: ReviewPanel;
  infoPanel?: WorkspaceInfoPanel;
  toolTraceSelection?: number;
  timelineSelection?: number;
  panelScrollTop: number;
  editingScope: boolean;
  environmentSelection: number;
  projectAction: number;
  dispatch?: DispatchPanel;
  dispatchOrigin: "conversation" | "project";
  toolPanel?: TaskToolPanel;
  codexOrigin: "conversation" | "project";
  codexSessions: CodexSession[];
  codexSelection: number;
  codexHistory?: CodexSessionRequests["codex.history"]["result"];
  returnToHome: boolean;
  restorePanel?: () => void;
} & ReadingPosition;

function display(value: string): string {
  return value.replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f]/g, "�");
}

function agentName(harness: string): string {
  if (harness === "pi") return "Pi";
  if (harness === "codex") return "Codex";
  return harness;
}

const stateLabels: Readonly<Record<string, string>> = {
  pending: "待审批", approved: "已批准", denied: "已拒绝", running: "运行中", streaming: "回复中",
  interrupted: "已中断", stopped: "已停止", complete: "已完成", completed: "已完成", failed: "失败",
  registered: "已登记", available: "可用", unavailable: "不可用", observed: "已发现", connected: "已连接",
  revoked: "已撤销", blocked: "受阻", delivered: "已交付", conflict: "有冲突", integrated: "已集成",
  checking: "检查中", advancing: "正在更新分支", unauthorized: "未授权", "check-failed": "检查失败",
};

function stateLabel(state: string): string {
  return stateLabels[state] ?? state;
}

class TaskTerminal implements Component {
  readonly #socket: string;
  readonly #homeCommand: readonly string[];
  readonly #state: string;
  readonly #readOnly: boolean;
  readonly #tui: TuiAltScreen;
  readonly #composers = new Map<string, Composer>();
  #composer: Composer;
  #agent?: AgentConversation;
  #agentRead = 0;
  #agentNeedsRefresh?: AgentConversation;
  readonly #headReads = new WeakSet<Composer>();
  #lastHeadRead = 0;
  readonly #heading: Component = { invalidate() {}, render: (width) => this.#renderHeading(width),
    handleMouse: ({ type, button, x, y, width }) => {
      if (type !== "click" || button !== "left") return;
      const badge = this.#cuckoo.compact();
      const layout = computeCanvasLayout(width);
      if (y <= 1 && badge && width >= 20 && this.#canOpenCuckoo() && x >= layout.marginLeft + layout.innerWidth - visibleWidth(badge) - 2) {
        this.#toggleCuckoo();
        return { handled: true };
      }
      if (this.#cuckooView) return;
      if (y <= 2 && this.#hasGroups() && !this.#hasPanel() && x < layout.marginLeft + 18) {
        this.#toggleNavigation();
        return { handled: true };
      }
    },
  };
  #footerText = "";
  readonly #footer: Component = { invalidate() {}, render: (width) => this.#renderFooter(width) };
  #projectAction = 0;
  #terminalPanel?: NativeTerminalPanel;
  #environmentPanel?: ProjectEnvironmentPanel;
  #settingsPanel?: SettingsPanel;
  #homePanel?: HomePanel;
  #approvalPanel?: ApprovalPanel;
  #reviewPanel?: ReviewPanel;
  #infoPanel?: WorkspaceInfoPanel;
  #compaction?: CompactionRecord;
  #slashSelection = 0;
  #tsHomeRoute?: HomeRouteState;
  #settings: LoungeSettings = defaultLoungeSettings();
  #homeStatus?: HomeStatus;
  #ephemeralMessages: EphemeralMessage[] = [];
  #ephemeralQa?: EphemeralQaTurn;
  #tasks: Task[] = [];
  #taskMemberships = new Map<string, string[]>();
  readonly #collapsedProjects = new Set<string>();
  readonly #expandedProjects = new Set<string>();
  #escInterruptArmAt = 0;
  #nativeTerminals = new Map<string | null, NativeTerminal[]>();
  #readingNativeTerminals = false;
  #lastNativeTerminalRead = 0;
  #loungeModel?: string;
  readonly #modelView = new ScrollView({
    invalidate: () => {},
    render: (width) => this.#renderPanelView(width),
  }, { follow: "none" });
  readonly #navigationOverlay: OverlayHandle;
  readonly #navigationOverlayOptions: OverlayOptions;
  readonly #cuckoo = new TerminalCuckoo();
  readonly #cuckooOverlay: Component = {
    invalidate: () => {},
    render: (width) => this.#renderCuckooOverlay(width),
  };
  readonly #scroll = new ScrollView({
    invalidate: () => {},
    render: (width) => this.#renderBody(width),
    handleMouse: ({ type, button, y }) => {
      if (type !== "click" || button !== "left" || this.#cuckooView || this.#navigating || !this.#renderedTimeline) return;
      const anchor = readingAnchor(this.#renderedTimeline, y);
      const row = anchor && this.#timeline.rows[anchor.row];
      if (!row) return;
      if (row.type === "tool") {
        if (!this.#expandedTools.delete(row.id)) this.#expandedTools.add(row.id);
        this.#render();
        return { handled: true };
      }
      if (row.type === "dispatch.updated") {
        void this.#navigate(() => this.#openDispatch(row.projectId, row.dispatchId, true));
        return { handled: true };
      }
      if (row.type === "result.recorded") {
        void this.#navigate(() => this.#openDispatch(row.result.projectId, row.result.dispatchId, true));
        return { handled: true };
      }
    },
  }, { primary: true, follow: "end" });
  readonly #scrollBanner: Component = {
    invalidate() {},
    render: (width) => {
      const layout = computeCanvasLayout(width);
      return padToCanvas([truncateToWidth(ui.accent("↓ 查看历史中 · 按 End 回到最新"), layout.innerWidth)], layout);
    },
    handleMouse: ({ type, button }) => {
      if (type !== "click" || button !== "left") return;
      this.#scroll.scrollToEnd();
      this.#render();
      return { handled: true };
    },
  };
  readonly #slashHints: Component = {
    invalidate() {},
    render: (width) => this.#renderSlashHints(width),
  };
  readonly #repositoryNavigation = new ScrollView({
    invalidate: () => {},
    render: (width) => this.#renderNavigation(width),
    handleMouse: ({ type, button, y }) => {
      if (type !== "click" || button !== "left" || y < 2 || this.#cuckooView) return;
      const entry = this.#groupEntries()[y - 2];
      if (!entry || entry.heading) return;
      this.#openGroupEntry(entry);
      this.#render();
      return { handled: true };
    },
  }, { follow: "none" });
  readonly #scopeInput = new Input({ prompt: "已批准的范围 ID › " });
  readonly #messages = new Map<string, TaskMessage>();
  readonly #interrupting = new Set<string>();
  readonly #pendingInput = new Map<string, PendingInput>();
  readonly #turnTools = new Map<string, TurnTool>();
  readonly #expandedTools = new Set<string>();
  #toolTraceSelection?: number;
  #homePlans: HomePlan[] = [];
  #timeline = new TaskTimeline();
  #timelineTextRows: string[] = [];
  #renderedTimeline?: RenderedTimeline;
  #catalog: CatalogEntry[] = [];
  #selection = 0;
  #repositories: RepositoryView[] = [];
  #registeredProjects: Project[] = [];
  #tasksByProject = new Map<string, Task[]>();
  #timelineSelection?: number;
  #pendingApprovals = 0;
  #repositoryRead = 0;
  #lastRepositoryRead = 0;
  #groupSelection = "";
  #activeRepository?: string;
  #environment?: ProjectEnvironment;
  #environmentError = "";
  #environmentRead = 0;
  #environmentSelection = 0;
  #navigating = false;
  #repositoryPicker: Project[] = [];
  #pickerOrigin: Page = "conversation";
  #editingScope = false;
  #repairAttempt?: { sequence: number; requestId: string };
  #deliveryAttempt?: { key: string; requestId: string };
  #lastSeq = 0;
  #page: Page = "catalog";
  #task?: Task;
  #dispatch?: DispatchPanel;
  #toolPanel?: TaskToolPanel;
  #dispatchOrigin: "conversation" | "project" = "conversation";
  #codexOrigin: "conversation" | "project" = "conversation";
  #codexSessions: CodexSession[] = [];
  #codexSelection = 0;
  #codexHistory?: CodexSessionRequests["codex.history"]["result"];
  #timer?: ReturnType<typeof setInterval>;
  #noticesTimer?: ReturnType<typeof setInterval>;
  #pollingNotices = false;
  #cuckooView?: ViewPosition;
  #returnPosition?: ViewPosition;
  #cuckooError = "";
  #exitAfterApproval = false;
  #latestNoticeAt?: number;
  readonly #latestNoticeIds = new Set<string>();
  #polling = false;
  #submitting = false;
  #opening = false;
  #notice = "";
  #connectionError = "";
  #closed = false;
  #homeOpen = false;
  #returnToHome = false;

  constructor(socketPath: string, homeCommand: readonly string[], state: string, readOnly: boolean) {
    this.#socket = socketPath;
    this.#homeCommand = homeCommand;
    this.#state = state;
    this.#readOnly = readOnly;
    try { this.#settings = loadLoungeSettings(state); } catch { this.#settings = defaultLoungeSettings(); }
    this.#tui = new TuiAltScreen(new ProcessTerminal(), true);
    this.#composer = this.#createComposer("Lounge");
    const editor: Component = {
      invalidate: () => {
        this.#composer.input.invalidate();
        this.#scopeInput.invalidate();
        this.#dispatch?.invalidate();
        this.#settingsPanel?.invalidate();
        this.#homePanel?.invalidate();
      },
      render: (width) => {
        if (this.#approvalPanel || this.#infoPanel || this.#timelineSelection !== undefined || this.#toolTraceSelection !== undefined) return [];
        const layout = computeCanvasLayout(width);
        if (this.#terminalPanel) return padToCanvas(this.#terminalPanel.editor(layout.innerWidth), layout);
        if (this.#environmentPanel) return padToCanvas(this.#environmentPanel.editor(layout.innerWidth), layout);
        if (this.#settingsPanel) return padToCanvas(this.#settingsPanel.editor(layout.innerWidth), layout);
        if (this.#homePanel) return padToCanvas(this.#homePanel.editor(layout.innerWidth), layout);
        if (this.#reviewPanel) return padToCanvas(this.#reviewPanel.editor(layout.innerWidth), layout);
        if (this.#page === "conversation") return padToCanvas(this.#renderEditor(layout.innerWidth), layout);
        const lines = this.#editingScope ? this.#scopeInput.render(layout.innerWidth)
          : this.#page === "dispatch" ? this.#dispatch?.editor(layout.innerWidth) ?? [] : [];
        return lines.length ? padToCanvas([renderHairline(layout.innerWidth), ...lines], layout) : [];
      },
    };
    this.#navigationOverlayOptions = {
      anchor: "top-left",
      width: this.#settings.sidebarWidth,
      minWidth: MIN_SIDEBAR_WIDTH,
      maxHeight: "100%",
      nonCapturing: true,
      visible: () => this.#navigating && !this.#hasPanel(),
    };
    this.#navigationOverlay = this.#tui.showOverlay(this.#repositoryNavigation, this.#navigationOverlayOptions);
    const footerBorder: Component = {
      invalidate() {},
      render: (width) => {
        const layout = computeCanvasLayout(width);
        return padToCanvas([renderHairline(layout.innerWidth)], layout);
      },
    };
    const bottomSpacer: Component = {
      invalidate() {},
      render: () => [""],
    };
    const showScrollBanner = () => this.#page === "conversation" && !this.#agent && !this.#scroll.isFollowingEnd
      && !this.#hasPanel();
    const showSlashHints = () => this.#page === "conversation" && !this.#navigating
      && !this.#hasPanel() && this.#slashHintMatches().length > 0;
    this.#tui.setLayoutRoot(new VStack([
      this.#heading,
      { component: this.#scroll, basis: 1, grow: 1, visible: () => !this.#hasPanel() },
      { component: this.#modelView, basis: 1, grow: 1, visible: () => this.#hasPanel() },
      { component: this.#scrollBanner, visible: showScrollBanner },
      { component: this.#slashHints, visible: showSlashHints },
      { component: this.#cuckooOverlay, visible: () => Boolean(this.#cuckooView) },
      footerBorder, this.#footer, editor, { component: bottomSpacer, visible: ({ height }) => height >= 22 },
    ]));
    this.#scopeInput.onSubmit = (value) => void this.#linkScope(value.trim());
    this.#scopeInput.focused = true;
    this.#tui.setFocus(this);
  }

  #createComposer(name: string): Composer {
    const plain = (text: string) => text;
    const input = new Editor(this.#tui, { borderColor: ui.dim, selectList: {
      selectedPrefix: ui.accent, selectedText: ui.accent, description: plain, scrollInfo: plain, noMatch: plain,
    } });
    input.disableSubmit = true;
    input.focused = true;
    return { input, name };
  }

  #selectComposer(task: Task): void {
    const key = `${task.id}/${this.#agent?.runId ?? ""}`;
    let composer = this.#composers.get(key);
    if (!composer) {
      composer = this.#createComposer(this.#agent ? agentName(this.#agent.dispatch.harness) : "Lounge");
      this.#composers.set(key, composer);
    }
    this.#composer = composer;
    this.#lastHeadRead = 0;
  }

  async #readRecipientHead(): Promise<void> {
    const composer = this.#composer;
    if (this.#headReads.has(composer)) return;
    this.#headReads.add(composer);
    const repositoryId = this.#activeRepository ?? this.#task?.project.id;
    const root = this.#agent?.dispatch.target.worktree ?? (this.#selectedRepository()?.project ?? this.#task?.project)?.gitRoot;
    this.#lastHeadRead = Date.now();
    try {
      const head = root ? await readGitHead(root) : "无 Git 分支";
      if (repositoryId === (this.#activeRepository ?? this.#task?.project.id) && composer.head !== head) {
        composer.head = head;
        if (this.#composer === composer) this.#tui.requestRender();
      }
    } finally {
      this.#headReads.delete(composer);
    }
  }

  #saveReading(): void {
    if (this.#page === "conversation" && !this.#cuckooView) {
      const { scrollTop, isFollowingEnd: following } = this.#scroll;
      const anchor = !following && !this.#agent && this.#renderedTimeline
        ? readingAnchor(this.#renderedTimeline, scrollTop) : undefined;
      this.#composer.reading = { scrollTop, following, anchor };
    }
  }

  #restoreReading(reading = this.#composer.reading): void {
    if (!reading || reading.following) {
      this.#scroll.scrollToEnd();
      return;
    }
    this.#render();
    this.#tui.renderNow();
    this.#applyReading(reading);
  }

  #applyReading(reading: ReadingPosition): void {
    if (reading.following) this.#scroll.scrollToEnd();
    else {
      const offset = reading.anchor && this.#renderedTimeline && !this.#agent && this.#page === "conversation"
        ? readingOffset(this.#renderedTimeline, reading.anchor) : reading.scrollTop;
      this.#scroll.scrollTo(offset, { disableFollow: true });
    }
  }

  async run(id: string, project: string, workspace?: WorkspaceTarget): Promise<void> {
    const requestedVisit = process.env.LOUNGE_CUCKOO_LOCATOR;
    const locator = requestedVisit ? JSON.parse(requestedVisit) as SessionLocator : undefined;
    if (locator && locator.taskId !== id) throw new Error("Cuckoo reminder does not match the requested task");
    if (id) await this.#open(id, locator);
    else if (project) await this.#start(project);
    else await this.#openBlankHome();
    if (workspace?.project) {
      if (!this.#registeredProjects.some(({ id }) => id === workspace.project)) throw new Error("找不到该项目登记");
      const environment = this.#openProject(workspace.project);
      if (workspace.scope) {
        const scopes = (await environment)?.tasks ?? [];
        const index = scopes.findIndex(({ task }) => task === workspace.scope);
        if (index === -1) throw new Error("找不到对应的项目任务范围");
        this.#environmentSelection = index;
      }
    }
    for (const signal of ["SIGTERM", "SIGINT", "SIGHUP"] as const) process.once(signal, () => this.#exit());
    this.#render();
    this.#tui.start();
    if (workspace?.approval) {
      this.#exitAfterApproval = true;
      if (workspace.project) this.#openProjectApprovals(workspace.approval);
      else this.#openHome({ approval: workspace.approval });
    } else if (workspace?.scope) this.#openEnvironment();
    void this.#refreshNativeTerminals();
    this.#timer = setInterval(() => void this.#poll(), 130);
    this.#noticesTimer = setInterval(() => void this.#refreshNotices(), 600);
    void this.#refreshNotices();
    const acknowledgment = process.env.LOUNGE_CUCKOO_VISIT;
    if (acknowledgment && this.#task) {
      try {
        writeFileSync(acknowledgment, JSON.stringify(locator ?? loungeSessionLocator(this.#task)), { flag: "wx", mode: 0o600 });
      } catch (error) {
        this.#notice = `Unable to confirm Cuckoo visit: ${error instanceof Error ? error.message : "unknown error"}`;
        this.#render();
      }
    }
  }

  #exit(): void {
    this.#closed = true;
    clearInterval(this.#timer);
    clearInterval(this.#noticesTimer);
    this.#tui.stop({ preserveScreen: true });
    process.exit(0);
  }

  async #openBlankHome(): Promise<void> {
    const [{ tasks, projects }, settingsResult, statusResult, models] = await Promise.all([
      this.#readWorkspace(),
      call(this.#socket, "settings.get").catch(() => undefined),
      call(this.#socket, "home.status").catch(() => undefined),
      call(this.#socket, "model.list").catch(() => undefined),
    ]);
    if (settingsResult) this.#applySettings(settingsResult.settings);
    if (statusResult) this.#homeStatus = statusResult.status;
    if (models) this.#loungeModel = models.selected;
    this.#saveReading();
    this.#task = undefined;
    this.#agent = undefined;
    this.#agentNeedsRefresh = undefined;
    this.#dispatch = undefined;
    this.#toolPanel = undefined;
    this.#activeRepository = undefined;
    this.#repositories = [];
    this.#pendingApprovals = 0;
    this.#messages.clear();
    this.#pendingInput.clear();
    this.#turnTools.clear();
    this.#homePlans = [];
    this.#compaction = undefined;
    this.#timeline = new TaskTimeline();
    this.#lastSeq = 0;
    this.#catalog = [...tasks.map((task) => ({ task })), ...projects.map((project) => ({ project }))];
    this.#page = "conversation";
    this.#navigating = false;
    this.#editingScope = false;
    this.#composer = this.#composers.get("__blank__") ?? this.#createComposer("Lounge");
    this.#composers.set("__blank__", this.#composer);
    this.#scroll.scrollToEnd();
    void this.#refreshNativeTerminals();
  }

  async #loadCatalog(): Promise<void> {
    const { tasks, projects } = await this.#readWorkspace();
    this.#saveReading();
    this.#catalog = [...tasks.map((task) => ({ task })), ...projects.map((project) => ({ project }))];
    this.#selection = 0;
    this.#page = "catalog";
    this.#navigating = false;
    this.#scroll.scrollTo(0, { disableFollow: true });
  }

  async #readWorkspace(): Promise<{ tasks: Task[]; projects: Project[] }> {
    const { tasks, projects, memberships } = await call(this.#socket, "workspace");
    const projectsByTask = new Map<string, string[]>();
    for (const { taskId, projectId } of memberships) {
      const list = projectsByTask.get(taskId) ?? [];
      list.push(projectId);
      projectsByTask.set(taskId, list);
    }
    const tasksByProject = new Map<string, Task[]>();
    for (const task of tasks) {
      for (const projectId of projectsByTask.get(task.id) ?? (task.project.kind === "home" ? [] : [task.project.id])) {
        const list = tasksByProject.get(projectId) ?? [];
        list.push(task);
        tasksByProject.set(projectId, list);
      }
    }
    this.#tasks = tasks;
    this.#taskMemberships = projectsByTask;
    this.#registeredProjects = projects;
    this.#tasksByProject = tasksByProject;
    return { tasks, projects };
  }

  async #start(project: string): Promise<void> {
    const { task } = await call(this.#socket, "start", { project });
    await this.#open(task.id);
  }

  async #open(id: string, expected?: SessionLocator, projectId?: string): Promise<void> {
    const workspace = this.#readWorkspace().catch(() => undefined);
    const hasWorkspace = this.#registeredProjects.length > 0;
    if (hasWorkspace) void workspace.then(() => this.#render());
    const [{ task, messages, lastSeq, timeline, homePlans = [], compaction, pendingInput = [], turnTools = [] }, view, models] =
      await Promise.all([call(this.#socket, "show", { id, timeline: true }), call(this.#socket, "repositories", { id }),
        call(this.#socket, "model.list", { id }).catch(() => undefined), hasWorkspace ? undefined : workspace]);
    if (projectId && !view.repositories.some(({ project }) => project.id === projectId)) {
      throw new Error("所选项目已不在此任务中");
    }
    const destination = loungeSessionLocator(task);
    if (expected && (destination.taskId !== expected.taskId || (!expected.codexThreadId &&
        (destination.repositoryId !== expected.repositoryId || destination.sessionId !== expected.sessionId)))) {
      throw new Error("The Cuckoo reminder no longer matches this task session");
    }
    let nativePanel: DispatchPanel | undefined;
    if (expected?.nativeRequestId) {
      const repository = view.repositories.find(({ project }) => project.id === expected.repositoryId);
      if (!repository) throw new Error("提醒对应的项目已不在此任务中");
      nativePanel = this.#createDispatchPanel({ ...task, project: repository.project }, true);
      await nativePanel.refresh();
      await nativePanel.openNativeRequest(expected);
    }
    const codex = !nativePanel && expected?.codexThreadId
      ? await call(this.#socket, "codex.history", { id, thread: expected.codexThreadId }) : undefined;
    if (codex && expected && (codex.session.threadId !== expected.sessionId ||
        codex.session.dispatchId !== expected.dispatchId || codex.session.runId !== expected.runId)) {
      throw new Error("The Cuckoo reminder no longer matches this Codex session");
    }
    if (codex && expected) {
      const repository = view.repositories.find((item) => item.project.id === expected.repositoryId);
      if (!repository || (codex.session.dispatchId ? codex.session.repositoryId !== repository.project.id
          : codex.session.state !== "observed" || repository.state !== "registered" || codex.session.cwd !== repository.project.path)) {
        throw new Error("The Cuckoo reminder no longer matches this repository");
      }
    }
    this.#saveReading();
    this.#task = task;
    this.#loungeModel = models?.selected;
    this.#agent = undefined;
    this.#agentNeedsRefresh = undefined;
    this.#dispatch = undefined;
    this.#toolPanel = undefined;
    this.#messages.clear();
    for (const message of messages) this.#messages.set(message.id, message);
    this.#pendingInput.clear();
    for (const input of pendingInput) this.#pendingInput.set(input.id, input);
    this.#turnTools.clear();
    for (const tool of turnTools) this.#turnTools.set(`${tool.assistantId}/${tool.id}`, tool);
    this.#homePlans = homePlans;
    this.#compaction = compaction;
    this.#timeline = new TaskTimeline(timeline);
    this.#lastSeq = lastSeq;
    this.#page = "conversation";
    this.#navigating = false;
    this.#editingScope = false;
    this.#groupSelection = `task:${id}`;
    this.#activeRepository = projectId;
    this.#ephemeralMessages = [];
    this.#ephemeralQa = undefined;
    this.#selectComposer(task);
    this.#repositories = view.repositories;
    this.#pendingApprovals = view.pendingApprovals;
    this.#lastRepositoryRead = Date.now();
    this.#refreshRecipientHead();
    this.#restoreReading();
    void this.#refreshNativeTerminals();
    if (nativePanel && expected) {
      this.#activeRepository = expected.repositoryId;
      this.#groupSelection = `dispatch:${expected.dispatchId}`;
      this.#showDispatchPanel(nativePanel, "conversation");
    } else if (codex && expected) {
      if (codex.session.dispatchId) await this.#openManagedCodex(codex.session);
      else {
        this.#codexOrigin = "conversation";
        this.#codexSessions = [codex.session];
        this.#codexSelection = 0;
        this.#codexHistory = codex;
        this.#page = "codex";
        this.#scroll.scrollTo(0, { disableFollow: true });
      }
    }
  }

  async #readRepositories(task = this.#task): Promise<void> {
    if (!task) return;
    const read = ++this.#repositoryRead;
    this.#lastRepositoryRead = Date.now();
    const view = await call(this.#socket, "repositories", { id: task.id });
    if (this.#task !== task || this.#repositoryRead !== read) return;
    this.#repositories = view.repositories;
    this.#pendingApprovals = view.pendingApprovals;
  }

  async #refreshRepositoryView(): Promise<void> {
    const task = this.#task;
    try {
      await this.#readRepositories(task);
    } catch (error) {
      if (this.#task === task) this.#notice = error instanceof Error ? error.message : "Unable to refresh repositories";
    }
    if (this.#task === task) this.#render();
  }

  async #refreshNativeTerminals(): Promise<void> {
    if (this.#readingNativeTerminals || this.#homeOpen || !this.#hasGroups()) return;
    this.#readingNativeTerminals = true;
    this.#lastNativeTerminalRead = Date.now();
    try {
      const terminals = await listWorkspaceTerminals(this.#homeCommand);
      const hadTerminals = this.#nativeTerminals.size > 0;
      this.#nativeTerminals = Map.groupBy(terminals, ({ project }) => project);
      if ((hadTerminals || terminals.length) && this.#hasGroups()) this.#tui.requestRender();
    } catch {
      return;
    } finally {
      this.#readingNativeTerminals = false;
    }
  }

  #refreshRecipientHead(): void {
    void this.#readRecipientHead();
  }

  #hasGroups(): boolean {
    return !this.#hasPanel() && ["conversation", "project", "catalog", "dispatch", "tools", "codex"].includes(this.#page);
  }

  #applySettings(settings: LoungeSettings): void {
    const normalized = normalizeLoungeSettings(settings);
    this.#settings = normalized;
    this.#navigationOverlayOptions.width = normalized.sidebarWidth;
    this.#repositoryNavigation.invalidate();
  }

  #selectedRepository(): RepositoryView | undefined {
    if (!this.#activeRepository) return this.#repositories[0];
    const repository = this.#repositories.find(({ project }) => project.id === this.#activeRepository);
    if (repository || this.#page !== "project") return repository;
    const project = this.#registeredProjects.find(({ id }) => id === this.#activeRepository);
    return project && { project, scopes: [], state: project.kind === "missing" ? "unavailable" : "registered" };
  }

  async #pickRepository(): Promise<void> {
    const { projects } = await call(this.#socket, "projects");
    const current = new Set(this.#repositories.map(({ project }) => project.id));
    this.#saveReading();
    this.#repositoryPicker = projects.filter((project) => !current.has(project.id));
    this.#pickerOrigin = this.#page;
    this.#page = "repository-picker";
    this.#navigating = false;
    this.#selection = 0;
    this.#scroll.scrollTo(0, { disableFollow: true });
  }

  async #addRepository(project: string): Promise<void> {
    if (!this.#task) return;
    await call(this.#socket, "add-repository", { id: this.#task.id, project });
    this.#page = this.#pickerOrigin;
    await this.#readRepositories();
    if (this.#page === "conversation") this.#restoreReading();
  }

  async #linkScope(scope: string): Promise<void> {
    const repository = this.#selectedRepository();
    const task = this.#task;
    if (!repository || !task || !scope) return;
    await this.#navigate(async () => {
      await call(this.#socket, "link-scope", { id: task.id, project: repository.project.id, scope });
      await this.#readRepositories();
      this.#editingScope = false;
    });
  }

  async #refreshNotices(): Promise<void> {
    if (this.#pollingNotices || this.#closed || this.#homeOpen) return;
    this.#pollingNotices = true;
    try {
      const { notices, preferences } = await call(this.#socket, "notices");
      if (this.#closed || this.#homeOpen) return;
      const changed = preferences && Object.keys(preferences).some((key) =>
        preferences[key as keyof CuckooPreferences] !== this.#cuckoo.preferences[key as keyof CuckooPreferences]);
      if (preferences) this.#cuckoo.preferences = preferences;
      const latest = Math.max(this.#latestNoticeAt ?? 0, ...notices.map(({ at }) => at));
      const incoming = this.#latestNoticeAt !== undefined && notices.some(({ id, at }) =>
        at > this.#latestNoticeAt! || (at === this.#latestNoticeAt && !this.#latestNoticeIds.has(id)));
      if (incoming && !this.#cuckoo.preferences.muted) process.stdout.write("\x07");
      if (latest !== this.#latestNoticeAt) this.#latestNoticeIds.clear();
      this.#latestNoticeAt = latest;
      for (const { id, at } of notices) if (at === latest) this.#latestNoticeIds.add(id);
      const updated = this.#cuckoo.update(notices);
      if (updated || changed || this.#cuckooError) {
        this.#cuckooError = "";
        this.#render();
      }
    } catch {
      if (!this.#closed && !this.#homeOpen && !this.#cuckooError) {
        this.#cuckooError = "提醒暂不可用";
        this.#render();
      }
    } finally {
      this.#pollingNotices = false;
    }
  }

  #canOpenCuckoo(): boolean {
    return this.#hasGroups() || this.#page === "catalog" || this.#task !== undefined;
  }

  #hasPanel(): boolean {
    return Boolean(this.#terminalPanel || this.#environmentPanel || this.#settingsPanel
      || this.#homePanel || this.#approvalPanel || this.#reviewPanel || this.#infoPanel)
      || this.#toolTraceSelection !== undefined || this.#timelineSelection !== undefined;
  }

  #viewPosition(): ViewPosition {
    this.#saveReading();
    return { page: this.#page, taskId: this.#task?.id, selection: this.#selection, composer: this.#composer,
      groupSelection: this.#groupSelection, activeRepository: this.#activeRepository, navigating: this.#navigating,
      repositoryScrollTop: this.#repositoryNavigation.scrollTop, agent: this.#agent,
      terminalPanel: this.#terminalPanel, environmentPanel: this.#environmentPanel, settingsPanel: this.#settingsPanel,
      homePanel: this.#homePanel, approvalPanel: this.#approvalPanel, reviewPanel: this.#reviewPanel,
      infoPanel: this.#infoPanel, toolTraceSelection: this.#toolTraceSelection, panelScrollTop: this.#modelView.scrollTop,
      timelineSelection: this.#timelineSelection,
      dispatch: this.#dispatch, dispatchOrigin: this.#dispatchOrigin, toolPanel: this.#toolPanel,
      codexOrigin: this.#codexOrigin, codexSessions: this.#codexSessions, codexSelection: this.#codexSelection,
      codexHistory: this.#codexHistory, editingScope: this.#editingScope, environmentSelection: this.#environmentSelection,
      projectAction: this.#projectAction,
      returnToHome: this.#returnToHome,
      scrollTop: this.#scroll.scrollTop, following: this.#scroll.isFollowingEnd,
      anchor: this.#page === "conversation" ? this.#composer.reading?.anchor : undefined };
  }

  #toggleCuckoo(): void {
    if (this.#opening) return;
    if (this.#cuckooView) {
      this.#closeCuckoo();
      this.#notice = "";
      this.#render();
    } else {
      this.#cuckooView = this.#viewPosition();
      this.#cuckooError = "";
      this.#notice = "";
      this.#render();
      void this.#refreshNotices();
    }
  }

  #closeCuckoo(): void {
    this.#cuckooView = undefined;
    this.#cuckooError = "";
  }

  async #dismissNotice(notice: CuckooNotice): Promise<void> {
    if (this.#readOnly) return;
    try {
      const { dismissed } = await call(this.#socket, "cuckoo.dismiss", { taskId: notice.locator.taskId, noticeId: notice.id });
      if (dismissed) this.#cuckoo.visit(notice.id);
    } catch {
      this.#cuckooError = "无法更新提醒，请重试";
    }
    this.#render();
  }

  #visitCuckoo(): void {
    const origin = this.#cuckooView;
    const notice = this.#cuckoo.selected;
    if (!origin || !notice) return;
    void this.#navigate(() => this.#openNotice(notice, origin));
  }

  async #openNotice(notice: CuckooNotice, origin: ViewPosition): Promise<void> {
    const { taskId, repositoryId, terminalId } = notice.locator;
    if (terminalId) {
      if (this.#readOnly) throw new Error("只读模式无法进入原生 CLI 操作");
      this.#closeCuckoo();
      const expected = JSON.stringify({ taskId, project: repositoryId, cwd: notice.projectPath });
      this.#openChild(["task", "terminal-open", terminalId, "--expected-notice", expected],
        "无法接回提醒对应的终端", notice.locator, { notice, origin });
      return;
    }
    await this.#open(notice.locator.taskId, notice.locator);
    this.#returnPosition ??= origin;
    this.#terminalPanel = undefined;
    this.#settingsPanel = undefined;
    this.#environmentPanel = undefined;
    this.#homePanel = undefined;
    this.#approvalPanel = undefined;
    this.#reviewPanel = undefined;
    this.#infoPanel = undefined;
    this.#toolTraceSelection = undefined;
    this.#timelineSelection = undefined;
    this.#returnToHome = false;
    this.#closeCuckoo();
    void this.#dismissNotice(notice);
  }

  #returnFromCuckoo(): void {
    const origin = this.#returnPosition;
    if (!origin) return;
    let restored = false;
    void this.#navigate(async () => {
      if (origin.taskId && origin.page !== "catalog") await this.#open(origin.taskId);
      this.#page = origin.page;
      this.#selection = origin.selection;
      this.#groupSelection = origin.groupSelection;
      this.#activeRepository = origin.activeRepository;
      this.#navigating = origin.navigating;
      this.#composer = origin.composer;
      this.#agent = origin.agent;
      this.#terminalPanel = origin.terminalPanel;
      this.#settingsPanel = origin.settingsPanel;
      this.#environmentPanel = origin.environmentPanel;
      this.#homePanel = origin.homePanel;
      this.#approvalPanel = origin.approvalPanel;
      this.#reviewPanel = origin.reviewPanel;
      this.#infoPanel = origin.infoPanel;
      this.#toolTraceSelection = origin.toolTraceSelection;
      this.#timelineSelection = origin.timelineSelection;
      this.#dispatch = origin.dispatch;
      this.#dispatchOrigin = origin.dispatchOrigin;
      this.#toolPanel = origin.toolPanel;
      this.#codexOrigin = origin.codexOrigin;
      this.#codexSessions = origin.codexSessions;
      this.#codexSelection = origin.codexSelection;
      this.#codexHistory = origin.codexHistory;
      this.#editingScope = origin.editingScope;
      this.#environmentSelection = origin.environmentSelection;
      this.#projectAction = origin.projectAction;
      this.#modelView.scrollTo(origin.panelScrollTop, { disableFollow: true });
      this.#returnToHome = origin.returnToHome;
      this.#returnPosition = undefined;
      this.#closeCuckoo();
      if (this.#agent && this.#task) await Promise.all([this.#refreshAgent(this.#task, this.#agent), this.#readRecipientHead()]);
      if (this.#page === "project") void this.#readEnvironment();
      this.#restoreScroll(origin);
      restored = true;
    }).then(() => { if (restored) origin.restorePanel?.(); });
  }

  #restoreScroll(position: ViewPosition): void {
    this.#render();
    // The new viewport must be measured before restoring a position on a longer page.
    this.#tui.renderNow();
    this.#repositoryNavigation.scrollTo(position.repositoryScrollTop, { disableFollow: true });
    this.#applyReading(position);
  }

  async #refreshAgent(task: Task, agent: AgentConversation): Promise<void> {
    const read = ++this.#agentRead;
    const { id, target } = agent.dispatch;
    const { dispatch, output } = await call(this.#socket, "dispatch.show", { id: task.id, dispatch: id });
    if (this.#task !== task || this.#agent !== agent || this.#agentRead !== read) return;
    if (dispatch.id !== id || dispatch.taskId !== task.id ||
      dispatch.receipt?.runId !== agent.runId || dispatch.target.project.id !== target.project.id) {
      throw new Error("The open Agent session no longer matches this run");
    }
    agent.dispatch = dispatch;
    agent.output = output;
  }

  async #poll(): Promise<void> {
    if (this.#polling || this.#closed || this.#homeOpen) return;
    if (this.#ephemeralQa?.status === "streaming") {
      this.#polling = true;
      try {
        const turn = await call(this.#socket, "qa.poll", { qaId: this.#ephemeralQa.qaId });
        this.#ephemeralQa = turn;
        const assistant = this.#ephemeralMessages.find(({ id }) => id === turn.qaId);
        if (assistant) {
          assistant.text = turn.text;
          assistant.status = turn.status;
          assistant.model = turn.model;
          assistant.usage = turn.usage;
          assistant.diagnostic = turn.diagnostic;
        }
        this.#render();
      } catch (error) {
        this.#ephemeralQa = undefined;
      } finally {
        this.#polling = false;
      }
      return;
    }
    const task = this.#task;
    if (this.#page === "catalog" || !task) return;
    this.#polling = true;
    try {
      const { events, lastSeq } = await call(this.#socket, "events", { id: task.id, after: this.#lastSeq });
      if (this.#task !== task || this.#closed) return;
      for (const event of events) {
        if (event.seq <= this.#lastSeq) continue;
        this.#timeline.append(event, this.#messages);
        updateMessages(this.#messages, event);
        if (event.type === "message.settled") this.#interrupting.delete(event.messageId);
        if (event.type === "turn.input") {
          this.#updatePendingInput(event.input);
          const composer = this.#composers.get(`${task.id}/`);
          if (composer) this.#restoreRetrievedInput(composer, event.input);
        }
        if (event.type === "turn.tool") this.#turnTools.set(`${event.tool.assistantId}/${event.tool.id}`, event.tool);
        if (event.type === "home.plan.previewed") this.#homePlans.push(event.plan);
        if (event.type === "context.compacted") this.#compaction = event.compaction;
      }
      this.#lastSeq = lastSeq;
      const agent = this.#agent;
      if (agent && (this.#agentNeedsRefresh === agent || this.#connectionError || events.some((event) =>
        (event.type === "dispatch.output" || event.type === "dispatch.updated")
        && event.dispatchId === agent.dispatch.id && event.runId === agent.runId
        && event.projectId === agent.dispatch.target.project.id))) {
        await this.#refreshAgent(task, agent);
        if (this.#agentNeedsRefresh === agent) this.#agentNeedsRefresh = undefined;
        if (this.#agent === agent) this.#render();
      }
      if (this.#connectionError || events.some((event) =>
        event.type.startsWith("repository.") || event.type === "home.plan.previewed" || event.type === "dispatch.updated" ||
        event.type === "codex.request.updated" || event.type === "dispatch.handoff" ||
        event.type === "integration.updated" || event.type === "delivery.updated")) {
        await this.#readRepositories(task);
      } else if ((this.#page === "project" || this.#pendingApprovals > 0)
        && Date.now() - this.#lastRepositoryRead >= REPOSITORY_REFRESH_MS) {
        void this.#refreshRepositoryView();
      }
      if (this.#task !== task || this.#closed) return;
      if (this.#page === "conversation" && !this.#cuckooView && Date.now() - this.#lastHeadRead >= REPOSITORY_REFRESH_MS) {
        this.#refreshRecipientHead();
      }
      if (Date.now() - this.#lastNativeTerminalRead >= REPOSITORY_REFRESH_MS) void this.#refreshNativeTerminals();
      if (this.#page === "tools") await this.#toolPanel?.refresh();
      if (events.length || this.#connectionError) {
        this.#connectionError = "";
        if (this.#page === "dispatch") await this.#dispatch?.refresh();
        this.#render();
      }
    } catch {
      if (this.#task === task && !this.#connectionError && !this.#closed) {
        this.#connectionError = "连接已断开，正在等待 Lounge 服务恢复…";
        this.#render();
      }
    } finally {
      this.#polling = false;
    }
  }

  async #navigate(action: () => Promise<void>): Promise<void> {
    if (this.#opening) return;
    this.#opening = true;
    this.#notice = "正在打开…";
    this.#render();
    try {
      await action();
      if (this.#notice === "正在打开…") this.#notice = "";
    } catch (error) {
      this.#notice = error instanceof Error ? error.message : "Navigation failed";
    } finally {
      this.#opening = false;
      this.#render();
    }
  }

  #updatePendingInput(input: PendingInput): void {
    if (input.state === "pending" || input.state === "paused") this.#pendingInput.set(input.id, input);
    else this.#pendingInput.delete(input.id);
  }

  #restoreRetrievedInput(composer: Composer, input: PendingInput): void {
    if (composer.retrieving !== input.id || input.state !== "retrieved") return;
    composer.retrieving = undefined;
    composer.attempt = undefined;
    const draft = composer.input.getExpandedText();
    composer.input.setText(draft ? `${draft}\n${input.text}` : input.text);
    composer.sendError = undefined;
  }

  async #sendReadOnly(text: string): Promise<void> {
    if (!text.trim() || this.#submitting || this.#opening || this.#ephemeralQa?.status === "streaming") return;
    const composer = this.#composer;
    const qaId = randomUUID();
    this.#submitting = true;
    composer.sendError = undefined;
    try {
      const prior = this.#ephemeralMessages
        .filter(({ status }) => status === "complete" || status === "interrupted")
        .map(({ role, text }) => ({ role, text }));
      const turn = await call(this.#socket, "qa.ask", {
        qaId,
        message: text,
        history: prior,
        ...(this.#task && { taskId: this.#task.id }),
        ...(this.#activeRepository && { project: this.#activeRepository }),
      });
      this.#ephemeralMessages.push(
        { id: `u-${qaId}`, role: "user", text, status: "complete" },
        { id: qaId, role: "assistant", text: turn.text, status: turn.status, model: turn.model },
      );
      this.#ephemeralQa = turn;
      if (composer.input.getExpandedText() === text) composer.input.setText("");
      this.#scroll.scrollToEnd();
    } catch (error) {
      composer.sendError = error instanceof Error ? error.message : "只读问答请求失败";
    } finally {
      this.#submitting = false;
      this.#render();
    }
  }

  async #send(text: string, queue = false, clearBlank = true): Promise<void> {
    if (!text.trim() || this.#submitting || this.#opening) return;
    const parsedSlash = !queue ? parseSlashCommand(text) : undefined;
    if (parsedSlash) {
      if (this.#readOnly && !isReadOnlySlashCommand(parsedSlash.name)) {
        this.#composer.sendError = `只读模式不支持 ${parsedSlash.invoked}，可用 /help 查看只读可用命令`;
        this.#render();
        return;
      }
      await this.#runSlashCommand(parsedSlash.name, parsedSlash.argument, parsedSlash.invoked);
      return;
    }
    if (this.#readOnly) {
      if (queue) {
        this.#composer.sendError = "只读内存问答不支持消息排队";
        this.#render();
        return;
      }
      await this.#sendReadOnly(text);
      return;
    }
    let task = this.#task;
    if (!task) {
      this.#submitting = true;
      this.#composer.sendError = undefined;
      const blankComposer = this.#composer;
      try {
        const started = await call(this.#socket, "start", { homeOnly: true });
        if (clearBlank && blankComposer.input.getExpandedText() === text) blankComposer.input.setText("");
        await this.#open(started.task.id);
        task = this.#task;
      } catch (error) {
        this.#composer.sendError = error instanceof Error ? error.message : "无法创建 Home 对话";
        this.#submitting = false;
        this.#render();
        return;
      }
      this.#submitting = false;
    }
    if (!task) return;
    const composer = this.#composer;
    const agent = this.#agent;
    let attempt = composer.attempt;
    if (attempt?.text !== text) {
      const assistantId = agent ? undefined : this.#currentReply()?.id;
      if (queue && !assistantId) {
        composer.sendError = "仅在回复进行中需要排队，空闲时直接 Enter 发送即可";
        this.#render();
        return;
      }
      const mode = assistantId ? queue ? "next" : "steer" : undefined;
      attempt = { text, requestId: randomUUID(), mode, assistantId };
      composer.attempt = attempt;
    }
    const { requestId, mode, assistantId } = attempt;
    this.#submitting = true;
    composer.sendError = undefined;
    try {
      if (agent) {
        await call(this.#socket, "dispatch.continue", {
          taskId: task.id, dispatchId: agent.dispatch.id, runId: agent.runId, requestId, message: text,
        });
      } else if (mode && assistantId) {
        const input = await call(this.#socket, "turn.input", { id: task.id, assistantId, requestId, message: text, mode });
        if (this.#task === task) this.#updatePendingInput(input);
      } else {
        await call(this.#socket, "send", { id: task.id, requestId, message: text });
      }
      composer.attempt = undefined;
      if (composer.input.getExpandedText() === text || composer.input.getExpandedText().trimStart().startsWith("/queue")) {
        composer.input.setText("");
      }
      if (this.#page === "conversation" && this.#composer === composer && !this.#opening) {
        this.#notice = "";
      }
    } catch (error) {
      if (error instanceof TaskError) composer.attempt = undefined;
      composer.sendError = error instanceof Error ? error.message : "消息发送失败";
    } finally {
      this.#submitting = false;
      this.#render();
    }
    void this.#poll();
  }

  async #runSlashCommand(command: string, argument: string, invoked = command): Promise<void> {
    const clearDraft = () => {
      if (this.#composer.input.getExpandedText().trimStart().startsWith("/")) this.#composer.input.setText("");
    };
    const navigate = (action: () => Promise<void>) => {
      clearDraft();
      void this.#navigate(action);
    };
    switch (command) {
      case "/new":
        clearDraft();
        if (this.#readOnly && (invoked === "/clear" || invoked === "/reset")) {
          if (this.#ephemeralQa?.status === "streaming") {
            this.#notice = "请先等待或 /stop 中断当前问答后再清空";
          } else {
            this.#ephemeralMessages = [];
            this.#ephemeralQa = undefined;
            this.#notice = "已清空只读问答历史";
          }
          this.#render();
          break;
        }
        navigate(() => this.#openBlankHome());
        break;
      case "/switch": navigate(() => this.#loadCatalog()); break;
      case "/rename":
        clearDraft();
        await this.#renameConversation(argument);
        break;
      case "/compact":
        clearDraft();
        await this.#compactConversation(argument);
        break;
      case "/fork":
        clearDraft();
        await this.#forkConversation();
        break;
      case "/stop":
        clearDraft();
        await this.#stopStreamingCommand();
        break;
      case "/copy":
        clearDraft();
        this.#copyLastReply();
        break;
      case "/export":
        clearDraft();
        this.#exportConversation(argument);
        break;
      case "/status":
        clearDraft();
        this.#openInfoPanel("status");
        break;
      case "/add-repo":
        if (!this.#task) {
          this.#notice = "请先开始或打开一个对话后再关联仓库";
          clearDraft();
          this.#render();
        } else navigate(() => this.#pickRepository());
        break;
      case "/env": {
        const target = argument || this.#activeRepository || this.#task?.project.id || this.#registeredProjects[0]?.id;
        if (!target || target === "__home__") {
          this.#notice = "暂无已登记项目；可用 /projects 或 /scan 先登记项目";
          clearDraft();
          this.#render();
          break;
        }
        clearDraft();
        this.#openProject(target);
        break;
      }
      case "/terminal": {
        const target = argument || this.#activeRepository || (this.#task?.project.kind === "home" ? undefined : this.#task?.project.id);
        clearDraft();
        this.#openTerminalPanel(target === "__home__" ? undefined : target);
        break;
      }
      case "/dispatch": navigate(() => this.#openDispatch(undefined, undefined, false)); break;
      case "/timeline":
        clearDraft();
        if (this.#timeline.dispatches().length) this.#openTimelineDispatches();
        else {
          this.#notice = "暂无时间线派遣";
          this.#render();
        }
        break;
      case "/cuckoo": clearDraft(); this.#toggleCuckoo(); break;
      case "/models":
        clearDraft();
        await this.#switchModelCommand(argument);
        break;
      case "/settings": clearDraft(); this.#openSettingsPanel("display"); break;
      case "/reload":
        clearDraft();
        await this.#reloadWorkspaceCommand();
        break;
      case "/home": clearDraft(); this.#openHome(); break;
      case "/projects":
        clearDraft();
        this.#openHome({ tab: "projects", ...(invoked === "/init" ? { subMode: "init" as const } : {}) });
        break;
      case "/scan":
        clearDraft();
        this.#openHome({ tab: "projects", subMode: "scan-input" });
        break;
      case "/add-project":
        clearDraft();
        this.#openHome({ tab: "projects", subMode: "add-path" });
        break;
      case "/kb":
        clearDraft();
        this.#openHome({ tab: "knowledge" });
        break;
      case "/presets":
        clearDraft();
        this.#openHome({ tab: "resources" });
        break;
      case "/approvals":
        clearDraft();
        this.#openApprovalsCommand();
        break;
      case "/doctor":
        clearDraft();
        this.#openHome({ tab: "system" });
        break;
      case "/deliver": {
        clearDraft();
        const repo = this.#selectedRepository();
        if (!repo) {
          this.#notice = "请先进入关联项目或打开项目环境 (/env) 后再交付";
          this.#render();
        } else if (repo.integration?.receipts[0]?.state === "conflict") {
          void this.#navigate(() => this.#repairConflict());
        } else {
          void this.#navigate(() => this.#deliverRepository());
        }
        break;
      }
      case "/tools":
        if (!this.#task) {
          this.#notice = "请先开始或打开一个对话后再查看任务工具";
          clearDraft();
          this.#render();
        } else navigate(() => this.#openToolRuns());
        break;
      case "/codex":
        if (!this.#task) {
          this.#notice = "请先打开一个关联了仓库的对话后再查看 Codex 会话";
          clearDraft();
          this.#render();
        } else navigate(() => this.#openCodexSessions());
        break;
      case "/review":
        clearDraft();
        this.#openReviewPanel(argument);
        break;
      case "/approve":
      case "/deny":
        clearDraft();
        void this.#decideLatestPendingDispatch(command === "/approve" ? "approve" : "deny");
        break;
      case "/auto-approve":
        clearDraft();
        void this.#toggleAutoApprove();
        break;
      case "/cleanup":
        clearDraft();
        void this.#cleanupWorktrees(this.#selectedRepository()?.project.id);
        break;
      case "/queue":
        if (!argument) {
          this.#composer.sendError = "用法：/queue <下一轮消息内容>";
          this.#render();
          break;
        }
        await this.#send(argument, true, false);
        break;
      case "/help":
        clearDraft();
        this.#openInfoPanel("help");
        break;
      case "/quit":
        this.#exit();
        break;
      default:
        this.#composer.sendError = `未知命令 ${command}，输入 /help 查看可用命令`;
        this.#render();
    }
  }

  #slashHintMatches(): readonly SlashCommand[] {
    const raw = this.#composer.input.getExpandedText().trimStart();
    if (!raw.startsWith("/") || /\s/.test(raw)) return [];
    return matchSlashCommands(raw).slice(0, 5);
  }

  #renderSlashHints(viewportWidth: number): readonly string[] {
    const matches = this.#slashHintMatches();
    if (!matches.length) return [];
    const active = Math.max(0, Math.min(matches.length - 1, this.#slashSelection));
    const layout = computeCanvasLayout(viewportWidth);
    const lines = matches.map(({ name, usage, description }, idx) => {
      const label = usage ?? name;
      const pad = " ".repeat(Math.max(1, 20 - visibleWidth(label)));
      const pointer = idx === active ? ui.accent("› ") : "  ";
      const text = truncateToWidth(`${pointer}${ui.accent(truncateToWidth(label, 18))}${pad}${ui.muted(description)}`, layout.innerWidth);
      return idx === active ? selectionRow(text, layout.innerWidth) : text;
    });
    return padToCanvas(lines, layout);
  }

  #openInfoPanel(tab: "help" | "status"): void {
    const panel = new WorkspaceInfoPanel({
      initialTab: tab,
      readStatus: () => this.#sessionStatusSnapshot(),
      onSelectCommand: (cmd) => {
        this.#infoPanel = undefined;
        if (cmd.usage) {
          this.#composer.input.setText(`${cmd.name} `);
          this.#composer.sendError = undefined;
          this.#render();
        } else {
          void this.#runSlashCommand(cmd.name, "", cmd.name);
        }
      },
      onChanged: () => this.#render(),
    });
    this.#infoPanel = panel;
    this.#modelView.scrollTo(0, { disableFollow: true });
    this.#render();
  }

  #sessionStatusSnapshot(): SessionStatusSnapshot {
    const messages = this.#readOnly ? this.#ephemeralMessages : [...this.#messages.values()];
    const cumulativeTokens = messages.reduce((acc, msg) => {
      const u = msg.usage;
      if (!u) return acc;
      acc.input += u.input;
      acc.output += u.output;
      acc.cacheRead += u.cacheRead;
      acc.cacheWrite += u.cacheWrite;
      acc.total += u.totalTokens;
      return acc;
    }, { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 });
    return {
      task: this.#task,
      readOnly: this.#readOnly,
      model: this.#loungeModel,
      head: this.#composer.head,
      repositories: this.#repositories.map(({ project }) => project.id),
      messageCount: messages.length,
      toolCount: this.#turnTools.size,
      dispatchCount: this.#timeline.dispatches().length,
      pendingInputCount: this.#pendingInput.size,
      latestUsage: this.#latestUsage(),
      cumulativeTokens,
      compaction: this.#compaction,
      homeStatus: this.#homeStatus,
      projectCount: this.#registeredProjects.length,
      taskCount: this.#tasks.length,
    };
  }

  async #renameConversation(title: string): Promise<void> {
    if (!this.#task) {
      this.#notice = "请先发送首条消息或打开一个对话后再重命名";
      this.#render();
      return;
    }
    if (!title) {
      this.#composer.sendError = "用法：/rename <对话标题>";
      this.#render();
      return;
    }
    try {
      const { task } = await call(this.#socket, "task.rename", { id: this.#task.id, title });
      this.#task = task;
      await this.#readWorkspace().catch(() => undefined);
      this.#notice = task.title ? `已重命名对话为：${task.title}` : "已恢复默认对话标题";
    } catch (error) {
      this.#composer.sendError = error instanceof Error ? error.message : "无法重命名对话";
    }
    this.#render();
  }

  async #compactConversation(instructions: string): Promise<void> {
    const task = this.#task;
    if (!task) {
      this.#notice = "当前为空白首页，暂无可压缩的历史对话";
      this.#render();
      return;
    }
    this.#submitting = true;
    this.#notice = "正在压缩对话上下文…";
    this.#composer.sendError = undefined;
    this.#render();
    try {
      const { compaction } = await call(this.#socket, "task.compact", {
        id: task.id,
        ...(instructions ? { instructions } : {}),
      });
      this.#compaction = compaction;
      this.#notice = `已完成上下文压缩（摘要 ${compaction.compactedCount} 条消息）`;
      await this.#poll();
    } catch (error) {
      this.#notice = "";
      this.#composer.sendError = error instanceof Error ? error.message : "上下文压缩失败";
    } finally {
      this.#submitting = false;
      this.#render();
    }
  }

  async #forkConversation(): Promise<void> {
    const task = this.#task;
    if (!task) {
      this.#notice = "请先打开一个已有对话后再分叉";
      this.#render();
      return;
    }
    await this.#navigate(async () => {
      const { task: forked } = await call(this.#socket, "task.fork", { id: task.id });
      await this.#open(forked.id);
      this.#notice = `已分叉为新对话 ${forked.title ?? forked.id.slice(0, 8)}`;
    });
  }

  async #stopStreamingCommand(): Promise<void> {
    const streaming = this.#readOnly ? this.#ephemeralQa?.status === "streaming" : Boolean(this.#currentReply());
    if (!streaming) {
      this.#notice = "当前没有正在进行的回复";
      this.#render();
      return;
    }
    this.#escInterruptArmAt = 0;
    await this.#interruptReply();
  }

  #copyLastReply(): void {
    const messages = this.#readOnly ? this.#ephemeralMessages : [...this.#messages.values()];
    const lastReply = [...messages].reverse().find((msg) => msg.role === "assistant" && msg.text.trim().length > 0);
    if (!lastReply) {
      this.#notice = "当前对话暂无可复制的回复";
      this.#render();
      return;
    }
    const res = spawnSync("pbcopy", [], { input: lastReply.text, encoding: "utf8" });
    this.#notice = res.status === 0
      ? `已复制最后一条回复到剪贴板 (${lastReply.text.length} 字符)`
      : "无法写入系统剪贴板 (pbcopy)";
    this.#render();
  }

  #exportConversation(targetArg: string): void {
    const messages = this.#readOnly ? this.#ephemeralMessages : [...this.#messages.values()];
    if (!messages.length && !this.#compaction) {
      this.#notice = "当前对话暂无可导出的消息";
      this.#render();
      return;
    }
    const baseDir = this.#selectedRepository()?.project.path
      ?? (this.#task?.project.kind !== "home" ? this.#task?.project.path : undefined)
      ?? this.#homeStatus?.home
      ?? process.cwd();
    const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
    const defaultName = `lounge-export-${(this.#task?.id ?? "readonly").slice(0, 8)}-${stamp}.md`;
    let destination: string;
    if (targetArg) {
      const expanded = targetArg.startsWith("~/") ? join(homedir(), targetArg.slice(2)) : targetArg;
      const resolved = isAbsolute(expanded) ? resolve(expanded) : resolve(baseDir, expanded);
      destination = resolved;
      try {
        if (statSync(resolved, { throwIfNoEntry: false })?.isDirectory()) {
          destination = join(resolved, defaultName);
        }
      } catch {}
    } else {
      destination = join(baseDir, defaultName);
    }
    const lines: string[] = [
      `# ${this.#task?.title ?? (this.#readOnly ? "Lounge 只读问答导出" : "Lounge 对话导出")}`,
      "",
      `- 会话 ID: \`${this.#task?.id ?? "readonly"}\``,
      `- 导出时间: ${new Date().toISOString()}`,
      ...(this.#loungeModel ? [`- 模型: \`${this.#loungeModel}\``] : []),
      ...(this.#repositories.length ? [`- 关联仓库: ${this.#repositories.map((r) => r.project.id).join(", ")}`] : []),
      ...(this.#compaction ? ["", "## 上下文压缩摘要", "", this.#compaction.summary] : []),
      "",
      "## 对话记录",
      "",
      ...messages.flatMap((msg) => [
        `### ${msg.role === "user" ? "用户" : "Lounge"}`,
        "",
        msg.text || "(空)",
        "",
      ]),
    ];
    try {
      writeFileSync(destination, lines.join("\n"), { encoding: "utf8", mode: 0o600 });
      this.#notice = `已导出对话至 ${destination}`;
    } catch (error) {
      this.#composer.sendError = `导出失败：${error instanceof Error ? error.message : "无法写入目标路径"}`;
    }
    this.#render();
  }

  async #switchModelCommand(query: string): Promise<void> {
    if (!query) {
      this.#openSettingsPanel("models");
      return;
    }
    if (this.#readOnly) {
      this.#composer.sendError = "只读模式不支持切换持久化模型";
      this.#render();
      return;
    }
    try {
      const catalog = await call(this.#socket, "model.list", this.#task ? { id: this.#task.id } : undefined);
      const q = query.toLowerCase();
      const exact = catalog.models.filter((m) => m.id.toLowerCase() === q || m.model.toLowerCase() === q);
      const matches = exact.length ? exact : catalog.models.filter((m) => m.id.toLowerCase().includes(q));
      if (matches.length === 1) {
        const chosen = matches[0]!;
        const updated = await call(this.#socket, "model.select", {
          model: chosen.id,
          ...(this.#task ? { id: this.#task.id } : {}),
        });
        this.#loungeModel = updated.selected ?? chosen.id;
        this.#notice = `已切换模型为 ${chosen.id}`;
        this.#render();
        return;
      }
      this.#composer.sendError = matches.length > 1
        ? `匹配到多个模型 (${matches.map((m) => m.id).slice(0, 3).join(", ")})，请在面板中选择`
        : `未找到已配置模型 "${query}"，已在模型面板打开配置`;
      this.#openSettingsPanel("models");
    } catch (error) {
      this.#composer.sendError = error instanceof Error ? error.message : "无法切换模型";
      this.#render();
    }
  }

  async #reloadWorkspaceCommand(): Promise<void> {
    await this.#navigate(async () => {
      const [, settingsResult, statusResult, models] = await Promise.all([
        this.#readWorkspace(),
        call(this.#socket, "settings.get").catch(() => undefined),
        call(this.#socket, "home.status").catch(() => undefined),
        call(this.#socket, "model.list", this.#task ? { id: this.#task.id } : undefined).catch(() => undefined),
      ]);
      if (settingsResult) this.#applySettings(settingsResult.settings);
      if (statusResult) this.#homeStatus = statusResult.status;
      if (models) this.#loungeModel = models.selected;
      if (this.#task) await this.#readRepositories(this.#task);
      void this.#refreshNativeTerminals();
      this.#notice = "已重新加载工作区、设置与模型状态";
    });
  }

  async #retrieveInput(): Promise<void> {
    const task = this.#task;
    const composer = this.#composer;
    const requestId = composer.retrieving ?? [...this.#pendingInput.values()]
      .find(({ state, mode }) => state === "paused" || mode === "next")?.id;
    if (!task || !requestId || this.#submitting || this.#agent) return;
    composer.retrieving = requestId;
    this.#submitting = true;
    try {
      const input = await call(this.#socket, "turn.retrieve", { id: task.id, requestId });
      this.#restoreRetrievedInput(composer, input);
      if (this.#task?.id === task.id) this.#updatePendingInput(input);
    } catch (error) {
      if (composer.retrieving === requestId) {
        if (error instanceof TaskError) composer.retrieving = undefined;
        composer.sendError = error instanceof Error ? error.message : "无法取回待发消息";
      }
    } finally {
      this.#submitting = false;
      this.#render();
    }
    void this.#poll();
  }

  #openChild(command: string[], failure: string, returnTarget?: TerminalReturn,
    visit?: { notice: CuckooNotice; origin: ViewPosition }): void {
    if (this.#homeOpen || (this.#opening && !visit)) return;
    const [cli, ...args] = this.#homeCommand;
    if (!cli) return;
    this.#homeOpen = true;
    this.#tui.stop({ preserveScreen: true });
    const child = spawn(cli, [...args, ...command], { stdio: "inherit" });
    child.once("close", (code) => {
      this.#homeOpen = false;
      if (this.#closed) return;
      this.#notice = code === 0 ? "" : failure;
      if (code === 0 && visit) void this.#dismissNotice(visit.notice);
      else if (visit) this.#cuckooView = visit.origin;
      void this.#terminalPanel?.refresh();
      this.#tui.start();
      this.#render();
      this.#tui.renderNow(true);
      void this.#refreshRepositoryView();
      void this.#refreshNativeTerminals();
      if (this.#page === "project") void this.#readEnvironment();
      if (command[1] === "terminal-open" && child.pid) void this.#nativeNotice(child.pid, returnTarget, visit?.origin);
    });
    child.once("error", () => { this.#notice = failure; });
  }

  async #nativeNotice(clientPid: number, returnTarget?: TerminalReturn,
    origin?: ViewPosition): Promise<void> {
    const path = join(this.#state, "native-terminals", `cuckoo-${clientPid}.visit`);
    let target: NoticeSelection | { returnToTask: true };
    try {
      target = JSON.parse(await readFile(path, "utf8"));
      await unlink(path);
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return;
      this.#notice = "无法读取原生终端的提醒选择";
      this.#render();
      return;
    }
    if ("returnToTask" in target) {
      if (returnTarget) void this.#navigate(async () => {
        const { taskId, repositoryId } = returnTarget;
        if (!taskId) {
          this.#terminalPanel = undefined;
          this.#environmentPanel = undefined;
          this.#openProject(repositoryId);
          return;
        }
        if (this.#task?.id !== taskId) await this.#open(taskId);
        if (!this.#repositories.some(({ project }) => project.id === repositoryId)) {
          throw new Error("原生终端对应的项目已不在此任务中");
        }
        this.#returnPosition ??= origin;
        this.#terminalPanel = undefined;
        this.#environmentPanel = undefined;
        await this.#openConversation({ key: conversationKey(repositoryId), repositoryId,
          conversation: true, label: "任务对话" });
      });
      return;
    }
    void this.#navigate(() => this.#locateNotice(target, this.#viewPosition()));
  }

  async #locateNotice(target: NoticeSelection, origin: ViewPosition): Promise<void> {
    const { notices } = await call(this.#socket, "notices");
    const notice = notices.find(({ id, locator }) => id === target.id && locator.taskId === target.taskId);
    if (!notice) throw new Error("提醒已更新，请重新打开 Cuckoo");
    await this.#openNotice(notice, origin);
  }

  #openBookshelfEditor(noteId: string, content: string): void {
    const dir = mkdtempSync(join(tmpdir(), "lounge-note-"));
    const draftPath = join(dir, "draft.md");
    try {
      writeFileSync(draftPath, content, { encoding: "utf8", mode: 0o600 });
      this.#tui.stop({ preserveScreen: true });
      const parts = (process.env.EDITOR || "vi").trim().split(/\s+/).filter(Boolean);
      const editor = parts[0] || "vi";
      const res = spawnSync(editor, [...parts.slice(1), draftPath], { stdio: "inherit" });
      this.#tui.start();
      if (res.error) {
        this.#notice = `无法打开编辑器 ${editor}: ${res.error.message}`;
        this.#render();
        return;
      }
      const nextContent = readFileSync(draftPath, "utf8");
      if (nextContent === content) {
        this.#notice = "笔记内容未变化";
        this.#render();
        return;
      }
      void this.#homePanel?.submitDraftUpdate(noteId, nextContent);
    } finally {
      try { rmSync(dir, { recursive: true, force: true }); } catch {}
    }
  }

  #openApprovalsCommand(): void {
    const project = this.#page === "project" ? (this.#selectedRepository()?.project.id ?? this.#activeRepository) : undefined;
    if (project) {
      this.#openProjectApprovals(undefined, project);
      return;
    }
    const focusApproval = [...this.#homePlans].reverse().find(Boolean)?.digest;
    this.#openHome({ tab: "approvals", ...(focusApproval ? { focusApproval } : {}) });
  }

  #openHome(options?: {
    tab?: HomeTabId;
    subMode?: HomeSubMode;
    approval?: string;
    focusApproval?: string;
    preset?: { id: string; revision: string };
  }): void {
    if (options?.approval) {
      this.#approvalPanel = new ApprovalPanel({
        command: this.#homeCommand,
        readOnly: this.#readOnly,
        initialDigest: options.approval,
        onChanged: (reset) => {
          if (reset) this.#modelView.scrollTo(0, { disableFollow: true });
          this.#render();
        },
        onExit: (applied) => {
          this.#approvalPanel = undefined;
          if (applied) {
            void this.#refreshRepositoryView();
            void this.#readWorkspace().catch(() => undefined);
          }
          if (this.#exitAfterApproval) this.#exit();
          else this.#render();
        },
      });
      this.#modelView.scrollTo(0, { disableFollow: true });
      this.#render();
      return;
    }
    this.#approvalPanel = undefined;
    this.#homePanel = new HomePanel({
      socket: this.#socket,
      command: this.#homeCommand,
      readOnly: this.#readOnly,
      initialStatus: this.#homeStatus,
      initialTab: options?.tab,
      initialSubMode: options?.subMode,
      initialRoute: this.#tsHomeRoute,
      initialApprovalDigest: options?.focusApproval,
      presetAt: options?.preset,
      onRouteChange: (route) => { this.#tsHomeRoute = route; },
      onChanged: (reset) => {
        if (reset) this.#modelView.scrollTo(0, { disableFollow: true });
        this.#render();
      },
      onWorkspaceChanged: () => {
        void this.#readWorkspace().then(() => this.#render(), () => undefined);
        void call(this.#socket, "home.status").then(({ status }) => {
          this.#homeStatus = status;
          this.#render();
        }, () => undefined);
      },
      onOpenProjectEnv: (projectId) => {
        this.#homePanel = undefined;
        this.#openProject(projectId);
      },
      onOpenProjectApprovals: (projectTarget) => {
        if (projectTarget?.project) {
          this.#homePanel = undefined;
          this.#openProjectApprovals(projectTarget.approval, projectTarget.project, () => {
            this.#openHome();
          });
        }
      },
      onBookshelfEditor: (noteId, content) => this.#openBookshelfEditor(noteId, content),
      onBookshelfChat: (noteId) => {
        this.#homePanel = undefined;
        this.#approvalPanel = undefined;
        this.#page = "conversation";
        this.#agent = undefined;
        this.#composer.input.setText(
          `请帮我草拟共享知识库笔记${noteId ? ` ${noteId}` : " <path/topic.md>"}。我确认草稿后会通过变更计划提交入库。`,
        );
        this.#composer.sendError = undefined;
        this.#render();
      },
    });
    this.#modelView.scrollTo(0, { disableFollow: true });
    this.#render();
  }

  #openHomeApprovalList(initialOperation?: { operation: ApprovalOperation; diff: string[] }): void {
    const savedHome = this.#homePanel;
    this.#homePanel = undefined;
    this.#approvalPanel = new ApprovalPanel({
      command: this.#homeCommand,
      readOnly: this.#readOnly,
      initialOperation,
      onChanged: (reset) => {
        if (reset) this.#modelView.scrollTo(0, { disableFollow: true });
        this.#render();
      },
      onExit: (applied) => {
        this.#approvalPanel = undefined;
        if (applied) void this.#readWorkspace().catch(() => undefined);
        if (savedHome) {
          this.#homePanel = savedHome;
          if (applied) void this.#homePanel.loadTab("approvals");
        }
        this.#render();
      },
    });
    this.#modelView.scrollTo(0, { disableFollow: true });
    this.#render();
  }

  #openReviewPanel(goal?: string): void {
    const repoIds = [
      ...(this.#activeRepository ? [this.#activeRepository] : []),
      ...this.#registeredProjects.map((p) => p.id),
    ];
    const projects = [...new Set(repoIds)];
    const initialProject = this.#selectedRepository()?.project.id ?? projects[0];
    this.#reviewPanel = new ReviewPanel({
      command: this.#homeCommand,
      projects,
      initialProject,
      initialGoal: goal,
      onChanged: () => this.#render(),
      onDraftToChat: (text) => {
        this.#reviewPanel = undefined;
        this.#page = "conversation";
        this.#agent = undefined;
        this.#composer.input.setText(text);
        this.#composer.sendError = undefined;
        this.#render();
      },
    });
    this.#modelView.scrollTo(0, { disableFollow: true });
    this.#render();
  }

  async #readEnvironment(): Promise<ProjectEnvironment | undefined> {
    const project = this.#selectedRepository()?.project.id;
    const [cli, ...args] = this.#homeCommand;
    if (!project || !cli) return;
    const read = ++this.#environmentRead;
    try {
      const { stdout } = await exec(cli, [...args, "task", "project-environment", project, "--json"], { timeout: 8000 });
      if (read !== this.#environmentRead || this.#selectedRepository()?.project.id !== project) return;
      this.#environment = (JSON.parse(stdout) as { facts: ProjectEnvironment }).facts;
      this.#environmentError = "";
      this.#environmentSelection = Math.max(0, Math.min(this.#environmentSelection, this.#environment.tasks.length - 1));
    } catch (error) {
      if (read !== this.#environmentRead || this.#selectedRepository()?.project.id !== project) return;
      this.#environmentError = "无法读取设备授权和环境回执。可在系统诊断中检查详细原因。";
    }
    this.#render();
    return this.#environment;
  }

  #openEnvironment(): void {
    const scope = this.#environment?.tasks[this.#environmentSelection];
    const project = this.#selectedRepository()?.project.id;
    if (!project) return;
    const panel = new ProjectEnvironmentPanel(this.#homeCommand, project, scope, this.#readOnly, (resetScroll) => {
      if (this.#environmentPanel !== panel) return;
      if (resetScroll) this.#modelView.scrollTo(0, { disableFollow: true });
      this.#render();
    }, (selection) => this.#openTerminalPanel(project, undefined, selection));
    this.#environmentPanel = panel;
    this.#modelView.scrollTo(0, { disableFollow: true });
    void panel.refresh();
  }

  #openProjectApprovals(approval?: string, project = this.#selectedRepository()?.project.id ?? this.#activeRepository,
    returnToPanel?: () => void): void {
    if (!project) return;
    this.#approvalPanel = new ApprovalPanel({
      command: this.#homeCommand,
      readOnly: this.#readOnly,
      project,
      initialDigest: approval,
      onChanged: (reset) => {
        if (reset) this.#modelView.scrollTo(0, { disableFollow: true });
        this.#render();
      },
      onExit: (applied) => {
        this.#approvalPanel = undefined;
        if (applied) {
          void this.#refreshRepositoryView();
          void this.#readEnvironment();
        }
        if (returnToPanel) {
          returnToPanel();
          return;
        }
        if (this.#exitAfterApproval) this.#exit();
        else this.#render();
      },
    });
    this.#modelView.scrollTo(0, { disableFollow: true });
    this.#render();
  }

  #openTerminalPanel(project?: string, terminal?: NativeTerminal, scope?: ManagedTerminalScope): void {
    const managed = scope ?? (terminal?.scope ? { task: terminal.scope, harness: terminal.harness } : undefined);
    const taskId = terminal ? terminal.taskId : managed && this.#repositories.some(({ project: entry }) => entry.id === project)
      ? this.#task?.id : undefined;
    const panel = new NativeTerminalPanel(this.#socket, this.#homeCommand, project, () => {
      if (this.#terminalPanel === panel && !this.#homeOpen) this.#render();
    }, (id) => this.#openChild(["task", "terminal-open", id], "无法接回该原生终端，请刷新状态",
      project ? { taskId, repositoryId: project } : undefined), terminal?.id, managed, taskId);
    this.#terminalPanel = panel;
    this.#modelView.scrollTo(0, { disableFollow: true });
    if (terminal?.status === "running") this.#openChild(["task", "terminal-open", terminal.id], "无法接回该原生终端，请刷新状态",
      project ? { taskId, repositoryId: project } : undefined);
    else void panel.refresh();
  }

  #isProjectExpanded(projectId: string): boolean {
    if (this.#collapsedProjects.has(projectId)) return false;
    if (this.#expandedProjects.has(projectId)) return true;
    if (this.#activeRepository === projectId) return true;
    if (this.#repositories.some(({ project }) => project.id === projectId)) return true;
    if ((this.#nativeTerminals.get(projectId) ?? []).some(({ status }) => status === "running")) return true;
    return false;
  }

  #toggleProjectCollapse(projectId: string, expand?: boolean): void {
    const target = expand ?? !this.#isProjectExpanded(projectId);
    if (target) {
      this.#collapsedProjects.delete(projectId);
      this.#expandedProjects.add(projectId);
    } else {
      this.#expandedProjects.delete(projectId);
      this.#collapsedProjects.add(projectId);
    }
  }

  #handleGroupInput(data: string): void {
    if (matchesKey(data, "escape") || matchesKey(data, "tab")) {
      this.#navigating = false;
      return;
    }
    const lower = data.length === 1 ? data.toLowerCase() : "";
    const rows = this.#groupEntries();
    const entries = rows.filter(({ heading }) => !heading);
    const index = entries.findIndex(({ key }) => key === this.#groupSelection);
    const selected = entries[index];
    const offset = matchesKey(data, "up") || lower === "k" ? -1 : matchesKey(data, "down") || lower === "j" ? 1 : 0;
    if (offset && entries.length) {
      const base = index >= 0 ? index : 0;
      const next = Math.max(0, Math.min(entries.length - 1, base + offset));
      this.#groupSelection = entries[next]!.key;
      revealSelection(this.#repositoryNavigation, rows.indexOf(entries[next]!) + 1);
      return;
    }
    if (matchesKey(data, "left") && selected?.repositoryId) {
      this.#toggleProjectCollapse(selected.repositoryId, false);
      this.#groupSelection = `repository:${selected.repositoryId}`;
      return;
    }
    if (matchesKey(data, "right") && selected?.collapseProject) {
      this.#toggleProjectCollapse(selected.collapseProject, true);
      return;
    }
    if (matchesKey(data, "enter") && selected) this.#openGroupEntry(selected);
  }

  #openGroupEntry(entry: GroupEntry): void {
    if (this.#opening || this.#homeOpen || this.#hasPanel()) return;
    this.#groupSelection = entry.key;
    if (entry.collapseProject) {
      this.#toggleProjectCollapse(entry.collapseProject);
    } else if (entry.newChat) {
      this.#navigating = false;
      void this.#navigate(() => this.#openBlankHome());
    } else if (entry.projectEnv) {
      this.#openProject(entry.projectEnv);
    } else if (entry.terminal && entry.repositoryId) {
      if (this.#readOnly) this.#notice = "只读工作区无法接回可交互的沙箱终端";
      else {
        this.#openProject(entry.repositoryId);
        this.#openTerminalPanel(entry.repositoryId, entry.terminal);
      }
    } else if (entry.agent && entry.repositoryId) {
      if (entry.agent.runId) void this.#navigate(() => this.#openConversation(entry));
      else void this.#navigate(() => this.#openDispatch(entry.repositoryId, entry.agent!.dispatchId, true));
    } else if (entry.taskId) {
      if (entry.taskId === this.#task?.id) {
        this.#saveReading();
        this.#page = "conversation";
        this.#agent = undefined;
        this.#navigating = false;
        this.#selectComposer(this.#task);
        this.#refreshRecipientHead();
        this.#restoreReading();
      } else {
        void this.#navigate(() => this.#open(entry.taskId!));
      }
    } else if (entry.repositoryId) this.#openProject(entry.repositoryId);
  }

  #toggleNavigation(): void {
    this.#navigating = !this.#navigating;
    if (this.#navigating) {
      const rows = this.#groupEntries();
      const visible = rows.filter(({ heading }) => !heading);
      if (!visible.some(({ key }) => key === this.#groupSelection)) {
        const preferred = this.#task ? `task:${this.#task.id}`
          : this.#activeRepository ? `repository:${this.#activeRepository}` : "home:new";
        this.#groupSelection = visible.find(({ key }) => key === preferred)?.key ?? visible[0]?.key ?? "";
      }
      const index = rows.findIndex(({ key }) => key === this.#groupSelection);
      if (index >= 0) revealSelection(this.#repositoryNavigation, index + 1);
      void this.#readWorkspace().then(() => this.#tui.requestRender(), () => {});
      void this.#refreshNativeTerminals();
    }
    this.#render();
  }

  async #openConversation(entry: GroupEntry): Promise<void> {
    const task = this.#task;
    if (!task) return;
    let agent: AgentConversation | undefined;
    if (entry.agent?.runId) {
      const { dispatchId, runId } = entry.agent;
      const { dispatch, output } = await call(this.#socket, "dispatch.show", { id: task.id, dispatch: dispatchId });
      if (dispatch.id !== dispatchId || dispatch.taskId !== task.id ||
        dispatch.receipt?.runId !== runId || dispatch.target.project.id !== entry.repositoryId) {
        throw new Error("The selected Agent session no longer matches this run");
      }
      agent = { dispatch, output, runId };
    }
    this.#saveReading();
    this.#activeRepository = entry.repositoryId;
    this.#groupSelection = entry.key;
    this.#agent = agent;
    this.#agentNeedsRefresh = agent;
    this.#page = "conversation";
    this.#navigating = false;
    this.#selectComposer(task);
    this.#refreshRecipientHead();
    this.#restoreReading();
  }

  #openProject(repositoryId?: string): Promise<ProjectEnvironment | undefined> {
    this.#saveReading();
    this.#activeRepository = repositoryId;
    if (repositoryId) this.#groupSelection = `repository:${repositoryId}`;
    this.#environment = undefined;
    this.#environmentSelection = 0;
    this.#environmentError = "";
    this.#page = "project";
    this.#navigating = false;
    this.#scroll.scrollTo(0, { disableFollow: true });
    void this.#refreshRepositoryView();
    return this.#readEnvironment();
  }

  async #decideTimelineDispatch(dispatchId: string, decision: "approve" | "deny"): Promise<void> {
    const task = this.#task;
    if (!task || this.#readOnly) return;
    await this.#navigate(async () => {
      const { dispatch } = await call(this.#socket, "dispatch.show", { id: task.id, dispatch: dispatchId });
      await call(this.#socket, "dispatch.decide", { id: task.id, dispatch: dispatch.id, digest: dispatch.digest, decision });
      this.#notice = `${decision === "approve" ? "已批准" : "已拒绝"}派遣 ${dispatchId.slice(0, 8)}`;
      await this.#poll();
    });
  }

  async #decideLatestPendingDispatch(decision: "approve" | "deny"): Promise<void> {
    const latest = [...this.#timeline.dispatches()].reverse().find((row) => row.state === "pending");
    if (!latest) {
      this.#notice = "当前对话暂无待审批派遣";
      this.#render();
      return;
    }
    await this.#decideTimelineDispatch(latest.dispatchId, decision);
  }

  async #toggleAutoApprove(): Promise<void> {
    if (!this.#task || this.#readOnly) return;
    if (!this.#task.autoApproveSandbox) {
      this.#notice = "根据 ADR-0004，每次新派遣必须人工确认，当前禁止开启自动批准";
      this.#render();
      return;
    }
    await this.#navigate(async () => {
      const { task } = await call(this.#socket, "task.auto-approve", { id: this.#task!.id, enabled: false });
      this.#task = task;
      this.#notice = "已关闭遗留自动批准标志（ADR-0004 强制逐项审批）";
    });
  }

  async #cleanupWorktrees(projectId?: string): Promise<void> {
    if (!this.#task || this.#readOnly) return;
    await this.#navigate(async () => {
      const { removed, skipped } = await call(this.#socket, "delivery.cleanup", {
        id: this.#task!.id, ...(projectId ? { project: projectId } : {}), includeAbandoned: true,
      });
      await this.#refreshRepositoryView();
      this.#notice = removed.length
        ? `已清理 ${removed.length} 个临时工作树${skipped.length ? ` · 跳过 ${skipped.length} 个活跃` : ""}`
        : `暂无可清理工作树${skipped.length ? ` · ${skipped.length} 个活跃中` : ""}`;
    });
  }

  #openTimelineDispatches(): void {
    this.#timelineSelection = 0;
    this.#modelView.scrollTo(0, { disableFollow: true });
  }

  #handleTimelineDispatches(data: string): void {
    const rows = this.#timeline.dispatches();
    const index = this.#timelineSelection ?? 0;
    const lower = data.length === 1 ? data.toLowerCase() : "";
    if (matchesKey(data, "escape")) this.#timelineSelection = undefined;
    else if (matchesKey(data, "up") || matchesKey(data, "down") || lower === "j" || lower === "k") {
      const up = matchesKey(data, "up") || lower === "k";
      this.#timelineSelection = Math.max(0, Math.min(rows.length - 1, index + (up ? -1 : 1)));
      revealSelection(this.#modelView, this.#timelineSelection);
    } else if (!this.#readOnly && (lower === "a" || lower === "x") && rows[index]?.state === "pending") {
      const row = rows[index]!;
      this.#timelineSelection = undefined;
      void this.#decideTimelineDispatch(row.dispatchId, lower === "a" ? "approve" : "deny");
      return;
    } else if (matchesKey(data, "enter") && rows[index]) {
      const { projectId, dispatchId } = rows[index];
      void this.#navigate(async () => {
        await this.#openDispatch(projectId, dispatchId, true);
        this.#timelineSelection = undefined;
      });
    }
    this.#render();
  }

  async #repairConflict(): Promise<void> {
    const task = this.#task;
    const repository = this.#selectedRepository();
    const conflict = repository?.integration?.receipts[0];
    if (!task || !repository || conflict?.state !== "conflict") return;
    if (this.#repairAttempt?.sequence !== conflict.sequence) {
      this.#repairAttempt = { sequence: conflict.sequence, requestId: randomUUID() };
    }
    await call(this.#socket, "integration.repair", { id: task.id, project: repository.project.id, ...this.#repairAttempt });
    this.#repairAttempt = undefined;
    await this.#poll();
  }

  async #deliverRepository(): Promise<void> {
    const task = this.#task;
    const repository = this.#selectedRepository();
    const delivery = repository?.delivery;
    const target = delivery?.target;
    if (!task || !repository || !target || ["checking", "advancing"].includes(delivery.state)) return;
    const key = `${task.id}/${target.id}`;
    if (this.#deliveryAttempt?.key !== key) this.#deliveryAttempt = { key, requestId: randomUUID() };
    await call(this.#socket, "delivery.submit", {
      id: task.id, project: repository.project.id, requestId: this.#deliveryAttempt.requestId, authorizationId: target.id,
    });
    this.#deliveryAttempt = undefined;
    await this.#poll();
  }

  #handleCatalogInput(data: string): void {
    const choosingRepository = this.#page === "repository-picker";
    const entries = choosingRepository ? this.#repositoryPicker : this.#catalog;
    const lower = data.length === 1 ? data.toLowerCase() : "";
    if (matchesKey(data, "up") || lower === "k") this.#selection = Math.max(0, this.#selection - 1);
    if (matchesKey(data, "down") || lower === "j") this.#selection = Math.min(Math.max(0, entries.length - 1), this.#selection + 1);
    revealSelection(this.#scroll, this.#selection);
    if (matchesKey(data, "escape")) {
      this.#page = choosingRepository ? this.#pickerOrigin : "conversation";
      if (this.#page === "conversation") this.#restoreReading();
      return;
    }
    if (!matchesKey(data, "enter")) return;
    if (choosingRepository) {
      const selected = this.#repositoryPicker[this.#selection];
      if (selected) void this.#navigate(() => this.#addRepository(selected.id));
    } else {
      const selected = this.#catalog[this.#selection];
      if (selected && "task" in selected) void this.#navigate(() => this.#open(selected.task.id));
      else if (selected && !this.#readOnly) void this.#navigate(() => this.#start(selected.project.id));
    }
  }

  async #openDispatch(repositoryId?: string, dispatchId?: string, direct = false): Promise<void> {
    const task = this.#task;
    if (!task) return;
    const origin = this.#page === "project" ? "project" : "conversation";
    const agent = origin === "conversation" ? this.#agent : undefined;
    const project = repositoryId ? this.#repositories.find(({ project }) => project.id === repositoryId)?.project
      : origin === "project" ? this.#selectedRepository()?.project : agent?.dispatch.target.project ?? this.#selectedRepository()?.project ?? task.project;
    if (!project) return;
    const panel = this.#createDispatchPanel({ ...task, project }, Boolean(repositoryId && dispatchId));
    await panel.refresh();
    if (dispatchId) await panel.open(dispatchId, direct);
    this.#saveReading();
    this.#showDispatchPanel(panel, origin);
  }

  #createDispatchPanel(task: Task, onlyProject: boolean): DispatchPanel {
    const panel = new DispatchPanel(this.#socket, task, (scroll) => {
      if (this.#dispatch !== panel) return;
      if (scroll === "top") this.#scroll.scrollTo(0, { disableFollow: true });
      this.#render();
    }, onlyProject, this.#readOnly, (id) => {
      this.#openChild(["task", "terminal-open", id], "无法接回该原生终端，请刷新状态",
        { taskId: task.id, repositoryId: task.project.id });
    }, (updated) => {
      if (this.#task?.id === updated.id) this.#task = { ...this.#task, autoApproveSandbox: updated.autoApproveSandbox };
    });
    return panel;
  }

  #showDispatchPanel(panel: DispatchPanel, origin: "project" | "conversation"): void {
    this.#dispatch = panel;
    this.#dispatchOrigin = origin;
    this.#page = "dispatch";
    this.#navigating = false;
    this.#scroll.scrollTo(0, { disableFollow: true });
  }

  async #openManagedCodex(session: CodexSession): Promise<void> {
    const { dispatchId, repositoryId, runId } = session;
    if (!dispatchId || !runId || !repositoryId || !this.#repositories.some(({ project }) => project.id === repositoryId)) {
      throw new Error("The selected Codex session no longer has a matching managed run");
    }
    await this.#openConversation({ key: `dispatch:${dispatchId}`, label: session.label, repositoryId, agent: { dispatchId, runId } });
  }

  async #openCodexSessions(): Promise<void> {
    if (!this.#task || (this.#page !== "conversation" && this.#page !== "project")) return;
    this.#saveReading();
    this.#codexOrigin = this.#page;
    this.#navigating = false;
    const { sessions } = await call(this.#socket, "codex.sessions", { id: this.#task.id });
    this.#codexSessions = sessions;
    this.#codexSelection = 0;
    this.#codexHistory = undefined;
    this.#page = "codex";
    this.#scroll.scrollTo(0, { disableFollow: true });
  }

  #handleCodexInput(data: string): void {
    const task = this.#task;
    if (!task || this.#opening) return;
    if (matchesKey(data, "escape")) {
      if (this.#codexHistory) {
        this.#codexHistory = undefined;
        this.#scroll.scrollTo(0, { disableFollow: true });
        revealSelection(this.#scroll, this.#codexSelection);
      } else {
        this.#page = this.#codexOrigin;
        if (this.#page === "conversation") this.#restoreReading();
        else this.#scroll.scrollTo(0, { disableFollow: true });
      }
      return;
    }
    if (this.#codexHistory) {
      if (matchesKey(data, "pageUp")) this.#tui.scrollBy(-8);
      else if (matchesKey(data, "pageDown")) this.#tui.scrollBy(8);
      return;
    }
    const lower = data.length === 1 ? data.toLowerCase() : "";
    if (matchesKey(data, "up") || matchesKey(data, "down") || lower === "j" || lower === "k") {
      const up = matchesKey(data, "up") || lower === "k";
      const change = up ? -1 : 1;
      this.#codexSelection = Math.max(0, Math.min(this.#codexSessions.length - 1, this.#codexSelection + change));
      revealSelection(this.#scroll, this.#codexSelection);
    } else if (matchesKey(data, "enter")) {
      const session = this.#codexSessions[this.#codexSelection];
      if (session) void this.#navigate(async () => {
        if (session.dispatchId) await this.#openManagedCodex(session);
        else {
          this.#codexHistory = await call(this.#socket, "codex.history", { id: task.id, thread: session.threadId });
          this.#scroll.scrollTo(0, { disableFollow: true });
        }
      });
    } else if (lower === "r") {
      void this.#navigate(async () => {
        const { sessions } = await call(this.#socket, "codex.sessions", { id: task.id });
        const selected = this.#codexSessions[this.#codexSelection]?.threadId;
        this.#codexSessions = sessions;
        this.#codexSelection = Math.max(0, sessions.findIndex(({ threadId }) => threadId === selected));
        revealSelection(this.#scroll, this.#codexSelection);
      });
    }
  }

  async #openToolRuns(): Promise<void> {
    const task = this.#task;
    if (!task) return;
    const panel = new TaskToolPanel(this.#socket, task.id, () => {
      if (this.#toolPanel === panel && this.#page === "tools") this.#render();
    });
    await panel.refresh();
    this.#saveReading();
    this.#toolPanel = panel;
    this.#page = "tools";
    this.#navigating = false;
    this.#scroll.scrollTo(0, { disableFollow: true });
  }

  #currentReply(): TaskMessage | undefined {
    return [...this.#messages.values()].find(({ role, status }) => role === "assistant" && status === "streaming");
  }

  async #interruptReply(): Promise<void> {
    if (this.#readOnly && this.#ephemeralQa?.status === "streaming") {
      try {
        await call(this.#socket, "qa.interrupt", { qaId: this.#ephemeralQa.qaId });
      } catch (error) {
        this.#composer.sendError = error instanceof Error ? error.message : "无法中断只读问答";
      }
      this.#render();
      return;
    }
    const task = this.#task;
    const reply = this.#currentReply();
    if (!task || !reply || this.#agent || this.#interrupting.has(reply.id)) return;
    const composer = this.#composer;
    composer.sendError = undefined;
    this.#interrupting.add(reply.id);
    this.#render();
    try {
      const { requested } = await call(this.#socket, "turn.interrupt", { id: task.id, assistantId: reply.id });
      if (!requested) this.#interrupting.delete(reply.id);
    } catch (error) {
      this.#interrupting.delete(reply.id);
      composer.sendError = error instanceof Error ? error.message : "无法请求中断";
    } finally {
      this.#render();
      void this.#poll();
    }
  }

  #openSettingsPanel(initialTab: SettingsTab = "display"): void {
    const panel = new SettingsPanel({
      socket: this.#socket,
      taskId: this.#task?.id,
      initialSettings: this.#settings,
      initialCuckoo: this.#cuckoo.preferences,
      initialHome: this.#homeStatus,
      initialTab,
      readOnly: this.#readOnly,
      onUpdate: ({ settings, cuckoo, homeChanged }) => {
        if (settings) this.#applySettings(settings);
        if (cuckoo) this.#cuckoo.preferences = cuckoo;
        if (homeChanged) {
          void this.#readWorkspace().then(() => this.#render(), () => undefined);
          void call(this.#socket, "home.status").then(({ status }) => {
            this.#homeStatus = status;
            this.#render();
          }, () => undefined);
        }
        if (this.#settingsPanel === panel && !this.#homeOpen) this.#render();
      },
    });
    this.#settingsPanel = panel;
    this.#modelView.scrollTo(0, { disableFollow: true });
    void panel.refresh();
  }

  #handleConversationEscape(): void {
    const streaming = this.#readOnly ? this.#ephemeralQa?.status === "streaming" : Boolean(this.#currentReply());
    if (!streaming) return;
    if (this.#composer.input.getExpandedText().length > 0) {
      const now = Date.now();
      if (now - this.#escInterruptArmAt > 3_000) {
        this.#escInterruptArmAt = now;
        this.#notice = "草稿非空 · 再按一次 Esc 中断回复";
        return;
      }
    }
    this.#escInterruptArmAt = 0;
    this.#notice = "";
    void this.#interruptReply();
  }

  handleInput(data: string): void {
    const printable = decodeKittyPrintable(data);
    if (printable && /^[ -~]$/u.test(printable)) data = printable;
    const lower = data.length === 1 ? data.toLowerCase() : "";
    if (matchesKey(data, "ctrl+c")) return this.#exit();
    if (this.#canOpenCuckoo() && (data === "\x1d" || matchesKey(data, "ctrl+]"))) return this.#toggleCuckoo();
    if (this.#returnPosition && (this.#cuckooView || this.#canOpenCuckoo() || ["codex", "tools", "dispatch"].includes(this.#page))
        && matchesKey(data, "ctrl+b")) return this.#returnFromCuckoo();
    if (this.#cuckooView) {
      if (matchesKey(data, "escape")) return this.#toggleCuckoo();
      if (matchesKey(data, "enter")) return this.#visitCuckoo();
      if (!this.#cuckoo.handleNavigation(data) && !this.#readOnly) {
        if (lower === "x" && this.#cuckoo.selected) void this.#dismissNotice(this.#cuckoo.selected);
      }
      this.#render();
      return;
    }
    if (this.#timelineSelection !== undefined) return this.#handleTimelineDispatches(data);
    if (this.#terminalPanel) {
      if (this.#opening) return;
      if (!this.#terminalPanel.handleInput(data)) {
        this.#terminalPanel = undefined;
        if (this.#returnToHome) {
          this.#returnToHome = false;
          this.#openHome();
          return;
        }
      }
      this.#render();
      return;
    }
    if (this.#environmentPanel) {
      if (matchesKey(data, "pageUp") || matchesKey(data, "pageDown")) {
        this.#modelView.scrollBy(matchesKey(data, "pageUp") ? -8 : 8);
      } else if (!this.#environmentPanel.handleInput(data)) {
        this.#environmentPanel = undefined;
        void this.#readEnvironment();
      }
      this.#render();
      return;
    }
    if (this.#settingsPanel) {
      if (matchesKey(data, "pageUp") || matchesKey(data, "pageDown")) {
        this.#modelView.scrollBy(matchesKey(data, "pageUp") ? -8 : 8);
      } else if (!this.#settingsPanel.handleInput(data)) {
        this.#loungeModel = this.#settingsPanel.selectedModel ?? this.#loungeModel;
        this.#settingsPanel = undefined;
      }
      this.#render();
      return;
    }
    if (this.#approvalPanel) {
      if (matchesKey(data, "pageUp") || matchesKey(data, "pageDown")) {
        this.#modelView.scrollBy(matchesKey(data, "pageUp") ? -8 : 8);
      } else if (!this.#approvalPanel.handleInput(data)) {
        this.#approvalPanel = undefined;
      }
      this.#render();
      return;
    }
    if (this.#homePanel) {
      if (matchesKey(data, "pageUp") || matchesKey(data, "pageDown")) {
        this.#modelView.scrollBy(matchesKey(data, "pageUp") ? -8 : 8);
      } else if (!this.#homePanel.handleInput(data)) {
        this.#homePanel = undefined;
      }
      this.#render();
      return;
    }
    if (this.#reviewPanel) {
      if (matchesKey(data, "pageUp") || matchesKey(data, "pageDown")) {
        this.#modelView.scrollBy(matchesKey(data, "pageUp") ? -8 : 8);
      } else if (!this.#reviewPanel.handleInput(data)) {
        this.#reviewPanel = undefined;
      }
      this.#render();
      return;
    }
    if (this.#infoPanel) {
      if (matchesKey(data, "pageUp") || matchesKey(data, "pageDown")) {
        this.#modelView.scrollBy(matchesKey(data, "pageUp") ? -8 : 8);
      } else if (!this.#infoPanel.handleInput(data)) {
        this.#infoPanel = undefined;
      }
      this.#render();
      return;
    }
    if (this.#toolTraceSelection !== undefined) {
      const tools = [...this.#turnTools.keys()];
      const index = this.#toolTraceSelection;
      if (matchesKey(data, "escape")) this.#toolTraceSelection = undefined;
      else if (matchesKey(data, "up") || matchesKey(data, "down")) {
        this.#toolTraceSelection = Math.max(0, Math.min(tools.length - 1, index + (matchesKey(data, "up") ? -1 : 1)));
        revealSelection(this.#modelView, this.#toolTraceSelection);
      } else if (matchesKey(data, "enter") && tools[index]) {
        const key = tools[index];
        if (!this.#expandedTools.delete(key)) this.#expandedTools.add(key);
        this.#toolTraceSelection = undefined;
      }
      this.#render();
      return;
    }
    if (this.#page === "codex") this.#handleCodexInput(data);
    else if (this.#page === "tools" && this.#toolPanel) {
      if (matchesKey(data, "pageUp")) this.#tui.scrollBy(-8);
      else if (matchesKey(data, "pageDown")) this.#tui.scrollBy(8);
      else if (!(this.#readOnly && lower === "r") && !this.#toolPanel.handleInput(data)) {
        this.#page = "conversation";
        this.#restoreReading();
      } else if (matchesKey(data, "left") || matchesKey(data, "right") || matchesKey(data, "up") || matchesKey(data, "down")) {
        this.#scroll.scrollTo(0, { disableFollow: true });
      }
    } else if (this.#page === "dispatch" && this.#dispatch) {
      if (matchesKey(data, "pageUp")) this.#tui.scrollBy(-8);
      else if (matchesKey(data, "pageDown")) this.#tui.scrollBy(8);
      else if (matchesKey(data, "end") && !this.#dispatch.editing) this.#scroll.scrollToEnd();
      else if (!this.#dispatch.handleInput(data)) {
        this.#page = this.#dispatchOrigin;
        if (this.#page === "conversation") this.#restoreReading();
        else this.#scroll.scrollTo(0, { disableFollow: true });
      }
    } else if (this.#editingScope) {
      if (matchesKey(data, "escape")) this.#editingScope = false;
      else this.#scopeInput.handleInput(data);
    } else if (this.#navigating) this.#handleGroupInput(data);
    else if (matchesKey(data, "tab") && this.#page === "conversation" && this.#slashHintMatches().length > 0) {
      const completed = autocompleteSlashDraft(this.#composer.input.getExpandedText(), this.#slashSelection);
      if (completed) {
        this.#composer.input.setText(completed);
        this.#slashSelection = 0;
        this.#composer.sendError = undefined;
      }
    } else if (matchesKey(data, "tab") && this.#hasGroups()) return this.#toggleNavigation();
    else if (matchesKey(data, "escape")) {
      if (this.#page === "repository-picker") {
        this.#page = this.#pickerOrigin;
        if (this.#page === "conversation") this.#restoreReading();
      } else if (this.#page === "project") {
        if (this.#task) {
          if (!this.#repositories.some(({ project }) => project.id === this.#activeRepository)) this.#activeRepository = undefined;
          this.#page = "conversation";
          this.#restoreReading();
        } else void this.#navigate(() => this.#openBlankHome());
      } else if (this.#page === "conversation") {
        this.#handleConversationEscape();
      }
    } else if (this.#page === "catalog" || this.#page === "repository-picker") {
      this.#handleCatalogInput(data);
    } else if (this.#page === "conversation") {
      const queueShortcut = matchesKey(data, "alt+enter") || data === "\x1b\r"
        || matchesKey(data, "ctrl+enter") || data === "\x1b[13;5u" || data === "\x1b[27;5;13~";
      if (matchesKey(data, "pageUp")) this.#tui.scrollBy(-8);
      else if (matchesKey(data, "pageDown")) this.#tui.scrollBy(8);
      else if (matchesKey(data, "end") && !this.#scroll.isFollowingEnd) this.#scroll.scrollToEnd();
      else if ((matchesKey(data, "up") || matchesKey(data, "down")) && this.#slashHintMatches().length > 0) {
        const count = this.#slashHintMatches().length;
        const delta = matchesKey(data, "up") ? -1 : 1;
        this.#slashSelection = (this.#slashSelection + delta + count) % count;
      } else if (!this.#readOnly && matchesKey(data, "ctrl+e") && !this.#agent && (this.#pendingInput.size || this.#composer.retrieving)) {
        void this.#retrieveInput();
      } else if (queueShortcut) {
        this.#escInterruptArmAt = 0;
        void this.#send(this.#composer.input.getExpandedText(), true);
      } else if (matchesKey(data, "enter") && data !== "\n") {
        this.#escInterruptArmAt = 0;
        void this.#send(this.#composer.input.getExpandedText());
      } else {
        this.#escInterruptArmAt = 0;
        this.#slashSelection = 0;
        this.#composer.sendError = undefined;
        this.#composer.input.handleInput(data);
        this.#tui.requestRender();
        return;
      }
    } else if (this.#page === "project") {
      const actions = this.#projectActions();
      if (matchesKey(data, "pageUp")) this.#tui.scrollBy(-8);
      else if (matchesKey(data, "pageDown")) this.#tui.scrollBy(8);
      else if (this.#environment?.tasks.length && (matchesKey(data, "left") || matchesKey(data, "right"))) {
        const delta = matchesKey(data, "left") ? -1 : 1;
        this.#environmentSelection = (this.#environmentSelection + delta + this.#environment.tasks.length) % this.#environment.tasks.length;
      } else if (matchesKey(data, "up")) {
        this.#projectAction = Math.max(0, this.#projectAction - 1);
      } else if (matchesKey(data, "down")) {
        this.#projectAction = Math.min(Math.max(0, actions.length - 1), this.#projectAction + 1);
      } else if (matchesKey(data, "enter")) {
        actions[this.#projectAction]?.run();
      }
    }
    this.#render();
  }

  #projectActions(): { id: string; title: string; badge?: string; badgeTone?: "accent" | "ok" | "warn" | "info" | "muted"; run: () => void }[] {
    const repository = this.#selectedRepository();
    const project = repository?.project.id ?? this.#activeRepository;
    const integration = repository?.integration;
    const delivery = repository?.delivery;
    const actions: { id: string; title: string; badge?: string; badgeTone?: "accent" | "ok" | "warn" | "info" | "muted"; run: () => void }[] = [];
    if (project && !this.#readOnly) {
      const scope = this.#environment?.tasks[this.#environmentSelection];
      actions.push({
        id: "terminal",
        title: "沙箱全自动终端",
        badge: "sandbox",
        badgeTone: "accent",
        run: () => this.#openTerminalPanel(project, undefined, scope),
      });
    }
    if (project) {
      actions.push(
        { id: "env", title: "环境与范围", badge: "环境", badgeTone: "info", run: () => this.#openEnvironment() },
        { id: "approvals", title: "变更审批", badge: "审批", badgeTone: "warn", run: () => this.#openProjectApprovals(undefined, project) },
      );
      const preset = this.#environment?.tasks[this.#environmentSelection]?.environment?.preset;
      if (preset) {
        actions.push({ id: "preset", title: `绑定预设 · ${preset.id}`, badge: "预设", badgeTone: "muted", run: () => this.#openHome({ tab: "resources", preset }) });
      }
    }
    if (!this.#readOnly && integration?.receipts[0]?.state === "conflict") {
      actions.push({ id: "repair", title: "修复冲突", badge: "冲突", badgeTone: "warn", run: () => void this.#navigate(() => this.#repairConflict()) });
    }
    if (!this.#readOnly && delivery?.target && !["checking", "advancing"].includes(delivery.state)) {
      actions.push({ id: "deliver", title: "交付成果", badge: "交付", badgeTone: "ok", run: () => void this.#navigate(() => this.#deliverRepository()) });
    }
    if (!this.#readOnly && this.#task && repository?.dispatches?.length) {
      actions.push({ id: "cleanup", title: "清理工作树", badge: "清理", badgeTone: "muted", run: () => void this.#cleanupWorktrees(project) });
    }
    if (!this.#readOnly && this.#task && repository) {
      actions.push({ id: "scope", title: "关联范围 ID", run: () => { this.#editingScope = true; this.#scopeInput.setValue(""); } });
    }
    actions.push({ id: "refresh", title: "刷新状态", run: () => { void this.#refreshRepositoryView(); void this.#readEnvironment(); } });
    actions.push({
      id: "back",
      title: this.#task ? "返回对话" : "返回首页",
      run: () => {
        if (this.#task) {
          if (!this.#repositories.some(({ project: p }) => p.id === this.#activeRepository)) this.#activeRepository = undefined;
          this.#page = "conversation";
          this.#restoreReading();
        } else void this.#navigate(() => this.#openBlankHome());
      },
    });
    return actions;
  }

  #renderPanelView(viewportWidth: number): readonly string[] {
    const layout = computeCanvasLayout(viewportWidth);
    const width = layout.innerWidth;
    let lines: string[] = [];

    if (this.#timelineSelection !== undefined) {
      const dispatches = this.#timeline.dispatches();
      lines = [
        ...renderSectionHeading("时间线派遣列表", `${dispatches.length} 项`, width),
        "",
        ...renderSelectableList(
          dispatches.map(({ projectId, dispatchId, state, runId }) => {
            const st = translateState(state);
            return {
              title: `${projectId} · ${(runId ?? dispatchId).slice(0, 12)}`,
              subtitle: state === "pending" && !this.#readOnly ? "按 A 批准 / X 拒绝 / Enter 查看详情" : undefined,
              badge: st.label,
              badgeTone: st.tone,
            };
          }),
          this.#timelineSelection,
          width,
          10,
        ),
      ];
    } else if (this.#toolTraceSelection !== undefined) {
      const tools = [...this.#turnTools.entries()];
      lines = [
        ...renderSectionHeading("对话工具调用记录", `${tools.length} 次`, width),
        "",
        ...renderSelectableList(
          tools.map(([key, tool]) => {
            const st = translateState(tool.status);
            return {
              title: `${this.#expandedTools.has(key) ? "收起" : "展开"} ${tool.name}`,
              subtitle: tool.target,
              badge: st.label,
              badgeTone: st.tone,
            };
          }),
          this.#toolTraceSelection,
          width,
          10,
        ),
      ];
    } else if (this.#terminalPanel) lines = this.#terminalPanel.renderLines(width);
    else if (this.#environmentPanel) lines = this.#environmentPanel.renderLines(width);
    else if (this.#settingsPanel) lines = this.#settingsPanel.renderLines(width);
    else if (this.#approvalPanel) lines = this.#approvalPanel.renderLines(width);
    else if (this.#homePanel) lines = this.#homePanel.renderLines(width);
    else if (this.#reviewPanel) lines = this.#reviewPanel.renderLines(width);
    else if (this.#infoPanel) lines = this.#infoPanel.renderLines(width);

    return padToCanvas(lines, layout);
  }

  #renderBody(viewportWidth: number): readonly string[] {
    const layout = computeCanvasLayout(viewportWidth);
    const width = layout.innerWidth;
    const inner = Math.max(20, width - 4);

    if (this.#page === "codex" && !this.#codexHistory) {
      const lines = [
        ...renderSectionHeading("本机 Codex 会话", `${this.#codexSessions.length} 个`, width),
        "",
        ...(this.#codexSessions.length
          ? renderSelectableList(
            this.#codexSessions.map(({ state, label }) => {
              const st = translateState(state);
              return { title: label.replaceAll("\n", " "), badge: st.label, badgeTone: st.tone };
            }),
            this.#codexSelection,
            width,
            10,
          )
          : renderCard({ title: "暂无 Codex 会话", width, lines: ["此任务的仓库下暂无手动 Codex 会话记录。"] })),
      ];
      return padToCanvas(lines, layout);
    }

    if (this.#page === "catalog") {
      const lines = [
        ...renderSectionHeading("切换项目或对话", `${this.#catalog.length} 项`, width),
        "",
        ...(this.#catalog.length
          ? renderSelectableList(
            this.#catalog.map((entry) => "task" in entry
              ? { title: entry.task.title ?? entry.task.id, subtitle: `对话 · ${entry.task.id.slice(0, 8)}`, badge: "继续", badgeTone: "info" }
              : { title: `${entry.project.name} (${entry.project.id})`, subtitle: "打开仓库或启动新任务", badge: "项目", badgeTone: "accent" }),
            this.#selection,
            width,
            10,
          )
          : renderCard({
            title: "暂无已登记项目",
            width,
            lines: [this.#readOnly ? "当前无已登记项目。" : "使用 /projects 或 /scan 导入本地 Git 仓库。"],
          })),
      ];
      return padToCanvas(lines, layout);
    }

    if (this.#page === "repository-picker") {
      const lines = [
        ...renderSectionHeading("向当前对话添加关联仓库", undefined, width),
        "",
        ...(this.#repositoryPicker.length
          ? renderSelectableList(
            this.#repositoryPicker.map((project) => ({ title: project.name, subtitle: project.path, badge: project.id, badgeTone: "accent" })),
            this.#selection,
            width,
            10,
          )
          : renderCard({ title: "无可添加项目", width, lines: ["已登记的仓库均已加入当前对话。"] })),
      ];
      return padToCanvas(lines, layout);
    }

    if (this.#page === "tools" && this.#toolPanel) {
      this.#renderedTimeline = undefined;
      return padToCanvas(this.#toolPanel.renderLines(width), layout);
    }

    if (this.#page === "dispatch" && this.#dispatch) {
      this.#renderedTimeline = undefined;
      return padToCanvas(this.#dispatch.renderLines(width), layout);
    }

    if (this.#page === "codex" && this.#codexHistory) {
      this.#renderedTimeline = undefined;
      const detail = this.#codexHistory;
      const st = translateState(detail.session.state);
      const lines: string[] = [
        ...renderSectionHeading("Codex 会话只读历史", st.label, width),
        "",
        ...renderCard({
          title: "会话信息",
          badgeText: st.label,
          badgeTone: st.tone,
          width,
          lines: renderKeyValueRows([
            { label: "工作目录", value: detail.session.cwd },
            ...(detail.session.diagnostic ? [{ label: "诊断", value: detail.session.diagnostic, tone: "warn" as const }] : []),
            ...(detail.session.openCommand?.length ? [{ label: "打开命令", value: detail.session.openCommand.join(" "), tone: "muted" as const }] : []),
          ], inner),
        }),
        "",
        ...detail.history.flatMap(({ role, text }) => role === "user"
          ? [...tintUserMessage(text, width), ""]
          : [ui.accent("◆ Codex"), ...renderMarkdownLines(text, Math.max(12, width - 2)).map((l) => `  ${l}`), ""]),
      ];
      return padToCanvas(lines, layout);
    }

    if (this.#page === "project") {
      this.#renderedTimeline = undefined;
      const repository = this.#selectedRepository();
      const project = repository?.project;
      if (!project) {
        return padToCanvas(renderCard({ title: "暂无已登记仓库", width, lines: ["可用 /projects 或 /scan 导入项目。"] }), layout);
      }
      const st = translateState(repository.state);
      const delivery = repository.delivery;
      const integration = repository.integration;
      const environment = this.#environment;
      const terminals = this.#nativeTerminals.get(project.id) ?? [];
      const runningCount = terminals.filter((t) => t.status === "running").length;
      const hasRuntimeOrDelivery = Boolean(terminals.length || delivery?.target || delivery?.receipt || delivery?.diagnostic || integration);
      const lines: string[] = [
        ...renderCard({
          title: `仓库 · ${project.id}`,
          badgeText: st.label,
          badgeTone: st.tone,
          tone: "accent",
          width,
          lines: renderKeyValueRows([
            { label: "项目路径", value: project.path },
            { label: "Git 根目录", value: `${project.gitRoot === project.path ? "同项目路径" : (project.gitRoot ?? "不可用")}${project.worktree?.path ? ` · 工作树 ${project.worktree.path}` : ""}` },
            { label: "项目指导", value: project.guidance ?? "未登记", tone: project.guidance ? "default" : "muted" },
            ...(repository.diagnostic ? [{ label: "诊断提示", value: repository.diagnostic, tone: "warn" as const }] : []),
          ], inner),
        }),
        ...(hasRuntimeOrDelivery ? ["", ...renderCard({
          title: "沙箱全自动终端 & 交付集成",
          width,
          lines: renderKeyValueRows([
            {
              label: "沙箱终端",
              value: terminals.length ? `${terminals.length} 条记录 · ${runningCount} 运行中` : "暂无",
              tone: runningCount > 0 ? "ok" : "muted",
            },
            {
              label: "交付状态",
              value: delivery?.target || delivery?.receipt || integration
                ? `${stateLabel(delivery?.state ?? "unauthorized")}${delivery?.target ? ` · 分支 ${delivery.target.ref.slice("refs/heads/".length)}` : ""}`
                : "待配置交付目标",
              tone: delivery?.state === "delivered" ? "ok" : "info",
            },
            ...((delivery?.diagnostic ?? delivery?.receipt?.diagnostic)
              ? [{ label: "交付说明", value: (delivery?.diagnostic ?? delivery?.receipt?.diagnostic)!, tone: "warn" as const }]
              : []),
            ...(delivery?.diagnostic && delivery?.receipt?.diagnostic && delivery.receipt.diagnostic !== delivery.diagnostic
              ? [{ label: "回执说明", value: delivery.receipt.diagnostic, tone: "warn" as const }] : []),
            ...(integration ? [
              { label: "集成分支", value: integration.ref },
              { label: "当前目标", value: integration.current?.commit ?? integration.current?.diagnostic ?? "不可用" },
              ...(!integration.receipts.length ? [{ label: "集成记录", value: "等待检查结果", tone: "muted" as const }] : []),
            ] : []),
          ], inner),
        })] : []),
      ];

      if (integration) {
        for (const r of integration.receipts) {
          const rst = translateState(r.state);
          const repairNote = r.state === "conflict"
            ? (integration.receipts[0]?.sequence === r.sequence
              ? "在源工作树完成归并提交后，选择下方「修复集成冲突」由原 Agent 复检。"
              : `请运行 lounge task integration-repair --sequence ${r.sequence} 修复此冲突。`)
            : undefined;
          lines.push("", ...renderCard({
            title: `集成 #${r.sequence}`,
            badgeText: stateLabel(r.state),
            badgeTone: rst.tone,
            width,
            lines: renderKeyValueRows([
              ...(r.repairOf !== undefined ? [{ label: "关联修复", value: `修复集成 #${r.repairOf}` }] : []),
              ...(r.sourceCheckExits ? [{ label: "源提交检查", value: r.sourceCheckExits.map((c) => c ?? "error").join(", ") }] : []),
              ...(r.candidateCheckExits ? [{ label: "候选提交检查", value: r.candidateCheckExits.map((c) => c ?? "error").join(", ") }] : []),
              ...(r.state === "conflict" ? [{ label: "冲突前目标", value: r.previousCommit ?? "配置基线" }] : []),
              ...(r.conflictPaths?.length ? [{ label: "冲突路径", value: r.conflictPaths.join(", "), tone: "warn" as const }] : []),
              ...(r.diagnostic ? [{ label: "诊断说明", value: r.diagnostic, tone: "warn" as const }] : []),
              { label: "来源提交", value: `${r.source.commit} · 运行 ${r.source.runId}` },
              ...(r.observedCommit && r.state !== "integrated" ? [{ label: "观测目标", value: r.observedCommit }] : []),
              { label: "来源工作树", value: r.source.worktree },
              ...(r.candidateCommit ? [{ label: "候选提交", value: r.candidateCommit }] : []),
              ...(r.candidateWorktree ? [{ label: "候选工作树", value: r.candidateWorktree }] : []),
              ...(repairNote ? [{ label: "修复引导", value: repairNote, tone: "warn" as const }] : []),
            ], inner),
          }));
        }
      }

      if (environment?.tasks.length || repository.scopes.length || repository.dispatches?.length) {
        const selectedScope = environment?.tasks[this.#environmentSelection];
        lines.push("", ...renderCard({
          title: "任务环境与范围",
          badgeText: environment ? `${environment.tasks.length} 个范围` : undefined,
          badgeTone: "info",
          width,
          lines: [
            ...(environment?.grants.map(({ harness, operations, binding }) =>
              `${ui.muted("设备授权")}  ${agentName(harness)} · ${operations.join(", ")} · ${translateState(binding).label}`) ?? []),
            ...(selectedScope ? [
              `${ui.accent("当前范围")}  ${selectedScope.task} (${selectedScope.harness} / ${selectedScope.role}) · ${selectedScope.environment ? `${selectedScope.environment.preset.id}@${selectedScope.environment.preset.revision.slice(0, 10)} · ${stateLabel(selectedScope.environment.recovery)}` : "未准备环境"}${environment!.tasks.length > 1 ? `  [←→ 切换 ${this.#environmentSelection + 1}/${environment!.tasks.length}]` : ""}`,
            ] : []),
            ...repository.scopes.map((s) => `${ui.muted("范围")}  ${s.id} · ${s.harness}/${s.role} · 生效: ${s.effectiveOperations.join(", ") || "无"}`),
            ...(repository.dispatches?.map((d) => `${ui.muted("工作树")}  ${agentName(d.harness)} · ${stateLabel(d.state)} · ${d.worktree}`) ?? []),
          ],
        }));
      }
      if (this.#environmentError) lines.push("", ...renderNoticeBanner(this.#environmentError, "warn", width));

      const actions = this.#projectActions();
      this.#projectAction = Math.max(0, Math.min(actions.length - 1, this.#projectAction));
      lines.push("", `  ${ui.title("仓库操作")}`, ...renderSelectableList(actions, this.#projectAction, width, 9));
      return padToCanvas(lines, layout);
    }

    if (this.#agent) {
      this.#renderedTimeline = undefined;
      const { dispatch, output, runId } = this.#agent;
      const { ref, resolvedRef, worktree } = dispatch.target;
      const st = translateState(dispatch.state);
      const lines = [
        ...renderCard({
          title: `${agentName(dispatch.harness)} 后台会话`,
          badgeText: st.label,
          badgeTone: st.tone,
          tone: "accent",
          width,
          lines: renderKeyValueRows([
            { label: "运行 ID", value: runId },
            { label: "起始提交", value: resolvedRef || ref },
            { label: "工作目录", value: worktree },
            ...(dispatch.diagnostic ? [{ label: "状态诊断", value: dispatch.diagnostic, tone: "warn" as const }] : []),
          ], inner),
        }),
        ...(output ? ["", ...renderCard({ title: "会话输出", width, lines: output.split("\n") })] : []),
      ];
      return padToCanvas(lines, layout);
    }

    const blocks: string[] = [];
    const output: string[] = [];
    for (const row of this.#timeline.rows) {
      const lines = this.#timelineLines(row, width);
      if (!lines.length) {
        blocks.push("");
        continue;
      }
      blocks.push(lines.join("\n"));
      output.push(...lines, "");
    }
    for (const msg of this.#ephemeralMessages) {
      const lines = msg.role === "user"
        ? tintUserMessage(msg.text, width)
        : [
          `${ui.accent("◆ Lounge")} ${ui.muted(`只读${msg.model ? ` · ${msg.model}` : ""}${msg.status !== "complete" ? ` · ${stateLabel(msg.status)}` : ""}`)}`,
          ...renderMarkdownLines(msg.text, Math.max(12, width - 2)).map((l) => `  ${l}`),
          ...(msg.diagnostic ? [`  ${ui.warn(msg.diagnostic)}`] : []),
        ];
      blocks.push(lines.join("\n"));
      output.push(...lines, "");
    }

    this.#timelineTextRows = blocks;
    if (output.length) {
      this.#renderedTimeline = { width, rows: this.#timelineTextRows };
      return padToCanvas(output, layout);
    }

    this.#renderedTimeline = undefined;
    const initReady = Boolean(this.#homeStatus?.initialized);
    const projectCount = this.#registeredProjects.length;
    const welcomeLines: string[] = [];
    if (!this.#task && (!initReady || !projectCount)) {
      welcomeLines.push(
        ...renderCard({
          title: "欢迎使用 Agent Lounge",
          badgeText: initReady ? "Home 已就绪" : "待初始化",
          badgeTone: initReady ? "ok" : "warn",
          tone: "accent",
          width,
          lines: [
            ...renderKeyValueRows([
              { label: "Home 目录", value: this.#homeStatus?.home ?? "尚未读取" },
              { label: "已登记项目", value: `${projectCount} 个`, tone: projectCount ? "ok" : "warn" },
            ], inner),
            "",
            this.#readOnly
              ? ui.info("当前为只读内存问答模式：下方可直接提问，不会修改任务库、Home 或代码仓。")
              : "输入 /init 或 /projects 初始化 Home · 输入 /scan 扫描导入 · 直接输入消息即可对话",
          ],
        }),
      );
    } else {
      welcomeLines.push(
        ...renderCard({
          title: this.#readOnly ? "只读内存问答模式" : "准备就绪，开始新对话",
          badgeText: this.#pendingApprovals ? `${this.#pendingApprovals} 待审批` : undefined,
          badgeTone: "warn",
          tone: "accent",
          width,
          lines: [
            this.#readOnly
              ? "输入问题并按 Enter 发起纯内存只读问答。"
              : "输入消息按 Enter 发送 · Tab 导航抽屉 · / 命令",
            ...(this.#pendingApprovals ? ["", ui.warn(`当前有 ${this.#pendingApprovals} 项待审批派遣，可输入 /dispatch 查看。`)] : []),
          ],
        }),
      );
    }
    return padToCanvas(["", ...welcomeLines], layout);
  }

  #timelineLines(row: TimelineRow, width: number): string[] {
    switch (row.type) {
      case "message": {
        const message = this.#messages.get(row.id);
        if (!message) return [];
        const last = this.#timeline.isLast(row);
        if (!row.text && !last) return [];
        if (message.role === "user") {
          const prefix = message.steering ? "[转向] " : "";
          return tintUserMessage(`${prefix}${row.text}`, width);
        }
        const header = `${ui.accent("◆")} ${ui.title(row.continuation ? "Lounge · 续" : "Lounge")}${message.model ? ui.muted(` · ${message.model}`) : ""}${last && message.status !== "complete" ? ui.warn(` · ${stateLabel(message.status)}`) : ""}`;
        const md = renderMarkdownLines(row.text, Math.max(12, width - 2)).map((l) => `  ${l}`);
        if (last && message.diagnostic) md.push(`  ${ui.warn(message.diagnostic)}`);
        return [header, ...md];
      }
      case "tool": {
        const { name, target, status, output, durationMs } = row.tool;
        const expanded = this.#expandedTools.has(row.id);
        const details = expanded ? output : status !== "complete" ? output?.split("\n", 1)[0] : undefined;
        const head = ["工具", name, target, stateLabel(status), durationMs === undefined ? undefined : `${durationMs} ms`].filter(Boolean).join(" · ");
        return renderCallout({ title: `${head} ${expanded ? "· 收起" : "· 展开"}`, tone: status === "failed" ? "err" : "info", lines: details ? [details] : [], width });
      }
      case "home.plan.previewed":
        return renderCallout({ title: `Home 计划 · ${row.plan.command} · /approvals`, tone: "warn", lines: [row.plan.digest], width });
      case "dispatch.updated":
        return renderCallout({
          title: row.state === "pending"
            ? `派遣 · ${row.projectId} · 待审批 · /approve`
            : `派遣 · ${row.projectId} · ${stateLabel(row.state)} · /dispatch`,
          tone: row.state === "pending" ? "warn" : row.state === "failed" ? "err" : "accent",
          lines: [row.runId ?? row.dispatchId],
          width,
        });
      case "codex.request.updated":
        return renderCallout({ title: `Codex 原生请求 · ${row.projectId} · ${stateLabel(row.request.state)}`, tone: "warn", lines: [`运行 ${row.request.runId}`], width });
      case "result.recorded": {
        const { projectId, outcome, summary, disposition, runId } = row.result;
        return renderCallout({
          title: `工作回报 · ${projectId} · ${stateLabel(outcome)}${disposition === "late" ? " · 迟到" : ""}`,
          tone: outcome === "complete" ? "ok" : "warn",
          lines: [`运行 ${runId}`, summary],
          width,
        });
      }
      case "result.forwarded":
        return renderCallout({ title: `已转交回报 · ${row.delivery.resultId}`, tone: "info", lines: row.delivery.note ? [row.delivery.note] : [], width });
      case "context.compacted":
        return renderCallout({
          title: `上下文已压缩 · 已摘要 ${row.compaction.compactedCount} 条历史消息`,
          tone: "info",
          lines: [row.compaction.summary],
          width,
        });
    }
  }

  #groupEntries(): GroupEntry[] {
    const entries: GroupEntry[] = [];
    const projects = new Map(this.#registeredProjects.map((project) => [project.id, project]));
    const repositories = new Map(this.#repositories.map((repository) => [repository.project.id, repository]));
    entries.push({ key: "group:home", heading: true, label: "Home" });
    entries.push({ key: "home:new", newChat: true, label: "+ 新建对话" });
    const orderedTasks = this.#task
      ? [this.#task, ...this.#tasks.filter(({ id }) => id !== this.#task?.id)]
      : this.#tasks;
    for (const task of orderedTasks) {
      const linked = this.#taskMemberships.get(task.id)
        ?? (task.project.kind === "home" ? [] : [task.project.id]);
      const tag = linked.length ? ` · [${linked.join(", ")}]` : "";
      const title = task.title ?? task.id.slice(0, 8);
      entries.push({ key: `task:${task.id}`, taskId: task.id, label: `  ◇ ${title}${tag}` });
    }
    if (projects.size) entries.push({ key: "group:projects", heading: true, label: "项目" });
    for (const project of projects.values()) {
      const repository = repositories.get(project.id);
      const state = repository?.state ?? (project.kind === "missing" ? "unavailable" : "registered");
      const dispatches = repository?.dispatches ?? [];
      const pending = dispatches.filter((dispatch) => dispatch.state === "pending").length;
      const expanded = this.#isProjectExpanded(project.id);
      const glyph = expanded ? "▾" : "▸";
      entries.push({
        key: `repository:${project.id}`,
        repositoryId: project.id,
        collapseProject: project.id,
        label: `${glyph} ${project.id} · ${pending ? `${pending} 待审批` : stateLabel(state)}`,
      });
      if (!expanded) continue;
      entries.push({
        key: `project-env:${project.id}`,
        repositoryId: project.id,
        projectEnv: project.id,
        label: "  ⚙ 环境与设置",
      });
      for (const terminal of this.#nativeTerminals.get(project.id) ?? []) {
        entries.push({
          key: `native:${terminal.id}`,
          repositoryId: project.id,
          terminal,
          label: `  ${nativeTerminalLabel(terminal)}`,
        });
      }
      for (const { id, runId, harness, state } of [...dispatches].sort((left, right) => Number(!left.runId) - Number(!right.runId))) {
        entries.push({
          key: `dispatch:${id}`,
          repositoryId: project.id,
          agent: { dispatchId: id, runId },
          label: `  ↳ 派遣 ${agentName(harness)} · ${stateLabel(state)} · ${(runId ?? id).slice(0, 8)}`,
        });
      }
    }
    return entries;
  }

  #renderNavigation(width: number): readonly string[] {
    const termRows = Math.max(10, (process.stdout.rows || 24) - 1);
    const active = this.#page === "project" ? `project-env:${this.#activeRepository}`
      : !this.#task ? "home:new"
      : this.#agent ? `dispatch:${this.#agent.dispatch.id}` : `task:${this.#task.id}`;
    const inner = Math.max(12, width - 1);
    const allEntries = this.#groupEntries();
    const lines = allEntries.map(({ key, label, heading }) => {
      if (heading) return { isHeading: true, raw: ui.accentSoft(truncateToWidth(` ${label}`, inner)), selected: false };
      const isCursor = this.#navigating && key === this.#groupSelection;
      const isOpen = key === active;
      const prefix = isCursor ? ui.accent("▎›") : isOpen ? ui.ok("• ") : "  ";
      const text = truncateToWidth(` ${prefix} ${display(label)}`, inner);
      return { isHeading: false, raw: text, selected: isCursor || isOpen };
    });

    const cursorIdx = Math.max(0, allEntries.findIndex(({ key }) => key === this.#groupSelection));
    const maxBodyRows = Math.max(4, termRows - 3);
    const start = Math.max(0, Math.min(lines.length - maxBodyRows, cursorIdx - Math.floor(maxBodyRows / 2)));
    const visibleSlice = lines.slice(start, start + maxBodyRows);

    const frameLine = (content: string, selectedRow = false) => {
      const innerLine = selectedRow ? selectionRow(content, inner) : surfaceLine(content, inner, "drawer");
      return `${innerLine}${ui.accentSoft("│")}`;
    };

    const output: string[] = [
      frameLine(ui.title("  Home 与项目导航")),
      frameLine(ui.dim("─".repeat(inner))),
      ...visibleSlice.map((item) => frameLine(item.raw, item.selected)),
    ];
    while (output.length < termRows - 1) output.push(frameLine(""));
    output.push(frameLine(ui.muted(" ↑↓ 选择 · ←→ 折叠 · Enter · Tab/Esc 收起")));
    return output;
  }

  #latestUsage(): UsageStats | undefined {
    const list: { role: string; usage?: UsageStats }[] = this.#readOnly
      ? this.#ephemeralMessages
      : [...this.#messages.values()];
    for (let index = list.length - 1; index >= 0; index--) {
      const usage = list[index]?.usage;
      if (usage && usage.totalTokens > 0) return usage;
    }
    return undefined;
  }

  #renderEditor(width: number): readonly string[] {
    const { head, input, name } = this.#composer;
    const dispatch = this.#agent?.dispatch;
    const model = dispatch ? dispatch.pi?.model ?? dispatch.codex?.model ?? dispatch.model : this.#loungeModel;
    const reply = this.#currentReply();
    const roActive = this.#readOnly && this.#ephemeralQa?.status === "streaming";
    const activity = roActive ? " · 问答回复中" : reply ? this.#interrupting.has(reply.id) ? " · 正在中断" : " · 回复中" : "";
    const modeLabel = this.#readOnly ? " · 只读内存问答" : "";
    const usageText = formatUsage(this.#latestUsage());
    const session = dispatch ? ` · ${agentName(dispatch.harness)}${model ? ` / ${model}` : ""}`
      : ` · Lounge${model ? ` / ${model}` : ""}${usageText}${modeLabel}${activity}`;
    input.focused = !this.#navigating;
    const totalPending = this.#pendingInput.size;
    const pending = !dispatch && totalPending
      ? [
          ...[...this.#pendingInput.values()].map(({ mode, state, text }) => {
            const label = state === "paused" ? "已暂停" : mode === "steer" ? "转向待送达" : "已排队";
            return truncateToWidth(`  ${ui.warn(label)} · ${display(text.split("\n", 1)[0])}`, width);
          }).slice(0, 2),
          ...(totalPending > 2 ? [truncateToWidth(`  ${ui.dim(`… 另有 ${totalPending - 2} 条待发，共 ${totalPending} 条`)}`, width)] : []),
        ] : [];
    const retrieve = !dispatch && !this.#readOnly && (this.#composer.retrieving || [...this.#pendingInput.values()]
      .some(({ mode, state }) => mode === "next" || state === "paused"))
      ? " · Ctrl+E 取回" : "";
    const linkedIds = this.#repositories.map(({ project }) => project.id);
    const singleBranch = linkedIds.length === 1 && head ? ` · ${head}` : "";
    const location = dispatch
      ? `${dispatch.target.project.id}${head ? ` · ${head}` : ""}`
      : this.#task
        ? (linkedIds.length ? `Home (${linkedIds.join(", ")})${singleBranch}` : "Home")
        : `Home${this.#registeredProjects.length ? ` (${this.#registeredProjects.length} 个项目)` : ""}`;
    const metaLine = truncateToWidth(ui.muted(`  ${display(`${location}${session}${retrieve}`)}`), width);
    const promptLine = truncateToWidth(this.#readOnly ? ui.accent("  只读提问 ›") : ui.accent(`  发送给 ${name}`) + ui.muted("  / 命令"), width);
    return [...pending, metaLine, promptLine, ...input.render(width).slice(1, -1)];
  }

  #renderCuckooOverlay(viewportWidth: number): readonly string[] {
    if (!this.#cuckooView) return [];
    const layout = computeCanvasLayout(viewportWidth);
    const width = layout.innerWidth;
    if (width < 12) return padToCanvas([truncateToWidth(`Cuckoo · ${this.#cuckoo.count} 条`, width)], layout);
    const inner = Math.max(8, width - 6);
    const items = this.#cuckoo.count ? this.#cuckoo.render(inner) : [ui.muted("暂无待处理提醒")];
    const hint = this.#cuckoo.count
      ? `↑↓ 选择 · Enter 打开${this.#readOnly ? "" : " · X 忽略"} · Esc 收起`
      : "Esc 收起 · /settings 偏好";
    const lines = [
      ...items,
      ...(this.#cuckooError ? [ui.err(this.#cuckooError)] : []),
      "",
      ui.dim(hint),
    ];
    return padToCanvas(renderCard({
      title: `Cuckoo · ${this.#cuckoo.count} 条`,
      tone: "accent",
      width,
      lines,
    }), layout);
  }

  #renderHeading(viewportWidth: number): readonly string[] {
    const layout = computeCanvasLayout(viewportWidth);
    const w = layout.innerWidth;
    const padTop = (process.stdout.rows || 24) >= 24;
    let leftTitle = "首页对话";
    let statusRight = "";

    if (this.#settingsPanel) leftTitle = "设置";
    else if (this.#approvalPanel) leftTitle = "变更计划审批";
    else if (this.#homePanel) leftTitle = "Home 管理台";
    else if (this.#reviewPanel) leftTitle = "独立只读审查";
    else if (this.#infoPanel) leftTitle = this.#infoPanel.headingTitle();
    else if (this.#terminalPanel) leftTitle = "沙箱全自动终端";
    else if (this.#environmentPanel) leftTitle = "项目环境与范围";
    else if (this.#timelineSelection !== undefined) leftTitle = "时间线派遣";
    else if (this.#toolTraceSelection !== undefined) leftTitle = "对话工具记录";
    else if (this.#page === "codex") leftTitle = "Codex 会话";
    else if (this.#page === "catalog") leftTitle = "切换项目或对话";
    else {
      const taskLabel = this.#task
        ? (this.#task.title ?? (/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(this.#task.id)
          ? this.#task.id.slice(0, 8) : this.#task.id))
        : "首页对话";
      const names: Record<Page, string> = {
        conversation: taskLabel,
        dispatch: "后台派遣",
        project: `项目 · ${this.#activeRepository ?? ""}`,
        "repository-picker": "添加关联仓库",
        tools: "任务工具",
        catalog: "项目与对话",
        codex: "Codex 会话",
      };
      leftTitle = names[this.#page];
      statusRight = this.#task
        ? `${this.#repositories.length} 仓库 · ${this.#pendingApprovals} 待审批`
        : `${this.#registeredProjects.length} 已登记项目 · ${this.#tasks.length} 对话`;
    }

    const compact = w < 86;
    const brand = compact ? "Lounge" : "Agent Lounge";
    const navChip = w >= 36 && this.#hasGroups() ? ui.muted(compact ? "[Tab] " : "[Tab 导航] ") : "";
    const cuckooChip = this.#canOpenCuckoo() && this.#cuckoo.compact()
      ? uiBadge(this.#cuckoo.compact(), this.#cuckoo.count ? "accent" : "muted")
      : "";
    const leftSide = w < 44
      ? `${navChip}${ui.title(sanitizeDisplay(leftTitle))}`
      : `${navChip}${ui.accent(brand)} ${ui.dim("/")} ${ui.title(sanitizeDisplay(leftTitle))}`;
    const rightSide = [statusRight ? ui.muted(statusRight) : "", cuckooChip].filter(Boolean).join("  ");
    const gap = rightSide ? Math.max(1, w - visibleWidth(leftSide) - visibleWidth(rightSide)) : 0;
    const headerRow = rightSide && visibleWidth(leftSide) + visibleWidth(rightSide) + 1 <= w
      ? `${leftSide}${" ".repeat(gap)}${rightSide}`
      : truncateToWidth(rightSide ? `${leftSide}  ${rightSide}` : leftSide, w);

    const out = [
      ...(padTop ? [""] : []),
      headerRow,
      renderHairline(w),
    ];
    return padToCanvas(out, layout);
  }

  #renderFooter(viewportWidth: number): readonly string[] {
    const layout = computeCanvasLayout(viewportWidth);
    const line = truncateToWidth(ui.muted(sanitizeDisplay(this.#footerText)), layout.innerWidth);
    return padToCanvas([`  ${line}`], layout);
  }

  #render(): void {
    let help = "";
    if (this.#timelineSelection !== undefined) {
      const hasPending = this.#timeline.dispatches().some((d) => d.state === "pending");
      help = hasPending && !this.#readOnly
        ? "↑↓ 选择 · A 批准 · X 拒绝 · Enter 详情 · Esc 返回"
        : "↑↓ 选择 · Enter 打开派遣 · Esc 返回";
    } else if (this.#toolTraceSelection !== undefined) {
      help = "↑↓ 选择 · Enter 展开或收起 · Esc 返回";
    } else if (this.#terminalPanel) help = this.#terminalPanel.help;
    else if (this.#environmentPanel) help = this.#environmentPanel.help();
    else if (this.#settingsPanel) help = this.#settingsPanel.help();
    else if (this.#approvalPanel) help = this.#approvalPanel.help();
    else if (this.#homePanel) help = this.#homePanel.help();
    else if (this.#reviewPanel) help = this.#reviewPanel.help();
    else if (this.#infoPanel) help = this.#infoPanel.help();
    else if (this.#page === "catalog") help = "↑↓ 选择 · Enter 打开 · Tab 项目树";
    else if (this.#page === "tools" && this.#toolPanel) help = this.#toolPanel.help();
    else if (this.#page === "dispatch" && this.#dispatch) help = this.#dispatch.help();
    else if (this.#page === "codex") {
      help = this.#codexHistory ? "PgUp/PgDn 滚动 · Esc 返回会话列表" : "↑↓ 选择 · Enter 查看 · r 刷新 · Esc 返回";
    } else if (this.#page === "repository-picker") help = "↑↓ 选择 · Enter 添加仓库 · Esc 返回";
    else if (this.#page === "project") {
      help = this.#editingScope ? "Enter 关联范围 · Esc 取消"
        : "↑↓ 选择操作 · Enter 执行 · ←→ 切环境 · Tab 导航 · Esc 返回";
    } else if (this.#agent) {
      help = "Tab 导航 · /dispatch 派遣";
    } else {
      help = this.#readOnly
        ? (this.#ephemeralQa?.status === "streaming" ? "Esc 中断 · 只读问答" : "Enter 提问 · Tab 导航 · / 命令")
        : (this.#currentReply() ? "Esc 中断 · Enter 转向 · /queue 排队" : "Tab 导航 · / 命令 · Ctrl+] 提醒");
    }

    if (this.#navigating && !this.#hasPanel()) {
      const item = this.#groupEntries().find(({ key }) => key === this.#groupSelection);
      const action = item?.collapseProject ? "折叠/展开"
        : item?.newChat ? "新建对话"
        : item?.projectEnv ? "项目环境"
        : item?.terminal ? "沙箱终端"
        : item?.agent ? (item.agent.runId ? "打开会话" : "打开派遣")
        : item?.taskId ? "打开对话"
        : "项目环境";
      help = `↑↓/jk 移动 · ←→ 折叠 · Enter ${action} · Tab/Esc 收起`;
    }
    if (this.#returnPosition && (this.#canOpenCuckoo() || ["codex", "tools", "dispatch"].includes(this.#page))) {
      help = `Ctrl+B 返回  │  ${help}`;
    }
    const sendError = this.#page === "conversation" ? this.#composer.sendError : "";
    this.#footerText = this.#notice || this.#connectionError || sendError || help;
    this.#tui.requestRender();
  }

  render(width: number): readonly string[] {
    return this.#composer.input.render(width);
  }

  invalidate(): void {
    this.#composer.input.invalidate();
  }
}

const [socket, id = "", project = "", cli, home, mode, state, access, snapshot, workspace] = process.argv.slice(2);
if (!socket || !cli || !home || !state) throw new Error("Expected Lounge daemon socket, CLI and Home paths");
const readOnly = access === "read-only";
setReadOnlyRpc(readOnly);
try {
  if (snapshot) {
    const { startTaskDaemon } = await import("./task-daemon.ts");
    await startTaskDaemon({ socketPath: socket, state: snapshot, snapshotSource: state, cli, home,
      source: mode === "source", onStop: () => {} });
  }
  await new TaskTerminal(socket, [cli, "--home", home, ...(mode === "source" ? ["--source"] : [])], state,
    readOnly).run(id, project, workspace ? JSON.parse(workspace) as WorkspaceTarget : undefined);
} catch (error) {
  console.error(error instanceof Error ? error.message : "Unable to open Lounge task");
  process.exit(1);
}
