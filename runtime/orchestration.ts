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
  return typeof method === "string"
    && ["run.status", "dispatch.request", "event.wait", "result.read", "result.publish"].includes(method);
}

export class Orchestration {
  readonly #options: Options;
  readonly #stop = new AbortController();

  constructor(options: Options) {
    this.#options = options;
  }

  request<K extends OrchestrationMethod>(
    id: string, method: K, params: Record<string, unknown>, signal?: AbortSignal, record?: (value: unknown) => void,
    project?: string,
  ): Promise<OrchestrationRequests[K]["result"]>;
  async request(id: string, method: OrchestrationMethod, params: Record<string, unknown>, signal?: AbortSignal,
    record?: (value: unknown) => void, project?: string): Promise<unknown> {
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
        const results = store.dispatches.results(id, run).filter(({ projectId }) => !project || projectId === project);
        if (run && !results.length) throw new TaskError(3, `Unknown work result: ${run}`);
        return { results };
      }
      case "result.publish": {
        const note = params.note;
        const run = taskId(params.run);
        if (note !== undefined && (typeof note !== "string" || Buffer.byteLength(note) > 4_096)) {
          throw new TaskError(2, "Result note must be text and at most 4 KiB");
        }
        if (project && !store.dispatches.results(id, run).some(({ projectId }) => projectId === project)) {
          throw new TaskError(3, `Unknown work result: ${run}`);
        }
        return { delivery: store.dispatches.forward(id, run, taskId(params.requestId), note,
          record && ((delivery) => record({ delivery }))) };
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
