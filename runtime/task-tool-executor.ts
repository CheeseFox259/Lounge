import { setTimeout as sleep } from "node:timers/promises";
import { Script } from "node:vm";
import { CodemodeSandbox, type CodemodeHostCall, type CodemodeOutcome, type CodemodeTool } from "@earendil-works/pi-codemode";
import { renderDeclarations } from "@earendil-works/pi-codemode/declarations";
import { parseCodemodeSource } from "@earendil-works/pi-codemode/source";
import { arr, compile, equal, int, obj, opt, str } from "@earendil-works/pi-schema";
import type { OrchestrationMethod } from "./orchestration-protocol.ts";
import type { Orchestration } from "./orchestration.ts";
import { TaskError } from "./task-protocol.ts";
import type { TaskToolStore, ToolCallLog, ToolReplay } from "./task-tool-store.ts";
import type { ToolEventWait, ToolInvocation, ToolVersion } from "./task-tool-protocol.ts";

export const TOOL_HOST_API_VERSION = 1;
const ATOMIC_HOST_EFFECTS = new Set<OrchestrationMethod>(["dispatch.request", "result.publish"]);
const MAX_VALUE_BYTES = 32_768;
const MAX_CALLS = 16;
const MAX_WORKERS = 4;
const TIMEOUT_MS = 12_000;
const MEMORY_BYTES = 16 * 1024 * 1024;

const projectId = obj({ id: str() }, { open: true });
const dispatchSummary = obj({ id: str(), state: str() }, { open: true });
const hostOperations = [
  { name: "run_status", method: "run.status", description: "Read this task's repositories, scopes and dispatch states.",
    inputSchema: obj({}), outputSchema: obj({
      repositories: arr(obj({ project: projectId, scopes: arr(obj({ id: str(), role: str() }, { open: true })) }, { open: true })),
      dispatches: arr(dispatchSummary),
    }) },
  { name: "event_wait", method: "event.wait", description: "Wait durably for an event after a cursor when type is given. A result needs dispatch and run IDs. Without type, optionally poll briefly with waitMs.",
    inputSchema: obj({ after: int({ minimum: 0 }), dispatch: opt(str()), run: opt(str()), type: opt(str()),
      outcome: opt(str()), waitMs: opt(int({ minimum: 0, maximum: 10_000 })) }),
    outputSchema: obj({ lastSeq: int(), events: arr(obj({ type: str(), seq: int() }, { open: true })) }) },
  { name: "result_read", method: "result.read", description: "Read this task's work results and their evidence.",
    inputSchema: obj({ run: opt(str()) }), outputSchema: obj({ results: arr(obj({ id: str(), runId: str(),
      projectId: str(), outcome: str(), summary: str() }, { open: true })) }) },
  { name: "result_publish", method: "result.publish", description: "Forward an existing result using a stable request ID.",
    inputSchema: obj({ run: str(), requestId: str(), note: opt(str()) }),
    outputSchema: obj({ delivery: obj({ requestId: str(), resultId: str() }, { open: true }) }) },
  { name: "dispatch_request", method: "dispatch.request", description: "Propose a dispatch for human approval.",
    inputSchema: obj({ project: opt(str()), scope: str(), role: str(), instructions: str(), ref: opt(str()),
      harness: opt(str()), retryOf: opt(str()) }), outputSchema: obj({ dispatch: dispatchSummary }) },
] satisfies (Omit<CodemodeTool, "execute"> & { method: OrchestrationMethod })[];

