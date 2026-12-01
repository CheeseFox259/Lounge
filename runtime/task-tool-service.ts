import { readFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";
import { compile } from "@earendil-works/pi-schema";
import { MAX_DISPATCH_TOOL_REVISIONS, type DispatchToolRevision } from "./dispatch-protocol.ts";
import { TaskError, taskId } from "./task-protocol.ts";
import type { TaskToolCapabilities } from "./task-tool-capabilities.ts";
import { boundedToolJson, checkToolSource, CodemodeTaskToolExecutor, TOOL_HOST_API_VERSION, toolDiagnostic } from "./task-tool-executor.ts";
import type { TaskToolMethod, TaskToolRequests, ToolCaller, ToolInvocation, ToolSchema, ToolVersion } from "./task-tool-protocol.ts";
import type { TaskStore } from "./task-store.ts";

export const taskToolSkill = readFileSync(new URL("../skills/local/task-tools/SKILL.md", import.meta.url), "utf8");
const methods = ["tool.interface", "tool.list", "tool.catalog", "tool.show", "tool.save", "tool.invoke", "tool.receipt", "tool.continue",
  "tool.capabilities", "tool.grant", "tool.revoke"] as const;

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
  readonly #capabilities: TaskToolCapabilities;
  readonly #stop = new AbortController();
  readonly #executions = new Set<Promise<ToolInvocation>>();

  constructor(store: TaskStore, executor: CodemodeTaskToolExecutor, capabilities: TaskToolCapabilities) {
    this.#store = store;
    this.#executor = executor;
    this.#capabilities = capabilities;
  }

  request<K extends TaskToolMethod>(id: string, method: K, params: Record<string, unknown>, caller?: ToolCaller,
    signal?: AbortSignal): Promise<TaskToolRequests[K]["result"]>;
  async request(id: string, method: TaskToolMethod, params: Record<string, unknown>, caller: ToolCaller = { kind: "user" },
    signal?: AbortSignal): Promise<unknown> {
    if (this.#stop.signal.aborted) throw new TaskError(3, "Lounge daemon is stopping");
    if (!this.#store.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
    const tools = this.#store.tools;
    const exactVersion = () => tools.show(id, taskId(params.toolId), revision(params.revision));
    switch (method) {
      case "tool.interface": {
        const capabilities = params.toolId === undefined && params.revision === undefined
          ? undefined : await this.#capabilities.views(exactVersion(), this.#signal(signal));
        const available = capabilities?.filter(({ state }) => state === "available").map(({ capability }) => capability);
        return { hostApiVersion: TOOL_HOST_API_VERSION, declarations: this.#executor.declarations(available), skill: taskToolSkill, capabilities };
      }
      case "tool.list": return { tools: tools.list(id) };
      case "tool.catalog": return { revisions: tools.catalog(id) };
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
      case "tool.continue": {
        if (caller.kind !== "user") throw new TaskError(4, "Only the user can continue an interrupted tool invocation");
        const { continuation, invocation } = tools.continue(id, taskId(params.invocationId), taskId(params.requestId));
        if (invocation) this.#track(this.#run(tools.show(id, invocation.toolId, invocation.revision), invocation, this.#stop.signal, true));
        return { continuation };
      }
      case "tool.receipt": return { invocations: tools.receipts(id, params.invocationId === undefined ? undefined : taskId(params.invocationId)) };
      case "tool.capabilities": return { capabilities: await this.#capabilities.views(exactVersion(), this.#signal(signal)) };
      case "tool.grant": {
        if (caller.kind !== "user") throw new TaskError(4, "Only the user can grant tool capabilities");
        return { capability: await this.#capabilities.grant(exactVersion(), params, this.#signal(signal)) };
      }
      case "tool.revoke": {
        if (caller.kind !== "user") throw new TaskError(4, "Only the user can revoke tool capabilities");
        return { capability: tools.revoke(exactVersion(), taskId(params.name)) };
      }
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
    return this.#track(this.#run(version, invocation, active));
  }

  dispatchRevisions(id: string, references: unknown): DispatchToolRevision[] {
    if (references === undefined) return [];
    if (!Array.isArray(references) || references.length > MAX_DISPATCH_TOOL_REVISIONS) {
      throw new TaskError(2, `Choose up to ${MAX_DISPATCH_TOOL_REVISIONS} exact task tool revisions`);
    }
    const names = new Set<string>();
    return references.map((reference: unknown) => {
      if (!reference || typeof reference !== "object" || !("toolId" in reference) || !("revision" in reference)) {
        throw new TaskError(2, "Each shared task tool needs an ID and an exact revision");
      }
      const { toolId, revision: selectedRevision, name, description, inputSchema, sourceHash, hostApiVersion } =
        this.#store.tools.show(id, taskId(reference.toolId), revision(reference.revision));
      if (hostApiVersion !== TOOL_HOST_API_VERSION) throw new TaskError(4, "Unsupported task tool host API version");
      const agentName = `lounge_tool_${toolId.replaceAll("-", "")}_${selectedRevision}`;
      if (names.has(agentName)) throw new TaskError(2, "Choose each task tool revision only once");
      names.add(agentName);
      return { toolId, revision: selectedRevision, name, description, inputSchema, sourceHash, hostApiVersion, agentName };
    });
  }

  #track(execution: Promise<ToolInvocation>): Promise<ToolInvocation> {
    this.#executions.add(execution);
    void execution.then(() => this.#executions.delete(execution), () => this.#executions.delete(execution));
    return execution;
  }

  async #run(version: ToolVersion, invocation: ToolInvocation, signal: AbortSignal, recovering = false): Promise<ToolInvocation> {
    let receipt: ToolInvocation;
    try {
      const input = compile(version.inputSchema).validate(invocation.input);
      if (!input.ok) return this.#finish(invocation, "failed", "input",
        `Invalid tool input: ${input.errors[0]?.path || "$"} ${input.errors[0]?.message}`);
      receipt = await this.#executor.execute(version, invocation, signal, this.#store.tools, recovering);
    } catch (error) {
      const [current] = this.#store.tools.receipts(invocation.taskId, invocation.id);
      return signal.aborted ? this.#finish(current, "interrupted", "interrupted", "Task tool invocation was interrupted")
        : this.#finish(current, "failed", "sandbox", toolDiagnostic(error));
    }
    if (receipt.status === "waiting") this.#track(this.#followWait(version, receipt,
      invocation.caller.kind === "dispatch" ? signal : this.#stop.signal));
    return receipt;
  }

  async #followWait(version: ToolVersion, invocation: ToolInvocation, signal: AbortSignal): Promise<ToolInvocation> {
    const store = this.#store.tools;
    let receipt = invocation;
    try {
      let wait = invocation.wait!;
      for (;;) {
        signal.throwIfAborted();
        const page = this.#executor.pollWait(invocation.taskId, wait);
        if (page.events.length) {
          receipt = store.checkpoint({ ...receipt, status: "running" });
          return this.#run(version, receipt, signal, true);
        }
        if (page.lastSeq > wait.cursor) {
          wait = { ...wait, cursor: page.lastSeq };
          receipt = store.checkpoint({ ...receipt, wait });
        }
        await sleep(100, undefined, { signal });
      }
    } catch (error) {
      return signal.aborted ? this.#finish(receipt, "interrupted", "interrupted", "Task tool event wait was interrupted")
        : this.#finish(receipt, "failed", "event-wait", toolDiagnostic(error));
    }
  }

  #finish(invocation: ToolInvocation, status: "failed" | "interrupted", kind: string, message: string): ToolInvocation {
    return this.#store.tools.checkpoint({ ...invocation, status, diagnostic: { kind, message }, finishedAt: Date.now(),
      canContinue: status === "interrupted" ? invocation.caller.kind !== "dispatch" : undefined });
  }

  #signal(signal?: AbortSignal): AbortSignal {
    return signal ? AbortSignal.any([signal, this.#stop.signal]) : this.#stop.signal;
  }

  async close(): Promise<void> {
    this.#stop.abort();
    await Promise.allSettled(this.#executions);
  }
}
