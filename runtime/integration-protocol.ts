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
  diagnostic?: string;
};

export type IntegrationOverview = {
  ref: string;
  receipts: (Pick<IntegrationReceipt, "sequence" | "state" | "source" | "candidateCommit" | "candidateWorktree" | "diagnostic">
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
  "integration.list": { params: { id: string; project?: string };
    result: { targets: IntegrationTarget[]; receipts: IntegrationReceipt[] } };
};
