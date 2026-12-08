import { randomUUID } from "node:crypto";
import { chmodSync } from "node:fs";
import { readFile, realpath } from "node:fs/promises";
import { createServer } from "node:net";
import { isAbsolute, join } from "node:path";
import { codexNativeState, listCodexSessions, readCodexSession } from "./codex/manual-sessions.ts";
import { CodexNativeRequests } from "./codex/native-requests.ts";
import { probeAllHarnesses, probeHarnessCapabilities } from "./adapters/capability-registry.ts";
import { codexBootIdentity, createCodexDispatch } from "./dispatch-codex.ts";
import { piDispatch } from "./dispatch-pi.ts";
import { DispatchService } from "./dispatch-service.ts";
import type { DispatchAuthority, HandoffSummary } from "./dispatch-protocol.ts";
import { IntegrationService } from "./integration-service.ts";
import { DeliveryService } from "./delivery-service.ts";
import { homeCli, homeTools, readHomeFact } from "./home-tools.ts";
import { isOrchestrationMethod, Orchestration } from "./orchestration.ts";
import { orchestrationTools } from "./orchestration-tools.ts";
import { boundDiagnostic } from "./agent-mailbox.ts";
import { emergenceModelTools, type ChecklistItemStatus, type WorkItemStatus } from "./context/emergence-planning.ts";
import { knowledgeModelTools, searchScopedKnowledge, type KnowledgeScope } from "./knowledge-fts.ts";
import type { WorkResult } from "./orchestration-protocol.ts";
import { TaskToolCapabilities } from "./task-tool-capabilities.ts";
import { CodemodeTaskToolExecutor } from "./task-tool-executor.ts";
import { taskToolModelTools } from "./task-tool-model.ts";
import { isTaskToolMethod, TaskToolService } from "./task-tool-service.ts";
import { askReadOnly, compactConversation, replyTo } from "./task-model.ts";
import { loadLoungeSettings, saveLoungeSettings } from "./lounge-settings.ts";
import { LoungeModelsStore, modelSelection } from "./lounge-models.ts";
import { nativeModelCatalog } from "./native-models.ts";
import { loungeSessionLocator, TaskError, taskId } from "./task-protocol.ts";
import type {
  CompactionRecord, CuckooNotice, CuckooPreferences, EphemeralQaTurn, HomeStatus, PendingInput, Project, RepositoryScope,
  ScannedProject, Task, TaskEventData,
} from "./task-protocol.ts";
import { repositoryView, requireCurrentScope } from "./task-repositories.ts";
import { TaskStore } from "./task-store.ts";

const MAX_TEXT_BYTES = 65_536;
const MAX_REQUEST_BYTES = 6 * MAX_TEXT_BYTES + 4096;
const STOP_REASONS = new Set(["turnEnded", "failure", "approval", "question", "rateLimit", "contextExhausted", "unclassified"]);
const SNAPSHOT_REQUESTS = new Set([
  "ping", "capabilities.probe", "task.events.audit", "agent.discover", "agent.inbox",
  "knowledge.search", "knowledge.candidates", "plan.state",
  "projects", "list", "workspace", "show", "events", "repositories", "notices", "cuckoo.indicator",
  "model.list", "model.preset", "model.catalog", "settings.get", "home.status", "home.scan",
  "qa.ask", "qa.poll", "qa.interrupt",
  "codex.sessions", "codex.history", "codex.requests", "dispatch.list", "dispatch.show", "dispatch.history",
  "dispatch.handoff-show", "tool.list", "tool.capabilities", "tool.catalog", "tool.receipt",
  "integration.list", "delivery.list", "run-status", "event-wait", "result-read",
]);

function messageText(text: unknown): string {
  if (typeof text !== "string" || !text.trim() || Buffer.byteLength(text) > MAX_TEXT_BYTES) {
    throw new TaskError(2, "消息必须含有正文且不超过 64 KiB");
  }
  return text;
}

type ActiveReply = {
  assistantId: string;
  controller: AbortController;
  waitingSteering: PendingInput[];
  steer?: (input: PendingInput) => void;
};

type HomeApprovalRecord = { digest: string; state: string; plan: { scope: string } };
type HomeResult = {
  project: Project;
  projects: Project[];
  scopeEvidence: RepositoryScope;
  operations: HomeApprovalRecord[];
  authority: DispatchAuthority;
  summary: HandoffSummary;
  review: import("./dispatch-protocol.ts").TerminalHandoffReview;
  terminal: import("./dispatch-protocol.ts").HandoffTerminal;
  status: HomeStatus;
};
export type DaemonOptions = {
  socketPath: string;
  state: string;
  cli: string;
  home: string;
  source: boolean;
  onStop: () => void;
  desktop?: true;
  snapshotSource?: string;
  onNotice?: (notice: CuckooNotice) => void;
};

