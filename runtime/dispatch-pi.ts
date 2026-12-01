import { fork } from "node:child_process";
import { access } from "node:fs/promises";
import { constants } from "node:fs";
import { fileURLToPath } from "node:url";
import type { DispatchAdapter, DispatchObservation } from "./dispatch-service.ts";
import { TaskError } from "./task-protocol.ts";

export type PiWorkerEvent = DispatchObservation | { type: "done"; diagnostic?: string };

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

  run(dispatch, directory, observe, signal) {
    signal.throwIfAborted();
    return new Promise((resolve, reject) => {
      // The desktop daemon's process executable is Lounge.app, so its worker needs the Node CLI.
      const child = fork(fileURLToPath(new URL("./dispatch-pi-worker.ts", import.meta.url)), [], {
        execPath: process.env.LOUNGE_RUNTIME_NODE ?? process.execPath,
        cwd: dispatch.target.worktree, stdio: ["ignore", "ignore", "inherit", "ipc"],
      });
      let result: Extract<PiWorkerEvent, { type: "done" }> | undefined;
      const stop = () => { if (child.connected) child.disconnect(); };
      signal.addEventListener("abort", stop, { once: true });
      child.on("message", (event: PiWorkerEvent) => {
        if (event.type === "done") result = event;
        else observe(event);
      });
      child.once("error", (error) => {
        signal.removeEventListener("abort", stop);
        reject(error);
      });
      child.once("exit", (code) => {
        signal.removeEventListener("abort", stop);
        if (code === 0 && result && !result.diagnostic) resolve();
        else reject(new Error(result?.diagnostic ?? "Pi worker stopped without a confirmed result"));
      });
      child.send({ dispatch, directory }, (error) => {
        if (error) {
          child.kill();
          reject(error);
        }
      });
    });
  },
};
