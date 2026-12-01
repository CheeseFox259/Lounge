import { randomUUID } from "node:crypto";
import { chmodSync } from "node:fs";
import { realpath } from "node:fs/promises";
import { createServer } from "node:net";
import { isAbsolute, join } from "node:path";
import { codexNativeState, listCodexSessions, readCodexSession } from "./codex/manual-sessions.ts";
import { CodexNativeRequests } from "./codex/native-requests.ts";
import { codexBootIdentity, createCodexDispatch } from "./dispatch-codex.ts";
import { piDispatch } from "./dispatch-pi.ts";
import { DispatchService } from "./dispatch-service.ts";
import type { DispatchAuthority, HandoffSummary } from "./dispatch-protocol.ts";
import { IntegrationService } from "./integration-service.ts";
import { DeliveryService } from "./delivery-service.ts";
import { homeCli, homeTools, readHomeFact } from "./home-tools.ts";
import { isOrchestrationMethod, Orchestration } from "./orchestration.ts";
import { orchestrationTools } from "./orchestration-tools.ts";
import type { WorkResult } from "./orchestration-protocol.ts";
import { TaskToolCapabilities } from "./task-tool-capabilities.ts";
import { CodemodeTaskToolExecutor } from "./task-tool-executor.ts";
import { taskToolModelTools } from "./task-tool-model.ts";
import { isTaskToolMethod, TaskToolService } from "./task-tool-service.ts";
import { replyTo } from "./task-model.ts";
import { loungeSessionLocator, TaskError, taskId } from "./task-protocol.ts";
import type { CuckooNotice, Project, RepositoryScope, Task, TaskEventData } from "./task-protocol.ts";
import { repositoryView, requireCurrentScope } from "./task-repositories.ts";
import { TaskStore } from "./task-store.ts";

const MAX_TEXT_BYTES = 65_536;
const MAX_REQUEST_BYTES = 6 * MAX_TEXT_BYTES + 4096;
const STOP_REASONS = new Set(["turnEnded", "failure", "approval", "question", "rateLimit", "contextExhausted", "unclassified"]);

type HomeApprovalRecord = { digest: string; state: string; plan: { scope: string } };
type HomeResult = {
  project: Project;
  projects: Project[];
  scopeEvidence: RepositoryScope;
  operations: HomeApprovalRecord[];
  authority: DispatchAuthority;
  summary: HandoffSummary;
};
export type DaemonOptions = {
  socketPath: string;
  state: string;
  cli: string;
  home: string;
  source: boolean;
  onStop: () => void;
  desktop?: true;
  onNotice?: (notice: CuckooNotice) => void;
};

export async function startTaskDaemon({ socketPath, state, cli, home, source, onStop, desktop, onNotice }: DaemonOptions) {
  const codexBoot = await codexBootIdentity();
  let store: TaskStore;
  let dispatches: DispatchService;
  let orchestration: Orchestration;
  let nativeRequests: CodexNativeRequests;
  let integration: IntegrationService;
  let delivery: DeliveryService;
  let taskTools: TaskToolService;
  let stopping = false;
  let closed = false;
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

  async function route(request: { method?: unknown; params?: Record<string, unknown> }) {
    const params = request.params ?? {};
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
      case "stop": stopping = true; return { stopped: true };
      case "projects": return { projects: await homeQuery("projects", ["project", "list"]) };
      case "start": {
        if (typeof params.project !== "string" || !params.project.trim()) {
          throw new TaskError(2, "Choose a registered project");
        }
        const id = params.id === undefined ? randomUUID() : taskId(params.id);
        const project = await readProject(params.project);
        if (stopping) throw new TaskError(3, "Lounge daemon is stopping");
        if (project.kind === "missing") throw new TaskError(3, `Registered project is missing: ${project.path}`);
        return { task: store.create(project, id) };
      }
      case "list": return { tasks: store.list() };
      case "notices": return { notices: store.notices() };
      case "cuckoo.observe": return { accepted: await observeCodexStop(params) };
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
      case "show": return store.snapshot(taskId(params.id));
      case "events": {
        if (typeof params.after !== "number" || !Number.isSafeInteger(params.after) || params.after < 0) {
          throw new TaskError(2, "Event cursor must be a nonnegative safe integer");
        }
        return store.events(taskId(params.id), params.after);
      }
      case "send": {
        const id = taskId(params.id);
        const requestId = taskId(params.requestId);
        const text = params.message;
        if (typeof text !== "string" || !text.trim() || Buffer.byteLength(text) > MAX_TEXT_BYTES) {
          throw new TaskError(2, "Message must contain text and be at most 64 KiB");
        }
        if (!store.get(id)) throw new TaskError(3, `Unknown Lounge task: ${id}`);
        const { receipt, accepted } = store.accept(id, requestId, text);
        if (accepted) {
          void runReply(id, receipt.messageId, receipt.assistantId, text);
        }
        return receipt;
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

  async function runReply(id: string, messageId: string, assistantId: string, text: string) {
    const snapshot = store.snapshot(id);
    let answer: string;
    try {
      answer = await replyTo(snapshot, messageId, text, (delta) => {
        if (!stopping) store.append(id, { type: "message.delta", messageId: assistantId, delta });
      }, [
        ...homeTools(runHome, home, state, (plan) => {
          if (!stopping) store.append(id, { type: "home.plan.previewed", plan });
        }),
        ...orchestrationTools(orchestration, id),
        ...taskToolModelTools(taskTools, id, assistantId),
      ]);
    } catch (error) {
      settleReply(snapshot.task, { type: "message.settled", messageId: assistantId, status: "failed",
        diagnostic: error instanceof Error ? error.message : "Lounge reply failed" });
      return;
    }
    settleReply(snapshot.task, { type: "message.settled", messageId: assistantId, status: "complete", text: answer });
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
        try {
          const request = JSON.parse(Buffer.concat(chunks).toString("utf8").split("\n", 1)[0]!) as
            Parameters<typeof route>[0];
          response = { result: await route(request) };
          shouldStop = request.method === "stop";
        } catch (error) {
          if (!(error instanceof TaskError || error instanceof SyntaxError)) console.error(error);
          response = { error: { code: error instanceof TaskError ? error.code : error instanceof SyntaxError ? 2 : 1,
            message: error instanceof TaskError ? error.message : "Lounge daemon could not process the request" } };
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
        store = new TaskStore(join(state, "tasks.sqlite"));
        if (codexBoot) store.dispatches.confirmRebootedCodex(codexBoot);
        nativeRequests = new CodexNativeRequests(store);
        dispatches = new DispatchService({
          state, store: store.dispatches,
          adapters: new Map([["pi", piDispatch], ["codex", createCodexDispatch(nativeRequests.connect, codexBoot)]]),
          taskTools: () => taskTools,
          onResult: settledDispatch,
          validateHandoff: (path) => homeQuery("summary", ["task", "handoff-summary", "--", path]),
          repository: (id, project) => {
            const task = store.get(id);
            if (!task) throw new TaskError(3, `Unknown Lounge task: ${id}`);
            return store.repository(id, project ?? task.project.id).project;
          },
          authority: readAuthority,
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
        });
        delivery = new DeliveryService({ state, store, readRepository: readRegisteredRepository });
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
    orchestration.close();
    nativeRequests.close();
    server.close();
    await taskTools.close();
    await Promise.all([dispatches.close(), integration.close(), delivery.close()]);
    store.close();
  };
  return { close };
}
