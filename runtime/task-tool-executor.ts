import { Script } from "node:vm";
import { CodemodeSandbox, type CodemodeTool } from "@earendil-works/pi-codemode";
import { renderDeclarations } from "@earendil-works/pi-codemode/declarations";
import { parseCodemodeSource } from "@earendil-works/pi-codemode/source";
import { arr, compile, int, obj, opt, str } from "@earendil-works/pi-schema";
import type { OrchestrationMethod } from "./orchestration-protocol.ts";
import type { Orchestration } from "./orchestration.ts";
import { TaskError } from "./task-protocol.ts";
import type { ToolInvocation, ToolVersion } from "./task-tool-protocol.ts";

export const TOOL_HOST_API_VERSION = 1;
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
  { name: "event_wait", method: "event.wait", description: "Read events after a cursor, optionally waiting up to 10000 ms.",
    inputSchema: obj({ after: int({ minimum: 0 }), dispatch: opt(str()), waitMs: opt(int({ minimum: 0, maximum: 10_000 })) }),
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

  #hostTools(taskId: string, startCall: () => number, diagnostics: Map<number, string>): CodemodeTool[] {
    return hostOperations.map(({ method, inputSchema, ...tool }) => {
      const validate = compile(inputSchema);
      return {
        ...tool, inputSchema,
        execute: async (args, { signal }) => {
          const index = startCall();
          try {
            boundedToolJson(args, `${tool.name} arguments`);
            if (!validate.check(args)) throw new TaskError(2, `Invalid ${tool.name} arguments: ${validate.errors(args)[0]?.message}`);
            signal.throwIfAborted();
            const result = await this.#orchestration.request(taskId, method, args, signal);
            const value: unknown = JSON.parse(JSON.stringify(result));
            boundedToolJson(value, `${tool.name} result`);
            return value;
          } catch (error) {
            diagnostics.set(index, toolDiagnostic(error));
            throw error;
          }
        },
      };
    });
  }

  declarations(): string {
    return renderDeclarations({ tools: hostOperations.map((operation) => ({ ...operation, execute: () => undefined })) });
  }

  #sandbox(tools: CodemodeTool[]) {
    return new CodemodeSandbox({ tools, memoryLimitBytes: MEMORY_BYTES, timeoutMs: TIMEOUT_MS, acquireWorker: () => {
      if (this.#workers >= MAX_WORKERS) throw new Error("Lounge task tool worker capacity is full");
      this.#workers++;
      return () => { this.#workers--; };
    } });
  }

  async execute(version: ToolVersion, invocation: ToolInvocation, signal: AbortSignal) {
    const budget = new AbortController();
    let callCount = 0;
    const diagnostics = new Map<number, string>();
    const sandbox = this.#sandbox(this.#hostTools(version.taskId, () => {
      const index = callCount++;
      if (index < MAX_CALLS) return index;
      budget.abort();
      throw new Error(`Task tool exceeds the ${MAX_CALLS}-call host limit`);
    }, diagnostics));
    try {
      const { code, options } = parseCodemodeSource(version.source);
      const result = await sandbox.execute(code, { store: { input: invocation.input },
        timeoutMs: Math.min(TIMEOUT_MS, options.timeoutMs ?? TIMEOUT_MS), signal: AbortSignal.any([signal, budget.signal]) });
      const calls = result.calls.map((call, index) => {
        const diagnostic = diagnostics.get(index);
        return diagnostic === undefined ? call : { ...call, diagnostic };
      });
      if (budget.signal.aborted) {
        return { calls, diagnostic: { kind: "call-limit", message: `Task tool exceeds the ${MAX_CALLS}-call host limit` } };
      }
      if (!result.ok) return { calls, diagnostic: codemodeDiagnostic(result.error) };
      try {
        boundedToolJson(result.value, "Tool output");
        const output = compile(version.outputSchema).validate(result.value);
        if (!output.ok) throw new TaskError(2, `Invalid tool output: ${output.errors[0]?.path || "$"} ${output.errors[0]?.message}`);
        return { calls, output: output.value };
      } catch (error) {
        return { calls, diagnostic: { kind: "output", message: toolDiagnostic(error) } };
      }
    } finally {
      await sandbox.close();
    }
  }
}

function codemodeDiagnostic(error: { kind: string; message: string; stack?: string }) {
  const location = error.stack?.match(/codemode\.js:\d+(?::\d+)?/)?.[0];
  return { kind: error.kind, message: toolDiagnostic(error.message) + (location ? ` (${location})` : "") };
}

export function toolDiagnostic(error: unknown): string {
  return (typeof error === "string" ? error : error instanceof Error ? error.message : "Task tool operation failed").slice(0, 2048);
}
