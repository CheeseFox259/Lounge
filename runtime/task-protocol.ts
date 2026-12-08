import type { TimelineRow } from "./task-timeline.ts";
import type { NativeRequestEvent, NativeRequestRequests } from "./codex/native-request-types.ts";
import type { TaskToolRequests } from "./task-tool-protocol.ts";
import type { Dispatch, DispatchEvent, DispatchRequests } from "./dispatch-protocol.ts";
import type { IntegrationEvent, IntegrationOverview, IntegrationRequests } from "./integration-protocol.ts";
import type { DeliveryEvent, DeliveryOverview, DeliveryRequests } from "./delivery-protocol.ts";

import type { OrchestrationEvent, OrchestrationRequests, ResultDelivery, WorkResult } from "./orchestration-protocol.ts";
import type { CodexSessionRequests } from "./codex/manual-sessions.ts";
import type { HarnessCapabilityProfile, HarnessName } from "./adapters/capability-registry.ts";
import type { WakePolicy } from "./agent-mailbox.ts";
import type { ChecklistItemStatus, EmergencePlanState, WorkItemStatus } from "./context/emergence-planning.ts";
import type { ContextBudgetResult, KnowledgeCandidateRecord, KnowledgeScope } from "./knowledge-fts.ts";
import type { AuditEventRow } from "./task-store.ts";
import type { ModelRequests } from "./model-protocol.ts";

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
  title?: string;
  autoApproveSandbox?: boolean;
};

export type UsageStats = {
  input: number;
  output: number;
  cacheRead: number;
  cacheWrite: number;
  totalTokens: number;
  contextWindow?: number;
};

export type LoungeSettings = {
  sidebarWidth: number;
  homePath?: string;
};

export type HomeStatus = {
  home: string;
  exists: boolean;
  hasAgentsMd: boolean;
  hasRepos: boolean;
  hasKnowledge: boolean;
  hasGit: boolean;
  initialized: boolean;
  projectCount: number;
};

export type ScannedProject = {
  id: string;
  name: string;
  path: string;
  guidance: string | null;
};

export type EphemeralQaTurn = {
  qaId: string;
  status: "streaming" | "complete" | "failed" | "interrupted";
  text: string;
  model?: string;
  usage?: UsageStats;
  diagnostic?: string;
};

export type SessionLocator = {
  taskId: string; repositoryId: string; sessionId: string;
  dispatchId?: string; runId?: string; codexThreadId?: string;
  nativeRequestId?: string; terminalId?: string;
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
export type CuckooPreferences = { muted: boolean; reducedMotion: boolean; visible: boolean };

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
export type PendingInput = {
  id: string;
  assistantId: string;
  text: string;
  mode: "steer" | "next";
  state: "pending" | "paused" | "delivered" | "retrieved";
  at: number;
};
export type TaskMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  status: MessageStatus;
  at: number;
  diagnostic?: string;
  model?: string;
  steering?: true;
  usage?: UsageStats;
};
export type TurnTool = {
  assistantId: string;
  id: string;
  name: string;
  at: number;
  target?: string;
  status: "running" | "complete" | "failed" | "interrupted";
  output?: string;
  durationMs?: number;
};

