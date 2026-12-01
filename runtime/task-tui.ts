import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { writeFileSync } from "node:fs";
import {
  HStack, Input, ProcessTerminal, ScrollView, Text, TuiAltScreen, VStack, matchesKey,
  truncateToWidth, type Component,
} from "@earendil-works/pi-tui";
import type { ResultDelivery, WorkResult } from "./orchestration-protocol.ts";
import type { CodexSession, CodexSessionRequests } from "./codex/manual-sessions.ts";
import { DispatchPanel } from "./dispatch-panel.ts";
import { loungeSessionLocator, updateMessages, type SessionLocator, type HomePlan, type Project, type RepositoryView, type Task, type TaskMessage } from "./task-protocol.ts";
import { call } from "./task-rpc.ts";
import { TerminalCuckoo } from "./terminal-cuckoo.ts";

type CatalogEntry = { task: Task } | { project: Project };
type Page = "catalog" | "conversation" | "project" | "repository-picker" | "dispatch" | "codex";
const WIDE_TERMINAL = 80;
const REPOSITORY_REFRESH_MS = 3_000;

function revealSelection(view: ScrollView, index: number): void {
  const { scrollTop, viewportHeight } = view;
  if (index < scrollTop) view.scrollTo(index, { disableFollow: true });
  if (viewportHeight > 0 && index >= scrollTop + viewportHeight) {
    view.scrollTo(index - viewportHeight + 1, { disableFollow: true });
  }
}

type SendAttempt = { taskId: string; text: string; requestId: string };
type ViewPosition = {
  page: Page;
  taskId?: string;
  selection: number;
  groupSelection: number;
  activeRepository?: string;
  navigating: boolean;
  repositoryScrollTop: number;
  input: Input;
  attempt?: SendAttempt;
  scrollTop: number;
  following: boolean;
};

function display(value: string): string {
  return value.replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f]/g, "�");
}

class TaskTerminal implements Component {
  readonly #socket: string;
  readonly #homeCommand: readonly string[];
  readonly #tui: TuiAltScreen;
  #input = this.#createInput();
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
  #groupSelection = 0;
  #activeRepository?: string;
  #navigating = false;
  #repositoryPicker: Project[] = [];
  #pickerOrigin: Page = "conversation";
  #editingScope = false;
  #lastSeq = 0;
  #page: Page = "catalog";
  #task?: Task;
  #dispatch?: DispatchPanel;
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
  #attempt?: SendAttempt;

