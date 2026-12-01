import { spawn } from "node:child_process";
import { lstat, realpath } from "node:fs/promises";
import { dirname, isAbsolute, relative, resolve, sep } from "node:path";
import type { BashOperations, EditOperations, ReadOperations, WriteOperations } from "@earendil-works/pi-coding-agent";

const sandbox = "/usr/bin/sandbox-exec";
const shell = "/bin/bash";
const shellFlags = ["--noprofile", "--norc", "-c"];
const pathFilter = (path: string) => `(subpath ${JSON.stringify(path)})`;

function profile(worktree: string, writable: boolean, processes: boolean): string {
  const directory = pathFilter(worktree);
  const ancestors: string[] = [];
  for (let parent = dirname(worktree); parent !== "/"; parent = dirname(parent)) {
    ancestors.push(`(literal ${JSON.stringify(parent)})`);
  }
  return [
    "(version 1)", "(deny default)",
    `(allow process-exec sysctl-read ${processes ? "process-fork" : ""})`,
    ancestors.length ? `(allow file-read-metadata ${ancestors.join(" ")})` : "",
    '(allow file-read* (literal "/") (subpath "/System/Library") (subpath "/Library/Apple/System")',
    ' (subpath "/usr/lib") (subpath "/usr/bin") (subpath "/bin") (literal "/dev/null") (literal "/dev/urandom")',
    ` (literal "/private/etc/localtime") ${directory})`,
    writable ? `(allow file-write* ${directory} (literal "/dev/null"))` : "",
    "(deny file-link)",
    '(deny file-read* file-write* (regex #"(^|/)\\.[gG][iI][tT](/|$)"))',
  ].join(" ");
}

type ProcessOptions = { signal?: AbortSignal; timeout: number; input?: string; onData: (data: Buffer) => void;
  onErrorData?: (data: Buffer) => void };
type ProcessResult = { exitCode: number | null };

export class WorktreeSandbox {
  readonly #worktree: string;
  readonly #writable: boolean;
  readonly #signal: AbortSignal;
  readonly #shellProfile: string;
  readonly #toolProfile: string;

  constructor(worktree: string, writable: boolean, signal: AbortSignal) {
    this.#worktree = worktree;
    this.#writable = writable;
    this.#signal = signal;
    this.#shellProfile = profile(worktree, writable, true);
    this.#toolProfile = profile(worktree, writable, false);
  }

  readonly read: ReadOperations = {
    readFile: (path) => this.readFile(path),
    access: async (path) => { await this.#filePath(path, false); },
    detectImageMimeType: async () => null,
  };

  readonly write: WriteOperations = {
    writeFile: async (path, content) => {
      await this.#filePath(path, true);
      if (Buffer.byteLength(content) > 2 * 1024 * 1024) throw new Error("File write exceeds 2 MiB");
      await this.#tool([shell, ...shellFlags, 'exec /bin/cat > "$1"', "lounge-write", path], content);
    },
    mkdir: async (path) => {
      await this.#inside(path, true);
      await this.#tool(["/bin/mkdir", "-p", path]);
    },
  };

  readonly edit: EditOperations = { ...this.read, writeFile: this.write.writeFile };

  readonly bash: BashOperations = {
    exec: (command, _cwd, options) => this.#process(this.#shellProfile,
      [shell, ...shellFlags, command], { ...options, timeout: Math.max(1, Math.min(options.timeout || 60, 120)) }),
  };

  async readFile(path: string): Promise<Buffer> {
    await this.#filePath(path, false);
    return this.#tool(["/bin/cat", path]);
  }

