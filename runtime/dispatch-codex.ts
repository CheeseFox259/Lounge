import { execFile, spawn } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { homedir } from "node:os";
import { join, resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { promisify } from "node:util";
import { CODEX_VERSION, type CodexRunBinding } from "./codex/types.ts";
import { readCodexHistory, verifyCodexHistoryThread } from "./codex/history.ts";
import { codexThreadParams, initializeCodex, verifyCodexThread } from "./codex/thread.ts";
import { CodexRpcError, CodexTransport, record } from "./codex/transport.ts";
import { runCodexTurn } from "./codex/turn.ts";
import type { DispatchBootIdentity } from "./dispatch-protocol.ts";
import { DispatchRunError, type DispatchAdapter } from "./dispatch-service.ts";
import { WorktreeSandbox } from "./dispatch-sandbox.ts";
import { TaskError } from "./task-protocol.ts";

const exec = promisify(execFile);
const probeCodexVersion = () => exec("codex", ["--version"], { timeout: 3_000, maxBuffer: 4096 });

function codexVersionProbeTimedOut(error: unknown): boolean {
  const failure = record(error);
  return failure?.code === null && failure.killed === true && failure.signal === "SIGTERM";
}

const args = [
  "app-server", "--listen", "stdio://", "--enable", "default_mode_request_user_input",
  "-c", "notify=[]", "-c", "web_search=\"disabled\"",
  "-c", "shell_environment_policy.inherit=\"none\"",
  "-c", "shell_environment_policy.set.PATH=\"/usr/bin:/bin\"",
  ...["apps", "plugins", "remote_plugin", "hooks", "multi_agent_v2", "request_permissions_tool",
    "remote_control", "shell_snapshot", "skill_mcp_dependency_install", "daybreak_program_propagation",
    "api_key_cyber_access_programs", "goals"].flatMap((name) => ["--disable", name]),
];

const nativeHome = () => resolve(process.env.CODEX_HOME || resolve(homedir(), ".codex"));
const uuid = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

export async function codexBootIdentity(): Promise<DispatchBootIdentity | undefined> {
  if (process.platform !== "darwin") return;
  try {
    const options = { timeout: 500, maxBuffer: 256 * 1024 };
    const [platform, boot] = await Promise.all([
      exec("/usr/sbin/ioreg", ["-rd1", "-c", "IOPlatformExpertDevice"], options),
      exec("/usr/sbin/sysctl", ["-n", "kern.bootsessionuuid"], options),
    ]);
    const host = platform.stdout.match(/"IOPlatformUUID" = "([^"]+)"/)?.[1];
    const session = boot.stdout.trim();
    if (!host || !uuid.test(host) || !uuid.test(session)) return;
    return { host: createHash("sha256").update(host.toLowerCase()).digest("hex"), session: session.toLowerCase() };
  } catch {
    // Without an identity, only direct evidence can confirm process exit.
  }
}

export type CodexConnectionHook = (connection: {
  transport: CodexTransport;
  binding: CodexRunBinding;
  taskId: string;
  projectId: string;
  dispatchId: string;
  runId: string;
}) => { update(binding: CodexRunBinding): void; stop(): Promise<void> | undefined } | void;

async function cleanBackgroundCommands(transport: CodexTransport, threadId: string): Promise<void> {
  const params = { threadId };
  const timeout = { timeout: 400 };
  const remaining = async () => {
    const page = record(await transport.request("thread/backgroundTerminals/list", { ...params, limit: 1 }, timeout));
    if (!Array.isArray(page?.data) || (page.nextCursor !== null && typeof page.nextCursor !== "string")) {
      throw new Error("Codex returned invalid background terminal evidence");
    }
    return page.data.length > 0 || page.nextCursor !== null;
  };
  try {
    if (!await remaining()) return;
    await transport.request("thread/backgroundTerminals/clean", params, timeout);
    // Clean enqueues a native operation. Wait for the subsequent query to
    // observe it, but do not use an empty list as proof about descendants.
    for (let attempt = 0; attempt < 6 && await remaining(); attempt++) await delay(50);
  } catch {
    // A dead or incompatible native connection does not prove quiescence.
  }
}

