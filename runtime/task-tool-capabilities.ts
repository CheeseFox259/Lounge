import { createHash, randomUUID } from "node:crypto";
import { lstat, realpath } from "node:fs/promises";
import { isAbsolute, join } from "node:path";
import { obj, str } from "@earendil-works/pi-schema";
import { WorktreeSandbox } from "./dispatch-sandbox.ts";
import { TaskError, taskId } from "./task-protocol.ts";
import type { RepositoryScope } from "./task-protocol.ts";
import type { ToolCapability, ToolCapabilityReceipt, ToolCapabilityTarget, ToolCapabilityView, ToolVersion } from "./task-tool-protocol.ts";
import type { TaskToolStore } from "./task-tool-store.ts";

const MAX_RESULT_BYTES = 16_384;
const MAX_SCRIPT_BYTES = 65_536;
const requirements = { directory: "read", script: "shell", service: "service" } as const;

export const capabilityOperations = [
  { name: "directory_read", kind: "directory", description: "Read one UTF-8 file relative to a directory granted to this revision.",
    inputSchema: obj({ name: str(), path: str() }), outputSchema: obj({ text: str() }) },
  { name: "script_run", kind: "script", description: "Run the exact reviewed project script with no arguments in a read-only sandbox.",
    inputSchema: obj({ name: str() }), outputSchema: obj({ text: str() }) },
  { name: "service_get", kind: "service", description: "Send a GET to the exact service endpoint granted to this revision.",
    inputSchema: obj({ name: str() }), outputSchema: obj({ text: str() }) },
] as const;

type Kind = ToolCapabilityTarget["kind"];
type Authority = { root: string; scope: RepositoryScope };
type ResolveAuthority = (taskId: string, projectId: string, scopeId: string, signal?: AbortSignal) => Promise<Authority>;
type PreparedTarget = { target: ToolCapabilityTarget; script?: string };

export class TaskToolCapabilities {
  readonly #store: TaskToolStore;
  readonly #resolve: ResolveAuthority;

  constructor(store: TaskToolStore, resolveAuthority: ResolveAuthority) {
    this.#store = store;
    this.#resolve = resolveAuthority;
  }

  async grant(version: ToolVersion, params: Record<string, unknown>, signal: AbortSignal): Promise<ToolCapability> {
    const { kind, target } = params;
    if (kind !== "directory" && kind !== "script" && kind !== "service") throw new TaskError(2, "Unknown capability kind");
    if (typeof target !== "string" || !target || Buffer.byteLength(target) > 2048) throw new TaskError(2, "Invalid capability target");
    const projectId = homeIdentifier(params.project);
    const scopeId = homeIdentifier(params.scope);
    const name = taskId(params.name);
    const { root, scope } = await this.#resolve(version.taskId, projectId, scopeId, signal);
    requireOperation(scope, kind);
    const prepared = await prepareTarget(kind, root, target, signal);
    const capability: ToolCapability = {
      taskId: version.taskId, toolId: version.toolId, revision: version.revision,
      id: randomUUID(), name, projectId: scope.projectId, scopeId, scopeDigest: scope.recordDigest,
      target: prepared.target, grantedAt: Date.now(),
    };
    signal.throwIfAborted();
    this.#store.grant(version, capability);
    return capability;
  }

  async views(version: ToolVersion, signal: AbortSignal): Promise<ToolCapabilityView[]> {
    const authorities = new Map<string, Promise<Authority>>();
    return Promise.all(this.#store.capabilities(version).map(async (capability): Promise<ToolCapabilityView> => {
      if (capability.revokedAt) return { capability, state: "revoked" };
      try {
        const key = `${capability.projectId}:${capability.scopeId}`;
        let authority = authorities.get(key);
        if (!authority) {
          authority = this.#resolve(version.taskId, capability.projectId, capability.scopeId, signal);
          authorities.set(key, authority);
        }
        await this.#check(capability, await authority, signal);
        this.#requireLive(version, capability);
        return { capability, state: "available" };
      } catch (error) {
        return { capability, state: "blocked", diagnostic: error instanceof Error ? error.message : "Capability is unavailable" };
      }
    }));
  }

  async run(version: ToolVersion, capability: ToolCapability, kind: Kind, path: unknown, signal: AbortSignal,
    beginEffect: () => void): Promise<string> {
    this.#requireLive(version, capability);
    if (capability.target.kind !== kind) throw new TaskError(4, `Capability ${capability.name} does not authorize ${kind} access`);
    const authority = await this.#resolve(version.taskId, capability.projectId, capability.scopeId, signal);
    const { target, script } = await this.#check(capability, authority, signal);
    const sandbox = (root: string) => new WorktreeSandbox(root, false, signal);
    signal.throwIfAborted();
    this.#requireLive(version, capability);
    switch (target.kind) {
      case "directory": {
        const root = join(authority.root, target.path);
        const content = await sandbox(root).readFile(join(root, relativeTarget(path)));
        if (!sameTarget(target, await prepareTarget(kind, authority.root, target.path, signal))) {
          throw new TaskError(4, `Capability ${capability.name} directory changed while reading`);
        }
        this.#requireLive(version, capability);
        return decode(content, MAX_RESULT_BYTES);
      }
      case "script":
        if (script === undefined) throw new Error("Reviewed script bytes are unavailable");
        return decode(await sandbox(authority.root).runReviewedScript(script), MAX_RESULT_BYTES);
      case "service":
        beginEffect();
        return getService(target.url, signal);
    }
  }

  #requireLive(version: ToolVersion, capability: ToolCapability): void {
    const current = this.#store.capabilities(version).find(({ name }) => name === capability.name);
    if (!current || current.id !== capability.id || current.revokedAt) {
      throw new TaskError(4, `Capability ${capability.name} was revoked or replaced`);
    }
  }

  async #check(capability: ToolCapability, { root, scope }: Authority, signal: AbortSignal): Promise<PreparedTarget> {
    const { target } = capability;
    if (scope.recordDigest !== capability.scopeDigest) throw new TaskError(4, "Capability's approved task scope changed");
    requireOperation(scope, target.kind);
    const checked = await prepareTarget(target.kind, root, target.kind === "service" ? target.url : target.path, signal);
    if (!sameTarget(target, checked)) throw new TaskError(4, `Approved ${target.kind} target changed for ${capability.name}`);
    return checked;
  }
}