export type CompactionRecord = {
  id: string;
  summary: string;
  compactedCount: number;
  upToMessageId: string;
  at: number;
  model?: string;
  usage?: UsageStats;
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
  | { type: "message.settled"; messageId: string; status: Exclude<MessageStatus, "streaming">; text?: string; diagnostic?: string; usage?: UsageStats }
  | { type: "context.compacted"; compaction: CompactionRecord }
  | { type: "turn.input"; input: PendingInput }
  | { type: "turn.tool"; tool: TurnTool }
  | { type: "cuckoo.notice"; notice: CuckooNotice };

export type TaskEvent = TaskEventData & { seq: number; taskId: string; at: number };
export type TaskSnapshot = {
  task: Task;
  messages: TaskMessage[];
  timeline?: TimelineRow[];
  lastSeq: number;
  homePlans?: HomePlan[];
  compaction?: CompactionRecord;
  pendingInput?: PendingInput[];
  turnTools?: TurnTool[];
  results?: WorkResult[];
  resultDeliveries?: ResultDelivery[];
};
export type MessageReceipt = { taskId: string; requestId: string; messageId: string; assistantId: string };

export type Requests = DispatchRequests & OrchestrationRequests & NativeRequestRequests & IntegrationRequests &
  DeliveryRequests & TaskToolRequests & CodexSessionRequests & ModelRequests & {
  ping: { params: undefined; result: { pid: number; desktop?: true } };
  "capabilities.probe": { params: { harness?: HarnessName } | undefined; result: { harnesses: Partial<Record<HarnessName, HarnessCapabilityProfile>> } };
  "task.wake-policy": { params: { id: string; policy?: WakePolicy }; result: { policy: WakePolicy; stopped: boolean; consecutiveAutoWakes: number; recoveredAfterRestart: boolean } };
  "task.events.audit": { params: { id: string; after?: number; correlationId?: string; dispatchId?: string; limit?: number }; result: { events: AuditEventRow[] } };
  "knowledge.search": { params: { id?: string; query: string; scope?: "project" | "home" | "all"; maxChars?: number; responseFormat?: "concise" | "detailed"; redact?: boolean }; result: ContextBudgetResult };
  "knowledge.propose": { params: { id: string; targetScope: KnowledgeScope; projectId?: string; targetPath: string; title: string; summary: string; contentMarkdown: string; evidenceRefs: string[] }; result: { candidate: KnowledgeCandidateRecord } };
  "knowledge.candidates": { params: { id: string }; result: { candidates: KnowledgeCandidateRecord[] } };
  "plan.state": { params: { id: string }; result: { plan: EmergencePlanState } };
  "plan.checklist": { params: { id: string; items: { id: string; title: string; status: ChecklistItemStatus; notes?: string }[]; summary?: string; expectedRevision?: number }; result: { plan: EmergencePlanState } };
  "plan.work-items": { params: { id: string; items: { id: string; title: string; status?: WorkItemStatus; deps?: string[]; ownerAgentId?: string }[]; summary?: string; expectedRevision?: number }; result: { plan: EmergencePlanState } };
  stop: { params: undefined; result: { stopped: boolean } };
  projects: { params: undefined; result: { projects: Project[] } };
  start: { params: { project?: string; homeOnly?: true; id?: string }; result: { task: Task } };
  "task.rename": { params: { id: string; title: string }; result: { task: Task } };
  "task.compact": { params: { id: string; instructions?: string }; result: { compaction: CompactionRecord } };
  "task.fork": { params: { id: string; newId?: string }; result: { task: Task } };
  "task.auto-approve": { params: { id: string; enabled: boolean }; result: { task: Task } };
  list: { params: undefined; result: { tasks: Task[] } };
  workspace: { params: undefined; result: {
    projects: Project[]; tasks: Task[]; memberships: { taskId: string; projectId: string }[];
  } };
  "settings.get": { params: undefined; result: { settings: LoungeSettings } };
  "settings.update": { params: Partial<LoungeSettings>; result: { settings: LoungeSettings } };
  "home.status": { params: undefined; result: { status: HomeStatus } };
  "home.init": { params: { bindHome?: string } | undefined; result: { status: HomeStatus; created: string[] } };
  "home.scan": { params: { directory: string }; result: { directory: string; candidates: ScannedProject[] } };
  "home.project.edit": { params: {
    action: "add" | "update" | "remove"; project: string; path?: string; name?: string;
    category?: string; lifecycle?: string; guidance?: string;
  }; result: { action: string; project: Record<string, unknown> } };
  "qa.ask": { params: {
    qaId?: string; message: string; taskId?: string; project?: string;
    history?: { role: "user" | "assistant"; text: string }[];
  }; result: EphemeralQaTurn };
  "qa.poll": { params: { qaId: string }; result: EphemeralQaTurn };
  "qa.interrupt": { params: { qaId: string }; result: { requested: boolean } };
  notices: { params: undefined; result: { notices: CuckooNotice[]; preferences: CuckooPreferences } };
  "cuckoo.preferences": { params: Partial<CuckooPreferences>; result: CuckooPreferences };
  "cuckoo.dismiss": { params: { taskId: string; noticeId: string }; result: { dismissed: boolean } };
  "cuckoo.observe": { params: {
    thread: string; at: number; cwd: string; journal: string; reason: CuckooNotice["reason"];
  }; result: { accepted: boolean } };
  repositories: { params: { id: string }; result: TaskRepositoriesView };
  "add-repository": { params: { id: string; project: string }; result: { repository: RepositoryView } };
  "link-scope": { params: { id: string; project: string; scope: string }; result: { scope: RepositoryScope } };
  show: { params: { id: string; timeline?: true }; result: TaskSnapshot };
  events: { params: { id: string; after: number }; result: { events: TaskEvent[]; lastSeq: number } };
  send: { params: { id: string; message: string; requestId: string }; result: MessageReceipt };
  "turn.interrupt": { params: { id: string; assistantId: string }; result: { requested: boolean } };
  "turn.input": { params: { id: string; assistantId: string; requestId: string; message: string; mode: PendingInput["mode"] }; result: PendingInput };
  "turn.retrieve": { params: { id: string; requestId: string }; result: PendingInput };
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
      const { status, diagnostic, usage } = event;
      messages.set(event.messageId, {
        ...previous, text: event.text ?? previous.text, status, diagnostic,
        ...(usage && { usage }),
      });
    }
  }
}