export function createCodexDispatch(onConnect: CodexConnectionHook, boot?: DispatchBootIdentity): DispatchAdapter {
  return {
    async validate() {
      try {
        if (process.platform !== "darwin") throw new Error("Unsupported platform");
        const { stdout } = await probeCodexVersion().catch((error: unknown) => {
          if (!codexVersionProbeTimedOut(error)) throw error;
          return probeCodexVersion();
        });
        if (stdout.trim() !== `codex-cli ${CODEX_VERSION}`) throw new Error("Unsupported version");
      } catch (error) {
        if (codexVersionProbeTimedOut(error)) {
          throw new TaskError(3, "Codex version check timed out. Try the dispatch again.");
        }
        throw new TaskError(3, `Managed Codex dispatch requires Codex CLI ${CODEX_VERSION} on macOS`);
      }
    },

    tools(operations) {
      if (!operations.includes("shell")) throw new TaskError(3, "Managed Codex dispatch requires an approved Shell scope");
      return operations.includes("write") ? ["read", "apply_patch", "shell"] : ["read", "shell"];
    },

    async history(dispatch, _directory, signal, cursor) {
      const binding = dispatch.codex;
      if (!binding) return { entries: [], diagnostic: "Codex has no saved thread identity" };
      signal.throwIfAborted();
      const codexHome = nativeHome();
      const child = spawn("codex", args, { cwd: codexHome, env: { ...process.env, CODEX_HOME: codexHome },
        stdio: ["pipe", "pipe", "pipe"] });
      const transport = new CodexTransport(child);
      const abort = () => transport.abort();
      signal.addEventListener("abort", abort, { once: true });
      try {
        if (await initializeCodex(transport, codexHome) !== binding.codexHome) {
          throw new Error("The current Codex Native State differs from the original thread");
        }
        return await readCodexHistory(transport, binding, cursor);
      } finally {
        signal.removeEventListener("abort", abort);
        await transport.dispose();
      }
    },

    async run(dispatch, _directory, observe, signal, continuation) {
      signal.throwIfAborted();
      const cwd = dispatch.target.worktree;
      const write = dispatch.authority.operations.includes("write");
      const runId = dispatch.receipt!.runId!;
      const codexHome = nativeHome();
      const profile = `lounge_${runId.replaceAll("-", "_")}`;
      const connectionId = randomUUID();
      let instructions = dispatch.authority.roleInstructions;
      const guide = dispatch.target.project.guidance;
      if (guide) {
        const guidance = await new WorktreeSandbox(cwd, false, signal).readFile(join(cwd, guide));
        if (guidance.length > 65_536) throw new Error("Registered project guidance exceeds 64 KiB");
        instructions += `\nRegistered project guidance (${guide})\n${guidance.toString("utf8")}`;
      }
      signal.throwIfAborted();
      if (boot) observe({ type: "codex-boot", identity: boot });
      const child = spawn("codex", args, { cwd, env: { ...process.env, CODEX_HOME: codexHome }, stdio: ["pipe", "pipe", "pipe"] });
      const transport = new CodexTransport(child);
      let binding: CodexRunBinding | undefined;
      let started = false;
      let toolProcessesUnconfirmed: boolean | undefined;
      let stopTimeout: NodeJS.Timeout | undefined;
      let interruptDelay: NodeJS.Timeout | undefined;
      let interrupted = false;
      let nativeRequests: ReturnType<CodexConnectionHook>;
      const interrupt = () => {
        if (interrupted || binding?.turnStatus !== "inProgress") return;
        interrupted = true;
        clearTimeout(interruptDelay);
        void transport.request("turn/interrupt", { threadId: binding.threadId, turnId: binding.turnId })
          .catch(() => { if (binding?.turnStatus === "inProgress") transport.abort(); });
      };
      const abort = () => {
        if (!binding?.turnId || binding.turnStatus !== "inProgress") return transport.abort();
        const cancellations = nativeRequests?.stop();
        if (cancellations) {
          void cancellations.then(interrupt);
          interruptDelay = setTimeout(interrupt, 500);
        } else interrupt();
        stopTimeout = setTimeout(() => transport.abort(), 1600);
      };
      signal.addEventListener("abort", abort, { once: true });
      try {
        const observedHome = await initializeCodex(transport, codexHome);
        const config = record(record(await transport.request("config/read", { cwd }))?.config);
        const mcp = Object.values(record(config?.mcp_servers) ?? {});
        if (!config || mcp.some((value) => record(value)?.enabled !== false)) {
          throw new Error("This Codex Native State has enabled MCP servers. Managed dispatch requires a configuration without those servers.");
        }
        const shellEnvironment = record(config.shell_environment_policy);
        if (Object.keys(record(shellEnvironment?.set) ?? {}).some((key) => key !== "PATH")) {
          throw new Error("Managed Codex dispatch requires a shell environment without extra configured variables");
        }
        const start = codexThreadParams(cwd, profile, write, instructions);
        const { ephemeral: _ephemeral, ...configuration } = start;
        const saved = dispatch.codex;
        if (continuation) {
          if (!saved || saved.codexHome !== observedHome || saved.permissionProfile !== profile) {
            throw new Error("Codex Native State or original permission profile changed");
          }
          const history = await readCodexHistory(transport, saved);
          if (history.continueBlocked) throw new Error(history.continueBlocked);
        }
        const response = await (continuation && saved
          ? transport.request("thread/resume", { ...configuration, threadId: saved.threadId, excludeTurns: true,
            model: saved.model, modelProvider: saved.modelProvider })
          : transport.request("thread/start", { ...start, historyMode: "paginated" })).catch((error: unknown) => {
          if (error instanceof CodexRpcError) throw error;
          throw new DispatchRunError("unknown", error instanceof Error ? error.message : "Could not verify the Codex thread");
        });
        binding = verifyCodexThread(response, {
          cwd, profile, write, connectionId, pid: child.pid!, codexHome: observedHome,
        });
        if (continuation && saved) {
          await verifyCodexHistoryThread(response, saved);
          if (binding.model !== saved.model || binding.modelProvider !== saved.modelProvider) {
            throw new Error("Codex resumed with a different model configuration");
          }
        }
        observe({ type: "codex", binding });
        nativeRequests = onConnect?.({ transport, binding, taskId: dispatch.taskId, projectId: dispatch.target.project.id,
          dispatchId: dispatch.id, runId });

        signal.throwIfAborted();
        started = true;
        const turn = await runCodexTurn(transport, binding.threadId, continuation?.clientMessageId ?? runId,
          continuation?.instructions ?? dispatch.instructions, (event) => {
          if (event.type === "output") observe(event);
          else {
            binding = { ...binding!, turnId: event.turnId, turnStatus: event.status };
            observe({ type: "codex", binding });
            nativeRequests?.update(binding);
          }
        });
        clearTimeout(stopTimeout);
        toolProcessesUnconfirmed = turn.toolProcessesUnconfirmed;
        if (toolProcessesUnconfirmed !== false) await cleanBackgroundCommands(transport, binding.threadId);
        if (turn.state !== "completed") {
          throw new DispatchRunError(turn.state, turn.diagnostic ?? `Codex turn ${turn.state}`);
        }
      } finally {
        signal.removeEventListener("abort", abort);
        clearTimeout(interruptDelay);
        clearTimeout(stopTimeout);
        await transport.dispose().catch(() => {
          throw new DispatchRunError("unknown", "Could not verify that Codex App Server exited");
        });
        if (!started || toolProcessesUnconfirmed !== undefined) {
          observe({ type: "stopped", evidence: toolProcessesUnconfirmed ? "tool-processes-unconfirmed" : "confirmed" });
        }
      }
    },
  };
}
