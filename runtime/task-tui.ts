import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { writeFileSync } from "node:fs";
import {
  Input, ProcessTerminal, ScrollView, Text, TuiAltScreen, VStack, matchesKey,
  truncateToWidth, visibleWidth, type Component,
} from "@earendil-works/pi-tui";
import {
  loungeSessionLocator, updateMessages, type Project, type SessionLocator, type Task, type TaskMessage,
} from "./task-protocol.ts";
import { call } from "./task-rpc.ts";
import { TerminalCuckoo } from "./terminal-cuckoo.ts";

type CatalogEntry = { task: Task } | { project: Project };
type Page = "catalog" | "conversation" | "project";
type SendAttempt = { taskId: string; text: string; requestId: string };
type ViewPosition = {
  page: Page;
  taskId?: string;
  selection: number;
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
  readonly #heading = new Text("");
  readonly #body = new Text("");
  readonly #footer = new Text("");
  readonly #cuckoo = new TerminalCuckoo();
  readonly #scroll = new ScrollView({
    invalidate: () => this.#body.invalidate(),
    render: (width) => this.#cuckooView ? this.#cuckoo.render(width, process.stdout.rows || 24)
      : this.#page === "catalog" && this.#catalog.length
      ? this.#catalog.map((entry, index) => {
        const label = "task" in entry ? `Resume ${entry.task.project.id} · ${entry.task.id}`
          : `Start · ${entry.project.name} (${entry.project.id})`;
        return truncateToWidth(display(`${index === this.#selection ? "›" : " "} ${label}`), width);
      })
      : this.#body.render(width),
  }, { primary: true, follow: "end" });
  readonly #messages = new Map<string, TaskMessage>();
  #catalog: CatalogEntry[] = [];
  #selection = 0;
  #lastSeq = 0;
  #page: Page = "catalog";
  #task?: Task;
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
      invalidate: () => this.#input.invalidate(),
      render: (width) => this.#page === "conversation" && !this.#cuckooView ? this.#input.render(width) : [],
    };
    this.#tui.setLayoutRoot(new VStack([
      this.#heading, { component: this.#scroll, basis: 1, grow: 1 }, this.#footer, editor,
    ]));
    this.#tui.setFocus(this);
  }

  #createInput(): Input {
    const input = new Input({ prompt: "Send to Lounge › " });
    input.onSubmit = (text) => void this.#send(text.trim());
    input.focused = true;
    return input;
  }

  async run(id: string, project: string): Promise<void> {
    if (id) await this.#open(id);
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
        writeFileSync(acknowledgment, JSON.stringify(loungeSessionLocator(this.#task)), { flag: "wx", mode: 0o600 });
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
    this.#scroll.scrollTo(0, { disableFollow: true });
  }

  async #start(project: string): Promise<void> {
    const { task } = await call(this.#socket, "start", { project });
    await this.#open(task.id);
  }

  async #open(id: string, expected?: SessionLocator): Promise<void> {
    const { task, messages, lastSeq } = await call(this.#socket, "show", { id });
    const destination = loungeSessionLocator(task);
    if (expected && (destination.taskId !== expected.taskId || destination.repositoryId !== expected.repositoryId ||
                     destination.sessionId !== expected.sessionId)) {
      throw new Error("The Cuckoo reminder no longer matches this task session");
    }
    this.#task = task;
    this.#messages.clear();
    for (const message of messages) this.#messages.set(message.id, message);
    this.#lastSeq = lastSeq;
    this.#page = "conversation";
    this.#input = this.#createInput();
    this.#attempt = undefined;
    this.#scroll.scrollToEnd();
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

  #toggleCuckoo(): void {
    if (this.#opening || this.#submitting) return;
    const previous = this.#cuckooView;
    if (previous) {
      this.#closeCuckoo();
      this.#restoreScroll(previous);
    } else {
      this.#cuckooView = { page: this.#page, taskId: this.#task?.id, selection: this.#selection, input: this.#input,
        attempt: this.#attempt, scrollTop: this.#scroll.scrollTop, following: this.#scroll.isFollowingEnd };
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
        if (event.seq > this.#lastSeq) updateMessages(this.#messages, event);
      }
      this.#lastSeq = lastSeq;
      if (events.length || this.#connectionError) {
        this.#connectionError = "";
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

  #openHome(): void {
    if (this.#homeOpen || this.#opening || this.#submitting) return;
    const [cli, ...args] = this.#homeCommand;
    if (!cli) return;
    this.#homeOpen = true;
    this.#tui.stop({ preserveScreen: true });
    const project = this.#page === "catalog" ? undefined : this.#task?.project.path;
    const child = spawn(cli, [...args, "tui", ...(project ? ["--project", project] : [])], { stdio: "inherit" });
    child.once("close", (code) => {
      this.#homeOpen = false;
      if (this.#closed) return;
      this.#notice = code === 0 ? "" : "Home controls could not open";
      this.#tui.start();
      this.#render();
      this.#tui.renderNow(true);
    });
    child.once("error", () => { this.#notice = "Home controls could not open"; });
  }

  handleInput(data: string): void {
    if (matchesKey(data, "ctrl+c") || (this.#page === "catalog" && !this.#cuckooView && data === "q")) return this.#exit();
    if (matchesKey(data, "f8")) return this.#toggleCuckoo();
    if (this.#returnPosition && (matchesKey(data, "f9") || matchesKey(data, "ctrl+b"))) {
      return this.#returnFromCuckoo();
    }
    if (this.#cuckooView) {
      if (matchesKey(data, "escape")) return this.#toggleCuckoo();
      if (matchesKey(data, "enter")) return this.#visitCuckoo();
      if (matchesKey(data, "up")) this.#cuckoo.move(-1);
      if (matchesKey(data, "down")) this.#cuckoo.move(1);
      this.#render();
      return;
    }
    if (matchesKey(data, "f3")) return this.#openHome();
    if (matchesKey(data, "escape")) {
      if (this.#page === "project") this.#page = "conversation";
      else if (this.#page === "conversation") void this.#navigate(() => this.#loadCatalog());
    } else if (this.#page === "catalog") {
      if (matchesKey(data, "up")) this.#selection = Math.max(0, this.#selection - 1);
      if (matchesKey(data, "down")) this.#selection = Math.min(Math.max(0, this.#catalog.length - 1), this.#selection + 1);
      const { scrollTop, viewportHeight } = this.#scroll;
      if (this.#selection < scrollTop) this.#scroll.scrollTo(this.#selection, { disableFollow: true });
      if (viewportHeight > 0 && this.#selection >= scrollTop + viewportHeight) {
        this.#scroll.scrollTo(this.#selection - viewportHeight + 1, { disableFollow: true });
      }
      if (matchesKey(data, "enter")) {
        const selected = this.#catalog[this.#selection];
        if (selected) void this.#navigate(() => "task" in selected
          ? this.#open(selected.task.id) : this.#start(selected.project.id));
      }
    } else if (this.#page === "conversation") {
      if (matchesKey(data, "f2")) this.#page = "project";
      else if (matchesKey(data, "pageUp")) this.#tui.scrollBy(-8);
      else if (matchesKey(data, "pageDown")) this.#tui.scrollBy(8);
      else this.#input.handleInput(data);
    }
    this.#render();
  }

  #render(): void {
    const width = Math.max(1, (process.stdout.columns || 80) - 2);
    let heading = "Agent Lounge · Tasks and registered projects";
    if (this.#cuckooView) {
      heading = `Cuckoo · ${this.#cuckoo.count} ${this.#cuckoo.count === 1 ? "reminder" : "reminders"}`;
    } else if (this.#task && this.#page !== "catalog") {
      const title = `Task ${this.#task.id}`;
      const fullTitle = `Agent Lounge · ${this.#task.project.id} · ${title}`;
      heading = visibleWidth(fullTitle) <= width ? fullTitle : `${title} · ${this.#task.project.id}`;
    }
    let body: string;
    let help: string;
    if (this.#cuckooView) {
      body = "";
      help = this.#cuckooError || (this.#cuckoo.count ? "Enter Open · ↑/↓ · Esc" : "Esc Close");
    } else if (this.#page === "catalog") {
      body = "No registered projects. Register one with lounge project add.";
      help = "↑/↓ Choose · Enter Open · F3 Home & Approvals · Ctrl+C Exit";
    } else if (this.#page === "project" && this.#task) {
      const { project } = this.#task;
      body = [project.name, `Registration  ${project.id}`, `Location  ${project.path}`,
        `Git root  ${project.gitRoot ?? "Unavailable"}`, `Guidance  ${project.guidance ?? "None registered"}`].join("\n");
      help = "Esc Conversation · Ctrl+C Disconnect";
    } else {
      body = [...this.#messages.values()].map(({ role, status, text, diagnostic }) => {
        const name = role === "user" ? "You" : "Lounge";
        const state = status === "complete" ? "" : ` · ${status}`;
        return `${name}${state}\n${text}${diagnostic ? `\n${diagnostic}` : ""}`;
      }).join("\n\n");
      help = "F2 Project · F3 Home & Approvals · Esc Tasks · Ctrl+C Disconnect";
    }
    this.#heading.setText(truncateToWidth(display(heading), width));
    this.#body.setText(display(body));
    if (this.#returnPosition) help = `F9 Return · ${help}`;
    else if (!this.#cuckooView) help = `F8 Cuckoo${this.#cuckoo.count ? ` (${this.#cuckoo.count})` : ""} · ${help}`;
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
