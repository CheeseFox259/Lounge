import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import {
  Input, ProcessTerminal, ScrollView, Text, TuiAltScreen, VStack, matchesKey,
  truncateToWidth, type Component,
} from "@earendil-works/pi-tui";
import { DispatchPanel } from "./dispatch-panel.ts";
import { updateMessages, type Project, type Task, type TaskMessage } from "./task-protocol.ts";
import { call } from "./task-rpc.ts";

type CatalogEntry = { task: Task } | { project: Project };
type Page = "catalog" | "conversation" | "project" | "dispatch";

function display(value: string): string {
  return value.replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f]/g, "�");
}

class TaskTerminal implements Component {
  readonly #socket: string;
  readonly #homeCommand: readonly string[];
  readonly #tui: TuiAltScreen;
  readonly #input = new Input({ prompt: "Send to Lounge › " });
  readonly #heading = new Text("");
  readonly #body = new Text("");
  readonly #footer = new Text("");
  readonly #scroll = new ScrollView({
    invalidate: () => this.#body.invalidate(),
    render: (width) => this.#page === "catalog" && this.#catalog.length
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
  #dispatch?: DispatchPanel;
  #timer?: ReturnType<typeof setInterval>;
  #polling = false;
  #submitting = false;
  #opening = false;
  #notice = "";
  #connectionError = "";
  #closed = false;
  #homeOpen = false;
  #attempt?: { taskId: string; text: string; requestId: string };

  constructor(socketPath: string, homeCommand: readonly string[]) {
    this.#socket = socketPath;
    this.#homeCommand = homeCommand;
    this.#tui = new TuiAltScreen(new ProcessTerminal(), true);
    const input = this.#input;
    const editor: Component = {
      invalidate: () => { input.invalidate(); this.#dispatch?.invalidate(); },
      render: (width) => this.#page === "conversation" ? input.render(width)
        : this.#page === "dispatch" ? this.#dispatch?.editor(width) ?? [] : [],
    };
    this.#tui.setLayoutRoot(new VStack([
      this.#heading, { component: this.#scroll, basis: 1, grow: 1 }, this.#footer, editor,
    ]));
    input.onSubmit = (text) => void this.#send(text.trim());
    this.#tui.setFocus(this);
    input.focused = true;
  }

  async run(id: string, project: string): Promise<void> {
    if (id) await this.#open(id);
    else if (project) await this.#start(project);
    else await this.#loadCatalog();
    for (const signal of ["SIGTERM", "SIGINT", "SIGHUP"] as const) process.once(signal, () => this.#exit());
    this.#render();
    this.#tui.start();
    this.#timer = setInterval(() => void this.#poll(), 130);
  }

  #exit(): void {
    this.#closed = true;
    clearInterval(this.#timer);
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

  async #open(id: string): Promise<void> {
    const { task, messages, lastSeq } = await call(this.#socket, "show", { id });
    this.#task = task;
    this.#dispatch = undefined;
    this.#messages.clear();
    for (const message of messages) this.#messages.set(message.id, message);
    this.#lastSeq = lastSeq;
    this.#page = "conversation";
    this.#input.setValue("");
    this.#attempt = undefined;
    this.#scroll.scrollToEnd();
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

  async #openDispatch(): Promise<void> {
    const task = this.#task;
    if (!task) return;
    const panel = new DispatchPanel(this.#socket, task, (scroll) => {
      if (this.#dispatch !== panel) return;
      if (scroll === "top") this.#scroll.scrollTo(0, { disableFollow: true });
      this.#render();
    });
    await panel.refresh();
    this.#dispatch = panel;
    this.#page = "dispatch";
    this.#scroll.scrollTo(0, { disableFollow: true });
  }

  handleInput(data: string): void {
    if (matchesKey(data, "ctrl+c") || (this.#page === "catalog" && data === "q")) return this.#exit();
    if (matchesKey(data, "f3")) return this.#openHome();
    if (this.#page === "dispatch" && this.#dispatch) {
      if (matchesKey(data, "pageUp")) this.#tui.scrollBy(-8);
      else if (matchesKey(data, "pageDown")) this.#tui.scrollBy(8);
      else if (matchesKey(data, "end") && !this.#dispatch.editing) this.#scroll.scrollToEnd();
      else if (!this.#dispatch.handleInput(data)) {
        this.#page = "conversation";
        this.#scroll.scrollToEnd();
      }
    } else if (matchesKey(data, "escape")) {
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
      else if (matchesKey(data, "f6")) void this.#navigate(() => this.#openDispatch());
      else if (matchesKey(data, "pageUp")) this.#tui.scrollBy(-8);
      else if (matchesKey(data, "pageDown")) this.#tui.scrollBy(8);
      else this.#input.handleInput(data);
    }
    this.#render();
  }

  #render(): void {
    const heading = this.#task && this.#page !== "catalog"
      ? `Agent Lounge · ${this.#task.project.id} · Task ${this.#task.id}`
      : "Agent Lounge · Tasks and registered projects";
    let body: string;
    let help: string;
    if (this.#page === "catalog") {
      body = "No registered projects. Register one with lounge project add.";
      help = "↑/↓ Choose · Enter Open · F3 Home & Approvals · Ctrl+C Exit";
    } else if (this.#page === "dispatch" && this.#dispatch) {
      body = this.#dispatch.body();
      help = this.#dispatch.help();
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
      help = "F2 Project · F3 Home & Approvals · F6 Dispatches · Esc Tasks · Ctrl+C Disconnect";
    }
    const width = process.stdout.columns || 80;
    this.#heading.setText(truncateToWidth(display(heading), width));
    this.#body.setText(display(body));
    this.#footer.setText(truncateToWidth(display(this.#connectionError || this.#notice || help), width));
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
