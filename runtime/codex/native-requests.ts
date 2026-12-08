import { createHmac, randomBytes, randomUUID } from "node:crypto";
import type { CodexConnectionHook } from "../dispatch-codex.ts";
import { TaskError, taskId, type CuckooNotice } from "../task-protocol.ts";
import type { TaskStore } from "../task-store.ts";
import type { NativeAction, NativeQuestion, NativeRequest } from "./native-request-types.ts";
import { record, type RpcId } from "./transport.ts";

const METHODS = {
  question: "item/tool/requestUserInput",
  command: "item/commandExecution/requestApproval",
  file: "item/fileChange/requestApproval",
} as const;
const MAX_PROMPT_BYTES = 32 * 1024;

function question(value: unknown): NativeQuestion | undefined {
  const params = record(value);
  if (typeof params?.id !== "string" || !params.id || typeof params.header !== "string" || typeof params.question !== "string") return;
  const options = [];
  if (params.options != null) {
    if (!Array.isArray(params.options) || params.options.length > 20) return;
    for (const option of params.options) {
      const item = record(option);
      if (typeof item?.label !== "string" || !item.label || typeof item.description !== "string") return;
      options.push({ label: item.label, description: item.description });
    }
  }
  return { id: params.id, header: params.header, question: params.question,
    other: params.isOther === true, secret: params.isSecret === true, options };
}

function action(method: string, params: Record<string, unknown>): NativeAction | undefined {
  if (method === METHODS.question) {
    if (!Array.isArray(params.questions) || params.questions.length === 0 || params.questions.length > 10) return;
    const questions: NativeQuestion[] = [];
    for (const value of params.questions) {
      const entry = question(value);
      if (!entry || questions.some(({ id }) => id === entry.id)) return;
      questions.push(entry);
    }
    return { kind: "question", questions };
  }
  if (method !== METHODS.command && method !== METHODS.file) return;
  const decisions = (["decline", "cancel"] as const).filter((decision) =>
    !Array.isArray(params.availableDecisions) || params.availableDecisions.includes(decision));
  if (decisions.length === 0) return;
  const details = [
    typeof params.command === "string" ? `Command  ${params.command}` : undefined,
    typeof params.kind === "string" ? `Action  ${params.kind}` : undefined,
    typeof params.cwd === "string" ? `Working directory  ${params.cwd}` : undefined,
    typeof params.reason === "string" ? `Reason  ${params.reason}` : undefined,
    typeof params.grantRoot === "string" ? `Requested write root  ${params.grantRoot}` : undefined,
    params.additionalPermissions ? `Requested permissions  ${JSON.stringify(params.additionalPermissions)}` : undefined,
    params.networkApprovalContext ? `Requested network  ${JSON.stringify(params.networkApprovalContext)}` : undefined,
  ].filter((line): line is string => line !== undefined);
  return { kind: method === METHODS.command ? "command" : "file change", details, decisions };
}

function payload(request: NativeRequest, answer: unknown): {
  wire: unknown; decision: NonNullable<NativeRequest["decision"]>;
} {
  const input = record(answer);
  const { action } = request;
  if (action.kind === "question") {
    const values: unknown[] | undefined = Array.isArray(input?.answers) ? input.answers : undefined;
    if (values?.length === action.questions.length && action.questions.every((question, index) => {
      const value = values[index];
      return typeof value === "string" && value.trim().length > 0 && Buffer.byteLength(value) <= 4096
        && (question.other || !question.options.length || question.options.some(({ label }) => label === value));
    })) {
      return { wire: { answers: Object.fromEntries(action.questions.map(({ id }, index) =>
        [id, { answers: [values[index]] }])) }, decision: "answered" };
    }
  } else if ((input?.decision === "decline" || input?.decision === "cancel") && action.decisions.includes(input.decision)) {
    return { wire: { decision: input.decision }, decision: input.decision };
  }
  throw new TaskError(2, "Choose a supported answer for this Codex native request");
}

function toolResult(request: NativeRequest, item: Record<string, unknown> | undefined): string | undefined {
  if (item?.id !== request.itemId) return;
  if (request.action.kind === "question") {
    if (item.type === "functionCallOutput" && item.name === "request_user_input") return "Input returned to Codex";
  } else if (item.type === (request.action.kind === "command" ? "commandExecution" : "fileChange")) {
    if (item.status !== "completed" && item.status !== "failed" && item.status !== "declined") return;
    return typeof item.exitCode === "number" ? `${item.status} (exit ${item.exitCode})` : item.status;
  }
}

export class CodexNativeRequests {
  readonly #store: TaskStore;
  readonly #onNotice: (notice: CuckooNotice) => void;
  readonly #answerKey = randomBytes(32);
  readonly #live = new Map<string, { send: (response: unknown) => void; update: (request: NativeRequest) => void; previous?: string }>();
  readonly #finish = new Set<(reason: string) => void>();

