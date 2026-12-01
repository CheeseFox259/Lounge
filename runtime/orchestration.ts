import { setTimeout as sleep } from "node:timers/promises";
import type { OrchestrationMethod, OrchestrationRequests } from "./orchestration-protocol.ts";
import type { DispatchService } from "./dispatch-service.ts";
import type { RepositoryMembership } from "./task-protocol.ts";
import { TaskError, taskId } from "./task-protocol.ts";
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
    id: string, method: K, params: Record<string, unknown>, signal?: AbortSignal,
  ): Promise<OrchestrationRequests[K]["result"]>;
  async request(id: string, method: OrchestrationMethod, params: Record<string, unknown>, signal?: AbortSignal): Promise<unknown> {
    const { store, dispatches, repositories } = this.#options;
    if (!store.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
    switch (method) {
      case "run.status":
        return { repositories: await repositories(id), dispatches: store.dispatches.list(id) };
      case "dispatch.request":
        return dispatches.request("dispatch.propose", { ...params, id }, signal);
      case "event.wait":
        return this.#wait(id, params, signal);
      case "result.read": {
        const run = params.run === undefined ? undefined : taskId(params.run);
        const results = store.dispatches.results(id, run);
        if (run && !results.length) throw new TaskError(3, `Unknown work result: ${run}`);
        return { results };
      }
      case "result.publish": {
        const note = params.note;
        if (note !== undefined && (typeof note !== "string" || Buffer.byteLength(note) > 4_096)) {
          throw new TaskError(2, "Result note must be text and at most 4 KiB");
        }
        return { delivery: store.dispatches.forward(id, taskId(params.run), taskId(params.requestId), note) };
      }
    }
  }

  async #wait(id: string, { after, dispatch, waitMs = 0 }: Record<string, unknown>, signal?: AbortSignal) {
    if (typeof after !== "number" || !Number.isSafeInteger(after) || after < 0) {
      throw new TaskError(2, "Event cursor must be a nonnegative safe integer");
    }
    if (typeof waitMs !== "number" || !Number.isInteger(waitMs) || waitMs < 0 || waitMs > 10_000) {
      throw new TaskError(2, "Event wait must be an integer between 0 and 10000 milliseconds");
    }
    const store = this.#options.store;
    const selected = dispatch === undefined ? undefined : taskId(dispatch);
    if (selected) store.dispatches.show(id, selected);
    const stop = signal ? AbortSignal.any([signal, this.#stop.signal]) : this.#stop.signal;
    const deadline = performance.now() + waitMs;
    let lastSeq = after;
    for (;;) {
      stop.throwIfAborted();
      const page = store.events(id, lastSeq);
      lastSeq = page.lastSeq;
      const events = page.events.filter((event) =>
        "dispatchId" in event && (!selected || selected === event.dispatchId));
      const remaining = deadline - performance.now();
      if (events.length || remaining <= 0) return { events, lastSeq };
      await sleep(Math.min(remaining, 100), undefined, { signal: stop });
    }
  }

  close(): void {
    this.#stop.abort();
  }
}
