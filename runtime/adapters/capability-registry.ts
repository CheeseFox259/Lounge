import { execFile } from "node:child_process";
import { accessSync, constants, statSync } from "node:fs";
import { delimiter, isAbsolute, join } from "node:path";
import { promisify } from "node:util";
import { probeCodexManagedCapabilities } from "./cli-capability-probe.ts";

const exec = promisify(execFile);

export type HarnessName = "pi" | "codex" | "claude" | "kimi" | "antigravity";

export type HarnessCapabilityProfile = {
  harness: HarnessName;
  available: boolean;
  executable?: string;
  cliVersion: string;
  versionDiagnostic?: string;
  probedAt: number;
  protocols: {
    managedAppServer: boolean;
    nativeJsonStream: boolean;
    rpc: boolean;
  };
  sandbox: {
    supported: boolean;
    mode: "seatbelt" | "workspace-write" | "plan" | "advisory" | "unknown";
    enforcement: "enforced" | "advisory" | "unsupported";
  };
  features: {
    skillsMountable: boolean;
    dynamicMessagingTools: boolean;
    multiAgentDisabled?: boolean;
  };
  diagnostics: string[];
};

const HARNESS_COMMANDS: Record<HarnessName, string> = {
  pi: "pi",
  codex: "codex",
  claude: "claude",
  kimi: "kimi",
  antigravity: "agy",
};

type CachedProfile = { stamp: string; profile: HarnessCapabilityProfile };
const registryCache = new Map<string, CachedProfile>();