  runReviewedScript(source: string): Promise<Buffer> {
    if (this.#writable) throw new Error("Reviewed scripts require a read-only sandbox");
    return this.#tool([shell, "--noprofile", "--norc", "-s"], source);
  }

  async #inside(path: string, missing: boolean): Promise<void> {
    const suffix = relative(this.#worktree, path);
    if (!isAbsolute(path) || suffix === ".." || suffix.startsWith(`..${sep}`) || isAbsolute(suffix)
        || suffix.split(sep).some((part) => part.toLowerCase() === ".git")) {
      throw new Error("Path is outside the approved worktree");
    }
    try {
      if (resolve(path) !== await realpath(path)) throw new Error("Symbolic links are outside managed file tool scope");
    } catch (error) {
      if (!missing || (error as NodeJS.ErrnoException).code !== "ENOENT" || path === this.#worktree) throw error;
      const info = await lstat(path).catch((failure: NodeJS.ErrnoException) => {
        if (failure.code !== "ENOENT") throw failure;
      });
      if (info) throw new Error("Symbolic links are outside managed file tool scope");
      await this.#inside(dirname(path), true);
    }
  }

  async #filePath(path: string, writing: boolean): Promise<void> {
    if (writing && !this.#writable) throw new Error("Worktree write is not approved");
    await this.#inside(path, writing);
    const info = await lstat(path).catch((error: NodeJS.ErrnoException) => {
      if (!writing || error.code !== "ENOENT") throw error;
    });
    if (info && (!info.isFile() || info.nlink !== 1)) throw new Error("Only regular, singly linked worktree files are allowed");
  }

  async #tool(args: string[], input?: string): Promise<Buffer> {
    const chunks: Buffer[] = [];
    const errors: Buffer[] = [];
    const limit = new AbortController();
    let total = 0;
    const collect = (destination: Buffer[]) => (data: Buffer) => {
      total += data.length;
      if (total > 2 * 1024 * 1024) limit.abort(new Error("Confined tool output exceeds 2 MiB"));
      else destination.push(data);
    };
    const result = await this.#process(this.#toolProfile, args, {
      timeout: 10, input, signal: limit.signal, onData: collect(chunks), onErrorData: collect(errors),
    });
    if (result.exitCode !== 0) {
      const message = Buffer.concat(errors.length ? errors : chunks).toString().trim().slice(0, 1000);
      throw new Error(message || "Confined command failed");
    }
    return Buffer.concat(chunks);
  }

  #process(policy: string, args: string[], options: ProcessOptions): Promise<ProcessResult> {
    const signals = [this.#signal, AbortSignal.timeout(options.timeout * 1000)];
    if (options.signal) signals.push(options.signal);
    const signal = AbortSignal.any(signals);
    return new Promise((resolve, reject) => {
      signal.throwIfAborted();
      const child = spawn(sandbox, ["-p", policy, ...args], {
        cwd: this.#worktree, detached: true, stdio: [options.input === undefined ? "ignore" : "pipe", "pipe", "pipe"],
        env: { PATH: "/usr/bin:/bin", HOME: this.#worktree, TMPDIR: this.#worktree, LANG: "C" },
      });
      const terminate = () => {
        if (child.pid === undefined) return;
        try {
          process.kill(-child.pid, "SIGKILL");
        } catch (error) {
          if ((error as NodeJS.ErrnoException).code !== "ESRCH") throw error;
        }
      };
      let size = 0;
      const forward = (receive: (data: Buffer) => void) => (data: Buffer) => {
        size += data.length;
        if (size > 4 * 1024 * 1024) terminate();
        else receive(data);
      };
      signal.addEventListener("abort", terminate, { once: true });
      child.stdout?.on("data", forward(options.onData));
      child.stderr?.on("data", forward(options.onErrorData ?? options.onData));
      child.stdin?.on("error", () => {});
      child.stdin?.end(options.input);
      child.once("error", reject);
      child.once("exit", terminate);
      child.once("close", (exitCode) => {
        signal.removeEventListener("abort", terminate);
        if (signal.aborted) reject(signal.reason);
        else if (size > 4 * 1024 * 1024) reject(new Error("Confined command exceeded the output limit"));
        else resolve({ exitCode });
      });
    });
  }
}
