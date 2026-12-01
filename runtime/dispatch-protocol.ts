import type { CodexRunBinding } from "./codex/types.ts";
import type { Project } from "./task-protocol.ts";

export type DispatchTarget = {
  project: Project;
  ref: string;
  resolvedRef: string;
  commit: string;
  worktree: string;
};

export type DispatchAuthority = {
  project: Project;
  scope: string;
  grant: string;
  preset: { id: string; revision: string };
  roleInstructions: string;
  operations: string[];
  conditions: unknown[];
};

export type DispatchProposal = {
  taskId: string;
  harness: string;
  role: string;
  instructions: string;
  target: DispatchTarget;
  authority: DispatchAuthority;
  tools: string[];
  retryOf?: string;
};

export type DispatchState = "pending" | "denied" | "stale" | "running" | "complete" | "blocked" | "failed" | "interrupted" | "unknown";

export type DispatchReceipt = {
  id: string;
  dispatchId: string;
  digest: string;
  decision: "approve" | "deny";
  at: number;
  runId?: string;
};
export type DispatchContinuation = { instructions: string; clientMessageId: string };
export type DispatchContinuationReceipt = {
  runId: string;
  requestId: string;
  clientMessageId: string;
  at: number;
  repairOf?: number;
};
export type PiRunBinding = {
  sessionId: string;
  path: string;
  model: string;
  provider: string;
  api: string;
  endpoint: string;
};
export type DispatchHistoryEntry = { id: string; status?: string; text: string };
export type DispatchHistory = {
  entries: DispatchHistoryEntry[];
  nextCursor?: string;
  diagnostic?: string;
  continueBlocked?: string;
};
export type DispatchWorktreeIdentity = { gitDirectory: string; device: number; inode: number };
export type Dispatch = DispatchProposal & {
  id: string;
  digest: string;
  state: DispatchState;
  createdAt: number;
  receipt?: DispatchReceipt;
  sessionPath?: string;
  pi?: PiRunBinding;
  codex?: CodexRunBinding;
  diagnostic?: string;
  stopEvidence?: "confirmed" | "tool-processes-unconfirmed";
  worktreeIdentity?: DispatchWorktreeIdentity;
  continuation?: DispatchContinuationReceipt;
};

export type DispatchEvent =
  | { type: "dispatch.updated"; dispatchId: string; projectId: string; runId?: string;
      state: DispatchState; diagnostic?: string; codex?: CodexRunBinding }
  | { type: "dispatch.output"; dispatchId: string; projectId: string; runId: string; text: string; replace?: boolean };

export type DispatchRequests = {
  "dispatch.propose": { params: { id: string; project?: string; scope: string; role: string;
    instructions: string; ref?: string; harness?: string; retryOf?: string }; result: { dispatch: Dispatch } };
  "dispatch.list": { params: { id: string }; result: { dispatches: Dispatch[] } };
  "dispatch.show": { params: { id: string; dispatch: string }; result: { dispatch: Dispatch; output: string } };
  "dispatch.history": { params: { id: string; dispatch: string; cursor?: string }; result: DispatchHistory };
  "dispatch.continue": { params: { taskId: string; dispatchId: string; runId: string; requestId: string; message?: string };
    result: { accepted: boolean; receipt: DispatchContinuationReceipt } };
  "dispatch.decide": { params: { id: string; dispatch: string; digest: string; decision: "approve" | "deny" };
    result: { dispatch: Dispatch; receipt: DispatchReceipt } };
};
