import { execFile, spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { homedir } from "node:os";
import { join, resolve } from "node:path";
import { promisify } from "node:util";
import { CODEX_VERSION, type CodexRunBinding } from "./codex/types.ts";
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
    "api_key_cyber_access_programs"].flatMap((name) => ["--disable", name]),
];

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

    async run(dispatch, _directory, observe, signal) {
      signal.throwIfAborted();
      const cwd = dispatch.target.worktree;
      const write = dispatch.authority.operations.includes("write");
      const runId = dispatch.receipt!.runId!;
      const codexHome = resolve(process.env.CODEX_HOME || resolve(homedir(), ".codex"));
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
      const abort = () => transport.abort();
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
        const params = codexThreadParams(cwd, profile, write, instructions);
        const response = await transport.request("thread/start", params).catch((error: unknown) => {
          if (error instanceof CodexRpcError) throw error;
          throw new DispatchRunError("unknown", error instanceof Error ? error.message : "Could not verify the Codex thread");
        });
        let binding = verifyCodexThread(response, {
          cwd, profile, write, connectionId, pid: child.pid!, codexHome: observedHome,
        });
        observe({ type: "codex", binding });
        const updateNativeRequests = onConnect?.({ transport, binding, taskId: dispatch.taskId, projectId: dispatch.target.project.id,
          dispatchId: dispatch.id, runId });

        const turn = await runCodexTurn(transport, binding.threadId, runId, dispatch.instructions, (event) => {
          if (event.type === "output") observe(event);
          else {
            binding = { ...binding, turnId: event.turnId, turnStatus: event.status };
            observe({ type: "codex", binding });
            updateNativeRequests?.(binding);
          }
        });
        if (turn.state !== "completed") {
          throw new DispatchRunError(turn.state, turn.diagnostic ?? `Codex turn ${turn.state}`);
        }
      } finally {
        signal.removeEventListener("abort", abort);
        await transport.dispose().catch(() => {
          throw new DispatchRunError("unknown", "Could not verify that Codex App Server exited");
        });
      }
    },
  };
}
