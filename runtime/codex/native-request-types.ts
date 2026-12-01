import type { RpcId } from "./transport.ts";

export type NativeQuestion = {
  id: string;
  header: string;
  question: string;
  other: boolean;
  secret: boolean;
  options: { label: string; description: string }[];
};

export type NativeAction =
  | { kind: "question"; questions: NativeQuestion[] }
  | { kind: "command" | "file change"; details: string[]; decisions: ("decline" | "cancel")[] };

export type NativeAnswer = { answers: string[] } | { decision: "decline" | "cancel" };

export type NativeRequest = {
  id: string;
  dispatchId: string;
  runId: string;
  connectionId: string;
  threadId: string;
  turnId: string;
  itemId: string;
  requestId: RpcId;
  method: string;
  action: NativeAction;
  state: "pending" | "sent" | "resolved" | "expired";
  decision?: "answered" | "decline" | "cancel";
  diagnostic?: string;
  result?: string;
};

export type NativeRequestEvent = { type: "codex.request.updated"; projectId: string; request: NativeRequest };

export type NativeRequestRequests = {
  "codex.requests": { params: { id: string; dispatch?: string }; result: { requests: NativeRequest[] } };
  "codex.answer": { params: { id: string; dispatch: string; request: string; answer: NativeAnswer };
    result: { request: NativeRequest } };
};
