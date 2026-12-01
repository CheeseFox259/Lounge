import type { DispatchContinuationReceipt } from "./dispatch-protocol.ts";

export type IntegrationTarget = {
  taskId: string;
  projectId: string;
  repository: string;
  gitDirectory: string;
  ref: string;
  baseCommit: string;
  checks: string[];
};

export type IntegrationSource = {
  resultId: string;
  runId: string;
  dispatchId: string;
  worktree: string;
  commit: string;
};

export type IntegrationCheck = {
  command: string;
  exitCode: number | null;
  output: string;
  diagnostic?: string;
};

export type IntegrationState = "queued" | "checking" | "advancing" | "integrated" | "blocked"
  | "check-failed" | "conflict" | "target-moved" | "interrupted";

export type IntegrationReceipt = {
  sequence: number;
  requestId: string;
  target: IntegrationTarget;
  source: IntegrationSource;
  state: IntegrationState;
  at: number;
  previousCommit?: string | null;
  observedCommit?: string | null;
  candidateCommit?: string;
  conflictTree?: string;
  candidateWorktree?: string;
  sourceCheckWorktree?: string;
  sourceChecks?: IntegrationCheck[];
  candidateChecks?: IntegrationCheck[];
  conflictPaths?: string[];
  repairOf?: number;
  diagnostic?: string;
};

export type IntegrationHead = { projectId: string; commit?: string; diagnostic?: string };

export type IntegrationOverview = {
  ref: string;
  current: IntegrationHead;
  receipts: (Pick<IntegrationReceipt, "sequence" | "state" | "source" | "candidateCommit" | "candidateWorktree"
    | "previousCommit" | "observedCommit" | "conflictPaths" | "repairOf" | "diagnostic">
    & { sourceCheckExits?: (number | null)[]; candidateCheckExits?: (number | null)[] })[];
};

export type IntegrationEvent = {
  type: "integration.updated";
  projectId: string;
  dispatchId: string;
  runId: string;
  requestId: string;
  sequence: number;
  state: IntegrationState;
};

export type IntegrationRequests = {
  "integration.configure": { params: { id: string; project: string; base: string; checks: string[] };
    result: { target: IntegrationTarget } };
  "integration.submit": { params: { id: string; project: string; result: string; requestId: string };
    result: { receipt: IntegrationReceipt } };
  "integration.repair": { params: { id: string; project: string; sequence: number; requestId: string };
    result: { accepted: boolean; receipt: DispatchContinuationReceipt } };
  "integration.list": { params: { id: string; project?: string };
    result: { targets: IntegrationTarget[]; receipts: IntegrationReceipt[]; current: IntegrationHead[] } };
};
