import { setTimeout as sleep } from "node:timers/promises";
import type { OrchestrationMethod, OrchestrationRequests } from "./orchestration-protocol.ts";
import type { DispatchService } from "./dispatch-service.ts";
import type { RepositoryMembership } from "./task-protocol.ts";
import { TaskError, taskId } from "./task-protocol.ts";
import type { ToolEventWait } from "./task-tool-protocol.ts";
import type { TaskStore } from "./task-store.ts";

type Options = {
  store: TaskStore;
  dispatches: DispatchService;
  repositories: (id: string) => Promise<RepositoryMembership[]>;
};

export function isOrchestrationMethod(method: unknown): method is OrchestrationMethod {
  return typeof method === "string" && [
    "run.status", "dispatch.request", "event.wait", "result.read", "result.publish",
    "agent.discover", "agent.send", "agent.inbox", "agent.ack",
  ].includes(method);
}

export class Orchestration {
  readonly #options: Options;
  readonly #stop = new AbortController();

  constructor(options: Options) {
    this.#options = options;
  }

  request<K extends OrchestrationMethod>(
    id: string, method: K, params: Record<string, unknown>, signal?: AbortSignal, record?: (value: unknown) => void,
    project?: string, caller?: { agentId: string; epoch?: number },
  ): Promise<OrchestrationRequests[K]["result"]>;
  async request(id: string, method: OrchestrationMethod, params: Record<string, unknown>, signal?: AbortSignal,
    record?: (value: unknown) => void, project?: string, caller?: { agentId: string; epoch?: number }): Promise<unknown> {
    const { store, dispatches, repositories } = this.#options;
    if (!store.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
    switch (method) {
      case "run.status":
        return { repositories: (await repositories(id)).filter((entry) => !project || entry.project.id === project),
          dispatches: store.dispatches.list(id).filter((entry) => !project || entry.target.project.id === project) };
      case "dispatch.request": {
        if (project && params.project !== undefined && params.project !== project) {
          throw new TaskError(4, "This task tool can only propose work for the approved repository");
        }
        return dispatches.request("dispatch.propose", { ...params, id, ...(project && { project }) }, signal,
          record && ((dispatch) => record({ dispatch })));
      }
      case "event.wait":
        return this.#wait(id, params, signal, project);
      case "result.read": {
        const run = params.run === undefined ? undefined : taskId(params.run);
        if (run === undefined) {
          const results = store.dispatches.results(id).filter(({ projectId }) => !project || projectId === project);
          return { status: "ready", ready: true, results };
        }
        const matching = store.dispatches.results(id, run);
        const visible = matching.filter(({ projectId }) => !project || projectId === project);
        if (matching.length > 0 && visible.length === 0) {
          throw new TaskError(4, `Work result ${run} is outside the approved project scope`);
        }
        if (visible.length > 0) {
          return { status: "ready", ready: true, results: visible };
        }
        const runs = store.dispatches.list(id).filter((dispatch) =>
          dispatch.receipt?.runId === run || dispatch.continuation?.clientMessageId === run);
        if (runs.length > 0) {
          const scoped = runs.filter((dispatch) => !project || dispatch.target.project.id === project);
          if (scoped.length === 0) {
            throw new TaskError(4, `Work result ${run} is outside the approved project scope`);
          }
          const active = scoped.find((dispatch) => dispatch.state === "running" || dispatch.state === "pending");
          if (active) {
            return { status: "not_ready", ready: false, runState: active.state, results: [] };
          }
        }
        throw new TaskError(3, `Unknown work result: ${run}`);
      }
      case "result.publish": {
        const note = params.note;
        if (note !== undefined && (typeof note !== "string" || Buffer.byteLength(note) > 4_096)) {
          throw new TaskError(2, "Result note must be text and at most 4 KiB");
        }
        const rawIds = [params.result_id, params.resultId, params.run].filter((v) => v !== undefined);
        if (rawIds.length === 0) {
          throw new TaskError(2, "result.publish requires result_id (or legacy run)");
        }
        const normalizedIds = rawIds.map((value) => taskId(value));
        if (new Set(normalizedIds).size > 1) {
          throw new TaskError(4, "Conflicting result_id and run values supplied to result.publish");
        }
        const resultId = normalizedIds[0]!;
        const targetResult = store.dispatches.result(id, resultId);
        if (targetResult && project && targetResult.projectId !== project) {
          throw new TaskError(4, `Work result ${resultId} is outside the approved project scope`);
        }
        if (!targetResult) {
          if (project && store.dispatches.results(id, resultId).some(({ projectId }) => projectId !== project)) {
            throw new TaskError(4, `Work result ${resultId} is outside the approved project scope`);
          }
          throw new TaskError(3, `Unknown work result: ${resultId}`);
        }
        return { delivery: store.dispatches.forward(id, resultId, taskId(params.requestId), note,
          record && ((delivery) => record({ delivery }))) };
      }
      case "agent.discover": {
        return { agents: store.mailbox.discoverIdentities(id, project) };
      }
      case "agent.send": {
        const toAgentId = String(params.toAgentId ?? "").trim();
        const body = typeof params.body === "string" ? params.body : "";
        const idempotencyKey = taskId(params.idempotencyKey);
        const kind = (params.kind ?? "peer_note") as "help_request" | "peer_note" | "handoff_notice" | "completion" | "escalation";
        if (!toAgentId) throw new TaskError(2, "agent.send requires target toAgentId");
        if (!body.trim() || Buffer.byteLength(body) > 16_384) {
          throw new TaskError(2, "Agent message body must be non-empty text of at most 16 KiB");
        }
        const artifactRefs = Array.isArray(params.artifactRefs)
          ? params.artifactRefs.map((ref) => taskId(ref))
          : [];
        const fromAgentId = caller?.agentId ?? `coordinator:${id}`;
        const fromEpoch = caller?.epoch ?? 1;
        const sent = store.mailbox.sendMessage({
          taskId: id,
          idempotencyKey,
          fromAgentId,
          fromEpoch,
          toAgentId,
          kind,
          body,
          artifactRefs,
          wakeMode: params.wakeMode === "trigger_turn" ? "trigger_turn" : "queue_only",
          ...(typeof params.waitFor === "string" && {
            waitFor: params.waitFor as "peer_reply" | "supervisor_reply" | "user_input",
          }),
          ...(typeof params.replyToMessageId === "string" && { replyToMessageId: params.replyToMessageId }),
          scopeProjectId: project,
        });
        record?.(sent);
        return sent;
      }
      case "agent.inbox": {
        const recipientAgentId = caller?.agentId ?? `coordinator:${id}`;
        const entries = store.mailbox.readInbox(id, recipientAgentId, {
          includeAcknowledged: params.includeAcknowledged === true,
          limit: typeof params.limit === "number" ? params.limit : 20,
        }).map(({ message, delivery }) => ({ message, delivery }));
        return { entries };
      }
      case "agent.ack": {
        const recipientAgentId = caller?.agentId ?? `coordinator:${id}`;
        const messageId = typeof params.messageId === "string" ? params.messageId.trim() : "";
        if (!messageId) throw new TaskError(2, "agent.ack requires messageId");
        const delivery = store.mailbox.ackMessage(id, recipientAgentId, messageId);
        record?.({ delivery });
        return { delivery };
      }
    }
  }

