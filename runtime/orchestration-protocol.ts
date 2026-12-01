import type { Dispatch } from "./dispatch-protocol.ts";
import type { RepositoryMembership, TaskEvent } from "./task-protocol.ts";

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
export type WorkResult = {
  id: string;
  taskId: string;
  projectId: string;
  dispatchId: string;
  runId: string;
  continuation?: Dispatch["continuation"];
  outcome: WorkOutcome;
  disposition: "recorded" | "late";
  at: number;
  source: { kind: "managed-adapter" | "daemon-recovery"; harness: string; sessionPath?: string; codex?: Dispatch["codex"] };
  summary: string;
  evidence: WorkEvidence;
};
export type ResultDelivery = { requestId: string; resultId: string; note?: string; at: number };
export type OrchestrationEvent =
  | { type: "result.recorded"; result: WorkResult; dispatchId: string; projectId: string; runId: string }
  | { type: "result.forwarded"; delivery: ResultDelivery; dispatchId: string; projectId: string; runId: string };
export type OrchestrationRequests = {
  "run.status": { params: { id: string }; result: { repositories: RepositoryMembership[]; dispatches: Dispatch[] } };
  "dispatch.request": { params: { id: string; scope: string; role: string; instructions: string;
    project?: string; ref?: string; harness?: string; retryOf?: string }; result: { dispatch: Dispatch } };
  "event.wait": { params: { id: string; after: number; dispatch?: string; waitMs?: number };
    result: { events: TaskEvent[]; lastSeq: number } };
  "result.read": { params: { id: string; run?: string }; result: { results: WorkResult[] } };
  "result.publish": { params: { id: string; run: string; requestId: string; note?: string };
    result: { delivery: ResultDelivery } };
};

export type OrchestrationMethod = keyof OrchestrationRequests;
