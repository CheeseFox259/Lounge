import { Input, matchesKey } from "@earendil-works/pi-tui";
import type { Dispatch } from "../dispatch-protocol.ts";
import type { NativeAnswer, NativeRequest } from "./native-request-types.ts";

const label = { pending: "待答复", sent: "已发送答复", resolved: "已处理", expired: "已失效" } as const;
const decision = { answered: "已答复", decline: "已拒绝", cancel: "已取消" } as const;

export class NativeRequestPanel {
  readonly #submit?: (request: string, answer: NativeAnswer) => void;
  readonly #input = new Input({ prompt: "答复 › " });
  readonly #masked = new Input({ prompt: "答复 › " });
  #requests: NativeRequest[] = [];
  #selection = 0;
  #requestId?: string;
  #option = 0;
  #answers: string[] = [];
  #writing = false;

  constructor(submit?: (request: string, answer: NativeAnswer) => void) {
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

  focus(requestId: string): void {
    this.#selection = this.#requests.findIndex(({ id }) => id === requestId);
    this.#requestId = requestId;
    this.#clearAnswer();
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
      this.#submit?.(request.id, { answers });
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
    } else if (request.state === "pending" && this.#submit) {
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
      return ["Codex 原生请求", "", ...this.#requests.map(({ method, state, requestId }, index) =>
        `${index === this.#selection ? "›" : " "} ${label[state]} · ${method.split("/").at(-1)} · ${JSON.stringify(requestId)}`),
      ].join("\n");
    }
    const { target, codex } = dispatch;
    const question = this.#question;
    const action = request.action;
    const choose = (options: string[]) => options.map((option, index) => `${index === this.#option ? "›" : " "} ${option}`);
    const details = action.kind === "question" ? action.questions.map(({ header, question }) => `${header} · ${question}`) : action.details;
    return [
      `Codex 原生请求 · ${{ command: "命令", "file change": "文件变更", question: "问题" }[action.kind]}`, `原生请求  ${label[request.state]}`,
      ...(request.decision ? [`决定  ${decision[request.decision]}`] : []),
      `工具结果  ${request.result ?? (request.state === "expired" ? "不可用" : "尚未报告")}`,
      ...(request.diagnostic ? [request.diagnostic] : []),
      ...(this.#submit && request.state === "pending" && question ? [
        "", `问题 ${this.#answers.length + 1}/${action.kind === "question" ? action.questions.length : 0} · ${question.header}`,
        question.question,
        ...choose([...question.options.map(({ label, description }) => `${label} · ${description}`),
          ...(question.other || !question.options.length ? [question.options.length ? "其他答复" : "填写答复"] : [])]),
      ] : ["", ...details]),
      ...(this.#submit && request.state === "pending" && action.kind !== "question"
        ? ["", "请选择如何处理此请求。Codex 的操作范围限于已批准的工作树。",
          ...choose(action.decisions.map((option) => option === "decline" ? "拒绝" : "取消"))] : []),
      "", `仓库  ${target.project.id}`, `起始提交  ${target.resolvedRef || target.ref} · ${target.commit}`,
      `工作树  ${target.worktree}`, ...(codex ? [`原生权限  ${codex.sandbox} · 网络已禁用`] : []),
      `来源  Codex App Server · ${request.method}`, `线程  ${request.threadId} · 回合  ${request.turnId}`,
      `项目  ${request.itemId} · 请求  ${JSON.stringify(request.requestId)}`, `连接  ${request.connectionId}`,
    ].join("\n");
  }

  help(): string {
    if (!this.#request) return "↑↓ 选择 · Enter 审阅 · Esc 派遣详情";
    if (!this.#submit) return "只读 · PgUp/PgDn 滚动 · Esc 原生请求";
    if (this.#request.state !== "pending") return "PgUp/PgDn 滚动 · Esc 原生请求";
    if (this.#writing) return "Enter 发送答复 · Esc 原生请求";
    return "↑↓ 选择 · Enter 确认 · PgUp/PgDn 滚动 · Esc 原生请求";
  }
}
