import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import { chmodSync } from "node:fs";
import { createServer } from "node:net";
import { join } from "node:path";
import { promisify } from "node:util";
import { replyTo } from "./task-model.ts";
import { TaskError, taskId } from "./task-protocol.ts";
import type { CuckooNotice, Project, RepositoryScope, Task, TaskEventData } from "./task-protocol.ts";
import { repositoryView, requireCurrentScope } from "./task-repositories.ts";
import { TaskStore } from "./task-store.ts";

const exec = promisify(execFile);
const MAX_TEXT_BYTES = 65_536;
const MAX_REQUEST_BYTES = 6 * MAX_TEXT_BYTES + 4096;

type HomeResult = { project: Project; projects: Project[]; scopeEvidence: RepositoryScope };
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
  let store: TaskStore;
  let stopping = false;
  let closed = false;
  async function homeQuery<K extends keyof HomeResult>(
    fact: K, command: string[],
  ): Promise<HomeResult[K]> {
    let output: string;
    try {
      ({ stdout: output } = await exec(cli, ["--home", home, ...(source ? ["--source"] : []), "--json", ...command],
        { timeout: 12_000, maxBuffer: 4 * 1024 * 1024 }));
    } catch (error) {
      const failed = error as { code?: unknown; stdout?: unknown };
      const diagnostics = typeof failed.stdout === "string" && failed.stdout
        ? (JSON.parse(failed.stdout) as { diagnostics?: string[] }).diagnostics
        : undefined;
      const code = typeof failed.code === "number" && failed.code >= 1 && failed.code <= 5 ? failed.code : 3;
      throw new TaskError(code, diagnostics?.[0] ?? "Unable to read the selected Home with lounge project.");
    }
    return (JSON.parse(output) as { facts: HomeResult }).facts[fact];
  }

  const readProject = (id: string) => homeQuery("project", ["project", "show", "--by-id", "--", id]);
  const readScope = (projectId: string, id: string) => homeQuery("scopeEvidence", [
    "task", "scope-evidence", `--scope=${id}`, "--", projectId,
  ]);
  const showRepository = (membership: ReturnType<TaskStore["repository"]>) =>
    repositoryView(membership, readProject, readScope);

  async function route(request: { method?: unknown; params?: Record<string, unknown> }) {
    const params = request.params ?? {};
    if (stopping && request.method !== "stop") throw new TaskError(3, "Lounge daemon is stopping");
    switch (request.method) {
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
      case "repositories": {
        const memberships = store.repositories(taskId(params.id));
        return { repositories: await Promise.all(memberships.map(showRepository)), pendingApprovals: 0 };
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

  async function runReply(id: string, messageId: string, assistantId: string, text: string) {
    const snapshot = store.snapshot(id);
    let answer: string;
    try {
      answer = await replyTo(snapshot, messageId, text, (delta) => {
        if (!stopping) store.append(id, { type: "message.delta", messageId: assistantId, delta });
      });
    } catch (error) {
      settleReply(snapshot.task, { type: "message.settled", messageId: assistantId, status: "failed",
        diagnostic: error instanceof Error ? error.message : "Lounge reply failed" });
      return;
    }
    settleReply(snapshot.task, { type: "message.settled", messageId: assistantId, status: "complete", text: answer });
  }

  function settleReply({ id, project }: Task, event: Extract<TaskEventData, { type: "message.settled" }>) {
    if (stopping) return;
    const notice: CuckooNotice = {
      id: event.messageId, at: Date.now(), reason: event.status === "failed" ? "failure" : "turnEnded",
      locator: { taskId: id, repositoryId: project.id, sessionId: id }, label: `${project.name} · ${id}`,
      projectPath: project.path,
    };
    store.settle(id, event, notice);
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
        resolve();
      } catch (error) {
        server.close();
        reject(error);
      }
    });
  });

  const close = () => {
    if (closed) return;
    closed = true;
    stopping = true;
    store.close();
    server.close();
  };
  return { close };
}