export function capabilityReceipt({ id, name, projectId, scopeId, target }: ToolCapability): ToolCapabilityReceipt {
  return { id, name, projectId, scopeId, target };
}

function requireOperation(scope: RepositoryScope, kind: Kind): void {
  const operation = requirements[kind];
  if (scope.state !== "current" || !scope.effectiveOperations.includes("read") || !scope.effectiveOperations.includes(operation)) {
    throw new TaskError(4, `Capability requires current ${operation} permission in the linked device and task scope`);
  }
}

function homeIdentifier(value: unknown): string {
  if (typeof value !== "string" || !/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$/.test(value)) {
    throw new TaskError(2, "Choose the registered project ID and approved scope ID");
  }
  return value;
}

function relativeTarget(value: unknown): string {
  if (typeof value !== "string" || !value || Buffer.byteLength(value) > 2048 || isAbsolute(value)
    || /[\x00-\x1f\x7f\\]/u.test(value) || value.split("/").some((part) => !part || part === "." || part === ".." || part.toLowerCase() === ".git")) {
    throw new TaskError(4, "Path must stay within the approved directory and use plain relative components");
  }
  return value;
}

async function prepareTarget(kind: Kind, root: string, value: string, signal: AbortSignal): Promise<PreparedTarget> {
  if (kind === "service") return { target: { kind, url: exactServiceUrl(value) } };
  if (process.platform !== "darwin") throw new TaskError(4, "Confined task tool filesystem access requires macOS");
  const path = relativeTarget(value);
  const location = join(root, path);
  if (await realpath(location) !== location) throw new TaskError(4, "Symbolic links are outside capability scope");
  if (kind === "directory") {
    const stat = await lstat(location, { bigint: true });
    if (!stat.isDirectory()) throw new TaskError(4, "Approved directory is no longer a directory");
    return { target: { kind, path, device: String(stat.dev), inode: String(stat.ino) } };
  }
  const content = await new WorktreeSandbox(root, false, signal).readFile(location);
  const script = decode(content, MAX_SCRIPT_BYTES);
  return { target: { kind, path, sha256: createHash("sha256").update(content).digest("hex") }, script };
}

function sameTarget(expected: ToolCapabilityTarget, checked: PreparedTarget): boolean {
  return JSON.stringify(expected) === JSON.stringify(checked.target);
}

function decode(content: Buffer, limit: number): string {
  if (content.length > limit) throw new TaskError(4, `Capability text exceeds ${limit} bytes`);
  const text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(content);
  if (text.includes("\0")) throw new TaskError(4, "Capability text contains a NUL byte");
  return text;
}

function exactServiceUrl(value: string): string {
  let url: URL;
  try { url = new URL(value); }
  catch { throw new TaskError(2, "Service target must be an absolute URL"); }
  const loopback = url.hostname === "127.0.0.1" || url.hostname === "[::1]";
  if (url.username || url.password || url.href.includes("#") || url.href.includes("?")
    || (url.protocol !== "https:" && !(url.protocol === "http:" && loopback))) {
    throw new TaskError(4, "Use a fixed HTTPS endpoint or local loopback HTTP endpoint without credentials, query, or fragment");
  }
  return url.href;
}

async function getService(url: string, signal: AbortSignal): Promise<string> {
  const response = await fetch(url, { method: "GET", redirect: "manual", signal: AbortSignal.any([signal, AbortSignal.timeout(5000)]) });
  if (!response.ok) {
    await response.body?.cancel();
    if (response.status >= 300 && response.status < 400) throw new TaskError(4, "Approved service redirected outside the exact endpoint");
    throw new TaskError(4, `Approved service returned HTTP ${response.status}`);
  }
  if (!response.body) return "";
  const reader = response.body.getReader();
  const chunks: Buffer[] = [];
  let length = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return decode(Buffer.concat(chunks, length), MAX_RESULT_BYTES);
      length += value.length;
      if (length > MAX_RESULT_BYTES) throw new TaskError(4, `Service response exceeds ${MAX_RESULT_BYTES} bytes`);
      chunks.push(Buffer.from(value));
    }
  } finally {
    await reader.cancel();
    reader.releaseLock();
  }
}
