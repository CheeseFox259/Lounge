import type { Dispatch } from "./dispatch-protocol.ts";
import type { RepositoryMembership, TaskEvent } from "./task-protocol.ts";

import { createHash } from "node:crypto";
import type {
  AgentIdentity, AgentMessageRecord, DeliveryRecord, MessageKind, WaitForState, WakeDecision, WakeMode,
} from "./agent-mailbox.ts";

export type WorkOutcome = "complete" | "blocked" | "failed" | "interrupted" | "unknown";
export type WorkCheck = { command: string; exitCode: number | null };
export type WorkEvidence = {
  worktree: string;
  baseCommit: string;
  /** Git observation at run settlement. */
  git?: { headCommit: string; clean: boolean };
  gitDiagnostic?: string;
  /** Shell invocations observed during the run. A selected commit needs its own validation. */
  checks: WorkCheck[];
};
export type AgentSemanticResult = {
  reportedOutcome?: WorkOutcome;
  summary: string;
  selfReported: boolean;
};
export type ExecutionDriftFlag =
  | "semantic-claims-complete-with-failing-host-check"
  | "git-evidence-missing"
  | "git-uncommitted-drift"
  | "unconfirmed-stop-processes";
export type ExecutionReceipt = {
  schemaVersion: 2;
  taskId: string;
  dispatchId: string;
  runId: string;
  correlationId: string;
  fenceEpoch?: number;
  hostObservedOutcome: WorkOutcome;
  hostChecks: WorkCheck[];
  hasFailingHostCheck: boolean;
  git?: { headCommit: string; clean: boolean };
  gitDiagnostic?: string;
  evidenceDigest: string;
  driftFlags: ExecutionDriftFlag[];
};

export function computeEvidenceDigest(evidence: WorkEvidence): string {
  const canonical = {
    worktree: evidence.worktree,
    baseCommit: evidence.baseCommit,
    git: evidence.git ? { headCommit: evidence.git.headCommit, clean: evidence.git.clean } : null,
    gitDiagnostic: evidence.gitDiagnostic ?? null,
    checks: evidence.checks.map(({ command, exitCode }) => ({ command, exitCode })),
  };
  return createHash("sha256").update(JSON.stringify(canonical)).digest("hex");
}

export type WorkResult = {
  id: string;
  taskId: string;
  projectId: string;
  dispatchId: string;
  runId: string;
  correlationId?: string;
  continuation?: Dispatch["continuation"];
  outcome: WorkOutcome;
  disposition: "recorded" | "late";
  at: number;
  source: { kind: "managed-adapter" | "daemon-recovery"; harness: string; sessionPath?: string; codex?: Dispatch["codex"] };
  summary: string;
  evidence: WorkEvidence;
  semanticResult?: AgentSemanticResult;
  executionReceipt?: ExecutionReceipt;
};
export type ResultDelivery = { requestId: string; resultId: string; note?: string; at: number };
export type OrchestrationEvent =
  | { type: "result.recorded"; result: WorkResult; dispatchId: string; projectId: string; runId: string }
  | { type: "result.forwarded"; delivery: ResultDelivery; dispatchId: string; projectId: string; runId: string }
  | { type: "agent.message"; messageId: string; fromAgentId: string; toAgentId: string; deliveryState: string };
export type OrchestrationRequests = {
  "run.status": { params: { id: string }; result: { repositories: RepositoryMembership[]; dispatches: Dispatch[] } };
  "dispatch.request": { params: { id: string; scope: string; role: string; instructions: string;
    project?: string; ref?: string; harness?: string; retryOf?: string }; result: { dispatch: Dispatch } };
  "event.wait": { params: { id: string; after: number; dispatch?: string; waitMs?: number };
    result: { events: TaskEvent[]; lastSeq: number } };
  "result.read": { params: { id: string; run?: string }; result: {
    status: "ready" | "not_ready"; ready: boolean; runState?: string; results: WorkResult[];
  } };
  "result.publish": { params: {
    id: string; run?: string; resultId?: string; result_id?: string; requestId: string; note?: string;
  }; result: { delivery: ResultDelivery } };
  "agent.discover": { params: { id: string }; result: { agents: AgentIdentity[] } };
  "agent.send": { params: {
    id: string; toAgentId: string; kind: MessageKind; body: string; idempotencyKey: string;
    artifactRefs?: string[]; wakeMode?: WakeMode; waitFor?: WaitForState; replyToMessageId?: string;
  }; result: { message: AgentMessageRecord; delivery: DeliveryRecord; wakeDecision: WakeDecision; replayed: boolean } };
  "agent.inbox": { params: { id: string; includeAcknowledged?: boolean; limit?: number };
    result: { entries: Array<{ message: AgentMessageRecord; delivery: DeliveryRecord }> } };
  "agent.ack": { params: { id: string; messageId: string }; result: { delivery: DeliveryRecord } };
};

export type OrchestrationMethod = keyof OrchestrationRequests;