  constructor(socketPath: string, homeCommand: readonly string[]) {
    this.#socket = socketPath;
    this.#homeCommand = homeCommand;
    this.#tui = new TuiAltScreen(new ProcessTerminal(), true);
    const editor: Component = {
      invalidate: () => { this.#input.invalidate(); this.#scopeInput.invalidate(); this.#dispatch?.invalidate(); },
      render: (width) => {
        if (this.#cuckooView) return [];
        if (this.#navigating && width < WIDE_TERMINAL) return [];
        if (this.#editingScope) return this.#scopeInput.render(width);
        if (this.#page === "dispatch") return this.#dispatch?.editor(width) ?? [];
        return this.#page === "conversation" ? this.#input.render(width) : [];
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

  #createInput(): Input {
    const input = new Input({ prompt: "Send to Lounge › " });
    input.onSubmit = (text) => void this.#send(text.trim());
    input.focused = true;
    return input;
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
    this.#task = task;
    this.#dispatch = undefined;
    this.#messages.clear();
    for (const message of messages) this.#messages.set(message.id, message);
    this.#homePlans = homePlans;
    this.#workResults = results;
    this.#resultDeliveries = resultDeliveries;
    this.#lastSeq = lastSeq;
    this.#page = "conversation";
    this.#navigating = false;
    this.#editingScope = false;
    this.#groupSelection = 0;
    this.#activeRepository = undefined;
    this.#input = this.#createInput();
    this.#attempt = undefined;
    this.#scroll.scrollToEnd();
    await this.#readRepositories(task);
    if (codex && expected) {
      const repository = this.#repositories.find((item) => item.project.id === expected.repositoryId);
      if (!repository || (codex.session.dispatchId ? codex.session.repositoryId !== repository.project.id
          : codex.session.state !== "observed" || repository.state !== "registered" || codex.session.cwd !== repository.project.path)) {
        throw new Error("The Cuckoo reminder no longer matches this repository");
      }
      if (codex.session.dispatchId) await this.#openDispatch(codex.session.dispatchId, repository.project);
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
    this.#scroll.scrollToEnd();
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
      this.#cuckooView = { page: this.#page, taskId: this.#task?.id, selection: this.#selection, input: this.#input,
        groupSelection: this.#groupSelection, activeRepository: this.#activeRepository, navigating: this.#navigating,
        repositoryScrollTop: this.#repositoryNavigation.scrollTop, attempt: this.#attempt,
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
      this.#input = origin.input;
      this.#attempt = origin.attempt;
      this.#returnPosition = undefined;
      this.#closeCuckoo();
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
      if (this.#connectionError || events.some((event) =>
        event.type.startsWith("repository.") || event.type === "home.plan.previewed" || event.type === "dispatch.updated")) {
        await this.#readRepositories(task);
      } else if ((this.#page === "project" || this.#pendingApprovals > 0)
        && Date.now() - this.#lastRepositoryRead >= REPOSITORY_REFRESH_MS) {
        void this.#refreshRepositoryView();
      }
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
    if (!this.#task || !text || this.#submitting) return;
    const inputAtSend = this.#input.getValue();
    this.#submitting = true;
    try {
      const taskId = this.#task.id;
      if (this.#attempt?.taskId !== taskId || this.#attempt.text !== text) {
        this.#attempt = { taskId, text, requestId: randomUUID() };
      }
      await call(this.#socket, "send", { id: taskId, requestId: this.#attempt.requestId, message: text });
      this.#attempt = undefined;
      if (this.#input.getValue() === inputAtSend) this.#input.setValue("");
      this.#notice = "";
      this.#scroll.scrollToEnd();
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
    const project = this.#hasGroups() ? this.#selectedRepository()?.project.id : undefined;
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
    if (matchesKey(data, "up")) this.#groupSelection = Math.max(0, this.#groupSelection - 1);
    if (matchesKey(data, "down")) this.#groupSelection = Math.min(this.#repositories.length, this.#groupSelection + 1);
    revealSelection(this.#repositoryNavigation, this.#groupSelection + 1);
    if (matchesKey(data, "enter")) {
      this.#activeRepository = this.#repositories[this.#groupSelection - 1]?.project.id;
      this.#page = this.#activeRepository ? "project" : "conversation";
      this.#navigating = false;
      if (this.#activeRepository) {
        this.#scroll.scrollTo(0, { disableFollow: true });
        void this.#refreshRepositoryView();
      } else this.#scroll.scrollToEnd();
    }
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

  async #openDispatch(dispatchId?: string, repository?: Project): Promise<void> {
    const task = this.#task;
    if (!task) return;
    const origin = this.#page === "project" ? "project" : "conversation";
    const project = repository ?? (origin === "project" ? this.#selectedRepository()?.project : task.project);
    if (!project) return;
    const panel = new DispatchPanel(this.#socket, { ...task, project }, (scroll) => {
      if (this.#dispatch !== panel) return;
      if (scroll === "top") this.#scroll.scrollTo(0, { disableFollow: true });
      this.#render();
    }, origin === "project");
    if (dispatchId) await panel.open(dispatchId);
    else await panel.refresh();
    this.#dispatch = panel;
    this.#dispatchOrigin = origin;
    this.#page = "dispatch";
    this.#scroll.scrollTo(0, { disableFollow: true });
  }

  async #openCodexSessions(): Promise<void> {
    if (!this.#task || (this.#page !== "conversation" && this.#page !== "project")) return;
    this.#codexOrigin = this.#page;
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
        if (this.#page === "conversation") this.#scroll.scrollToEnd();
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
        if (session.dispatchId) await this.#openDispatch(session.dispatchId,
          this.#repositories.find(({ project }) => project.id === session.repositoryId)?.project);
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

  handleInput(data: string): void {
    if (matchesKey(data, "ctrl+c") || (this.#page === "catalog" && !this.#cuckooView && data === "q")) return this.#exit();
    if (this.#cuckooView || this.#canOpenCuckoo()) {
      if (matchesKey(data, "f8")) return this.#toggleCuckoo();
      if (this.#returnPosition && (matchesKey(data, "f9") || matchesKey(data, "ctrl+b"))) {
        return this.#returnFromCuckoo();
      }
    }
    if (this.#cuckooView) {
      if (matchesKey(data, "escape")) return this.#toggleCuckoo();
      if (matchesKey(data, "enter")) return this.#visitCuckoo();
      if (matchesKey(data, "up")) this.#cuckoo.move(-1);
      if (matchesKey(data, "down")) this.#cuckoo.move(1);
      this.#render();
      return;
    }
    if (this.#page === "codex") this.#handleCodexInput(data);
    else if (this.#page === "dispatch" && this.#dispatch) {
      if (matchesKey(data, "pageUp")) this.#tui.scrollBy(-8);
      else if (matchesKey(data, "pageDown")) this.#tui.scrollBy(8);
      else if (matchesKey(data, "end") && !this.#dispatch.editing) this.#scroll.scrollToEnd();
      else if (!this.#dispatch.handleInput(data)) {
        this.#page = this.#dispatchOrigin;
        if (this.#page === "conversation") this.#scroll.scrollToEnd();
        else this.#scroll.scrollTo(0, { disableFollow: true });
      }
    } else if (this.#editingScope) {
      if (matchesKey(data, "escape")) this.#editingScope = false;
      else this.#scopeInput.handleInput(data);
    } else if (matchesKey(data, "f3")) return this.#openHome();
    else if (matchesKey(data, "f10")) void this.#navigate(() => this.#openCodexSessions());
    else if (matchesKey(data, "f5") && this.#page === "conversation") {
      const plan = this.#homePlans.at(-1);
      if (plan) this.#openHome(plan.digest);
      return;
    } else if (this.#navigating) this.#handleGroupInput(data);
    else if (matchesKey(data, "tab") && this.#hasGroups()) this.#navigating = true;
    else if (matchesKey(data, "f6") && this.#hasGroups()) void this.#navigate(() => this.#openDispatch());
    else if (matchesKey(data, "f4") && this.#hasGroups()) void this.#navigate(() => this.#pickRepository());
    else if (matchesKey(data, "escape")) {
      if (this.#page === "repository-picker") this.#page = this.#pickerOrigin;
      else if (this.#page === "project") { this.#page = "conversation"; this.#scroll.scrollToEnd(); }
      else if (this.#page === "conversation") void this.#navigate(() => this.#loadCatalog());
    } else if (this.#page === "catalog" || this.#page === "repository-picker") {
      this.#handleCatalogInput(data);
    } else if (this.#page === "conversation") {
      if (matchesKey(data, "f2")) {
        this.#page = "project";
        this.#scroll.scrollTo(0, { disableFollow: true });
        void this.#refreshRepositoryView();
      } else if (matchesKey(data, "pageUp")) this.#tui.scrollBy(-8);
      else if (matchesKey(data, "pageDown")) this.#tui.scrollBy(8);
      else this.#input.handleInput(data);
    } else if (this.#page === "project") {
      if (matchesKey(data, "f7")) { this.#editingScope = true; this.#scopeInput.setValue(""); }
      if (matchesKey(data, "pageUp")) this.#tui.scrollBy(-8);
      if (matchesKey(data, "pageDown")) this.#tui.scrollBy(8);
      if (data === "r") void this.#refreshRepositoryView();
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

  #renderNavigation(width: number): readonly string[] {
    const labels = ["Task conversation", ...this.#repositories.map(({ project, state, dispatches }) => {
      const pending = dispatches?.filter((dispatch) => dispatch.state === "pending").length ?? 0;
      return `Repository ${project.id} · ${pending ? `${pending} pending` : state}`;
    })];
    return ["Repositories", ...labels.map((label, index) =>
      truncateToWidth(display(`${this.#navigating && index === this.#groupSelection ? "›" : " "} ${label}`), width))];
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
    if (this.#page === "repository-picker") lines.push("Add registered repository");
    return lines.map((line) => truncateToWidth(display(line), width));
  }

  #render(): void {
    let body: string;
    let help: string;
    if (this.#cuckooView) {
      body = "";
      help = this.#cuckooError || (this.#cuckoo.count ? "Enter Open · ↑/↓ · Esc" : "Esc Close");
    } else if (this.#page === "catalog") {
      body = "No registered projects. Register one with lounge project add.";
      help = "↑/↓ Choose · Enter Open · F3 Home & Approvals · Ctrl+C Exit";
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
      body = project ? [
        `Repository ${project.id}`, `Status  ${repository.state}`, repository.diagnostic,
        `Location  ${project.path}`, `Git root  ${project.gitRoot ?? "Unavailable"}`,
        project.worktree?.path ? `Worktree  ${project.worktree.path}` : undefined,
        `Guidance  ${project.guidance ?? "None registered"}`, "", scopes || "No approved task scope linked",
        dispatches && `\nDispatches\n${dispatches}`,
      ].filter((line) => line !== undefined).join("\n") : "No registered repository";
      help = this.#editingScope ? "Enter Link scope · Esc Cancel" : "F10 Codex Sessions · F6 Dispatches · F7 Link scope · Tab Repositories · R Refresh · Esc Conversation";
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
      help = `Tab Repositories${review} · F6 Dispatches · F10 Codex Sessions · F4 Add · F2 Details · F3 Home · Esc Tasks`;
    }
    if (this.#navigating && !this.#cuckooView) help = "↑/↓ Choose · Enter Open · Tab Return";
    const width = Math.max(1, (process.stdout.columns || 80) - 2);
    this.#body.setText(display(body));
    if (this.#returnPosition && (this.#cuckooView || this.#canOpenCuckoo())) help = `F9 Return · ${help}`;
    else if (!this.#cuckooView && this.#canOpenCuckoo()) help = `F8 Cuckoo${this.#cuckoo.count ? ` (${this.#cuckoo.count})` : ""} · ${help}`;
    this.#footer.setText(truncateToWidth(display(this.#notice || (this.#cuckooView ? "" : this.#connectionError) || help), width));
    this.#tui.requestRender();
  }

  render(width: number): readonly string[] {
    return this.#input.render(width);
  }

  invalidate(): void {
    this.#input.invalidate();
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
