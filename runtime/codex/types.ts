export const CODEX_VERSION = "0.172.0";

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
  approvalPolicy: "never";
  permissionProfile: string;
  sandbox: "workspaceWrite" | "readOnly";
  turnId?: string;
  turnStatus?: "inProgress" | CodexTerminalStatus;
  historyPath?: string;
};
