// Adapted from Paseo, Copyright (c) 2025-present Mohamed Boudra.
// SPDX-License-Identifier: Apache-2.0
// Source: packages/server/src/server/agent/providers/codex/app-server-transport.ts
// Commit: 8be985cb27b6a787e2945df1476c0ed2a22b9a02.
// Lounge changes the request IDs, bounded writes, synchronous reply delivery and exit handling.

import type { ChildProcessWithoutNullStreams } from "node:child_process";
import { ProviderLineReader } from "./line-reader.ts";

const MAX_INBOUND = 16 * 1024 * 1024;
const MAX_OUTBOUND = 1024 * 1024;
const DEFAULT_TIMEOUT = 12_000;

export type RpcId = number | string;
type Child = Pick<ChildProcessWithoutNullStreams, "stdin" | "stdout" | "stderr" | "once" | "kill">;
type Frame = Record<string, unknown>;
type ReplyOptions = { timeout?: number; onReply?: (value: unknown) => void };
type Pending = {
  resolve: (value: unknown) => void;
  reject: (error: Error) => void;
  timer: NodeJS.Timeout;
  onReply?: ReplyOptions["onReply"];
};

export function record(value: unknown): Frame | undefined {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Frame : undefined;
}

function isId(value: unknown): value is RpcId {
  return typeof value === "string" || (typeof value === "number" && Number.isSafeInteger(value));
}

export class CodexRpcError extends Error {
  readonly code?: number;

  constructor(method: string, value: unknown) {
    super(`Codex rejected ${method}`);
    const code = record(value)?.code;
    if (typeof code === "number") this.code = code;
  }
}

export class CodexTransport {
  readonly #child: Child;
  readonly #reader: ProviderLineReader;
  readonly #pending = new Map<RpcId, Pending & { method: string }>();
  readonly #markClosed: (error: Error) => void;
  readonly closed: Promise<Error>;
  readonly exited: Promise<void>;
  #failure?: Error;
  #nextId = 1;
  readonly #notifications = new Set<(method: string, params: unknown) => void>();
  #serverRequest?: (method: string, id: RpcId, params: unknown) => void;
  #stop?: Promise<void>;

  constructor(child: Child) {
    this.#child = child;
    const { promise, resolve } = Promise.withResolvers<Error>();
    this.closed = promise;
    this.#markClosed = resolve;
    const exited = Promise.withResolvers<void>();
    this.exited = exited.promise;
    this.#reader = new ProviderLineReader(MAX_INBOUND, (line) => this.#read(line), () => {
      this.#fail(new Error("Codex App Server exceeded the JSONL frame limit"));
    });
    child.stdout.on("data", (chunk: Buffer) => this.#reader.write(chunk));
    child.stderr.resume();
    child.stdin.on("error", () => this.#fail(new Error("Codex App Server stdin disconnected")));
    child.stdout.on("error", () => this.#fail(new Error("Codex App Server stdout disconnected")));
    child.once("error", () => this.#fail(new Error("Could not start Codex App Server")));
    // close waits for queued stdout data, including a final turn/completed frame.
    child.once("close", (code, signal) => {
      exited.resolve();
      this.#fail(new Error(`Codex App Server disconnected (${signal ?? code ?? "unknown"})`), false);
    });
  }

  subscribeNotifications(handler: (method: string, params: unknown) => void): () => void {
    this.#notifications.add(handler);
    return () => { this.#notifications.delete(handler); };
  }

  onServerRequest(handler: ((method: string, id: RpcId, params: unknown) => void) | undefined): void {
    this.#serverRequest = handler;
  }

  request(method: string, params?: unknown, options: ReplyOptions = {}): Promise<unknown> {
    return new Promise((resolve, reject) => {
      if (this.#failure) return reject(this.#failure);
      const id = this.#nextId++;
      const timer = setTimeout(() => {
        this.#pending.delete(id);
        reject(new Error(`Codex request timed out for ${method}`));
      }, options.timeout ?? DEFAULT_TIMEOUT);
      this.#pending.set(id, { method, timer, resolve, reject, onReply: options.onReply });
      try {
        this.#write({ id, method, params });
      } catch (error) {
        this.#pending.delete(id);
        clearTimeout(timer);
        reject(error);
      }
    });
  }

  notify(method: string, params?: unknown): void {
    this.#write({ method, params });
  }

  respond(id: RpcId, result: unknown): void {
    this.#write({ id, result });
  }

  reject(id: RpcId, code: number, message: string): void {
    this.#write({ id, error: { code, message } });
  }

  dispose(): Promise<void> {
    if (this.#stop) return this.#stop;
    this.#stop = (async () => {
      this.#child.stdin.end();
      if (await this.#waitForClose(1_000)) return;
      this.#child.kill("SIGTERM");
      if (await this.#waitForClose(1_000)) return;
      this.#child.kill("SIGKILL");
      if (await this.#waitForClose(1_000)) return;
      throw new Error("Could not confirm Codex App Server exit");
    })();
    return this.#stop;
  }

  // Synchronous termination on daemon abort. Native process trees require
  // separate stop evidence before a later transfer of worktree write access.
  abort(): void {
    this.#child.stdin.end();
    this.#child.kill("SIGTERM");
  }

  #waitForClose(timeout: number): Promise<boolean> {
    return new Promise((resolve) => {
      const timer = setTimeout(() => resolve(false), timeout);
      void this.exited.then(() => {
        clearTimeout(timer);
        resolve(true);
      });
    });
  }

  #write(value: Frame): void {
    const input = this.#child.stdin;
    if (this.#failure || !input.writable || input.destroyed) throw new Error("Codex App Server connection is closed");
    const payload = JSON.stringify(value) + "\n";
    if (input.writableLength + Buffer.byteLength(payload) > MAX_OUTBOUND) {
      throw new Error("Codex App Server request queue exceeded the byte limit");
    }
    input.write(payload);
  }

  #read(line: string): void {
    if (!line.trim()) return;
    try {
      const msg = record(JSON.parse(line));
      if (!msg) throw new Error("Expected object");
      const { id, method, params } = msg;
      if (typeof method === "string") {
        if (id === undefined) {
          for (const handler of this.#notifications) handler(method, params);
        }
        else if (!isId(id)) throw new Error("Invalid server request ID");
        else if (this.#serverRequest) this.#serverRequest(method, id, params);
        else this.reject(id, -32601, "This client has no handler for the Codex request");
        return;
      }
      if (!isId(id) || (("result" in msg) === ("error" in msg))) throw new Error("Invalid RPC response");
      const request = this.#pending.get(id);
      if (!request) return;
      this.#pending.delete(id);
      clearTimeout(request.timer);
      if ("error" in msg) request.reject(new CodexRpcError(request.method, msg.error));
      else {
        try {
          request.onReply?.(msg.result);
          request.resolve(msg.result);
        } catch (error) {
          request.reject(error instanceof Error ? error : new Error("Invalid Codex response"));
        }
      }
    } catch {
      this.#fail(new Error("Invalid JSONL from Codex App Server"));
    }
  }

  #fail(error: Error, terminate = true): void {
    if (this.#failure) return;
    this.#failure = error;
    this.#reader.close();
    for (const request of this.#pending.values()) {
      clearTimeout(request.timer);
      request.reject(error);
    }
    this.#pending.clear();
    this.#notifications.clear();
    this.#serverRequest = undefined;
    this.#markClosed(error);
    if (terminate) this.abort();
  }
}
