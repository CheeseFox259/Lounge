import { fork } from "node:child_process";
import { access } from "node:fs/promises";
import { constants } from "node:fs";
import { fileURLToPath } from "node:url";
import { inspectProcessIdentity, verifyOwnedProcess } from "./adapters/process-tree.ts";
import { piDispatchHistory } from "./dispatch-pi-history.ts";
import type { DispatchAdapter, DispatchObservation } from "./dispatch-service.ts";
import { TaskError } from "./task-protocol.ts";
import type { ToolInvocation } from "./task-tool-protocol.ts";
import { listPiModels, piModelRevision, resolvePiModel } from "./pi-models.ts";

export type PiWorkerEvent = Exclude<DispatchObservation, { type: "stopped" }>
  | { type: "done"; diagnostic?: string; shellStarted: boolean }
  | { type: "task-tool"; requestId: string; name: string; callId: string; input: unknown };
export type PiWorkerReply = { type: "task-tool-result"; requestId: string } &
  ({ invocation: ToolInvocation } | { error: string });

export const piDispatch: DispatchAdapter = {
  async validate() {
    try {
      if (process.platform !== "darwin") throw new Error("Unsupported platform");
      await access("/usr/bin/sandbox-exec", constants.X_OK);
    } catch {
      throw new TaskError(3, "Managed Pi dispatch requires the macOS filesystem sandbox");
    }
  },
  models: listPiModels,
  async modelRevision(model) {
    return piModelRevision((await resolvePiModel(model, true)).model);
  },

  tools(operations) {
    return ["read", ...(operations.includes("write") ? ["edit", "write"] : []),
      ...(operations.includes("shell") ? ["bash"] : [])];
  },

  history: (dispatch, directory, _signal, cursor) => piDispatchHistory(dispatch, directory, cursor),

  run(dispatch, directory, observe, signal, continuation, invokeTool) {
    signal.throwIfAborted();
    if (dispatch.toolRevisions?.length && !invokeTool) {
      throw new Error("The approved Pi task tools have no invocation handler");
    }
    return new Promise((resolve, reject) => {
      // The desktop daemon's process executable is Lounge.app, so its worker needs the Node CLI.
      const child = fork(fileURLToPath(new URL("./dispatch-pi-worker.ts", import.meta.url)), [], {
        execPath: process.env.LOUNGE_RUNTIME_NODE ?? process.execPath,
        cwd: dispatch.target.worktree, stdio: ["ignore", "ignore", "inherit", "ipc"],
      });
      const childIdentity = child.pid ? inspectProcessIdentity(child.pid) : undefined;
      let result: Extract<PiWorkerEvent, { type: "done" }> | undefined;
      let stopTimeout: NodeJS.Timeout | undefined;
      const stop = () => {
        if (child.connected) child.send({ type: "stop" }, () => {});
        stopTimeout = setTimeout(() => {
          void (async () => {
            const identity = await childIdentity;
            if (!identity || (await verifyOwnedProcess(identity)).sameProcess) {
              child.kill("SIGKILL");
            }
          })();
        }, 2500);
      };
      signal.addEventListener("abort", stop, { once: true });
      child.on("message", (event: PiWorkerEvent) => {
        if (event.type === "done") result = event;
        else if (event.type === "task-tool") {
          const { requestId, name, callId, input } = event;
          const send = (reply: PiWorkerReply) => {
            if (child.connected) child.send(reply, () => {});
          };
          const rejection = (error: unknown) => send({ type: "task-tool-result", requestId,
            error: error instanceof Error ? error.message.slice(0, 1_000) : "Task tool invocation failed" });
          if (!invokeTool) rejection(new Error("This dispatch has no approved task tools"));
          else void invokeTool(name, callId, input).then((invocation) => send({ type: "task-tool-result", requestId, invocation }), rejection);
        } else observe(event);
      });
      child.once("error", (error) => {
        clearTimeout(stopTimeout);
        signal.removeEventListener("abort", stop);
        reject(error);
      });
      child.once("close", (code) => {
        clearTimeout(stopTimeout);
        signal.removeEventListener("abort", stop);
        if (result) {
          observe({ type: "stopped", evidence: result?.shellStarted ? "tool-processes-unconfirmed" : "confirmed" });
        }
        if (code === 0 && result && !result.diagnostic) resolve();
        else reject(new Error(result?.diagnostic ?? "Pi worker stopped without a confirmed result"));
      });
      child.send({ dispatch, directory, continuation }, (error) => {
        if (error) {
          child.kill();
          reject(error);
        }
      });
    });
  },
};