  prepareToolWait(id: string, args: { after: number; type: string; dispatch?: string; run?: string; outcome?: string },
    project?: string): ToolEventWait {
    const { after, type, dispatch, run, outcome } = args;
    if (!Number.isSafeInteger(after) || after < 0) throw new TaskError(2, "Event cursor must be a nonnegative safe integer");
    if (!/^[a-z][a-z0-9.-]{0,99}$/.test(type)) throw new TaskError(2, "Invalid task event type");
    if ((type === "result.recorded" || run !== undefined) && (!dispatch || !run)) {
      throw new TaskError(2, "Waiting for a run event requires its dispatch and run IDs");
    }
    if (outcome !== undefined && (type !== "result.recorded" ||
      !["complete", "blocked", "failed", "interrupted", "unknown"].includes(outcome))) {
      throw new TaskError(2, "Outcome must select a recorded result outcome");
    }
    const store = this.#options.store;
    if (dispatch) this.#assertDispatchProject(id, taskId(dispatch), project);
    const resultId = type === "result.recorded" && dispatch && run
      ? store.dispatches.currentResultId(id, dispatch, taskId(run)) : undefined;
    return { cursor: after, type, dispatch, run, resultId, outcome, project };
  }

  pollToolWait(id: string, query: ToolEventWait) {
    const store = this.#options.store;
    if (query.dispatch && query.run && query.resultId &&
      store.dispatches.currentResultId(id, query.dispatch, query.run) !== query.resultId) {
      throw new TaskError(4, "The selected work attempt has a newer continuation");
    }
    const { events, lastSeq } = store.events(id, query.cursor, 128);
    const event = events.find((event) => event.type === query.type
      && (!query.project || ("projectId" in event && event.projectId === query.project))
      && (!query.dispatch || ("dispatchId" in event && event.dispatchId === query.dispatch))
      && (!query.run || ("runId" in event && event.runId === query.run))
      && (event.type !== "result.recorded" || (event.result.id === query.resultId
        && event.result.disposition === "recorded" && (!query.outcome || event.result.outcome === query.outcome))));
    return { events: event ? [event] : [], lastSeq: event?.seq ?? lastSeq };
  }

  #assertDispatchProject(id: string, dispatch: string, project?: string): void {
    const entry = this.#options.store.dispatches.show(id, dispatch).dispatch;
    if (project && entry.target.project.id !== project) throw new TaskError(3, `Unknown dispatch: ${dispatch}`);
  }

  async #wait(id: string, { after, dispatch, waitMs = 0 }: Record<string, unknown>, signal?: AbortSignal, project?: string) {
    if (typeof after !== "number" || !Number.isSafeInteger(after) || after < 0) {
      throw new TaskError(2, "Event cursor must be a nonnegative safe integer");
    }
    if (typeof waitMs !== "number" || !Number.isInteger(waitMs) || waitMs < 0 || waitMs > 10_000) {
      throw new TaskError(2, "Event wait must be an integer between 0 and 10000 milliseconds");
    }
    const store = this.#options.store;
    const selected = dispatch === undefined ? undefined : taskId(dispatch);
    if (selected) this.#assertDispatchProject(id, selected, project);
    const stop = signal ? AbortSignal.any([signal, this.#stop.signal]) : this.#stop.signal;
    const deadline = performance.now() + waitMs;
    let lastSeq = after;
    for (;;) {
      stop.throwIfAborted();
      const page = store.events(id, lastSeq);
      lastSeq = page.lastSeq;
      const events = page.events.filter((event) =>
        "dispatchId" in event && (!project || ("projectId" in event && event.projectId === project))
        && (!selected || selected === event.dispatchId));
      const remaining = deadline - performance.now();
      if (events.length || remaining <= 0) return { events, lastSeq };
      await sleep(Math.min(remaining, 100), undefined, { signal: stop });
    }
  }

  close(): void {
    this.#stop.abort();
  }
}
