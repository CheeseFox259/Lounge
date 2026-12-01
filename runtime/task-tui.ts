import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { writeFileSync } from "node:fs";
import {
  HStack, Input, ProcessTerminal, ScrollView, Text, TuiAltScreen, VStack, matchesKey,
  truncateToWidth, wrapTextWithAnsi, type Component,
} from "@earendil-works/pi-tui";
import type { ResultDelivery, WorkResult } from "./orchestration-protocol.ts";
import type { CodexSession, CodexSessionRequests } from "./codex/manual-sessions.ts";
import { DispatchPanel } from "./dispatch-panel.ts";
import type { Dispatch } from "./dispatch-protocol.ts";
import { readGitHead } from "./dispatch-worktree.ts";
import { loungeSessionLocator, updateMessages, type SessionLocator, type HomePlan, type Project, type RepositoryView, type Task, type TaskMessage } from "./task-protocol.ts";
import { call } from "./task-rpc.ts";
import { TaskToolPanel } from "./task-tool-panel.ts";
import { TerminalCuckoo } from "./terminal-cuckoo.ts";

type CatalogEntry = { task: Task } | { project: Project };
type Page = "catalog" | "conversation" | "project" | "repository-picker" | "dispatch" | "codex" | "tools";
const WIDE_TERMINAL = 80;
const REPOSITORY_REFRESH_MS = 3_000;

function revealSelection(view: ScrollView, index: number): void {
  const { scrollTop, viewportHeight } = view;
  if (index < scrollTop) view.scrollTo(index, { disableFollow: true });
  if (viewportHeight > 0 && index >= scrollTop + viewportHeight) {
    view.scrollTo(index - viewportHeight + 1, { disableFollow: true });
  }
}

type SendAttempt = { text: string; requestId: string };
type ReadingPosition = { scrollTop: number; following: boolean };
type Composer = { input: Input; attempt?: SendAttempt; reading?: ReadingPosition; head?: string };
type AgentConversation = { dispatch: Dispatch; output: string; runId: string };
type GroupEntry = { key: string; label: string; repositoryId?: string; agent?: { dispatchId: string; runId: string } };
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
} & ReadingPosition;

function display(value: string): string {
  return value.replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f]/g, "�");
}

function agentName(harness: string): string {
  if (harness === "pi") return "Pi";
  if (harness === "codex") return "Codex";
  return harness;
}

