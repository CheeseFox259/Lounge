import { readFileSync } from "node:fs";
import { compile } from "@earendil-works/pi-schema";
import { TaskError, taskId } from "./task-protocol.ts";
import { boundedToolJson, checkToolSource, CodemodeTaskToolExecutor, TOOL_HOST_API_VERSION, toolDiagnostic } from "./task-tool-executor.ts";
import type { TaskToolMethod, TaskToolRequests, ToolCaller, ToolInvocation, ToolSchema, ToolVersion } from "./task-tool-protocol.ts";
import type { TaskStore } from "./task-store.ts";

export const taskToolSkill = readFileSync(new URL("../skills/local/task-tools/SKILL.md", import.meta.url), "utf8");
const methods = ["tool.interface", "tool.list", "tool.show", "tool.save", "tool.invoke", "tool.receipt"] as const;

export function isTaskToolMethod(method: unknown): method is TaskToolMethod {
  return methods.some((allowed) => method === allowed);
}

function text(value: unknown, label: string, maxBytes: number): string {
  if (typeof value !== "string" || !value.trim() || Buffer.byteLength(value) > maxBytes) {
    throw new TaskError(2, `${label} must contain text and be at most ${maxBytes} bytes`);
  }
  return value;
}

function revision(value: unknown): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 1) {
    throw new TaskError(2, "Tool revision must be a positive safe integer");
  }
  return value;
}

// The small local schema vocabulary keeps validation bounded and avoids evaluating author-supplied regular expressions.
const schemaAnnotations = ["title", "description"];
const schemaTypes = {
  object: ["properties", "required", "additionalProperties"],
  array: ["items", "minItems", "maxItems"],
  string: ["minLength", "maxLength"],
  number: ["minimum", "maximum"], integer: ["minimum", "maximum"], boolean: [], null: [],
};

function checkSchema(value: unknown): asserts value is ToolSchema {
  if (typeof value === "boolean") return;
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Expected a schema object or boolean");
  const schema = value as Record<string, unknown>;
  const { type, properties, required, additionalProperties, items } = schema;
  if (typeof type !== "string" || !Object.hasOwn(schemaTypes, type)) throw new Error("Expected a supported JSON Schema type");
  for (const key of Object.keys(schema)) {
    if (!["type", ...schemaAnnotations, ...schemaTypes[type as keyof typeof schemaTypes]].includes(key)) {
      throw new Error(`Unsupported ${type} schema keyword: ${key}`);
    }
    if (schemaAnnotations.includes(key) && typeof schema[key] !== "string") throw new Error(`${key} must be text`);
    if (["minLength", "maxLength", "minItems", "maxItems"].includes(key)
        && (!Number.isSafeInteger(schema[key]) || Number(schema[key]) < 0)) {
      throw new Error(`${key} must be a nonnegative integer`);
    }
    if (["minimum", "maximum"].includes(key) && typeof schema[key] !== "number") throw new Error(`${key} must be a number`);
  }
  if (properties !== undefined) {
    if (!properties || typeof properties !== "object" || Array.isArray(properties)) throw new Error("properties must be an object");
    for (const property of Object.values(properties)) checkSchema(property);
  }
  if (required !== undefined && (!Array.isArray(required) || required.some((name) =>
    typeof name !== "string" || !properties || !Object.hasOwn(properties, name)))) {
    throw new Error("required must list properties of this object");
  }
  if (additionalProperties !== undefined && typeof additionalProperties !== "boolean") {
    throw new Error("additionalProperties must be a boolean");
  }
  if (items !== undefined) checkSchema(items);
}

function schema(value: unknown, label: string): ToolSchema {
  try {
    boundedToolJson(value, label, 8_192);
    checkSchema(value);
    compile(value);
    return value;
  } catch (error) {
    throw new TaskError(2, `${label}: ${toolDiagnostic(error)}`);
  }
}

export class TaskToolService {
  readonly #store: TaskStore;
  readonly #executor: CodemodeTaskToolExecutor;
  readonly #stop = new AbortController();
  readonly #executions = new Set<Promise<ToolInvocation>>();

