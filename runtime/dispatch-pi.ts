import { fork } from "node:child_process";
import { access } from "node:fs/promises";
import { constants } from "node:fs";
import { fileURLToPath } from "node:url";
import { piDispatchHistory } from "./dispatch-pi-history.ts";
import type { DispatchAdapter, DispatchObservation } from "./dispatch-service.ts";
import { TaskError } from "./task-protocol.ts";

export type PiWorkerEvent = Exclude<DispatchObservation, { type: "stopped" }>
  | { type: "done"; diagnostic?: string; shellStarted: boolean };

export const piDispatch: DispatchAdapter = {
  async validate() {
    try {
      if (process.platform !== "darwin") throw new Error("Unsupported platform");
      await access("/usr/bin/sandbox-exec", constants.X_OK);
    } catch {
      throw new TaskError(3, "Managed Pi dispatch requires the macOS filesystem sandbox");
    }
  },

  tools(operations) {
    return ["read", ...(operations.includes("write") ? ["edit", "write"] : []),
      ...(operations.includes("shell") ? ["bash"] : [])];
  },

  history: (dispatch, directory, _signal, cursor) => piDispatchHistory(dispatch, directory, cursor),

  run(dispatch, directory, observe, signal, continuation) {
    signal.throwIfAborted();
    return new Promise((resolve, reject) => {
      // The desktop daemon's process executable is Lounge.app, so its worker needs the Node CLI.
      const child = fork(fileURLToPath(new URL("./dispatch-pi-worker.ts", import.meta.url)), [], {
        execPath: process.env.LOUNGE_RUNTIME_NODE ?? process.execPath,
        cwd: dispatch.target.worktree, stdio: ["ignore", "ignore", "inherit", "ipc"],
      });
      let result: Extract<PiWorkerEvent, { type: "done" }> | undefined;
      let stopTimeout: NodeJS.Timeout | undefined;
      const stop = () => {
        if (child.connected) child.send({ type: "stop" }, () => {});
        stopTimeout = setTimeout(() => child.kill("SIGKILL"), 2500);
      };
      signal.addEventListener("abort", stop, { once: true });
      child.on("message", (event: PiWorkerEvent) => {
        if (event.type === "done") result = event;
        else observe(event);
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