export function boundedToolJson(value: unknown, label: string, maximum = MAX_VALUE_BYTES): void {
  function check(part: unknown, depth: number): void {
    if (depth > 24) throw new TaskError(2, `${label} exceeds the JSON nesting limit`);
    if (part === null || typeof part === "string" || typeof part === "boolean"
        || (typeof part === "number" && Number.isFinite(part))) return;
    if (Array.isArray(part)) {
      for (const entry of part) check(entry, depth + 1);
      return;
    }
    if (part && typeof part === "object" && [Object.prototype, null].includes(Object.getPrototypeOf(part))) {
      for (const entry of Object.values(part)) check(entry, depth + 1);
      return;
    }
    throw new TaskError(2, `${label} must be JSON`);
  }
  check(value, 0);
  if (Buffer.byteLength(JSON.stringify(value)) > maximum) {
    throw new TaskError(2, `${label} exceeds the ${maximum}-byte JSON limit`);
  }
}

export function checkToolSource(source: string): void {
  try {
    const { code } = parseCodemodeSource(source);
    // Compile the async function body without evaluating it on the host.
    new Script(`(async (tools, console) => {${code}\n})`, { filename: "codemode.js" });
  } catch (error) {
    const location = error instanceof Error ? error.stack?.match(/^codemode\.js:\d+/)?.[0] : undefined;
    throw new TaskError(2, `Source check: ${toolDiagnostic(error)}${location ? ` (${location})` : ""}`);
  }
}

export class CodemodeTaskToolExecutor {
  readonly #orchestration: Orchestration;
  #workers = 0;

  constructor(orchestration: Orchestration) {
    this.#orchestration = orchestration;
  }

  declarations(): string {
    return renderDeclarations({ tools: hostOperations.map((operation) => ({ ...operation, execute: () => undefined })) });
  }

  pollWait(taskId: string, wait: ToolEventWait) {
    return this.#orchestration.pollToolWait(taskId, wait);
  }