  constructor(store: TaskStore, onNotice: (notice: CuckooNotice) => void, recover = true) {
    this.#store = store;
    this.#onNotice = onNotice;
    if (!recover) return;
    for (const { taskId, request, projectId } of store.nativeRequests()) {
      if (request.state === "pending" || request.state === "sent") {
        this.#save(taskId, projectId, { ...request, state: "expired", diagnostic: "Lounge daemon restarted; the native connection ended" });
      }
    }
  }

  #save(taskId: string, projectId: string, request: NativeRequest): void {
    this.#store.append(taskId, { type: "codex.request.updated", projectId, request });
  }

  connect: CodexConnectionHook = ({ transport, binding, taskId, projectId, dispatchId, runId }) => {
    const { threadId, connectionId } = binding;
    const records = new Map<RpcId, NativeRequest>();
    const approvedTurn = { id: binding.turnId, active: binding.turnStatus === "inProgress" };
    const early: (() => void)[] = [];
    const patches = new Map<string, string[]>();
    const cancelledApprovals = new Set<RpcId>();
    const stopped = Promise.withResolvers<void>();
    let detached = false;
    let stopping = false;
    let earlyBytes = 0;

    const update = (request: NativeRequest) => {
      records.set(request.requestId, request);
      this.#save(taskId, projectId, request);
    };
    const handle = (size: number, event: () => void) => {
      if (approvedTurn.id) event();
      else if ((earlyBytes += size) <= 1024 * 1024 && early.length < 128) early.push(event);
      else transport.abort();
    };
    const expire = (diagnostic: string, turnId?: string) => {
      for (const request of records.values()) {
        if ((!turnId || request.turnId === turnId) && (request.state === "pending" || request.state === "sent")) {
          update({ ...request, state: "expired", diagnostic });
        }
      }
    };

    transport.onServerRequest((method, requestId, value) => {
      if (records.has(requestId)) return;
      const params = record(value);
      if (!Object.values(METHODS).some((supported) => supported === method)) {
        transport.reject(requestId, -32601, "Unsupported Codex native request");
        return;
      }
      const bytes = Buffer.byteLength(JSON.stringify(params ?? {}));
      if (!params || params.threadId !== threadId || typeof params.turnId !== "string" || typeof params.itemId !== "string"
          || !params.turnId || !params.itemId || bytes > MAX_PROMPT_BYTES) {
        transport.reject(requestId, -32602, "Invalid Codex native request identity or size");
        return;
      }
      handle(bytes, () => {
        if (records.has(requestId)) return;
        const parsed = action(method, params);
        const turnId = approvedTurn.id;
        if (stopping || !approvedTurn.active || !turnId || params.turnId !== turnId || !parsed) {
          transport.reject(requestId, -32602, "No supported response for this Codex request in the active turn");
          return;
        }
        const itemId = params.itemId as string;
        if (parsed.kind === "file change") parsed.details.push(...(patches.get(JSON.stringify([turnId, itemId])) ?? []));
        const request: NativeRequest = { id: randomUUID(), dispatchId, runId, threadId, connectionId, turnId,
          itemId, requestId, method, action: parsed, state: "pending" };
        const notice: CuckooNotice = {
          id: `codex-request:${request.id}`, at: Date.now(), reason: parsed.kind === "question" ? "question" : "approval",
          locator: { taskId, repositoryId: projectId, dispatchId, runId, sessionId: threadId, codexThreadId: threadId,
            nativeRequestId: request.id },
          projectPath: binding.cwd, label: `${projectId} · Codex`,
        };
        this.#store.recordNativeRequest(taskId, { type: "codex.request.updated", projectId, request }, notice);
        records.set(requestId, request);
        this.#live.set(request.id, { send: (wire) => transport.respond(requestId, wire), update });
        this.#onNotice(notice);
      });
    });

    const notify = (method: string, params: Record<string, unknown>) => {
      if (method === "serverRequest/resolved") {
        const id = params.requestId;
        if (typeof id !== "string" && typeof id !== "number") return;
        const previous = records.get(id);
        if (!previous) return;
        if (previous.state === "sent") update({ ...previous, state: "resolved" });
        else if (previous.state === "pending") {
          update({ ...previous, state: "expired", diagnostic: "Codex closed the request before a Lounge answer" });
        }
        return;
      }
      const turn = record(params.turn);
      const turnId = turn?.id ?? params.turnId;
      if (typeof turnId !== "string") return;
      const item = record(params.item);
      if (method === "item/fileChange/patchUpdated" || (method === "item/started" && item?.type === "fileChange")) {
        const id = params.itemId ?? item?.id;
        const changes = params.changes ?? item?.changes;
        if (typeof id !== "string" || !Array.isArray(changes)) return;
        const paths = changes.slice(0, 32).flatMap((change) => {
          const path = record(change)?.path;
          return typeof path === "string" ? [`File  ${path.slice(0, 1024)}`] : [];
        });
        const key = JSON.stringify([turnId, id]);
        if (!patches.has(key) && patches.size >= 128) patches.delete(patches.keys().next().value!);
        patches.set(key, paths);
        for (const request of records.values()) {
          if (request.turnId !== turnId || request.itemId !== id || request.action.kind !== "file change" || request.state !== "pending") continue;
          const details = request.action.details.filter((line) => !line.startsWith("File  "));
          update({ ...request, action: { ...request.action, details: [...details, ...paths] } });
        }
      } else if (method === "item/completed" || method === "turn/completed") {
        const items = method === "turn/completed" && Array.isArray(turn?.items) ? turn.items.map(record) : [item];
        for (const request of records.values()) {
          if (request.turnId !== turnId) continue;
          const result = toolResult(request, items.find((entry) => entry?.id === request.itemId));
          if (result && result !== request.result) update({ ...request, result });
          if (result && cancelledApprovals.delete(request.requestId) && !cancelledApprovals.size) stopped.resolve();
        }
      }
    };
    const unsubscribe = transport.subscribeNotifications((method, value) => {
      if (!["serverRequest/resolved", "item/started", "item/completed", "item/fileChange/patchUpdated", "turn/completed"].includes(method)) return;
      const params = record(value);
      if (!params || params.threadId !== threadId) return;
      handle(Buffer.byteLength(JSON.stringify(params)), () => notify(method, params));
    });
    const finish = (reason: string) => {
      if (detached) return;
      detached = true;
      this.#finish.delete(finish);
      unsubscribe();
      transport.onServerRequest(undefined);
      expire(reason);
      stopped.resolve();
      for (const request of records.values()) this.#live.delete(request.id);
    };
    this.#finish.add(finish);
    void transport.closed.then((error) => finish(error.message));
    return {
      update(current) {
        approvedTurn.id = current.turnId;
        approvedTurn.active = current.turnStatus === "inProgress";
        for (const event of early.splice(0)) event();
        if (!approvedTurn.active && current.turnId) expire(`The Codex turn ${current.turnStatus ?? "ended"}`, current.turnId);
      },
      stop() {
        stopping = true;
        for (const request of records.values()) {
          if (request.state !== "pending" || request.action.kind === "question"
              || !request.action.decisions.includes("cancel")) continue;
          try {
            transport.respond(request.requestId, { decision: "cancel" });
            cancelledApprovals.add(request.requestId);
          } catch {
            // A disconnected transport must still close before we confirm stop.
          }
        }
        expire("The user stopped this Codex turn for handoff", approvedTurn.id);
        if (cancelledApprovals.size) return stopped.promise;
      },
    };
  };

  pending(id: string): number {
    return this.#store.nativeRequests(id).filter(({ request }) => request.state === "pending").length;
  }

  request(method: string, params: Record<string, unknown>) {
    const id = taskId(params.id);
    if (method === "codex.requests") {
      if (!this.#store.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
      const dispatch = params.dispatch === undefined ? undefined : taskId(params.dispatch);
      return { requests: this.#store.nativeRequests(id, dispatch).map(({ request }) => request) };
    }
    const dispatchId = taskId(params.dispatch);
    const found = this.#store.nativeRequests(id, dispatchId).find(({ request }) => request.id === params.request);
    if (!found) throw new TaskError(3, "Unknown Codex native request in this dispatch");
    const { request } = found;
    const live = this.#live.get(request.id);
    const response = payload(request, params.answer);
    const fingerprint = createHmac("sha256", this.#answerKey).update(JSON.stringify(response.wire)).digest("hex");
    if (live?.previous === fingerprint) return { request };
    if (request.state !== "pending" || !live) {
      throw new TaskError(4, request.diagnostic ?? "This Codex native request is already closed");
    }
    const { dispatch } = this.#store.dispatches.show(id, dispatchId);
    if (dispatch.state !== "running" || dispatch.receipt?.runId !== request.runId
        || dispatch.codex?.connectionId !== request.connectionId || dispatch.codex.turnId !== request.turnId
        || dispatch.codex.turnStatus !== "inProgress") {
      throw new TaskError(4, "This Codex native request no longer belongs to the active run and turn");
    }
    try {
      live.send(response.wire);
    } catch {
      throw new TaskError(4, "Could not send the answer to the Codex native connection");
    }
    live.previous = fingerprint;
    const sent: NativeRequest = { ...request, state: "sent", decision: response.decision };
    live.update(sent);
    return { request: sent };
  }

  close(): void {
    for (const finish of this.#finish) finish("Lounge daemon stopped; the native connection ended");
  }
}
