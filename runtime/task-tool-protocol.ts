export type ToolSchema = Record<string, unknown> | boolean;
export type ToolReference = { toolId: string; revision: number };
export type ToolDefinition = {
  name: string;
  description: string;
  source: string;
  inputSchema: ToolSchema;
  outputSchema: ToolSchema;
};
export type ToolVersion = ToolReference & ToolDefinition & {
  taskId: string;
  sourceHash: string;
  hostApiVersion: number;
  createdAt: number;
};
export type ToolCaller = { kind: "user" } | { kind: "task-model" }
  | { kind: "dispatch"; projectId: string; dispatchId: string; runId: string };
export type ToolEventWait = {
  cursor: number;
  type: string;
  project?: string;
  dispatch?: string;
  run?: string;
  resultId?: string;
  outcome?: string;
};
export type ToolContinuation = { invocationId: string; requestId: string; at: number };
export type ToolInvocation = ToolReference & {
  id: string;
  taskId: string;
  requestId: string;
  caller: ToolCaller;
  sourceHash: string;
  hostApiVersion: number;
  input: unknown;
  startedAt: number;
  finishedAt?: number;
  status: "running" | "waiting" | "complete" | "failed" | "interrupted";
  output?: unknown;
  diagnostic?: { kind: string; message: string };
  wait?: ToolEventWait;
  canContinue?: boolean;
  calls: { name: string; status: "ok" | "error" | "cancelled" | "pending"; durationMs: number; diagnostic?: string }[];
};
export type TaskToolRequests = {
  "tool.interface": { params: { id: string }; result: { hostApiVersion: number; declarations: string; skill: string } };
  "tool.list": { params: { id: string }; result: { tools: ToolVersion[] } };
  "tool.show": { params: { id: string; toolId: string; revision?: number }; result: { version: ToolVersion } };
  "tool.save": {
    params: { id: string; toolId?: string; baseRevision?: number } & ToolDefinition;
    result: { version: ToolVersion };
  };
  "tool.invoke": {
    params: { id: string; input: unknown; requestId: string } & ToolReference;
    result: { invocation: ToolInvocation };
  };
  "tool.continue": { params: { id: string; invocationId: string; requestId: string }; result: { continuation: ToolContinuation } };
  "tool.receipt": { params: { id: string; invocationId?: string }; result: { invocations: ToolInvocation[] } };
};
export type TaskToolMethod = keyof TaskToolRequests;
