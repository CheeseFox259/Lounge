import type { NativeRequestEvent, NativeRequestRequests } from "./codex/native-request-types.ts";
import type { TaskToolRequests } from "./task-tool-protocol.ts";
import type { Dispatch, DispatchEvent, DispatchRequests } from "./dispatch-protocol.ts";
import type { IntegrationEvent, IntegrationOverview, IntegrationRequests } from "./integration-protocol.ts";
import type { DeliveryEvent, DeliveryOverview, DeliveryRequests } from "./delivery-protocol.ts";

import type { OrchestrationEvent, OrchestrationRequests, ResultDelivery, WorkResult } from "./orchestration-protocol.ts";
import type { CodexSessionRequests } from "./codex/manual-sessions.ts";

export type Project = {
  id: string;
  name: string;
  path: string;
  guidance: string | null;
  gitRoot?: string | null;
  kind?: string;
  worktree?: { path: string; commonGitDirectory: string } | null;
};

export type Task = {
  id: string;
  project: Project;
  createdAt: number;
};

export type SessionLocator = {
  taskId: string; repositoryId: string; sessionId: string;
  dispatchId?: string; runId?: string; codexThreadId?: string;
};

export function loungeSessionLocator(task: Task): SessionLocator {
  return { taskId: task.id, repositoryId: task.project.id, sessionId: task.id };
}
export type CuckooNotice = {
  id: string;
  at: number;
  reason: "turnEnded" | "failure" | "approval" | "question" | "rateLimit" | "contextExhausted" | "unclassified";
  locator: SessionLocator;
  label: string;
  projectPath: string;
};

export type RepositoryScope = {
  id: string;
  projectId: string;
  harness: string;
  role: string;
  operations: string[];
  recordDigest: string;
  state: "current" | "blocked" | "drifted";
  effectiveOperations: string[];
  enforcement: "advisory" | "unknown";
  diagnostic?: string;
};

export type RepositoryMembership = { project: Project; scopes: RepositoryScope[] };
export type RepositoryDispatch = Pick<Dispatch, "id" | "harness" | "state"> & { runId?: string; worktree: string };
export type RepositoryView = RepositoryMembership & {
  dispatches?: RepositoryDispatch[];
  integration?: IntegrationOverview;
  delivery?: DeliveryOverview;
  state: "registered" | "unavailable" | "drifted";
  diagnostic?: string;
};
export type TaskRepositoriesView = { repositories: RepositoryView[]; pendingApprovals: number };

export type MessageStatus = "streaming" | "complete" | "failed" | "interrupted";
export type TaskMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  status: MessageStatus;
  at: number;
  diagnostic?: string;
};

export type HomePlan = { digest: string; command: string };

export type TaskEventData =
  | DispatchEvent
  | OrchestrationEvent
  | NativeRequestEvent
  | IntegrationEvent
  | DeliveryEvent
  | { type: "task.opened" }
  | { type: "repository.added"; projectId: string }
  | { type: "repository.scope-linked"; projectId: string; scopeId: string }
  | { type: "home.plan.previewed"; plan: HomePlan }
  | { type: "message.opened"; message: TaskMessage }
  | { type: "message.delta"; messageId: string; delta: string }
  | { type: "message.settled"; messageId: string; status: Exclude<MessageStatus, "streaming">; text?: string; diagnostic?: string }
  | { type: "cuckoo.notice"; notice: CuckooNotice };

export type TaskEvent = TaskEventData & { seq: number; taskId: string; at: number };
export type TaskSnapshot = {
  task: Task;
  messages: TaskMessage[];
  lastSeq: number;
  homePlans?: HomePlan[];
  results?: WorkResult[];
  resultDeliveries?: ResultDelivery[];
};
export type MessageReceipt = { taskId: string; requestId: string; messageId: string; assistantId: string };

export type Requests = DispatchRequests & OrchestrationRequests & NativeRequestRequests & IntegrationRequests &
  DeliveryRequests & TaskToolRequests & CodexSessionRequests & {
  ping: { params: undefined; result: { pid: number; desktop?: true } };
  stop: { params: undefined; result: { stopped: boolean } };
  projects: { params: undefined; result: { projects: Project[] } };
  start: { params: { project: string; id?: string }; result: { task: Task } };
  list: { params: undefined; result: { tasks: Task[] } };
  notices: { params: undefined; result: { notices: CuckooNotice[] } };
  "cuckoo.observe": { params: {
    thread: string; at: number; cwd: string; journal: string; reason: CuckooNotice["reason"];
  }; result: { accepted: boolean } };
  repositories: { params: { id: string }; result: TaskRepositoriesView };
  "add-repository": { params: { id: string; project: string }; result: { repository: RepositoryView } };
  "link-scope": { params: { id: string; project: string; scope: string }; result: { scope: RepositoryScope } };
  show: { params: { id: string }; result: TaskSnapshot };
  events: { params: { id: string; after: number }; result: { events: TaskEvent[]; lastSeq: number } };
  send: { params: { id: string; message: string; requestId: string }; result: MessageReceipt };
};

export class TaskError extends Error {
  readonly code: number;

  constructor(code: number, message: string) {
    super(message);
    this.code = code;
  }
}

export function taskId(input: unknown): string {
  if (typeof input !== "string" || !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}$/.test(input)) {
    throw new TaskError(2, "Task and request IDs must contain 1–100 letters, digits, underscores or hyphens");
  }
  return input;
}

export function updateMessages(messages: Map<string, TaskMessage>, event: TaskEvent): void {
  if (event.type === "message.opened") {
    messages.set(event.message.id, event.message);
  } else if (event.type === "message.delta" || event.type === "message.settled") {
    const previous = messages.get(event.messageId);
    if (!previous) throw new Error("Message event has no opening event");
    if (event.type === "message.delta") {
      messages.set(event.messageId, { ...previous, text: previous.text + event.delta });
    } else {
      const { status, diagnostic } = event;
      messages.set(event.messageId, { ...previous, text: event.text ?? previous.text, status, diagnostic });
    }
  }
}
