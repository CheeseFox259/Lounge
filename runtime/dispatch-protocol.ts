import type { CodexRunBinding } from "./codex/types.ts";
import type { EffectiveEnvironmentSummary, SkillRoot } from "./context/effective-env.ts";
import type { Project } from "./task-protocol.ts";
import type { ToolReference, ToolVersion } from "./task-tool-protocol.ts";

export type DispatchTarget = {
  project: Project;
  ref: string;
  resolvedRef: string;
  commit: string;
  worktree: string;
  executionMode?: "worktree" | "in-place";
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

export type DispatchToolRevision = Pick<ToolVersion, "toolId" | "revision" | "name" | "description" | "inputSchema"
  | "sourceHash" | "hostApiVersion"> & { agentName: string };

export const MAX_DISPATCH_TOOL_REVISIONS = 8;

export type DispatchProposal = {
  taskId: string;
  harness: string;
  role: string;
  instructions: string;
  model?: string;
  modelRevision?: string;
  target: DispatchTarget;
  authority: DispatchAuthority;
  tools: string[];
  toolRevisions?: DispatchToolRevision[];
  skillRoots?: SkillRoot[];
  allowedSkillRoots?: string[];
  effectiveEnv?: EffectiveEnvironmentSummary;
  retryOf?: string;
  handoffId?: string;
  writeEpoch?: number;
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
  modelRevision?: string;
};
export type DispatchHistoryEntry = { id: string; status?: string; text: string };
export type DispatchHistory = {
  entries: DispatchHistoryEntry[];
  nextCursor?: string;
  diagnostic?: string;
  continueBlocked?: string;
};
export type DispatchWorktreeIdentity = { gitDirectory: string; device: number; inode: number };
export type DispatchBootIdentity = { host: string; session: string };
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
  codexBoot?: DispatchBootIdentity;
  worktreeIdentity?: DispatchWorktreeIdentity;
  writeRevokedAt?: number;
  fenceEpoch?: number;
  continuation?: DispatchContinuationReceipt;
};

export type HandoffSummary = {
  goal: string;
  decisions: string[];
  checks: string[];
  openQuestions: string[];
  nextStep: string;
};
export type HandoffBrief = {
  schemaVersion: 1;
  source: { dispatchId: string; runId: string; sessionId: string; resultId: string; boundary: string };
  worktree: string;
  summary: HandoffSummary;
  digest: string;
};
export type TerminalHandoffReview = {
  digest: string;
  cwd: string;
  model: string | null;
  prompt: string;
  nativeState: string;
  role: string;
  operations: string[];
  preset: { id: string; revision: string };
};
export type DispatchHandoff = {
  id: string;
  taskId: string;
  projectId: string;
  sourceId: string;
  writerId: string;
  target: { harness: "pi" | "codex"; scope: string; role: string; terminal?: true };
  state: "waiting" | "review" | "blocked" | "transferred" | "cancelled";
  stopRequested?: boolean;
  brief?: HandoffBrief;
  dispatchId?: string;
  terminalReview?: TerminalHandoffReview;
  terminalId?: string;
  terminalEpoch?: number;
  terminalLaunch?: "launching" | "failed" | "review";
  diagnostic?: string;
  recovery?: string;
  canRetryTarget?: boolean;
};
export function harnessName(harness: string): string {
  return harness === "codex" ? "Codex" : "Pi";
}

export type HandoffTerminal = { id: string; cwd: string; taskId: string; panePid: number;
  status: "running" | "exited" | "unavailable" };
export type HandoffView = { handoff?: DispatchHandoff; dispatch?: Dispatch; terminal?: HandoffTerminal };

export type DispatchEvent =
  | { type: "dispatch.updated"; dispatchId: string; projectId: string; runId?: string;
      state: DispatchState; diagnostic?: string; codex?: CodexRunBinding }
  | { type: "dispatch.handoff"; dispatchId: string; projectId: string; handoffId: string; state: DispatchHandoff["state"] }
  | { type: "dispatch.output"; dispatchId: string; projectId: string; runId: string; text: string; replace?: boolean };

export type DispatchRequests = {
  "dispatch.handoff-request": { params: { id: string; dispatch: string; scope: string; role: string; terminal?: boolean }; result: HandoffView };
  "dispatch.handoff-show": { params: { id: string; dispatch: string }; result: HandoffView };
  "dispatch.handoff-preview": { params: { id: string; dispatch: string }; result: HandoffView };
  "dispatch.handoff-confirm": { params: { id: string; dispatch: string; digest: string }; result: HandoffView };
  "dispatch.handoff-cancel": { params: { id: string; dispatch: string }; result: HandoffView };
  "dispatch.handoff-stop": { params: { id: string; dispatch: string }; result: HandoffView };
  "dispatch.handoff-retry": { params: { id: string; dispatch: string }; result: HandoffView };
  "dispatch.propose": { params: { id: string; project?: string; scope: string; role: string;
    instructions: string; ref?: string; harness?: string; retryOf?: string; model?: string;
    executionMode?: "worktree" | "in-place";
    toolRevisions?: ToolReference[] }; result: { dispatch: Dispatch } };
  "dispatch.list": { params: { id: string }; result: { dispatches: Dispatch[] } };
  "dispatch.show": { params: { id: string; dispatch: string }; result: { dispatch: Dispatch; output: string } };
  "dispatch.history": { params: { id: string; dispatch: string; cursor?: string }; result: DispatchHistory };
  "dispatch.continue": { params: { taskId: string; dispatchId: string; runId: string; requestId: string; message?: string };
    result: { accepted: boolean; receipt: DispatchContinuationReceipt } };
  "dispatch.decide": { params: { id: string; dispatch: string; digest: string; decision: "approve" | "deny" };
    result: { dispatch: Dispatch; receipt: DispatchReceipt } };
};