  async execute(version: ToolVersion, initial: ToolInvocation, signal: AbortSignal, store: TaskToolStore, recovering = false): Promise<ToolInvocation> {
    const replay = store.replay(initial);
    if (!replay) throw new TaskError(4, "This invocation has no deterministic call record");
    const execution = new ToolExecution(initial, replay, store);
    const declarations = hostOperations.map(({ name, description }) => ({ name, jsName: name, description }));
    const hostInterface = this.declarations();
    if (replay.declarations && (!equal(replay.declarations, declarations) || replay.interface !== hostInterface)) {
      return execution.finish("failed", { kind: "replay", message: "The tool host declarations changed since invocation" });
    }
    const abort = new AbortController();
    const active = AbortSignal.any([signal, abort.signal]);
    while (recovering && this.#workers >= MAX_WORKERS) await sleep(25, undefined, { signal });
    signal.throwIfAborted();
    if (this.#workers >= MAX_WORKERS) throw new Error("Lounge task tool worker capacity is full");
    this.#workers++;
    let workerExit: Promise<void> | undefined;
    const sandbox = new CodemodeSandbox({ memoryLimitBytes: MEMORY_BYTES,
      acquireWorker: () => {
        active.throwIfAborted();
        return () => undefined;
      },
      onWorkerStarted: (exited) => { workerExit = exited; },
    });
    const knownCalls = replay.calls.length;
    let delivered = 0;
    let pending = Promise.resolve();
    let diagnostic: ToolInvocation["diagnostic"];
    const fail = (kind: string, error: unknown) => {
      diagnostic ??= { kind, message: toolDiagnostic(error) };
      abort.abort();
    };
    try {
      const { code, options } = parseCodemodeSource(version.source);
      const run = sandbox.start(code, {
        startedAt: initial.startedAt, seed: replay.seed, tools: declarations, store: { input: initial.input },
        timeoutMs: Math.min(TIMEOUT_MS, options.timeoutMs ?? TIMEOUT_MS), signal: active,
        onStarted: (fingerprint) => {
          try {
            if (replay.fingerprint && replay.fingerprint !== fingerprint) throw new Error("Codemode VM fingerprint changed");
            if (!replay.fingerprint) {
              replay.declarations = declarations;
              replay.interface = hostInterface;
              replay.fingerprint = fingerprint;
              execution.save();
            }
          } catch (error) { fail("replay", error); }
        },
        onCall: (call) => {
          if (call.id > MAX_CALLS) {
            fail("call-limit", `Task tool exceeds the ${MAX_CALLS}-call host limit`);
            return;
          }
          try { boundedToolJson(call.args, `${call.name} arguments`); }
          catch (error) { fail("call-input", error); return; }
          const previous = replay.calls[call.id - 1];
          if (call.target !== "tool" || (previous && (previous.id !== call.id || previous.name !== call.name
            || !equal(previous.args, call.args)))) {
            fail("replay", `Call ${call.id} did not match the recorded operation ${previous?.name ?? call.name}`);
            return;
          }
          // Process and deliver calls in issue order, including calls from Promise.all.
          // Waits stop the queue at the durable cursor until the same call can be answered.
          pending = pending.then(async () => {
            if (run.finished || active.aborted) return;
            if (call.id !== delivered + 1) throw new Error("Codemode host call sequence changed");
            const log = previous ?? { id: call.id, name: call.name, args: call.args };
            if (log.effect && log.outcome === undefined) {
              fail("effect-unknown", `The outcome of ${call.name} call ${call.id} is unknown. Inspect task history.`);
              return;
            }
            if (!log.outcome && await this.#answerCall(log, execution, active)) {
              abort.abort();
              return;
            }
            if (run.finished || active.aborted) return;
            if (!log.outcome || log.deliveredAt === undefined) throw new Error("Host answer was not recorded");
            run.deliver(++delivered, log.deliveredAt, call.id, log.outcome);
          }).catch((error) => fail("replay", error));
        },
      });
      const result = await run.result;
      abort.abort();
      if (signal.aborted) return execution.finish("interrupted", { kind: "interrupted", message: "Task tool invocation was interrupted" });
      if (execution.invocation.status === "waiting") return execution.invocation;
      if (diagnostic) return execution.finish("failed", diagnostic);
      if (delivered < knownCalls) {
        return execution.finish("failed", { kind: "replay", message: "Codemode ended before replaying the saved call record" });
      }
      if (!result.ok) return execution.finish("failed", codemodeDiagnostic(result.error));
      try {
        boundedToolJson(result.value, "Tool output");
        const output = compile(version.outputSchema).validate(result.value);
        if (!output.ok) throw new TaskError(2, `Invalid tool output: ${output.errors[0]?.path || "$"} ${output.errors[0]?.message}`);
        return execution.finish("complete", undefined, output.value);
      } catch (error) {
        return execution.finish("failed", { kind: "output", message: toolDiagnostic(error) });
      }
    } finally {
      abort.abort();
      await sandbox.close();
      await workerExit;
      this.#workers--;
    }
  }

  async #answerCall(log: ToolCallLog, execution: ToolExecution, signal: AbortSignal): Promise<boolean> {
    const { taskId, caller } = execution.invocation;
    const project = caller.kind === "dispatch" ? caller.projectId : undefined;
    const { name, args } = log;
    const started = performance.now();
    const complete = (value: unknown, atomic = false) => {
      signal.throwIfAborted();
      const normalized: unknown = JSON.parse(JSON.stringify(value));
      boundedToolJson(normalized, `${name} result`);
      execution.record(log, { ok: true, value: normalized }, started, atomic);
    };
    try {
      const operation = hostOperations.find((operation) => operation.name === name);
      if (!operation) throw new Error(`Unknown task tool operation: ${name}`);
      const parsed = compile(operation.inputSchema).validate(args);
      if (!parsed.ok) throw new TaskError(2, `Invalid ${name} arguments: ${parsed.errors[0]?.message}`);
      const input = parsed.value;
      if (operation.method === "event.wait") {
        if ("type" in input && typeof input.type === "string") {
          if (input.waitMs !== undefined) throw new TaskError(2, "Use either type or waitMs to select event wait behavior");
          const query = execution.invocation.wait ?? this.#orchestration.prepareToolWait(taskId, { ...input, type: input.type }, project);
          const page = this.pollWait(taskId, query);
          if (page.events.length) complete(page);
          else execution.wait(log, { ...query, cursor: page.lastSeq });
          return !page.events.length;
        }
        if ("run" in input || "outcome" in input) throw new TaskError(2, "Specify an event type to select a run or outcome");
      }
      // Local effect writes and successful answers share the same SQLite transaction.
      const effect = ATOMIC_HOST_EFFECTS.has(operation.method);
      if (effect) execution.beginEffect(log);
      const value = await this.#orchestration.request(taskId, operation.method, input, signal,
        effect ? (result) => complete(result, true) : undefined, project);
      if (!effect) complete(value);
    } catch (error) {
      if (!signal.aborted) execution.record(log, { ok: false, message: toolDiagnostic(error) }, started);
    }
    return false;
  }
}

