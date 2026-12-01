import { Input, matchesKey } from "@earendil-works/pi-tui";
import type { Dispatch } from "../dispatch-protocol.ts";
import type { NativeAnswer, NativeRequest } from "./native-request-types.ts";

const label = { pending: "Awaiting answer", sent: "Answer sent", resolved: "Resolved", expired: "Expired" } as const;
const decision = { answered: "Answered", decline: "Declined", cancel: "Canceled" } as const;

export class NativeRequestPanel {
  readonly #submit: (request: string, answer: NativeAnswer) => void;
  readonly #input = new Input({ prompt: "Answer › " });
  readonly #masked = new Input({ prompt: "Answer › " });
  #requests: NativeRequest[] = [];
  #selection = 0;
  #requestId?: string;
  #option = 0;
  #answers: string[] = [];
  #writing = false;

  constructor(submit: (request: string, answer: NativeAnswer) => void) {
    this.#submit = submit;
    this.#input.focused = true;
    this.#masked.focused = true;
    this.#input.onSubmit = (value) => {
      if (value.trim()) this.#answer(value);
    };
  }

  update(requests: NativeRequest[]): void {
    const selected = this.#requests[this.#selection]?.id;
    this.#requests = requests;
    this.#selection = Math.max(0, requests.findIndex(({ id }) => id === selected));
    if (!this.#request || this.#request.state !== "pending") this.#clearAnswer();
  }

  get #request(): NativeRequest | undefined {
    return this.#requests.find(({ id }) => id === this.#requestId);
  }

  get #question() {
    const action = this.#request?.action;
    return action?.kind === "question" ? action.questions[this.#answers.length] : undefined;
  }

  #clearAnswer(): void {
    this.#writing = false;
    this.#option = 0;
    this.#answers = [];
    this.#input.setValue("");
  }

  #answer(value: string): void {
    const request = this.#request;
    if (request?.state !== "pending" || request.action.kind !== "question") return;
    const answers = [...this.#answers, value];
    if (answers.length === request.action.questions.length) {
      this.#submit(request.id, { answers });
      return;
    }
    this.#answers = answers;
    this.#option = 0;
    this.#writing = false;
    this.#input.setValue("");
  }

  #move(data: string, index: number, length: number): number {
    const offset = matchesKey(data, "up") ? -1 : matchesKey(data, "down") ? 1 : 0;
    return Math.min(Math.max(0, length - 1), Math.max(0, index + offset));
  }

  handleInput(data: string): "close" | "top" | undefined {
    if (matchesKey(data, "escape")) {
      if (!this.#requestId) return "close";
      this.#requestId = undefined;
      this.#clearAnswer();
      return "top";
    }
    const request = this.#request;
    const enter = matchesKey(data, "enter");
    if (!request) {
      this.#selection = this.#move(data, this.#selection, this.#requests.length);
      if (enter) {
        this.#requestId = this.#requests[this.#selection]?.id;
        return "top";
      }
    } else if (request.state === "pending") {
      const question = this.#question;
      if (question) {
        if (this.#writing) {
          this.#input.handleInput(data);
        } else {
          const choices = question.options.length + Number(question.other || !question.options.length);
          this.#option = this.#move(data, this.#option, choices);
          if (enter) {
            const option = question.options[this.#option];
            if (option) this.#answer(option.label);
            else this.#writing = true;
          }
        }
      } else if (request.action.kind !== "question") {
        const { decisions } = request.action;
        this.#option = this.#move(data, this.#option, decisions.length);
        if (enter) this.#submit(request.id, { decision: decisions[this.#option] });
      }
    }
  }

  get editing(): boolean { return this.#writing; }

  editor(width: number): string[] {
    if (!this.#writing) return [];
    if (!this.#question?.secret) return this.#input.render(width);
    this.#masked.setValue("•".repeat(this.#input.getValue().length));
    return this.#masked.render(width);
  }

  invalidate(): void {
    this.#input.invalidate();
    this.#masked.invalidate();
  }

  body(dispatch: Dispatch): string {
    const request = this.#request;
    if (!request) {
      return ["Codex native requests", "", ...this.#requests.map(({ method, state, requestId }, index) =>
        `${index === this.#selection ? "›" : " "} ${label[state]} · ${method.split("/").at(-1)} · ${JSON.stringify(requestId)}`),
      ].join("\n");
    }
    const { target, codex } = dispatch;
    const question = this.#question;
    const action = request.action;
    const choose = (options: string[]) => options.map((option, index) => `${index === this.#option ? "›" : " "} ${option}`);
    const details = action.kind === "question" ? action.questions.map(({ header, question }) => `${header} · ${question}`) : action.details;
    return [
      `Codex native request · ${action.kind}`, `Native request  ${label[request.state]}`,
      ...(request.decision ? [`Decision  ${decision[request.decision]}`] : []),
      `Tool result  ${request.result ?? (request.state === "expired" ? "Unavailable" : "Not reported")}`,
      ...(request.diagnostic ? [request.diagnostic] : []),
      ...(request.state === "pending" && question ? [
        "", `Question ${this.#answers.length + 1} of ${action.kind === "question" ? action.questions.length : 0} · ${question.header}`,
        question.question,
        ...choose([...question.options.map(({ label, description }) => `${label} · ${description}`),
          ...(question.other || !question.options.length ? [question.options.length ? "Other answer" : "Write an answer"] : [])]),
      ] : ["", ...details]),
      ...(request.state === "pending" && action.kind !== "question"
        ? ["", "The approved Lounge scope confines Codex to its worktree. Choose how to end this request.",
          ...choose(action.decisions.map((option) => option === "decline" ? "Decline" : "Cancel"))] : []),
      "", `Repository  ${target.project.id}`, `Starting point  ${target.resolvedRef || target.ref} · ${target.commit}`,
      `Worktree  ${target.worktree}`, ...(codex ? [`Native permissions  ${codex.sandbox} · network disabled`] : []),
      `Source  Codex App Server · ${request.method}`, `Thread  ${request.threadId} · Turn  ${request.turnId}`,
      `Item  ${request.itemId} · Request  ${JSON.stringify(request.requestId)}`, `Connection  ${request.connectionId}`,
    ].join("\n");
  }

  help(): string {
    if (!this.#request) return "↑/↓ Choose · Enter Review · Esc Dispatch";
    if (this.#request.state !== "pending") return "PgUp/PgDn Scroll · Esc Native requests";
    if (this.#writing) return "Enter Send answer · Esc Native requests";
    return "↑/↓ Choose · Enter Confirm · PgUp/PgDn Scroll · Esc Native requests";
  }
}
