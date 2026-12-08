import { execFile } from "node:child_process";
import { accessSync, constants, statSync } from "node:fs";
import { delimiter, isAbsolute, join } from "node:path";
import { promisify } from "node:util";
import { TaskError } from "../task-protocol.ts";

const exec = promisify(execFile);

export type CodexFeatureState = {
  name: string;
  stage: string;
  enabled: boolean;
};

export type CodexManagedCapabilities = {
  executable: string;
  cliVersion: string;
  versionDiagnostic?: string;
  appServerSupported: boolean;
  disableFlagSupported: boolean;
  enableFlagSupported: boolean;
  configFlagSupported: boolean;
  features: Record<string, CodexFeatureState>;
  disableFeatures: string[];
  enableFeatures: string[];
};

const CODEX_ISOLATION_FEATURES = [
  "multi_agent",
  "multi_agent_v2",
  "collab",
  "agent_message_board",
  "agent_message_board_mcp",
];

const CODEX_MANAGED_DISABLE_FEATURES = [
  "apps",
  "plugins",
  "remote_plugin",
  "hooks",
  "multi_agent",
  "multi_agent_v2",
  "collab",
  "agent_message_board",
  "agent_message_board_mcp",
  "request_permissions_tool",
  "remote_control",
  "shell_snapshot",
  "skill_mcp_dependency_install",
  "daybreak_program_propagation",
  "api_key_cyber_access_programs",
  "goals",
  "browser_use",
  "browser_use_external",
  "browser_use_full_cdp_access",
  "computer_use",
  "in_app_browser",
  "tui_workspace",
  "code_mode",
  "sleep_tool",
];

const CODEX_OPTIONAL_ENABLE_FEATURES = ["default_mode_request_user_input"];

type CacheEntry = {
  stamp: string;
  capabilities: CodexManagedCapabilities;
};

const probeCache = new Map<string, CacheEntry>();

function isProbeTimeout(error: unknown): boolean {
  return typeof error === "object" && error !== null && "killed" in error && error.killed === true;
}

export function extractCodexVersion(raw: string | undefined): string {
  if (!raw) return "unknown";
  const firstLine = raw.trim().split(/\r?\n/, 1)[0]?.trim() ?? "";
  if (!firstLine) return "unknown";
  const prefixed = /^codex-cli\s+(.+)$/i.exec(firstLine);
  if (prefixed?.[1]) return prefixed[1].trim();
  const ua = /\/(\d+\.\d+\.\d+(?:[-+][\w.-]+)?)\b/.exec(firstLine);
  if (ua?.[1]) return ua[1];
  return firstLine;
}

export function parseCodexFeaturesList(output: string): Record<string, CodexFeatureState> {
  const entries: Record<string, CodexFeatureState> = {};
  for (const raw of output.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line) continue;
    const match = /^(\S+)\s+(.+?)\s+(true|false)$/.exec(line);
    if (!match) continue;
    entries[match[1]!] = { name: match[1]!, stage: match[2]!.trim(), enabled: match[3] === "true" };
  }
  return entries;
}

function resolveExecutableOnPath(command: string): string | undefined {
  if (isAbsolute(command) || command.includes("/")) {
    try {
      accessSync(command, constants.X_OK);
      return command;
    } catch {
      return undefined;
    }
  }
  const pathEnv = process.env.PATH ?? "";
  for (const dir of pathEnv.split(delimiter)) {
    if (!dir) continue;
    const candidate = join(dir, command);
    try {
      accessSync(candidate, constants.X_OK);
      return candidate;
    } catch {
      continue;
    }
  }
  return undefined;
}

function binaryStamp(executable: string): string {
  try {
    const info = statSync(executable);
    return `${executable}:${info.mtimeMs}:${info.size}:${process.env.PATH ?? ""}`;
  } catch {
    return `${executable}:unstat:${process.env.PATH ?? ""}`;
  }
}

async function runWithTimeoutRetry(
  executable: string,
  args: string[],
  timeoutMs: number,
): Promise<{ stdout: string; stderr: string }> {
  return exec(executable, args, { timeout: timeoutMs, maxBuffer: 256 * 1024 }).catch((error: unknown) => {
    if (!isProbeTimeout(error)) throw error;
    return exec(executable, args, { timeout: timeoutMs, maxBuffer: 256 * 1024 });
  });
}

export function clearCodexCapabilityCache(): void {
  probeCache.clear();
}