class TaskTerminal implements Component {
  readonly #socket: string;
  readonly #homeCommand: readonly string[];
  readonly #tui: TuiAltScreen;
  readonly #composers = new Map<string, Composer>();
  #composer = this.#createComposer("Lounge");
  #agent?: AgentConversation;
  #agentRead = 0;
  #lastHeadRead = 0;
  readonly #heading: Component = { invalidate() {}, render: (width) => this.#renderHeading(width) };
  readonly #body = new Text("");
  readonly #footer = new Text("");
  readonly #cuckoo = new TerminalCuckoo();
  readonly #scroll = new ScrollView({
    invalidate: () => this.#body.invalidate(),
    render: (width) => this.#cuckooView ? this.#cuckoo.render(width, process.stdout.rows || 24) : this.#renderBody(width),
  }, { primary: true, follow: "end" });
  readonly #repositoryNavigation = new ScrollView({
    invalidate() {},
    render: (width) => this.#renderNavigation(width),
  }, { follow: "none" });
  readonly #scopeInput = new Input({ prompt: "Approved scope ID › " });
  readonly #messages = new Map<string, TaskMessage>();
  #homePlans: HomePlan[] = [];
  #workResults: WorkResult[] = [];
  #resultDeliveries: ResultDelivery[] = [];
  #catalog: CatalogEntry[] = [];
  #selection = 0;
  #repositories: RepositoryView[] = [];
  #pendingApprovals = 0;
  #repositoryRead = 0;
  #lastRepositoryRead = 0;
  #groupSelection = "lounge";
  #activeRepository?: string;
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
  #cuckooAnimation?: ReturnType<typeof setInterval>;
  #noticesTimer?: ReturnType<typeof setInterval>;
  #pollingNotices = false;
  #cuckooView?: ViewPosition;
  #returnPosition?: ViewPosition;
  #cuckooError = "";
  #polling = false;
  #submitting = false;
  #opening = false;
  #notice = "";
  #connectionError = "";
  #closed = false;
  #homeOpen = false;

  constructor(socketPath: string, homeCommand: readonly string[]) {
    this.#socket = socketPath;
    this.#homeCommand = homeCommand;
    this.#tui = new TuiAltScreen(new ProcessTerminal(), true);
    const editor: Component = {
      invalidate: () => { this.#composer.input.invalidate(); this.#scopeInput.invalidate(); this.#dispatch?.invalidate(); },
      render: (width) => {
        if (this.#cuckooView) return [];
        if (this.#page === "conversation") return this.#renderEditor(width);
        if (this.#navigating && width < WIDE_TERMINAL) return [];
        if (this.#editingScope) return this.#scopeInput.render(width);
        if (this.#page === "dispatch") return this.#dispatch?.editor(width) ?? [];
        return [];
      },
    };
    const body = new HStack([
      { component: this.#repositoryNavigation, basis: 20, grow: 1,
        visible: ({ width }) => !this.#cuckooView && ((this.#hasGroups() && (width >= WIDE_TERMINAL || this.#navigating))
          || (this.#page === "dispatch" && width >= WIDE_TERMINAL)) },
      { component: this.#scroll, basis: 29, grow: 4,
        visible: ({ width }) => Boolean(this.#cuckooView) || width >= WIDE_TERMINAL || !this.#navigating },
    ], { gap: 2 });
    this.#tui.setLayoutRoot(new VStack([
      this.#heading, { component: body, basis: 1, grow: 1 }, this.#footer, editor,
    ]));
    this.#scopeInput.onSubmit = (value) => void this.#linkScope(value.trim());
    this.#scopeInput.focused = true;
    this.#tui.setFocus(this);
  }

  #createComposer(name: string): Composer {
    const input = new Input({ prompt: `Send to ${name} › ` });
    input.onSubmit = (text) => void this.#send(text);
    input.focused = true;
    return { input };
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
    const root = this.#agent?.dispatch.target.worktree ?? this.#task?.project.gitRoot;
    this.#lastHeadRead = Date.now();
    const head = root ? await readGitHead(root) : "no Git branch";
    if (this.#composer === composer) composer.head = head;
  }

  #saveReading(): void {
    if (this.#page === "conversation" && !this.#cuckooView) {
      this.#composer.reading = { scrollTop: this.#scroll.scrollTop, following: this.#scroll.isFollowingEnd };
    }
  }

  #restoreReading(reading = this.#composer.reading): void {
    if (!reading || reading.following) {
      this.#scroll.scrollToEnd();
      return;
    }
    this.#render();
    this.#tui.renderNow();
    this.#scroll.scrollTo(reading.scrollTop, { disableFollow: true });
  }

  async run(id: string, project: string): Promise<void> {
    const requestedVisit = process.env.LOUNGE_CUCKOO_LOCATOR;
    const locator = requestedVisit ? JSON.parse(requestedVisit) as SessionLocator : undefined;
    if (locator && locator.taskId !== id) throw new Error("Cuckoo reminder does not match the requested task");
    if (id) await this.#open(id, locator);
    else if (project) await this.#start(project);
    else await this.#loadCatalog();
    for (const signal of ["SIGTERM", "SIGINT", "SIGHUP"] as const) process.once(signal, () => this.#exit());
    this.#render();
    this.#tui.start();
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
    clearInterval(this.#cuckooAnimation);
    clearInterval(this.#noticesTimer);
    this.#tui.stop({ preserveScreen: true });
    process.exit(0);
  }

  async #loadCatalog(): Promise<void> {
    const [{ tasks }, { projects }] = await Promise.all([
      call(this.#socket, "list"), call(this.#socket, "projects"),
    ]);
    this.#saveReading();
    this.#catalog = [...tasks.map((task) => ({ task })), ...projects.map((project) => ({ project }))];
    this.#selection = 0;
    this.#page = "catalog";
    this.#navigating = false;
    this.#scroll.scrollTo(0, { disableFollow: true });
  }

  async #start(project: string): Promise<void> {
    const { task } = await call(this.#socket, "start", { project });
    await this.#open(task.id);
  }

  async #open(id: string, expected?: SessionLocator): Promise<void> {
    const { task, messages, lastSeq, homePlans = [], results = [], resultDeliveries = [] } =
      await call(this.#socket, "show", { id });
    const destination = loungeSessionLocator(task);
    if (expected && (destination.taskId !== expected.taskId || (!expected.codexThreadId &&
        (destination.repositoryId !== expected.repositoryId || destination.sessionId !== expected.sessionId)))) {
      throw new Error("The Cuckoo reminder no longer matches this task session");
    }
    const codex = expected?.codexThreadId
      ? await call(this.#socket, "codex.history", { id, thread: expected.codexThreadId }) : undefined;
    if (codex && expected && (codex.session.threadId !== expected.sessionId ||
        codex.session.dispatchId !== expected.dispatchId || codex.session.runId !== expected.runId)) {
      throw new Error("The Cuckoo reminder no longer matches this Codex session");
    }
    const view = codex && expected ? await call(this.#socket, "repositories", { id }) : undefined;
    if (codex && expected) {
      const repository = view?.repositories.find((item) => item.project.id === expected.repositoryId);
      if (!repository || (codex.session.dispatchId ? codex.session.repositoryId !== repository.project.id
          : codex.session.state !== "observed" || repository.state !== "registered" || codex.session.cwd !== repository.project.path)) {
        throw new Error("The Cuckoo reminder no longer matches this repository");
      }
    }
    this.#saveReading();
    this.#task = task;
    this.#agent = undefined;
    this.#dispatch = undefined;
    this.#toolPanel = undefined;
    this.#messages.clear();
    for (const message of messages) this.#messages.set(message.id, message);
    this.#homePlans = homePlans;
    this.#workResults = results;
    this.#resultDeliveries = resultDeliveries;
    this.#lastSeq = lastSeq;
    this.#page = "conversation";
    this.#navigating = false;
    this.#editingScope = false;
    this.#groupSelection = "lounge";
    this.#activeRepository = undefined;
    this.#selectComposer(task);
    if (view) {
      this.#repositories = view.repositories;
      this.#pendingApprovals = view.pendingApprovals;
      this.#lastRepositoryRead = Date.now();
    }
    await Promise.all([view ? undefined : this.#readRepositories(task), this.#readRecipientHead()]);
    this.#restoreReading();
    if (codex && expected) {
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

  #hasGroups(): boolean {
    return this.#page === "conversation" || this.#page === "project";
  }

  #selectedRepository(): RepositoryView | undefined {
    return this.#repositories.find(({ project }) => project.id === this.#activeRepository) ?? this.#repositories[0];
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
    await this.#readRepositories();
    this.#page = this.#pickerOrigin;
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
      const { notices } = await call(this.#socket, "notices");
      if (this.#closed || this.#homeOpen) return;
      const updated = this.#cuckoo.update(notices);
      if (updated || this.#cuckooError) {
        this.#cuckooError = "";
        this.#render();
      }
    } catch {
      if (!this.#closed && !this.#homeOpen && !this.#cuckooError) {
        this.#cuckooError = "Reminders unavailable";
        this.#render();
      }
    } finally {
      this.#pollingNotices = false;
    }
  }

  #canOpenCuckoo(): boolean {
    return !this.#editingScope && (this.#page === "catalog" || this.#hasGroups());
  }

  #toggleCuckoo(): void {
    if (this.#opening || this.#submitting) return;
    const previous = this.#cuckooView;
    if (previous) {
      this.#closeCuckoo();
      this.#restoreScroll(previous);
    } else {
      this.#saveReading();
      this.#cuckooView = { page: this.#page, taskId: this.#task?.id, selection: this.#selection, composer: this.#composer,
        groupSelection: this.#groupSelection, activeRepository: this.#activeRepository, navigating: this.#navigating,
        repositoryScrollTop: this.#repositoryNavigation.scrollTop, agent: this.#agent,
        scrollTop: this.#scroll.scrollTop, following: this.#scroll.isFollowingEnd };
      this.#scroll.scrollTo(0, { disableFollow: true });
      this.#notice = "";
      this.#cuckooAnimation = setInterval(() => {
        if (this.#cuckoo.animates(process.stdout.columns, process.stdout.rows)) this.#tui.requestRender();
      }, 42);
      this.#render();
      void this.#refreshNotices();
    }
  }

  #closeCuckoo(): void {
    this.#cuckooView = undefined;
    clearInterval(this.#cuckooAnimation);
  }

  #visitCuckoo(): void {
    const origin = this.#cuckooView;
    const notice = this.#cuckoo.selected;
    if (!origin || !notice) return;
    void this.#navigate(async () => {
      await this.#open(notice.locator.taskId, notice.locator);
      this.#returnPosition ??= origin;
      this.#closeCuckoo();
      this.#cuckoo.visit(notice.id);
    });
  }

  #returnFromCuckoo(): void {
    const origin = this.#returnPosition;
    if (!origin) return;
    void this.#navigate(async () => {
      if (origin.taskId && origin.page !== "catalog") await this.#open(origin.taskId);
      this.#page = origin.page;
      this.#selection = origin.selection;
      this.#groupSelection = origin.groupSelection;
      this.#activeRepository = origin.activeRepository;
      this.#navigating = origin.navigating;
      this.#composer = origin.composer;
      this.#agent = origin.agent;
      this.#returnPosition = undefined;
      this.#closeCuckoo();
      if (this.#agent && this.#task) await Promise.all([this.#refreshAgent(this.#task, this.#agent), this.#readRecipientHead()]);
      this.#restoreScroll(origin);
    });
  }

  #restoreScroll(position: ViewPosition): void {
    this.#render();
    // The new viewport must be measured before restoring a position on a longer page.
    this.#tui.renderNow();
    this.#repositoryNavigation.scrollTo(position.repositoryScrollTop, { disableFollow: true });
    if (position.following) this.#scroll.scrollToEnd();
    else this.#scroll.scrollTo(position.scrollTop, { disableFollow: true });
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
    const task = this.#task;
    if (this.#page === "catalog" || !task || this.#polling || this.#closed || this.#homeOpen) return;
    this.#polling = true;
    try {
      const { events, lastSeq } = await call(this.#socket, "events", { id: task.id, after: this.#lastSeq });
      if (this.#task !== task || this.#closed) return;
      for (const event of events) {
        if (event.seq <= this.#lastSeq) continue;
        updateMessages(this.#messages, event);
        if (event.type === "home.plan.previewed") this.#homePlans.push(event.plan);
        if (event.type === "result.recorded") this.#workResults.push(event.result);
        if (event.type === "result.forwarded") this.#resultDeliveries.push(event.delivery);
      }
      this.#lastSeq = lastSeq;
      const agent = this.#agent;
      if (agent && (this.#connectionError || events.some((event) =>
        (event.type === "dispatch.output" || event.type === "dispatch.updated")
        && event.dispatchId === agent.dispatch.id && event.runId === agent.runId
        && event.projectId === agent.dispatch.target.project.id))) {
        await this.#refreshAgent(task, agent);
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
        await this.#readRecipientHead();
        this.#render();
      }
      if (this.#page === "tools") await this.#toolPanel?.refresh();
      if (events.length || this.#connectionError) {
        this.#connectionError = "";
        if (this.#page === "dispatch") await this.#dispatch?.refresh();
        this.#render();
      }
    } catch {
      if (this.#task === task && !this.#connectionError && !this.#closed) {
        this.#connectionError = "Disconnected · waiting for the Lounge daemon";
        this.#render();
      }
    } finally {
      this.#polling = false;
    }
  }

  async #navigate(action: () => Promise<void>): Promise<void> {
    if (this.#opening || this.#submitting) return;
    this.#opening = true;
    try {
      await action();
      this.#notice = "";
    } catch (error) {
      this.#notice = error instanceof Error ? error.message : "Navigation failed";
    } finally {
      this.#opening = false;
      this.#render();
    }
  }

  async #send(text: string): Promise<void> {
    const task = this.#task;
    if (!task || !text.trim() || this.#submitting || this.#opening) return;
    const composer = this.#composer;
    const agent = this.#agent;
    this.#submitting = true;
    try {
      if (composer.attempt?.text !== text) composer.attempt = { text, requestId: randomUUID() };
      const { requestId } = composer.attempt;
      if (agent) {
        await call(this.#socket, "dispatch.continue", {
          taskId: task.id, dispatchId: agent.dispatch.id, runId: agent.runId, requestId, message: text,
        });
      } else {
        await call(this.#socket, "send", { id: task.id, requestId, message: text });
      }
      composer.attempt = undefined;
      if (composer.input.getValue() === text) composer.input.setValue("");
      if (this.#page === "conversation" && this.#composer === composer) {
        this.#notice = "";
        this.#scroll.scrollToEnd();
      }
      await this.#poll();
    } catch (error) {
      this.#notice = error instanceof Error ? error.message : "Message could not be sent";
    } finally {
      this.#submitting = false;
      this.#render();
    }
  }

  #openHome(approval?: string): void {
    if (this.#homeOpen || this.#opening || this.#submitting) return;
    const [cli, ...args] = this.#homeCommand;
    if (!cli) return;
    this.#homeOpen = true;
    this.#tui.stop({ preserveScreen: true });
    const project = this.#page === "project" ? this.#selectedRepository()?.project.id
      : this.#page === "conversation" ? this.#agent?.dispatch.target.project.id ?? this.#task?.project.id : undefined;
    const target = approval ? ["--approval", approval] : project ? ["--context-project", project] : [];
    const child = spawn(cli, [...args, "tui", ...target], { stdio: "inherit" });
    child.once("close", (code) => {
      this.#homeOpen = false;
      if (this.#closed) return;
      this.#notice = code === 0 ? "" : "Home controls could not open";
      this.#tui.start();
      this.#render();
      this.#tui.renderNow(true);
      void this.#refreshRepositoryView();
    });
    child.once("error", () => { this.#notice = "Home controls could not open"; });
  }

  #handleGroupInput(data: string): void {
    if (matchesKey(data, "escape") || matchesKey(data, "tab")) this.#navigating = false;
    const entries = this.#groupEntries();
    const index = entries.findIndex(({ key }) => key === this.#groupSelection);
    const offset = matchesKey(data, "up") ? -1 : matchesKey(data, "down") ? 1 : 0;
    if (offset) {
      const next = Math.max(0, Math.min(entries.length - 1, index + offset));
      this.#groupSelection = entries[next]!.key;
      revealSelection(this.#repositoryNavigation, next + 1);
    }
    if (matchesKey(data, "enter") && !this.#opening && !this.#submitting) {
      const entry = entries[index];
      if (!entry) return;
      if (entry.agent || entry.key === "lounge") void this.#navigate(() => this.#openConversation(entry));
      else this.#openProject(entry.repositoryId);
    }
  }

  async #openConversation(entry: GroupEntry): Promise<void> {
    const task = this.#task;
    if (!task) return;
    let agent: AgentConversation | undefined;
    if (entry.agent) {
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
    this.#agent = agent;
    this.#page = "conversation";
    this.#navigating = false;
    this.#selectComposer(task);
    await Promise.all([this.#readRecipientHead(), agent && this.#refreshAgent(task, agent)]);
    this.#restoreReading();
  }

  #openProject(repositoryId?: string): void {
    this.#saveReading();
    this.#activeRepository = repositoryId;
    this.#page = "project";
    this.#navigating = false;
    this.#scroll.scrollTo(0, { disableFollow: true });
    void this.#refreshRepositoryView();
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
    if (matchesKey(data, "up")) this.#selection = Math.max(0, this.#selection - 1);
    if (matchesKey(data, "down")) this.#selection = Math.min(Math.max(0, entries.length - 1), this.#selection + 1);
    revealSelection(this.#scroll, this.#selection);
    if (!matchesKey(data, "enter")) return;
    if (choosingRepository) {
      const selected = this.#repositoryPicker[this.#selection];
      if (selected) void this.#navigate(() => this.#addRepository(selected.id));
    } else {
      const selected = this.#catalog[this.#selection];
      if (selected) void this.#navigate(() => "task" in selected
        ? this.#open(selected.task.id) : this.#start(selected.project.id));
    }
  }

  async #openDispatch(): Promise<void> {
    const task = this.#task;
    if (!task) return;
    const origin = this.#page === "project" ? "project" : "conversation";
    const agent = origin === "conversation" ? this.#agent : undefined;
    const project = origin === "project" ? this.#selectedRepository()?.project : agent?.dispatch.target.project ?? task.project;
    if (!project) return;
    const panel = new DispatchPanel(this.#socket, { ...task, project }, (scroll) => {
      if (this.#dispatch !== panel) return;
      if (scroll === "top") this.#scroll.scrollTo(0, { disableFollow: true });
      this.#render();
    }, origin === "project" || Boolean(agent));
    await panel.refresh();
    this.#saveReading();
    this.#dispatch = panel;
    this.#dispatchOrigin = origin;
    this.#page = "dispatch";
    this.#scroll.scrollTo(0, { disableFollow: true });
  }

  async #openManagedCodex(session: CodexSession): Promise<void> {
    const { dispatchId, repositoryId, runId } = session;
    if (!dispatchId || !runId || !this.#repositories.some(({ project }) => project.id === repositoryId)) {
      throw new Error("The selected Codex session no longer has a matching managed run");
    }
    await this.#openConversation({ key: dispatchId, label: session.label, repositoryId, agent: { dispatchId, runId } });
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
    if (matchesKey(data, "up") || matchesKey(data, "down")) {
      const change = matchesKey(data, "up") ? -1 : 1;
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
    } else if (data === "r") {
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
    this.#scroll.scrollTo(0, { disableFollow: true });
  }

  handleInput(data: string): void {
    if (matchesKey(data, "ctrl+c") || (this.#page === "catalog" && !this.#cuckooView && data === "q")) return this.#exit();
    if (this.#returnPosition && (this.#cuckooView || this.#canOpenCuckoo() || this.#page === "codex" || this.#page === "tools")
        && (matchesKey(data, "f9") || matchesKey(data, "ctrl+b"))) return this.#returnFromCuckoo();
    if ((this.#cuckooView || this.#canOpenCuckoo()) && matchesKey(data, "f8")) return this.#toggleCuckoo();
    if (this.#cuckooView) {
      if (matchesKey(data, "escape")) return this.#toggleCuckoo();
      if (matchesKey(data, "enter")) return this.#visitCuckoo();
      if (matchesKey(data, "up")) this.#cuckoo.move(-1);
      if (matchesKey(data, "down")) this.#cuckoo.move(1);
      this.#render();
      return;
    }
    if (this.#page === "codex") this.#handleCodexInput(data);
    else if (this.#page === "tools" && this.#toolPanel) {
      if (matchesKey(data, "pageUp")) this.#tui.scrollBy(-8);
      else if (matchesKey(data, "pageDown")) this.#tui.scrollBy(8);
      else if (!this.#toolPanel.handleInput(data)) {
        this.#page = "conversation";
        this.#restoreReading();
      } else if (data === "c" || matchesKey(data, "up") || matchesKey(data, "down")) this.#scroll.scrollTo(0, { disableFollow: true });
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
    } else if (matchesKey(data, "f3")) return this.#openHome();
    else if (matchesKey(data, "f10")) void this.#navigate(() => this.#openCodexSessions());
    else if (matchesKey(data, "f5") && this.#page === "conversation" && !this.#agent) {
      const plan = this.#homePlans.at(-1);
      if (plan) this.#openHome(plan.digest);
      return;
    } else if (this.#navigating) this.#handleGroupInput(data);
    else if (matchesKey(data, "tab") && this.#hasGroups()) {
      this.#navigating = true;
      const index = this.#groupEntries().findIndex(({ key }) => key === this.#groupSelection);
      if (index >= 0) revealSelection(this.#repositoryNavigation, index + 1);
    } else if (matchesKey(data, "f11") && this.#page === "conversation" && !this.#agent) {
      void this.#navigate(() => this.#openToolRuns());
    } else if (matchesKey(data, "f6") && this.#hasGroups()) void this.#navigate(() => this.#openDispatch());
    else if (matchesKey(data, "f4") && this.#hasGroups()) void this.#navigate(() => this.#pickRepository());
    else if (matchesKey(data, "escape")) {
      if (this.#page === "repository-picker") {
        this.#page = this.#pickerOrigin;
        if (this.#page === "conversation") this.#restoreReading();
      } else if (this.#page === "project") {
        this.#page = "conversation";
        this.#restoreReading();
      } else if (this.#page === "conversation") void this.#navigate(() => this.#loadCatalog());
    } else if (this.#page === "catalog" || this.#page === "repository-picker") {
      this.#handleCatalogInput(data);
    } else if (this.#page === "conversation") {
      if (matchesKey(data, "f2")) {
        this.#openProject(this.#agent?.dispatch.target.project.id ?? this.#task?.project.id);
      } else if (matchesKey(data, "pageUp")) this.#tui.scrollBy(-8);
      else if (matchesKey(data, "pageDown")) this.#tui.scrollBy(8);
      else this.#composer.input.handleInput(data);
    } else if (this.#page === "project") {
      if (matchesKey(data, "f7")) { this.#editingScope = true; this.#scopeInput.setValue(""); }
      if (matchesKey(data, "pageUp")) this.#tui.scrollBy(-8);
      if (matchesKey(data, "pageDown")) this.#tui.scrollBy(8);
      if (data === "r") void this.#refreshRepositoryView();
      if (data === "p") void this.#navigate(() => this.#repairConflict());
      if (data === "d") void this.#navigate(() => this.#deliverRepository());
    }
    this.#render();
  }

  #renderBody(width: number): readonly string[] {
    const labels = this.#page === "codex" && !this.#codexHistory ? this.#codexSessions.map(
      ({ state, label }) => `${state} · ${label.replaceAll("\n", " ")}`)
      : this.#page === "catalog" ? this.#catalog.map((entry) => "task" in entry
      ? `Resume ${entry.task.project.id} · ${entry.task.id}`
      : `Start · ${entry.project.name} (${entry.project.id})`)
      : this.#page === "repository-picker" ? this.#repositoryPicker.map((project) => `${project.name} (${project.id})`)
      : [];
    if (!labels.length) return this.#body.render(width);
    const selection = this.#page === "codex" ? this.#codexSelection : this.#selection;
    return labels.map((label, index) => truncateToWidth(display(`${index === selection ? "›" : " "} ${label}`), width));
  }

  #groupEntries(): GroupEntry[] {
    const entries: GroupEntry[] = [{ key: "lounge", label: "Task conversation" }];
    for (const { project, state, dispatches = [] } of this.#repositories) {
      const pending = dispatches.filter((dispatch) => dispatch.state === "pending").length;
      entries.push({ key: `repository:${project.id}`, repositoryId: project.id,
        label: `Repository ${project.id} · ${pending ? `${pending} pending` : state}` });
      for (const { id, runId, harness, state } of dispatches) {
        if (!runId) continue;
        entries.push({ key: `session:${runId}`, repositoryId: project.id, agent: { dispatchId: id, runId },
          label: `  ${agentName(harness)} ${runId.slice(0, 8)} · ${state}` });
      }
    }
    return entries;
  }

  #renderNavigation(width: number): readonly string[] {
    const active = this.#page === "project" ? `repository:${this.#activeRepository}`
      : this.#agent ? `session:${this.#agent.runId}` : "lounge";
    return ["Repositories", ...this.#groupEntries().map(({ key, label }) => {
      const highlight = this.#navigating && key === this.#groupSelection ? "›" : " ";
      const open = key === active ? "•" : " ";
      return truncateToWidth(display(`${highlight}${open} ${label}`), width);
    })];
  }

  #renderEditor(width: number): readonly string[] {
    const { head, input } = this.#composer;
    const repository = this.#agent?.dispatch.target.project.id ?? this.#task?.project.id;
    const session = this.#agent ? ` · ${this.#agent.runId.slice(0, 8)}` : "";
    input.focused = !this.#navigating;
    return [...wrapTextWithAnsi(display(`${repository} · ${head ?? "branch unavailable"}${session}`), width), ...input.render(width)];
  }

  #renderHeading(width: number): readonly string[] {
    if (this.#cuckooView) {
      const count = this.#cuckoo.count;
      return [truncateToWidth(`Cuckoo · ${count} ${count === 1 ? "reminder" : "reminders"}`, width)];
    }
    if (this.#page === "codex") return [truncateToWidth("Codex sessions", width)];
    if (!this.#task || this.#page === "catalog") {
      return [truncateToWidth("Agent Lounge · Tasks and registered projects", width)];
    }
    const task = `Task ${this.#task.id}`;
    const counts = `${this.#repositories.length} repositories · ${this.#pendingApprovals} pending approvals`;
    const compactCounts = `${this.#repositories.length} repos · ${this.#pendingApprovals} pending`;
    const combined = `${counts} · ${task}`;
    const lines = combined.length <= width ? [combined] : [counts.length <= width ? counts : compactCounts, task];
    if (this.#repositories.some(({ delivery }) => delivery?.target || delivery?.receipt)) {
      const delivered = this.#repositories.filter(({ delivery }) => delivery?.state === "delivered").length;
      lines.push(`Delivery ${delivered}/${this.#repositories.length}`);
    }
    if (this.#page === "repository-picker") lines.push("Add registered repository");
    return lines.map((line) => truncateToWidth(display(line), width));
  }

  #render(): void {
    let body: string;
    let help: string;
    const width = Math.max(1, (process.stdout.columns || 80) - 2);
    if (this.#cuckooView) {
      body = "";
      help = this.#cuckooError || (this.#cuckoo.count ? "Enter Open · ↑/↓ · Esc" : "Esc Close");
    } else if (this.#page === "catalog") {
      body = "No registered projects. Register one with lounge project add.";
      help = "↑/↓ Choose · Enter Open · F3 Home & Approvals · Ctrl+C Exit";
    } else if (this.#page === "tools" && this.#toolPanel) {
      body = this.#toolPanel.body();
      help = this.#toolPanel.help();
    } else if (this.#page === "dispatch" && this.#dispatch) {
      body = this.#dispatch.body();
      help = this.#dispatch.help();
    } else if (this.#page === "codex") {
      const detail = this.#codexHistory;
      body = detail ? [
        `Read-only history · ${detail.session.state}`, detail.session.cwd, detail.session.diagnostic,
        detail.session.openCommand?.join(" "), detail.diagnostic, "",
        ...detail.history.map(({ role, text }) => `${role === "user" ? "You" : "Codex"}\n${text}\n`),
      ].filter((line) => line !== undefined).join("\n") : "No Codex sessions for this task's repositories.";
      help = detail ? "PgUp/PgDn Scroll · Esc Sessions" : "↑/↓ Choose · Enter Open · R Refresh · Esc Task";
    } else if (this.#page === "repository-picker") {
      body = "All registered repositories are already part of this task.";
      help = "↑/↓ Choose · Enter Add repository · Esc Return";
    } else if (this.#page === "project") {
      const repository = this.#selectedRepository();
      const project = repository?.project;
      const scopes = repository?.scopes.map((scope) => [
        `${scope.id} · ${scope.harness} / ${scope.role} · ${scope.state}`,
        `Requested ${scope.operations.join(", ") || "none"} · Effective ${scope.effectiveOperations.join(", ") || "none"}${
          scope.enforcement === "advisory" ? " (advisory)" : ""}`,
        scope.diagnostic,
      ].filter(Boolean).join("\n")).join("\n\n");
      const dispatches = repository?.dispatches?.map(({ harness, state, runId, id, worktree }) =>
        `${harness} · ${state} · ${runId ?? id}\nWorktree  ${worktree}`).join("\n\n");
      const integration = repository?.integration;
      const delivery = repository?.delivery;
      const integrated = integration?.receipts.map(({ sequence, state, source, candidateCommit, candidateWorktree,
        previousCommit, observedCommit, conflictPaths, repairOf, diagnostic, sourceCheckExits, candidateCheckExits }, index) => [
        `Integration #${sequence} · ${state}`,
        repairOf !== undefined && `Repairs Integration #${repairOf}`,
        sourceCheckExits && `Source checks  ${sourceCheckExits.map((code) => code ?? "error").join(", ")}`,
        candidateCheckExits && `Candidate checks  ${candidateCheckExits.map((code) => code ?? "error").join(", ")}`,
        state === "conflict" && `Conflicting target  ${previousCommit ?? "Configured base"}`,
        conflictPaths?.length && `Conflict paths  ${conflictPaths.join(", ")}`,
        diagnostic,
        `Source  ${source.commit} · Run ${source.runId}`,
        observedCommit && state !== "integrated" && `Observed target  ${observedCommit}`,
        `Source worktree  ${source.worktree}`,
        state === "conflict" && (index === 0
          ? "Prepare the recorded Git merge in the source worktree, then press p to ask the original Agent to repair it."
          : `Request repair of this conflict with lounge task integration-repair --sequence ${sequence}.`),
        candidateCommit && `Candidate  ${candidateCommit}`,
        candidateWorktree && `Candidate worktree  ${candidateWorktree}`,
      ].filter(Boolean).join("\n"));
      body = project ? [
        `Repository ${project.id}`, `Status  ${repository.state}`, repository.diagnostic,
        delivery?.target || delivery?.receipt || integration ? `Delivery  ${delivery?.state ?? "unauthorized"}${
          delivery?.target ? ` · ${delivery.target.ref.slice("refs/heads/".length)}` : ""}` : undefined,
        delivery?.diagnostic ?? (delivery?.receipt?.state === delivery?.state ? delivery?.receipt?.diagnostic : undefined),
        delivery?.target && delivery.receipt && `Delivery receipt  ${delivery.receipt.requestId}`,
        `Location  ${project.path}`, `Git root  ${project.gitRoot ?? "Unavailable"}`,
        project.worktree?.path ? `Worktree  ${project.worktree.path}` : undefined,
        `Guidance  ${project.guidance ?? "None registered"}`, "", scopes || "No approved task scope linked",
        integration && `\nIntegration\nBranch  ${integration.ref}\nCurrent target  ${
          integration.current?.commit ?? integration.current?.diagnostic ?? "Unavailable"}\n${
          integrated?.join("\n\n") || "Waiting for a checked result"}`,
        dispatches && `\nDispatches\n${dispatches}`,
      ].filter((line) => line !== undefined).join("\n") : "No registered repository";
      const repair = integration?.receipts[0]?.state === "conflict" ? "P Repair conflict · " : "";
      const deliver = delivery?.target && !["checking", "advancing"].includes(delivery.state) ? "D Deliver · " : "";
      help = this.#editingScope ? "Enter Link scope · Esc Cancel"
        : `${repair}${deliver}F10 Codex Sessions · F6 Dispatches · F7 Link scope · Tab Repositories · R Refresh · Esc Conversation`;
    } else if (this.#agent) {
      const { dispatch, output, runId } = this.#agent;
      const { ref, resolvedRef, worktree } = dispatch.target;
      body = [`${agentName(dispatch.harness)} session · ${dispatch.state}`, `Run ${runId}`,
        `Started from ${resolvedRef || ref}`, `Worktree ${worktree}`, dispatch.diagnostic, output].filter(Boolean).join("\n");
      help = "Tab Repositories · F6 Dispatches · F10 Codex Sessions · F2 Details · F3 Home · Esc Tasks";
    } else {
      const messages = [...this.#messages.values()].map(({ role, status, text, diagnostic, at }) => {
        const name = role === "user" ? "You" : "Lounge";
        const state = status === "complete" ? "" : ` · ${status}`;
        return { at, text: `${name}${state}\n${text}${diagnostic ? `\n${diagnostic}` : ""}` };
      });
      const results = this.#workResults.map(({ projectId, outcome, summary, disposition, runId, at }) => {
        const late = disposition === "late" ? " · late" : "";
        return { at, text: `Work result · ${projectId} · ${outcome}${late}\nRun ${runId}\n${summary}` };
      });
      const deliveries = this.#resultDeliveries.map(({ resultId, note, at }) => ({
        at, text: `Result forwarded · ${resultId}${note ? `\n${note}` : ""}`,
      }));
      body = [...messages, ...results, ...deliveries].sort((left, right) => left.at - right.at)
        .map(({ text }) => text).join("\n\n");
      const plan = this.#homePlans.at(-1);
      if (plan) body += `\n\nHome Change Plan · ${plan.command}\n${plan.digest}`;
      const review = plan ? " · F5 Review Plan" : "";
      help = width < 90
        ? `F11 Tool runs · F6 Dispatch${review} · F10 Codex · Tab Repos · F3 Home`
        : `Tab Repositories${review} · F6 Dispatches · F10 Codex Sessions · F11 Tool runs · F4 Add · F2 Details · F3 Home · Esc Tasks`;
    }
    if (this.#navigating && !this.#cuckooView) help = "↑/↓ Choose · Enter Open · Tab Return";
    this.#body.setText(display(body));
    if (this.#returnPosition && (this.#cuckooView || this.#canOpenCuckoo() || this.#page === "codex" || this.#page === "tools")) help = `F9 Return · ${help}`;
    else if (!this.#cuckooView && this.#canOpenCuckoo()) help = `F8 Cuckoo${this.#cuckoo.count ? ` (${this.#cuckoo.count})` : ""} · ${help}`;
    this.#footer.setText(truncateToWidth(display(this.#notice || (this.#cuckooView ? "" : this.#connectionError) || help), width));
    this.#tui.requestRender();
  }

  render(width: number): readonly string[] {
    return this.#composer.input.render(width);
  }

  invalidate(): void {
    this.#composer.input.invalidate();
  }
}

const [socket, id = "", project = "", cli, home, mode] = process.argv.slice(2);
if (!socket || !cli || !home) throw new Error("Expected Lounge daemon socket, CLI and Home paths");
try {
  await new TaskTerminal(socket, [cli, "--home", home, ...(mode === "source" ? ["--source"] : [])]).run(id, project);
} catch (error) {
  console.error(error instanceof Error ? error.message : "Unable to open Lounge task");
  process.exitCode = 1;
}
