import { createConnection } from "node:net";
import { TaskError } from "./task-protocol.ts";
import type { Requests } from "./task-protocol.ts";

type Response<T> = { result: T } | { error: { code: number; message: string } };

export function call<K extends keyof Requests>(
  socketPath: string, method: K, params?: Requests[K]["params"],
): Promise<Requests[K]["result"]> {
  return new Promise((resolve, reject) => {
    const socket = createConnection(socketPath);
    const chunks: Buffer[] = [];
    socket.setTimeout(15_000, () => socket.destroy(new Error("Lounge daemon request timed out")));
    socket.once("error", reject);
    socket.once("connect", () => socket.write(JSON.stringify({ method, params }) + "\n"));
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
