export const CODEX_VERSION = "0.172.0";

export const CODEX_APPROVAL_POLICY = { granular: {
  sandbox_approval: true, rules: false, skill_approval: false, request_permissions: false, mcp_elicitations: false,
} } as const;

export type CodexTerminalStatus = "completed" | "failed" | "interrupted";

export type CodexRunBinding = {
  connectionId: string;
  pid: number;
  codexHome: string;
  cliVersion: typeof CODEX_VERSION;
  threadId: string;
  sessionId: string;
  cwd: string;
  runtimeWorkspaceRoots: string[];
  model: string;
  modelProvider: string;
  approvalPolicy: "never" | typeof CODEX_APPROVAL_POLICY;
  permissionProfile: string;
  sandbox: "workspaceWrite" | "readOnly";
  turnId?: string;
  turnStatus?: "inProgress" | CodexTerminalStatus;
  historyPath?: string;
};
