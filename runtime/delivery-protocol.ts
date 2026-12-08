import type { IntegrationCheck } from "./integration-protocol.ts";

export type DeliveryTarget = {
  id: string;
  taskId: string;
  projectId: string;
  repository: string;
  gitDirectory: string;
  ref: string;
  authorizedAt: number;
};

export type DeliveryState = "unauthorized" | "checking" | "advancing" | "delivered" | "blocked"
  | "conflict" | "check-failed" | "target-moved" | "interrupted" | "unknown";

export type DeliveryAttempt = {
  previousCommit: string;
  observedCommit?: string | null;
  candidateCommit?: string;
  worktree?: string;
  checks?: IntegrationCheck[];
  conflictTree?: string;
  conflictPaths?: string[];
};

export type DeliveryReceipt = {
  requestId: string;
  taskId: string;
  projectId: string;
  target?: DeliveryTarget;
  authorizationId?: string;
  integrationSequence?: number;
  integrationRef?: string;
  sourceCommit?: string;
  state: DeliveryState;
  attempts: DeliveryAttempt[];
  diagnostic?: string;
  at: number;
};

export type DeliveryOverview = {
  projectId: string;
  target?: DeliveryTarget;
  state: DeliveryState | "waiting";
  diagnostic?: string;
  receipt?: Pick<DeliveryReceipt, "requestId" | "sourceCommit" | "diagnostic" | "state">;
};

export type DeliveryEvent = { type: "delivery.updated"; projectId: string; requestId?: string; state?: DeliveryState };

export type DeliveryRequests = {
  "delivery.authorize": { params: { id: string; project: string; branch: string }; result: { target: DeliveryTarget } };
  "delivery.revoke": { params: { id: string; project: string }; result: { revoked: boolean } };
  "delivery.submit": { params: { id: string; project: string; requestId: string; authorizationId?: string };
    result: { receipt: DeliveryReceipt } };
  "delivery.list": { params: { id: string; project?: string };
    result: { repositories: DeliveryOverview[]; receipts: DeliveryReceipt[] } };
  "delivery.cleanup": { params: { id: string; project?: string; includeAbandoned?: boolean };
    result: { removed: string[]; skipped: string[] } };
};