function findExecutable(command: string, pathEnv = process.env.PATH ?? ""): string | undefined {
  if (isAbsolute(command) || command.includes("/")) {
    try {
      accessSync(command, constants.X_OK);
      return command;
    } catch {
      return undefined;
    }
  }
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

function statStamp(harness: HarnessName, executable: string | undefined, pathEnv: string): string {
  if (!executable) return `${harness}:missing:${pathEnv}`;
  try {
    const info = statSync(executable);
    return `${harness}:${executable}:${info.mtimeMs}:${info.size}:${pathEnv}`;
  } catch {
    return `${harness}:${executable}:unstat:${pathEnv}`;
  }
}

async function diagnosticVersion(executable: string, env?: NodeJS.ProcessEnv): Promise<{
  version: string;
  diagnostic?: string;
}> {
  try {
    const { stdout, stderr } = await exec(executable, ["--version"], {
      ...(env && { env }),
      timeout: 3_000,
      maxBuffer: 64 * 1024,
    });
    const first = `${stdout}\n${stderr}`.trim().split(/\r?\n/, 1)[0]?.trim();
    return { version: first || "unknown" };
  } catch (error) {
    return {
      version: "unknown",
      diagnostic: error instanceof Error ? error.message : "--version probe failed",
    };
  }
}

async function readHelp(executable: string, args: string[], env?: NodeJS.ProcessEnv): Promise<{
  ok: boolean;
  text: string;
}> {
  try {
    const { stdout, stderr } = await exec(executable, args, {
      ...(env && { env }),
      timeout: 4_000,
      maxBuffer: 256 * 1024,
    });
    return { ok: true, text: `${stdout}\n${stderr}` };
  } catch {
    return { ok: false, text: "" };
  }
}

export function clearCapabilityRegistryCache(): void {
  registryCache.clear();
}

/**
 * Probe live runtime capabilities across Pi, Codex, Claude Code, Kimi Code, and Antigravity.
 * External user CLI `--version` strings are recorded purely as diagnostics and never gate availability.
 */
export async function probeHarnessCapabilities(
  harness: HarnessName,
  options: { pathEnv?: string; useCache?: boolean } = {},
): Promise<HarnessCapabilityProfile> {
  const pathEnv = options.pathEnv ?? (process.env.PATH ?? "");
  const env = options.pathEnv ? { ...process.env, PATH: pathEnv } : undefined;
  const useCache = options.useCache !== false && !options.pathEnv;

  if (harness === "codex" && !options.pathEnv) {
    try {
      const codexCaps = await probeCodexManagedCapabilities();
      const isolated = !["multi_agent", "multi_agent_v2", "collab"].some(
        (name) => codexCaps.features[name]?.enabled && !codexCaps.disableFeatures.includes(name) && !codexCaps.configFlagSupported,
      );
      return {
        harness: "codex",
        available: true,
        executable: codexCaps.executable,
        cliVersion: codexCaps.cliVersion,
        ...(codexCaps.versionDiagnostic && { versionDiagnostic: codexCaps.versionDiagnostic }),
        probedAt: Date.now(),
        protocols: {
          managedAppServer: codexCaps.appServerSupported,
          nativeJsonStream: true,
          rpc: false,
        },
        sandbox: {
          supported: codexCaps.configFlagSupported,
          mode: "workspace-write",
          enforcement: codexCaps.configFlagSupported ? "enforced" : "advisory",
        },
        features: {
          skillsMountable: false,
          dynamicMessagingTools: false,
          multiAgentDisabled: isolated,
        },
        diagnostics: codexCaps.versionDiagnostic ? [codexCaps.versionDiagnostic] : [],
      };
    } catch (error) {
      const executable = findExecutable("codex", pathEnv);
      return {
        harness: "codex",
        available: Boolean(executable),
        ...(executable && { executable }),
        cliVersion: "unknown",
        probedAt: Date.now(),
        protocols: { managedAppServer: false, nativeJsonStream: false, rpc: false },
        sandbox: { supported: false, mode: "unknown", enforcement: "unsupported" },
        features: { skillsMountable: false, dynamicMessagingTools: false, multiAgentDisabled: false },
        diagnostics: [error instanceof Error ? error.message : "Codex capability probe failed"],
      };
    }
  }

  const command = HARNESS_COMMANDS[harness];
  const executable = findExecutable(command, pathEnv);
  const stamp = statStamp(harness, executable, pathEnv);
  if (useCache) {
    const cached = registryCache.get(stamp);
    if (cached && cached.stamp === stamp) return cached.profile;
  }

  const now = Date.now();
  const hasSeatbelt = process.platform === "darwin" && Boolean(findExecutable("/usr/bin/sandbox-exec", "/usr/bin"));

  if (harness === "pi") {
    const versionProbe = executable ? await diagnosticVersion(executable, env) : { version: "bundled-sdk-1.6.0" };
    const help = executable ? await readHelp(executable, ["--help"], env) : { ok: false, text: "" };
    const profile: HarnessCapabilityProfile = {
      harness: "pi",
      available: true, // Managed Pi runs in-process via locked @earendil-works/pi-* 1.6.0 SDK
      ...(executable && { executable }),
      cliVersion: versionProbe.version,
      ...(versionProbe.diagnostic && { versionDiagnostic: versionProbe.diagnostic }),
      probedAt: now,
      protocols: {
        managedAppServer: false,
        nativeJsonStream: true,
        rpc: help.ok && help.text.includes("rpc"),
      },
      sandbox: {
        supported: hasSeatbelt,
        mode: hasSeatbelt ? "seatbelt" : "advisory",
        enforcement: hasSeatbelt ? "enforced" : "advisory",
      },
      features: {
        skillsMountable: true,
        dynamicMessagingTools: true,
      },
      diagnostics: hasSeatbelt ? [] : ["macOS sandbox-exec not detected; Pi worker isolation falls back to advisory boundaries"],
    };
    if (useCache) registryCache.set(stamp, { stamp, profile });
    return profile;
  }

  if (!executable) {
    const profile: HarnessCapabilityProfile = {
      harness,
      available: false,
      cliVersion: "unknown",
      probedAt: now,
      protocols: { managedAppServer: false, nativeJsonStream: false, rpc: false },
      sandbox: { supported: false, mode: "unknown", enforcement: "unsupported" },
      features: { skillsMountable: false, dynamicMessagingTools: false },
      diagnostics: [`${command} was not found on PATH`],
    };
    if (useCache) registryCache.set(stamp, { stamp, profile });
    return profile;
  }

  const [{ version, diagnostic }, help] = await Promise.all([
    diagnosticVersion(executable, env),
    readHelp(executable, ["--help"], env),
  ]);
  const diagnostics = diagnostic ? [diagnostic] : [];

  let profile: HarnessCapabilityProfile;
  if (harness === "codex") {
    const appHelp = await readHelp(executable, ["app-server", "--help"], env);
    const hasAppServer = appHelp.ok && (appHelp.text.includes("--listen") || appHelp.text.includes("app-server"));
    const hasConfig = appHelp.text.includes("--config") || appHelp.text.includes("-c,");
    profile = {
      harness,
      available: true,
      executable,
      cliVersion: version,
      ...(diagnostic && { versionDiagnostic: diagnostic }),
      probedAt: now,
      protocols: { managedAppServer: hasAppServer, nativeJsonStream: help.text.includes("--json"), rpc: false },
      sandbox: {
        supported: hasConfig || help.text.includes("--sandbox"),
        mode: "workspace-write",
        enforcement: hasConfig ? "enforced" : "advisory",
      },
      features: {
        skillsMountable: false,
        dynamicMessagingTools: false,
        multiAgentDisabled: appHelp.text.includes("--disable") || hasConfig,
      },
      diagnostics,
    };
  } else if (harness === "claude") {
    profile = {
      harness,
      available: true,
      executable,
      cliVersion: version,
      ...(diagnostic && { versionDiagnostic: diagnostic }),
      probedAt: now,
      protocols: {
        managedAppServer: false,
        nativeJsonStream: help.text.includes("stream-json") || help.text.includes("--output-format"),
        rpc: false,
      },
      sandbox: {
        supported: hasSeatbelt || help.text.includes("--permission-mode"),
        mode: hasSeatbelt ? "seatbelt" : "advisory",
        enforcement: hasSeatbelt ? "enforced" : "advisory",
      },
      features: {
        skillsMountable: true,
        dynamicMessagingTools: false,
      },
      diagnostics,
    };
  } else if (harness === "kimi") {
    profile = {
      harness,
      available: true,
      executable,
      cliVersion: version,
      ...(diagnostic && { versionDiagnostic: diagnostic }),
      probedAt: now,
      protocols: {
        managedAppServer: false,
        nativeJsonStream: help.text.includes("--output-format") || help.text.includes("--print"),
        rpc: false,
      },
      sandbox: {
        supported: hasSeatbelt,
        mode: hasSeatbelt ? "seatbelt" : "advisory",
        enforcement: hasSeatbelt ? "enforced" : "advisory",
      },
      features: {
        skillsMountable: help.text.includes("--skills-dir"),
        dynamicMessagingTools: false,
      },
      diagnostics,
    };
  } else {
    profile = {
      harness: "antigravity",
      available: true,
      executable,
      cliVersion: version,
      ...(diagnostic && { versionDiagnostic: diagnostic }),
      probedAt: now,
      protocols: {
        managedAppServer: false,
        nativeJsonStream: help.text.includes("--print"),
        rpc: false,
      },
      sandbox: {
        supported: help.text.includes("--sandbox") || help.text.includes("--mode"),
        mode: help.text.includes("--sandbox") ? "plan" : "advisory",
        enforcement: help.text.includes("--sandbox") ? "enforced" : "advisory",
      },
      features: {
        skillsMountable: help.text.includes("plugin"),
        dynamicMessagingTools: false,
      },
      diagnostics,
    };
  }

  if (useCache) registryCache.set(stamp, { stamp, profile });
  return profile;
}

export async function probeAllHarnesses(options: { pathEnv?: string; useCache?: boolean } = {}): Promise<
  Record<HarnessName, HarnessCapabilityProfile>
> {
  const names: HarnessName[] = ["pi", "codex", "claude", "kimi", "antigravity"];
  const results = await Promise.all(names.map((name) => probeHarnessCapabilities(name, options)));
  return Object.fromEntries(names.map((name, i) => [name, results[i]!])) as Record<
    HarnessName,
    HarnessCapabilityProfile
  >;
}