export async function probeCodexManagedCapabilities(): Promise<CodexManagedCapabilities> {
  if (process.platform !== "darwin") {
    throw new TaskError(3, "Managed Codex dispatch currently requires macOS");
  }
  const executable = resolveExecutableOnPath("codex");
  if (!executable) {
    throw new TaskError(3, "Codex CLI (`codex`) was not found on PATH");
  }
  const stamp = binaryStamp(executable);
  const cached = probeCache.get(stamp);
  if (cached && cached.stamp === stamp) return cached.capabilities;

  // 1. Diagnostic-only version probe (never rejects on format or unparsed string; preserves timeout recovery).
  let cliVersion = "unknown";
  let versionDiagnostic: string | undefined;
  try {
    const { stdout, stderr } = await runWithTimeoutRetry(executable, ["--version"], 3_000);
    const extracted = extractCodexVersion(stdout || stderr);
    cliVersion = extracted || "unknown";
  } catch (error) {
    if (isProbeTimeout(error)) {
      throw new TaskError(3, "Codex capability probe timed out on --version. Try the dispatch again.");
    }
    const err = error as NodeJS.ErrnoException;
    if (err?.code === "ENOENT") {
      throw new TaskError(3, "Codex CLI (`codex`) was not found on PATH");
    }
    versionDiagnostic = err?.message ?? "Codex --version exited non-zero";
  }

  // 2. App-server transport capability probe (no version assumptions).
  let appHelpText = "";
  try {
    const { stdout, stderr } = await runWithTimeoutRetry(executable, ["app-server", "--help"], 5_000);
    appHelpText = `${stdout}\n${stderr}`;
  } catch (error) {
    if (isProbeTimeout(error)) {
      throw new TaskError(3, "Codex app-server capability probe timed out. Try the dispatch again.");
    }
    throw new TaskError(3, "Installed Codex CLI does not support the `app-server` subcommand required for managed dispatch");
  }

  const appServerSupported = appHelpText.includes("--listen") || appHelpText.includes("app-server");
  if (!appServerSupported) {
    throw new TaskError(3, "Installed Codex CLI `app-server` did not advertise required stdio transport options");
  }

  const disableFlagSupported = appHelpText.includes("--disable");
  const enableFlagSupported = appHelpText.includes("--enable");
  const configFlagSupported = appHelpText.includes("--config") || appHelpText.includes("-c,");

  if (!configFlagSupported) {
    throw new TaskError(3,
      "Installed Codex CLI `app-server` does not advertise `-c`/`--config` sandbox and environment isolation overrides");
  }

  // 3. Runtime feature discovery for safety/isolation boundary enforcement.
  let features: Record<string, CodexFeatureState> = {};
  try {
    const { stdout } = await exec(executable, ["features", "list"], { timeout: 5_000, maxBuffer: 512 * 1024 });
    features = parseCodexFeaturesList(stdout);
  } catch {
    features = {};
  }

  const hasFeatureCatalog = Object.keys(features).length > 0;
  let disableFeatures: string[];
  let enableFeatures: string[];

  if (hasFeatureCatalog) {
    const activeIsolation = CODEX_ISOLATION_FEATURES.filter((name) => features[name]?.enabled);
    if (activeIsolation.length > 0 && !disableFlagSupported && !configFlagSupported) {
      throw new TaskError(3,
        `Codex CLI enables subagent/multi-agent features (${activeIsolation.join(", ")}) without --disable or -c override support`);
    }
    disableFeatures = disableFlagSupported
      ? CODEX_MANAGED_DISABLE_FEATURES.filter((name) => {
          const entry = features[name];
          return entry !== undefined && entry.stage !== "removed";
        })
      : [];
    enableFeatures = enableFlagSupported
      ? CODEX_OPTIONAL_ENABLE_FEATURES.filter((name) => {
          const entry = features[name];
          return entry !== undefined && entry.stage !== "removed";
        })
      : [];
  } else {
    // Minimal wrapper / pre-feature-list binary: rely on --disable support reported by --help.
    if (!disableFlagSupported && !configFlagSupported) {
      throw new TaskError(3,
        "Codex CLI neither lists feature gates nor supports --disable/-c safety configuration");
    }
    disableFeatures = disableFlagSupported
      ? ["apps", "plugins", "remote_plugin", "hooks", "multi_agent", "multi_agent_v2",
         "request_permissions_tool", "remote_control", "shell_snapshot", "skill_mcp_dependency_install",
         "daybreak_program_propagation", "api_key_cyber_access_programs", "goals"]
      : [];
    enableFeatures = enableFlagSupported ? [...CODEX_OPTIONAL_ENABLE_FEATURES] : [];
  }

  const capabilities: CodexManagedCapabilities = {
    executable,
    cliVersion,
    ...(versionDiagnostic && { versionDiagnostic }),
    appServerSupported,
    disableFlagSupported,
    enableFlagSupported,
    configFlagSupported,
    features,
    disableFeatures,
    enableFeatures,
  };
  probeCache.set(stamp, { stamp, capabilities });
  return capabilities;
}

export function buildCodexAppServerArgs(capabilities: CodexManagedCapabilities): string[] {
  const args: string[] = [
    "app-server",
    "--listen",
    "stdio://",
    ...capabilities.enableFeatures.flatMap((name) => ["--enable", name]),
  ];
  if (capabilities.configFlagSupported) {
    args.push(
      "-c", "notify=[]",
      "-c", "web_search=\"disabled\"",
      "-c", "shell_environment_policy.inherit=\"none\"",
      "-c", "shell_environment_policy.set.PATH=\"/usr/bin:/bin\"",
    );
  }
  for (const name of capabilities.disableFeatures) {
    args.push("--disable", name);
  }
  if (!capabilities.disableFlagSupported && capabilities.configFlagSupported) {
    for (const name of CODEX_ISOLATION_FEATURES) {
      if (capabilities.features[name]?.enabled) {
        args.push("-c", `features.${name}=false`);
      }
    }
  }
  return args;
}
