import { execFile, spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { homedir } from "node:os";
import { join, resolve } from "node:path";
import { promisify } from "node:util";
import { CODEX_VERSION, type CodexRunBinding } from "./codex/types.ts";
import { readCodexHistory, verifyCodexHistoryThread } from "./codex/history.ts";
import { codexThreadParams, initializeCodex, verifyCodexThread } from "./codex/thread.ts";
import { CodexRpcError, CodexTransport, record } from "./codex/transport.ts";
import { runCodexTurn } from "./codex/turn.ts";
import { DispatchRunError, type DispatchAdapter } from "./dispatch-service.ts";
import { WorktreeSandbox } from "./dispatch-sandbox.ts";
import { TaskError } from "./task-protocol.ts";

const exec = promisify(execFile);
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

export type CodexConnectionHook = (connection: {
  transport: CodexTransport;
  binding: CodexRunBinding;
  taskId: string;
  projectId: string;
  dispatchId: string;
  runId: string;
}) => ((binding: CodexRunBinding) => void) | void;

export function createCodexDispatch(onConnect?: CodexConnectionHook): DispatchAdapter {
  return {
    async validate() {
      try {
        if (process.platform !== "darwin") throw new Error("Unsupported platform");
        const { stdout } = await exec("codex", ["--version"], { timeout: 3_000, maxBuffer: 4096 });
        if (stdout.trim() !== `codex-cli ${CODEX_VERSION}`) throw new Error("Unsupported version");
      } catch {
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
      const child = spawn("codex", args, { cwd, env: { ...process.env, CODEX_HOME: codexHome }, stdio: ["pipe", "pipe", "pipe"] });
      const transport = new CodexTransport(child);
      let binding: CodexRunBinding | undefined;
      let started = false;
      let toolProcessesUnconfirmed: boolean | undefined;
      let stopTimeout: NodeJS.Timeout | undefined;
      const abort = () => {
        if (!binding?.turnId || binding.turnStatus !== "inProgress") return transport.abort();
        void transport.request("turn/interrupt", { threadId: binding.threadId, turnId: binding.turnId })
          .catch(() => transport.abort());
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
        const updateNativeRequests = onConnect?.({ transport, binding, taskId: dispatch.taskId, projectId: dispatch.target.project.id,
          dispatchId: dispatch.id, runId });

        signal.throwIfAborted();
        started = true;
        const turn = await runCodexTurn(transport, binding.threadId, continuation?.clientMessageId ?? runId,
          continuation?.instructions ?? dispatch.instructions, (event) => {
          if (event.type === "output") observe(event);
          else {
            binding = { ...binding!, turnId: event.turnId, turnStatus: event.status };
            observe({ type: "codex", binding });
            updateNativeRequests?.(binding);
          }
        });
        toolProcessesUnconfirmed = turn.toolProcessesUnconfirmed;
        if (turn.state !== "completed") {
          throw new DispatchRunError(turn.state, turn.diagnostic ?? `Codex turn ${turn.state}`);
        }
      } finally {
        signal.removeEventListener("abort", abort);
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
