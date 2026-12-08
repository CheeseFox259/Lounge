import { randomUUID } from "node:crypto";
import { createConnection } from "node:net";
import { TaskError } from "./task-protocol.ts";
import type { Requests } from "./task-protocol.ts";

type Response<T> = { result: T; correlationId?: string } | { error: { code: number; message: string; correlationId?: string } };

let readOnlyRpc = false;

export function setReadOnlyRpc(enabled: boolean): void {
  readOnlyRpc = enabled;
}

export function call<K extends keyof Requests>(
  socketPath: string, method: K, params?: Requests[K]["params"], options?: { correlationId?: string },
): Promise<Requests[K]["result"]> {
  const correlationId = options?.correlationId ?? randomUUID();
  return new Promise((resolve, reject) => {
    const socket = createConnection(socketPath);
    const chunks: Buffer[] = [];
    const timeoutMs = method === "task.compact" ? 60_000 : method === "model.catalog" ? 25_000 : 15_000;
    socket.setTimeout(timeoutMs, () => socket.destroy(new Error("Lounge daemon request timed out")));
    socket.once("error", reject);
    socket.once("connect", () => socket.write(
      JSON.stringify({ method, params, correlationId, ...(readOnlyRpc && { readOnly: true }) }) + "\n",
    ));
    socket.on("data", (chunk: Buffer) => chunks.push(chunk));
    socket.once("end", () => {
      try {
        const response = JSON.parse(Buffer.concat(chunks).toString("utf8")) as Response<Requests[K]["result"]>;
        if ("error" in response) reject(new TaskError(response.error.code, response.error.message));
        else resolve(response.result);
      } catch (error) {
        reject(error);
      }
    });
  });
}