export async function startTaskDaemon({ socketPath, state, cli, home, source, onStop, desktop, snapshotSource, onNotice }: DaemonOptions) {
  const recover = snapshotSource === undefined;
  const settingsRoot = snapshotSource ?? state;
  const codexBoot = recover ? await codexBootIdentity() : undefined;
  const models = new LoungeModelsStore(settingsRoot);
  type EphemeralState = { turn: EphemeralQaTurn; controller: AbortController };
  const ephemeralTurns = new Map<string, EphemeralState>();
  let store: TaskStore;
  let dispatches: DispatchService;
  let orchestration: Orchestration;
  let nativeRequests: CodexNativeRequests;
  let integration: IntegrationService;
  let delivery: DeliveryService;
  let taskTools: TaskToolService;
  let stopping = false;
  let closed = false;
  const activeReplies = new Map<string, ActiveReply>();
  const runHome = homeCli({ cli, home, source });
  const homeQuery = async <K extends keyof HomeResult>(fact: K, command: string[], signal?: AbortSignal): Promise<HomeResult[K]> =>
    readHomeFact<HomeResult[K]>(await runHome(command, signal), fact);

  const readProject = (id: string, signal?: AbortSignal) => homeQuery("project", ["project", "show", "--by-id", "--", id], signal);
  const readScope = (projectId: string, id: string, signal?: AbortSignal) => homeQuery("scopeEvidence", [
    "task", "scope-evidence", `--scope=${id}`, "--", projectId,
  ], signal);
  const showRepository = (membership: ReturnType<TaskStore["repository"]>) =>
    repositoryView(membership, readProject, readScope);
  const readRegisteredRepository = async (id: string, project: string) => {
    const repository = await showRepository(store.repository(id, project));
    if (repository.state !== "registered") {
      throw new TaskError(4, repository.diagnostic ?? "Registered repository changed");
    }
    return repository.project;
  };

  const readAuthority = async (scope: string, role: string, project: string, harness: string, task: string) => {
    const authority = await homeQuery("authority", ["task", "dispatch-authority", "--", scope, role, project, harness]);
    const registration = store.repository(task, project).project;
    if (authority.project.path !== registration.path || authority.project.gitRoot !== registration.gitRoot ||
        authority.project.worktree?.commonGitDirectory !== registration.worktree?.commonGitDirectory) {
      throw new TaskError(4, "The registered repository location changed since it joined the task");
    }
    const linked = store.repositoryScope(task, project, scope);
    if (linked) {
      const current = await readScope(project, scope);
      requireCurrentScope(current);
      if (current.recordDigest !== linked.recordDigest) {
        throw new TaskError(4, "The approved scope changed. Review and relink it before dispatching.");
      }
    }
    return authority;
  };

  async function pendingHomeApprovals(id: string): Promise<number> {
    const digests = new Set(store.snapshot(id).homePlans?.map(({ digest }) => digest));
    if (!digests.size) return 0;
    const operations = await homeQuery("operations", ["status", "--operations"]);
    return operations.filter(({ digest, plan, state }) =>
      state === "awaiting" && plan.scope === `home:${home}` && digests.has(digest)).length;
  }

  async function route(request: { method?: unknown; params?: Record<string, unknown>; readOnly?: unknown }) {
    const params = request.params ?? {};
    const readOnlyRequest = !recover || request.readOnly === true;
    if (readOnlyRequest && (typeof request.method !== "string" || !SNAPSHOT_REQUESTS.has(request.method))) {
      throw new TaskError(3, "只读模式仅支持浏览与临时内存问答，不会写入任务库、Home 或代码仓");
    }
    if (stopping && request.method !== "stop") throw new TaskError(3, "Lounge daemon is stopping");
    if (isTaskToolMethod(request.method)) return taskTools.request(taskId(params.id), request.method, params);
    if (isOrchestrationMethod(request.method)) {
      return orchestration.request(taskId(params.id), request.method, params);
    }
    if (typeof request.method === "string" && request.method.startsWith("integration.")) {
      return integration.request(request.method, params);
    }
    if (typeof request.method === "string" && request.method.startsWith("delivery.")) {
      return delivery.request(request.method, params);
    }
    if (typeof request.method === "string" && request.method.startsWith("dispatch.")) {
      return dispatches.request(request.method, params);
    }
    switch (request.method) {
      case "codex.requests":
      case "codex.answer": return nativeRequests.request(request.method, params);
      case "ping": return { pid: process.pid, ...(desktop && { desktop }) };
      case "capabilities.probe": {
        if (typeof params.harness === "string"
            && ["pi", "codex", "claude", "kimi", "antigravity"].includes(params.harness)) {
          const harness = params.harness as "pi" | "codex" | "claude" | "kimi" | "antigravity";
          return { harnesses: { [harness]: await probeHarnessCapabilities(harness) } };
        }
        return { harnesses: await probeAllHarnesses() };
      }
      case "stop": stopping = true; return { stopped: true };
      case "projects": return { projects: await homeQuery("projects", ["project", "list"]) };
      case "settings.get": return { settings: loadLoungeSettings(settingsRoot) };
      case "settings.update": return { settings: saveLoungeSettings(settingsRoot, params) };
      case "home.status": return { status: await homeQuery("status", ["task", "home-status"]) as unknown as HomeStatus };
      case "home.init": {
        const bind = typeof params.bindHome === "string" && params.bindHome.trim() ? ["--bind-home", params.bindHome] : [];
        const result = await runHome(["task", "home-init", ...bind]);
        return {
          status: readHomeFact<HomeStatus>(result, "status"),
          created: readHomeFact<string[]>(result, "created"),
        };
      }
      case "home.scan": {
        if (typeof params.directory !== "string" || !params.directory.trim()) {
          throw new TaskError(2, "请填写要扫描的项目目录路径");
        }
        const result = await runHome(["task", "home-scan", "--directory", params.directory]);
        return {
          directory: readHomeFact<string>(result, "directory"),
          candidates: readHomeFact<ScannedProject[]>(result, "candidates"),
        };
      }
      case "home.project.edit": {
        const action = params.action;
        if (action !== "add" && action !== "update" && action !== "remove") {
          throw new TaskError(2, "不支持的项目编辑动作");
        }
        if (typeof params.project !== "string" || !params.project.trim()) {
          throw new TaskError(2, "请填写项目标识");
        }
        const argv = ["task", `home-project-${action}`];
        for (const [key, flag] of [["path", "--path"], ["name", "--name"], ["category", "--category"],
          ["lifecycle", "--lifecycle"], ["guidance", "--guidance"]] as const) {
          const val = params[key];
          if (action !== "remove" && typeof val === "string" && val.trim()) argv.push(flag, val.trim());
        }
        argv.push("--", params.project.trim());
        const result = await runHome(argv);
        return { action, project: readHomeFact<Record<string, unknown>>(result, "project") };
      }
      case "qa.ask": {
        const text = messageText(params.message);
        const qaId = typeof params.qaId === "string" && params.qaId ? taskId(params.qaId) : randomUUID();
        const history = Array.isArray(params.history)
          ? params.history.filter((row): row is { role: "user" | "assistant"; text: string } =>
              Boolean(row) && (row.role === "user" || row.role === "assistant") && typeof row.text === "string")
          : [];
        const selectedTaskId = typeof params.taskId === "string" && params.taskId ? taskId(params.taskId) : undefined;
        const selectedTask = selectedTaskId ? store.get(selectedTaskId) : undefined;
        const selection = selectedTaskId ? models.selected(store.model(selectedTaskId)) : models.selected();
        const contextHint = selectedTask
          ? `Current task ID: ${selectedTask.id}, project: ${selectedTask.project.id} (${selectedTask.project.path}).`
          : typeof params.project === "string" && params.project
            ? `Focused project ID: ${params.project}.`
            : `Home directory: ${home}.`;
        const controller = new AbortController();
        const turn: EphemeralQaTurn = { qaId, status: "streaming", text: "" };
        const entry: EphemeralState = { turn, controller };
        ephemeralTurns.set(qaId, entry);
        if (ephemeralTurns.size > 32) {
          const oldest = ephemeralTurns.keys().next().value;
          if (oldest && oldest !== qaId) ephemeralTurns.delete(oldest);
        }
        void (async () => {
          try {
            const outcome = await askReadOnly(qaId, history, text, contextHint, models, selection, controller.signal, (delta) => {
              if (!stopping) entry.turn.text += delta;
            });
            entry.turn.model = outcome.model;
            if (outcome.status === "interrupted") {
              entry.turn.status = "interrupted";
            } else {
              entry.turn.status = "complete";
              entry.turn.text = outcome.text;
              entry.turn.usage = outcome.usage;
            }
          } catch (error) {
            entry.turn.status = "failed";
            entry.turn.diagnostic = error instanceof Error ? error.message : "只读问答失败";
          }
        })();
        return { ...turn };
      }
      case "qa.poll": {
        const entry = ephemeralTurns.get(taskId(params.qaId));
        if (!entry) throw new TaskError(3, "未找到该只读问答回合");
        return { ...entry.turn };
      }
      case "qa.interrupt": {
        const entry = ephemeralTurns.get(taskId(params.qaId));
        if (!entry || entry.turn.status !== "streaming") return { requested: false };
        entry.controller.abort();
        return { requested: true };
      }
      case "start": {
        const id = params.id === undefined ? randomUUID() : taskId(params.id);
        if (params.homeOnly === true && params.project === undefined) {
          const project: Project = { id: "__home__", name: "Home", path: home, guidance: null, kind: "home" };
          return { task: store.create(project, id) };
        }
        if (typeof params.project !== "string" || !params.project.trim()) {
          throw new TaskError(2, "Choose a registered project");
        }
        const project = await readProject(params.project);
        if (stopping) throw new TaskError(3, "Lounge daemon is stopping");
        if (project.kind === "missing") throw new TaskError(3, `Registered project is missing: ${project.path}`);
        return { task: store.create(project, id) };
      }
      case "list": return { tasks: store.list() };
      case "workspace": {
        const projects = await homeQuery("projects", ["project", "list"]);
        return { projects, tasks: store.list(), memberships: store.taskMemberships() };
      }
      case "notices": return { notices: store.notices(), preferences: store.cuckooPreferences() };
      case "cuckoo.indicator": {
        const { visible, reducedMotion } = store.cuckooPreferences();
        return { visible, reducedMotion, count: store.notices().length };
      }
      case "cuckoo.preferences": {
        const preferences: Partial<CuckooPreferences> = {};
        for (const key of ["muted", "reducedMotion", "visible"] as const) {
          const value = params[key];
          if (value === undefined) continue;
          if (typeof value !== "boolean") throw new TaskError(2, "无效的 Cuckoo 设置");
          preferences[key] = value;
        }
        return store.cuckooPreferences(preferences);
      }
      case "cuckoo.dismiss": {
        if (typeof params.noticeId !== "string" || !params.noticeId || params.noticeId.length > 512) {
          throw new TaskError(2, "无效的提醒 ID");
        }
        return { dismissed: store.dismissNotice(taskId(params.taskId), params.noticeId) };
      }
      case "model.list": return models.list(params.id === undefined ? undefined : store.model(taskId(params.id)));
      case "model.preset": return models.preset(params.provider);
      case "model.save": return models.save(params);
      case "model.remove": return models.remove(modelSelection(params.model));
      case "model.catalog": {
        const harness = params.harness;
        if (harness === "codex" || (harness === "pi" && params.managed === true)) return dispatches.models(harness);
        if (harness === "pi" || harness === "claude" || harness === "kimi" || harness === "antigravity") return nativeModelCatalog(harness);
        throw new TaskError(2, "未知 CLI");
      }
      case "model.select": {
        const model = modelSelection(params.model);
        if (params.id === undefined) return models.selectDefault(model);
        const id = taskId(params.id);
        const view = models.list(store.model(id));
        if (!view.models.some(({ id }) => id === model)) throw new TaskError(3, "此 Lounge 模型尚未配置");
        store.selectModel(id, model);
        return { ...view, selected: model };
      }
      case "cuckoo.observe": return { accepted: await observeCodexStop(params) };
      case "cuckoo.terminal": {
        const id = taskId(params.id);
        const terminalId = taskId(params.terminal);
        const { reason, cwd } = params;
        if (!/^[0-9a-f]{32}$/.test(terminalId) || (reason !== "approval" && reason !== "question")
          || typeof cwd !== "string" || !isAbsolute(cwd)) return { accepted: false };
        const { project } = store.repository(id, taskId(params.project));
        const binding = await readFile(join(state, "native-terminals", `${terminalId}.json`), "utf8")
          .then((content) => JSON.parse(content), () => undefined);
        if (!binding || binding.home !== home || binding.id !== terminalId || binding.taskId !== id ||
          binding.project !== project.id || binding.cwd !== cwd || binding.harness !== "codex" || !binding.authority) {
          return { accepted: false };
        }
        const notice: CuckooNotice = {
          id: `terminal:${terminalId}:${randomUUID()}`, at: Date.now(), reason,
          locator: { taskId: id, repositoryId: project.id, sessionId: terminalId, terminalId },
          label: `${project.name} · Codex`, projectPath: cwd,
        };
        const accepted = store.recordNotice(notice);
        if (accepted) presentNotice(notice);
        return { accepted };
      }
      case "codex.sessions":
      case "codex.history":
      case "codex.attach": {
        const id = taskId(params.id);
        const repositories = await Promise.all(store.repositories(id).map(showRepository));
        const roots = repositories.flatMap(({ project, state }) => state === "registered" ? [project.path] : []);
        const runs = store.dispatches.list(id);
        const nativeState = await realpath(codexNativeState()).catch(() => undefined);
        const isManaged = (thread: string) => nativeState !== undefined && store.dispatches.ownsCodexThread(nativeState, thread);
        if (request.method === "codex.sessions") return listCodexSessions(roots, runs, isManaged);
        if (typeof params.thread === "string" && !runs.some(({ codex }) => codex?.threadId === params.thread)
            && isManaged(params.thread)) {
          throw new TaskError(4, "This Codex session belongs to another Lounge task");
        }
        const result = await readCodexSession(roots, runs, params.thread, request.method === "codex.attach");
        return request.method === "codex.attach" ? { session: result.session } : result;
      }
      case "repositories": {
        const id = taskId(params.id);
        const memberships = store.repositories(id);
        const [repositories, pendingApprovals] = await Promise.all([
          Promise.all(memberships.map(showRepository)), pendingHomeApprovals(id),
        ]);
        const dispatchesByProject = new Map<string, NonNullable<(typeof repositories)[number]["dispatches"]>>();
        let pendingDispatches = 0;
        for (const dispatch of store.dispatches.list(id)) {
          const { id, harness, state, target, receipt } = dispatch;
          const rows = dispatchesByProject.get(target.project.id) ?? [];
          rows.push({ id, harness, state, worktree: target.worktree, runId: receipt?.runId });
          dispatchesByProject.set(target.project.id, rows);
          if (state === "pending") pendingDispatches++;
        }
        return {
          repositories: await Promise.all(repositories.map(async (repository) => {
            const projectId = repository.project.id;
            const [integrationOverview, deliveryOverview] = await Promise.all([
              integration.overview(id, projectId), delivery.overview(id, projectId),
            ]);
            return { ...repository, dispatches: dispatchesByProject.get(projectId) ?? [],
              integration: integrationOverview, delivery: deliveryOverview };
          })),
          pendingApprovals: pendingApprovals + pendingDispatches + nativeRequests.pending(id),
        };
      }
      case "add-repository": {
        const id = taskId(params.id);
        if (typeof params.project !== "string" || !params.project.trim()) {
          throw new TaskError(2, "Choose a registered project");
        }
        const project = await readProject(params.project);
        if (stopping) throw new TaskError(3, "Lounge daemon is stopping");
        if (project.kind === "missing") throw new TaskError(3, `Registered project is missing: ${project.path}`);
        return { repository: await showRepository(store.addRepository(id, project)) };
      }
      case "link-scope": {
        const id = taskId(params.id);
        if (typeof params.project !== "string" || !params.project.trim() || typeof params.scope !== "string") {
          throw new TaskError(2, "Choose a repository and an approved scope ID");
        }
        const repository = await showRepository(store.repository(id, params.project));
        if (repository.state !== "registered") {
          throw new TaskError(4, repository.diagnostic ?? "The registered repository has changed");
        }
        const scope = await readScope(repository.project.id, params.scope);
        if (stopping) throw new TaskError(3, "Lounge daemon is stopping");
        requireCurrentScope(scope);
        store.linkRepositoryScope(id, scope);
        return { scope };
      }
      case "show": return store.snapshot(taskId(params.id), params.timeline === true);
      case "events": {
        if (typeof params.after !== "number" || !Number.isSafeInteger(params.after) || params.after < 0) {
          throw new TaskError(2, "Event cursor must be a nonnegative safe integer");
        }
        return store.events(taskId(params.id), params.after);
      }
      case "send": {
        const id = taskId(params.id);
        const requestId = taskId(params.requestId);
        const text = messageText(params.message);
        if (!store.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
        const { receipt, accepted, model } = store.accept(id, requestId, text, () => models.selected(store.model(id)));
        if (accepted) {
          void runReply(id, receipt.messageId, receipt.assistantId, text, model);
        }
        return receipt;
      }
      case "turn.interrupt": {
        const id = taskId(params.id);
        const assistantId = taskId(params.assistantId);
        store.mailbox.markStopped(id, true);
        const reply = activeReplies.get(id);
        if (reply?.assistantId !== assistantId) return { requested: false };
        reply.controller.abort();
        return { requested: true };
      }
      case "turn.input": {
        const id = taskId(params.id);
        if (!store.get(id)) throw new TaskError(3, "找不到该 Lounge 任务");
        const assistantId = taskId(params.assistantId);
        const mode = params.mode;
        if (mode !== "next" && mode !== "steer") throw new TaskError(2, "未知的待发消息方式");
        const reply = activeReplies.get(id);
        const active = reply?.assistantId === assistantId && !reply.controller.signal.aborted;
        const { input, accepted } = store.addInput(id, { id: taskId(params.requestId), assistantId,
          text: messageText(params.message), mode, state: "pending", at: Date.now() }, active);
        if (active && accepted && mode === "steer") {
          if (reply.steer) reply.steer(input);
          else reply.waitingSteering.push(input);
        }
        return input;
      }
      case "turn.retrieve": return store.retrieveInput(taskId(params.id), taskId(params.requestId));
      case "task.rename": {
        const id = taskId(params.id);
        const title = typeof params.title === "string" ? params.title : "";
        return { task: store.rename(id, title) };
      }
      case "task.fork": {
        const id = taskId(params.id);
        const newId = params.newId === undefined ? randomUUID() : taskId(params.newId);
        return { task: store.fork(id, newId) };
      }
      case "task.compact": {
        const id = taskId(params.id);
        const instructions = typeof params.instructions === "string" && params.instructions.trim()
          ? params.instructions.trim()
          : undefined;
        const input = store.compactionInput(id);
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 55_000);
        try {
          const outcome = await compactConversation({
            sessionId: id,
            messages: input.messages,
            priorSummary: input.priorSummary,
            instructions,
            registry: models,
            selection: models.selected(store.model(id)),
            signal: controller.signal,
          });
          const compaction: CompactionRecord = {
            id: randomUUID(),
            summary: outcome.summary,
            compactedCount: input.messages.length,
            upToMessageId: input.upToMessageId,
            at: Date.now(),
            model: outcome.model,
            ...(outcome.usage && { usage: outcome.usage }),
          };
          store.recordCompaction(id, compaction);
          return { compaction };
        } finally {
          clearTimeout(timer);
        }
      }
      case "task.auto-approve": {
        const id = taskId(params.id);
        const enabled = Boolean(params.enabled);
        if (enabled) {
          throw new TaskError(4, "根据 ADR-0004，每次新派遣必须人工批准，当前禁止开启自动批准");
        }
        return { task: store.setAutoApproveSandbox(id, false) };
      }
      case "task.wake-policy": {
        const id = taskId(params.id);
        if (!store.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
        if (params.policy !== undefined) {
          if (params.policy !== "queue_only" && params.policy !== "trigger_turn") {
            throw new TaskError(2, "Invalid wake policy; expected queue_only or trigger_turn");
          }
          store.mailbox.setWakePolicy(id, params.policy);
        }
        return store.mailbox.wakePolicy(id);
      }
      case "task.events.audit": {
        const id = taskId(params.id);
        return {
          events: store.auditEvents(id, {
            ...(typeof params.after === "number" && { after: params.after }),
            ...(typeof params.correlationId === "string" && { correlationId: params.correlationId }),
            ...(typeof params.dispatchId === "string" && { dispatchId: params.dispatchId }),
            ...(typeof params.limit === "number" && { limit: params.limit }),
          }),
        };
      }
      case "knowledge.search": {
        const taskKey = typeof params.id === "string" && params.id ? taskId(params.id) : undefined;
        const projects = taskKey
          ? store.repositories(taskKey).map((m) => m.project).filter((p) => p.kind !== "home")
          : [];
        const scope = params.scope === "project" || params.scope === "home" || params.scope === "all"
          ? params.scope
          : taskKey ? "all" : "home";
        return searchScopedKnowledge({
          home,
          state,
          query: typeof params.query === "string" ? params.query : "",
          scope,
          projects,
          ...(typeof params.maxChars === "number" && { maxChars: params.maxChars }),
          ...(typeof params.redact === "boolean" && { redact: params.redact }),
          ...(params.responseFormat === "concise" || params.responseFormat === "detailed"
            ? { responseFormat: params.responseFormat }
            : {}),
        });
      }
      case "knowledge.propose": {
        const id = taskId(params.id);
        if (!store.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
        return {
          candidate: store.candidates.stageCandidate({
            taskId: id,
            targetScope: params.targetScope === "project" ? "project" : "home" as KnowledgeScope,
            ...(typeof params.projectId === "string" && params.projectId ? { projectId: params.projectId } : {}),
            targetPath: typeof params.targetPath === "string" ? params.targetPath : "",
            title: typeof params.title === "string" ? params.title : "",
            summary: typeof params.summary === "string" ? params.summary : "",
            contentMarkdown: typeof params.contentMarkdown === "string" ? params.contentMarkdown : "",
            evidenceRefs: Array.isArray(params.evidenceRefs) ? params.evidenceRefs.map(String) : [],
          }),
        };
      }
      case "knowledge.candidates": {
        const id = taskId(params.id);
        return { candidates: store.candidates.listCandidates(id) };
      }
      case "plan.state": {
        const id = taskId(params.id);
        return { plan: store.planner.getState(id) };
      }
      case "plan.checklist": {
        const id = taskId(params.id);
        if (!store.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
        return {
          plan: store.planner.setChecklist(
            id,
            Array.isArray(params.items)
              ? params.items as { id: string; title: string; status: ChecklistItemStatus; notes?: string }[]
              : [],
            {
              ...(typeof params.summary === "string" && { summary: params.summary }),
              ...(typeof params.expectedRevision === "number" && { expectedRevision: params.expectedRevision }),
            },
          ),
        };
      }
      case "plan.work-items": {
        const id = taskId(params.id);
        if (!store.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
        return {
          plan: store.planner.setWorkItems(
            id,
            Array.isArray(params.items)
              ? params.items as { id: string; title: string; status?: WorkItemStatus; deps?: string[]; ownerAgentId?: string }[]
              : [],
            {
              ...(typeof params.summary === "string" && { summary: params.summary }),
              ...(typeof params.expectedRevision === "number" && { expectedRevision: params.expectedRevision }),
            },
          ),
        };
      }
      case "agent.discover":
      case "agent.send":
      case "agent.inbox":
      case "agent.ack": {
        const id = taskId(params.id);
        const callerId = typeof params.agentId === "string" && params.agentId.trim()
          ? params.agentId.trim() : `coordinator:${id}`;
        return orchestration.request(id, request.method, params, undefined, undefined, undefined, { agentId: callerId });
      }
      default: throw new TaskError(2, "Unknown Lounge daemon request");
    }
  }

  async function observeCodexStop(params: Record<string, unknown>): Promise<boolean> {
    if (!desktop || stopping) return false;
    const thread = taskId(params.thread);
    const { at, cwd, journal, reason } = params;
    if (typeof at !== "number" || !Number.isSafeInteger(at) || at <= 0
        || typeof cwd !== "string" || !isAbsolute(cwd) || typeof journal !== "string" || !isAbsolute(journal)
        || typeof reason !== "string" || !STOP_REASONS.has(reason)) return false;
    const nativeState = await realpath(codexNativeState()).catch(() => undefined);
    if (!nativeState || stopping) return false;
    if (store.dispatches.ownsCodexThread(nativeState, thread)) return false;
    for (const task of store.list()) {
      const registration = store.repositories(task.id).find(({ project }) => project.path === cwd);
      if (!registration) continue;
      const { project, state } = await showRepository(registration);
      if (stopping || store.dispatches.ownsCodexThread(nativeState, thread)) return false;
      if (state !== "registered") continue;
      const observation = await readCodexSession([project.path], [], thread, false, false).catch(() => undefined);
      if (stopping || store.dispatches.ownsCodexThread(nativeState, thread)) return false;
      if (observation?.session.state !== "observed" || !observation.session.openCommand
          || observation.session.journal !== journal) return false;
      const notice: CuckooNotice = {
        id: `codex:${thread}:${at}:${reason}`, at, reason: reason as CuckooNotice["reason"],
        locator: { taskId: task.id, repositoryId: project.id, sessionId: thread, codexThreadId: thread },
        label: `${project.name} · Codex · ${observation.session.label}`, projectPath: cwd,
      };
      if (!store.recordNotice(notice)) return false;
      presentNotice(notice);
      return true;
    }
    return false;
  }

  function settledDispatch(result: WorkResult): void {
    const binding = result.source.codex;
    if (!binding || !binding.turnId || stopping) return;
    const notice: CuckooNotice = {
      id: `codex:${result.runId}:${binding.turnId}`, at: result.at,
      reason: result.outcome === "complete" ? "turnEnded" : "failure",
      locator: { taskId: result.taskId, repositoryId: result.projectId, sessionId: binding.threadId,
        dispatchId: result.dispatchId, runId: result.runId, codexThreadId: binding.threadId },
      label: `${result.projectId} · Codex · ${result.dispatchId}`, projectPath: binding.cwd,
    };
    if (store.recordNotice(notice)) presentNotice(notice);
  }

  async function runReply(id: string, messageId: string, assistantId: string, text: string, selection?: string) {
    const snapshot = store.snapshot(id);
    const controller = new AbortController();
    const reply: ActiveReply = { assistantId, controller, waitingSteering: [] };
    activeReplies.set(id, reply);
    let outcome: Awaited<ReturnType<typeof replyTo>>;
    try {
      outcome = await replyTo(snapshot, messageId, text, (delta) => {
        if (!stopping) store.append(id, { type: "message.delta", messageId: assistantId, delta });
      }, [
        ...homeTools(runHome, home, state, (plan) => {
          if (!stopping) store.append(id, { type: "home.plan.previewed", plan });
        }),
        ...orchestrationTools(orchestration, id),
        ...taskToolModelTools(taskTools, id, assistantId),
        ...knowledgeModelTools({ store, home, state, taskId: id }),
        ...emergenceModelTools(store.planner, id),
      ], models, selection, {
        assistantId,
        signal: controller.signal,
        connectSteering: (send) => {
          reply.steer = send;
          for (const input of reply.waitingSteering.splice(0)) send(input);
        },
        steeringDelivered: (requestId) => { if (!stopping) store.deliverSteering(id, requestId); },
        toolChanged: (tool) => { if (!stopping) store.append(id, { type: "turn.tool", tool }); },
      });
    } catch (error) {
      settleReply(snapshot.task, { type: "message.settled", messageId: assistantId, status: "failed",
        diagnostic: error instanceof Error ? error.message : "Lounge reply failed" });
      return;
    } finally {
      activeReplies.delete(id);
    }
    settleReply(snapshot.task, { type: "message.settled", messageId: assistantId, ...outcome });
    if (outcome.status === "complete" && !stopping) {
      const next = store.pendingInputs(id).find(({ mode, state }) => mode === "next" && state === "pending");
      if (next) {
        const { receipt, accepted, model } = store.accept(id, randomUUID(), next.text,
          () => models.selected(store.model(id)), next.id);
        if (accepted) void runReply(id, receipt.messageId, receipt.assistantId, next.text, model);
      }
    }
  }

  function settleReply(task: Task, event: Extract<TaskEventData, { type: "message.settled" }>) {
    if (stopping) return;
    const { id, project } = task;
    const notice: CuckooNotice = {
      id: event.messageId, at: Date.now(), reason: event.status === "failed" ? "failure" : "turnEnded",
      locator: loungeSessionLocator(task), label: `${project.name} · ${id}`,
      projectPath: project.path,
    };
    store.settle(id, event, notice);
    presentNotice(notice);
  }

  function presentNotice(notice: CuckooNotice): void {
    try {
      onNotice?.(notice);
    } catch (error) {
      console.error("Unable to present Cuckoo notice", error);
    }
  }

  const server = createServer((socket) => {
    const chunks: Buffer[] = [];
    let size = 0;
    socket.setTimeout(15_000, () => socket.destroy());
    socket.on("error", () => socket.destroy());
    socket.on("data", (chunk: Buffer) => {
      size += chunk.length;
      if (size > MAX_REQUEST_BYTES) {
        socket.end(JSON.stringify({ error: { code: 2, message: "Lounge request is too large" } }) + "\n");
        return;
      }
      chunks.push(chunk);
      if (!chunk.includes(10)) return;
      socket.pause();
      void (async () => {
        let response;
        let shouldStop = false;
        let correlationId: string | undefined;
        try {
          const request = JSON.parse(Buffer.concat(chunks).toString("utf8").split("\n", 1)[0]!) as
            Parameters<typeof route>[0] & { correlationId?: unknown };
          correlationId = typeof request.correlationId === "string" && request.correlationId.trim()
            ? request.correlationId.trim()
            : randomUUID();
          if (request.method === "model.catalog") socket.setTimeout(25_000);
          else if (request.method === "task.compact") socket.setTimeout(60_000);
          response = { result: await route(request), correlationId };
          shouldStop = request.method === "stop";
        } catch (error) {
          if (!(error instanceof TaskError || error instanceof SyntaxError)) console.error(error);
          response = { error: { code: error instanceof TaskError ? error.code : error instanceof SyntaxError ? 2 : 1,
            message: boundDiagnostic(error instanceof TaskError ? error.message : "Lounge daemon could not process the request", 2_048),
            ...(correlationId ? { correlationId } : {}) } };
        }
        socket.end(JSON.stringify(response) + "\n", () => {
          if (shouldStop) onStop();
        });
      })();
    });
  });

  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(socketPath, () => {
      try {
        chmodSync(socketPath, 0o600);
        store = new TaskStore(join(state, "tasks.sqlite"), recover);
        if (codexBoot) store.dispatches.confirmRebootedCodex(codexBoot);
        nativeRequests = new CodexNativeRequests(store, presentNotice, recover);
        dispatches = new DispatchService({
          state, store: store.dispatches,
          adapters: new Map([["pi", piDispatch], ["codex", createCodexDispatch(nativeRequests.connect, codexBoot)]]),
          taskTools: () => taskTools,
          onResult: settledDispatch,
          validateHandoff: (path) => homeQuery("summary", ["task", "handoff-summary", "--", path]),
          reviewTerminal: ({ taskId, id, terminalId }, prompt) => homeQuery("review",
            ["task", "terminal-handoff-preview", `--prompt=${prompt}`, "--", taskId, id, terminalId!]),
          launchTerminal: ({ taskId, id, terminalId }) => homeQuery("terminal",
            ["task", "terminal-handoff-launch", "--", taskId, id, terminalId!]),
          repository: (id, project) => {
            const task = store.get(id);
            if (!task) throw new TaskError(3, `Unknown Lounge task: ${id}`);
            return store.repository(id, project ?? task.project.id).project;
          },
          authority: readAuthority,
          shouldAutoApprove: () => false,
          resultRecorded: (id, project) => integration.wake(id, project),
        });
        integration = new IntegrationService({
          state, store, dispatches, readRepository: readRegisteredRepository,
          checkAuthority: async (dispatch) => {
            const { authority, role, target, harness, taskId } = dispatch;
            const current = await readAuthority(authority.scope, role, target.project.id, harness, taskId);
            if (JSON.stringify(current) !== JSON.stringify(authority) ||
                !["write", "shell"].every((operation) => current.operations.includes(operation))) {
              throw new TaskError(4, "Integration requires the current approved dispatch write and Shell authority");
            }
          },
        }, recover);
        delivery = new DeliveryService({ state, store, readRepository: readRegisteredRepository }, recover);
        orchestration = new Orchestration({
          store, dispatches,
          repositories: (id) => Promise.all(store.repositories(id).map(showRepository)),
        });
        const toolCapabilities = new TaskToolCapabilities(store.tools, async (task, projectId, scopeId, signal) => {
          const registration = store.repository(task, projectId).project;
          const linked = store.repositoryScope(task, registration.id, scopeId);
          if (!linked) throw new TaskError(4, "Link the approved scope to this task and repository before granting a capability");
          const [project, scope] = await Promise.all([readProject(registration.id, signal), readScope(registration.id, scopeId, signal)]);
          if (!project.gitRoot || project.path !== registration.path || project.gitRoot !== registration.gitRoot
              || project.worktree?.commonGitDirectory !== registration.worktree?.commonGitDirectory) {
            throw new TaskError(4, "The registered repository location changed since it joined the task");
          }
          requireCurrentScope(scope);
          if (scope.recordDigest !== linked.recordDigest
              || scope.recordDigest !== store.repositoryScope(task, registration.id, scopeId)?.recordDigest) {
            throw new TaskError(4, "The approved scope changed. Review and relink it before using a capability.");
          }
          return { root: project.gitRoot, scope };
        });
        taskTools = new TaskToolService(store, new CodemodeTaskToolExecutor(orchestration, toolCapabilities), toolCapabilities);
        resolve();
      } catch (error) {
        server.close();
        reject(error);
      }
    });
  });

  const close = async () => {
    if (closed) return;
    closed = true;
    stopping = true;
    for (const { controller } of activeReplies.values()) controller.abort();
    orchestration.close();
    nativeRequests.close();
    server.close();
    await taskTools.close();
    await Promise.all([dispatches.close(), integration.close(), delivery.close()]);
    store.close();
  };
  return { close };
}