  constructor(store: TaskStore, executor: CodemodeTaskToolExecutor) {
    this.#store = store;
    this.#executor = executor;
  }

  request<K extends TaskToolMethod>(id: string, method: K, params: Record<string, unknown>, caller?: ToolCaller,
    signal?: AbortSignal): Promise<TaskToolRequests[K]["result"]>;
  async request(id: string, method: TaskToolMethod, params: Record<string, unknown>, caller: ToolCaller = { kind: "user" },
    signal?: AbortSignal): Promise<unknown> {
    if (this.#stop.signal.aborted) throw new TaskError(3, "Lounge daemon is stopping");
    if (!this.#store.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
    const tools = this.#store.tools;
    switch (method) {
      case "tool.interface": return { hostApiVersion: TOOL_HOST_API_VERSION, declarations: this.#executor.declarations(), skill: taskToolSkill };
      case "tool.list": return { tools: tools.list(id) };
      case "tool.show": return { version: tools.show(id, taskId(params.toolId),
        params.revision === undefined ? undefined : revision(params.revision)) };
      case "tool.save": {
        const base = params.toolId === undefined && params.baseRevision === undefined ? undefined
          : { toolId: taskId(params.toolId), revision: revision(params.baseRevision) };
        const definition = {
          name: text(params.name, "Tool name", 100), description: text(params.description, "Tool description", 1024),
          source: text(params.source, "Tool source", 16_384), inputSchema: schema(params.inputSchema, "Input schema"),
          outputSchema: schema(params.outputSchema, "Output schema"),
        };
        checkToolSource(definition.source);
        return { version: tools.save(id, definition, TOOL_HOST_API_VERSION, base) };
      }
      case "tool.invoke": return { invocation: await this.invoke(id, params, caller, signal) };
      case "tool.receipt": return { invocations: tools.receipts(id, params.invocationId === undefined ? undefined : taskId(params.invocationId)) };
    }
  }

  async invoke(id: string, params: Record<string, unknown>, caller: ToolCaller, signal?: AbortSignal): Promise<ToolInvocation> {
    const active = this.#signal(signal);
    if (active.aborted) throw new TaskError(3, "Tool invocation was interrupted before starting");
    const tools = this.#store.tools;
    const version = tools.show(id, taskId(params.toolId), revision(params.revision));
    if (version.hostApiVersion !== TOOL_HOST_API_VERSION) throw new TaskError(4, "Unsupported task tool host API version");
    boundedToolJson(params.input, "Tool input");
    const { invocation, accepted } = tools.begin(version, caller, taskId(params.requestId), params.input);
    if (!accepted) return invocation;
    const execution = this.#execute(version, invocation, active);
    this.#executions.add(execution);
    try {
      return await execution;
    } finally {
      this.#executions.delete(execution);
    }
  }

  async #execute(version: ToolVersion, invocation: ToolInvocation, signal: AbortSignal): Promise<ToolInvocation> {
    let outcome: Partial<ToolInvocation>;
    try {
      const input = compile(version.inputSchema).validate(invocation.input);
      outcome = input.ok ? await this.#executor.execute(version, invocation, signal) : {
        diagnostic: { kind: "input", message: `Invalid tool input: ${input.errors[0]?.path || "$"} ${input.errors[0]?.message}` },
      };
    } catch (error) {
      outcome = { diagnostic: { kind: "sandbox", message: toolDiagnostic(error) } };
    }
    return this.#store.tools.finish({ ...invocation, ...outcome, finishedAt: Date.now(),
      status: signal.aborted ? "interrupted" : outcome.diagnostic ? "failed" : "complete" });
  }

  #signal(signal?: AbortSignal): AbortSignal {
    return signal ? AbortSignal.any([signal, this.#stop.signal]) : this.#stop.signal;
  }

  async close(): Promise<void> {
    this.#stop.abort();
    await Promise.allSettled(this.#executions);
  }
}
