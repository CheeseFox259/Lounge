import { realpath } from "node:fs/promises";
import { isAbsolute } from "node:path";
import { CODEX_APPROVAL_POLICY, extractCodexVersion, type CodexRunBinding } from "./types.ts";
import { record, type CodexTransport } from "./transport.ts";

export async function initializeCodex(transport: CodexTransport, expectedHome: string): Promise<string> {
  const reply = record(await transport.request("initialize", {
    clientInfo: { name: "agent_lounge", title: "Agent Lounge", version: "1.0.0" },
    capabilities: { experimentalApi: true },
  }));
  if (typeof reply?.codexHome !== "string" || !isAbsolute(reply.codexHome) || await realpath(expectedHome) !== reply.codexHome
      || reply.platformOs !== "macos" || typeof reply.userAgent !== "string"
      || !reply.userAgent.trim()) {
    throw new Error("Codex App Server did not confirm the selected Native State and macOS protocol identity");
  }
  transport.notify("initialized");
  return reply.codexHome;
}

export function codexThreadParams(cwd: string, profile: string, write: boolean, instructions: string) {
  return {
    cwd, runtimeWorkspaceRoots: [cwd], approvalPolicy: CODEX_APPROVAL_POLICY, approvalsReviewer: "user",
    permissions: profile, developerInstructions: instructions, ephemeral: false,
    config: {
      permissions: { [profile]: {
        filesystem: { ":root": "deny", ":minimal": "read",
          ":workspace_roots": { ".": write ? "write" : "read", ".git": "deny", ".codex": "deny" },
          ":tmpdir": "deny", ":slash_tmp": "deny",
        },
        network: { enabled: false },
      } },
    },
  };
}

function exactRoot(roots: unknown, cwd: string): boolean {
  return Array.isArray(roots) && roots.length === 1 && roots[0] === cwd;
}

export function verifyCodexThread(
  value: unknown,
  expected: { cwd: string; profile: string; write: boolean; codexHome: string; connectionId: string; pid: number; fallbackCliVersion?: string },
): CodexRunBinding {
  const result = record(value);
  const thread = record(result?.thread);
  const policy = record(result?.sandbox);
  const active = record(result?.activePermissionProfile);
  const approval = record(record(result?.approvalPolicy)?.granular);
  const approvalFlags = Object.entries(CODEX_APPROVAL_POLICY.granular);
  const verifiedApproval = Object.keys(approval ?? {}).length === approvalFlags.length
    && approvalFlags.every(([key, flag]) => approval?.[key] === flag);
  const { cwd, profile, write, connectionId, pid, codexHome } = expected;
  const sandbox = write ? "workspaceWrite" : "readOnly";
  const environment = Array.isArray(thread?.environments) && thread.environments.length === 1 ? record(thread.environments[0]) : undefined;
  if (!result || !thread || !policy || !active || result.cwd !== cwd || thread.cwd !== cwd
      || !exactRoot(result.runtimeWorkspaceRoots, cwd) || environment?.environmentId !== "local"
      || environment.cwd !== cwd || !exactRoot(environment.runtimeWorkspaceRoots, cwd)
      || !verifiedApproval || result.approvalsReviewer !== "user" || active.id !== profile || active.extends !== null
      || policy.type !== sandbox || policy.networkAccess !== false
      || (write && (!Array.isArray(policy.writableRoots) || policy.writableRoots.length !== 0
        || policy.excludeTmpdirEnvVar !== true || policy.excludeSlashTmp !== true))
      || typeof thread.id !== "string" || typeof thread.sessionId !== "string" || !thread.id || !thread.sessionId
      || thread.ephemeral !== false || thread.parentThreadId !== null
      || typeof result.model !== "string" || typeof result.modelProvider !== "string" || !result.model || !result.modelProvider
      || thread.modelProvider !== result.modelProvider) {
    throw new Error("Codex did not confirm the approved worktree, native permissions, and session identity");
  }
  const observedCliVersion = typeof thread.cliVersion === "string" && thread.cliVersion.trim()
    ? thread.cliVersion.trim()
    : (expected.fallbackCliVersion || "unknown");
  return {
    connectionId, pid, codexHome, cliVersion: observedCliVersion, threadId: thread.id, sessionId: thread.sessionId,
    cwd, runtimeWorkspaceRoots: [cwd], model: result.model, modelProvider: result.modelProvider,
    approvalPolicy: CODEX_APPROVAL_POLICY, permissionProfile: profile, sandbox,
    ...(typeof thread.path === "string" && isAbsolute(thread.path) ? { historyPath: thread.path } : {}),
  };
}
