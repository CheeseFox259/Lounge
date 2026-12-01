export type ToolSchema = Record<string, unknown> | boolean;
export type ToolReference = { toolId: string; revision: number };
export type ToolCatalogEntry = ToolReference & { name: string };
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
export type ToolCapabilityTarget =
  | { kind: "directory"; path: string; device: string; inode: string }
  | { kind: "script"; path: string; sha256: string }
  | { kind: "service"; url: string };
export type ToolCapability = ToolReference & {
  id: string;
  taskId: string;
  name: string;
  projectId: string;
  scopeId: string;
  scopeDigest: string;
  grantedAt: number;
  revokedAt?: number;
  target: ToolCapabilityTarget;
};
export type ToolCapabilityView = {
  capability: ToolCapability;
  state: "available" | "blocked" | "revoked";
  diagnostic?: string;
};
export type ToolCapabilityReceipt = Pick<ToolCapability, "id" | "name" | "projectId" | "scopeId" | "target">;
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
  calls: { name: string; status: "ok" | "error" | "cancelled" | "pending"; durationMs: number; diagnostic?: string;
    capability?: ToolCapabilityReceipt }[];
};
export type TaskToolRequests = {
  "tool.interface": { params: { id: string; toolId?: string; revision?: number };
    result: { hostApiVersion: number; declarations: string; skill: string; capabilities?: ToolCapabilityView[] } };
  "tool.list": { params: { id: string }; result: { tools: ToolVersion[] } };
  "tool.catalog": { params: { id: string }; result: { revisions: ToolCatalogEntry[] } };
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
  "tool.capabilities": { params: { id: string } & ToolReference; result: { capabilities: ToolCapabilityView[] } };
  "tool.grant": { params: { id: string; project: string; scope: string; kind: ToolCapabilityTarget["kind"]; name: string; target: string }
    & ToolReference; result: { capability: ToolCapability } };
  "tool.revoke": { params: { id: string; name: string } & ToolReference; result: { capability: ToolCapability } };
};
export type TaskToolMethod = keyof TaskToolRequests;