class ToolExecution {
  invocation: ToolInvocation;
  readonly #replay: ToolReplay;
  readonly #store: TaskToolStore;

  constructor(invocation: ToolInvocation, replay: ToolReplay, store: TaskToolStore) {
    this.invocation = invocation;
    this.#replay = replay;
    this.#store = store;
  }

  save(atomic = false): void {
    if (atomic) this.#store.write(this.invocation, this.#replay);
    else this.#store.checkpoint(this.invocation, this.#replay);
  }

  wait(log: ToolCallLog, query: ToolEventWait): void {
    this.#replay.calls[log.id - 1] = log;
    this.invocation = { ...this.invocation, status: "waiting", wait: query };
    this.#call(log, "pending", 0);
    this.save();
  }

  beginEffect(log: ToolCallLog): void {
    log.effect = true;
    this.#replay.calls[log.id - 1] = log;
    this.#call(log, "pending", 0);
    this.save();
  }

  record(log: ToolCallLog, outcome: CodemodeOutcome, started: number, atomic = false): void {
    log.outcome = outcome;
    log.deliveredAt = Math.max(Date.now(), this.#replay.calls[log.id - 2]?.deliveredAt ?? this.invocation.startedAt);
    this.#replay.calls[log.id - 1] = log;
    this.invocation = { ...this.invocation, status: "running", wait: undefined };
    this.#call(log, outcome.ok ? "ok" : "error", Math.max(0, performance.now() - started), outcome.ok ? undefined : outcome.message);
    this.save(atomic);
  }

  #call(log: ToolCallLog, status: ToolInvocation["calls"][number]["status"], durationMs: number, diagnostic?: string): void {
    const calls = [...this.invocation.calls];
    calls[log.id - 1] = { name: log.name, status, durationMs, diagnostic };
    this.invocation = { ...this.invocation, calls };
  }

  finish(status: "complete" | "failed" | "interrupted", diagnostic?: ToolInvocation["diagnostic"], output?: unknown): ToolInvocation {
    const unknown = this.#replay.calls.find((call) => call.effect && !call.outcome);
    if (unknown) {
      status = "interrupted";
      diagnostic = { kind: "effect-unknown", message: `The outcome of ${unknown.name} call ${unknown.id} is unknown. Inspect task history.` };
    }
    this.invocation = { ...this.invocation, status, diagnostic, output, finishedAt: Date.now(),
      canContinue: status === "interrupted" ? !unknown : undefined };
    this.save();
    return this.invocation;
  }

}

function codemodeDiagnostic(error: { kind: string; message: string; stack?: string }) {
  const location = error.stack?.match(/codemode\.js:\d+(?::\d+)?/)?.[0];
  return { kind: error.kind, message: toolDiagnostic(error.message) + (location ? ` (${location})` : "") };
}

export function toolDiagnostic(error: unknown): string {
  return (typeof error === "string" ? error : error instanceof Error ? error.message : "Task tool operation failed").slice(0, 2048);
}
