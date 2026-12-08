import { execFile } from "node:child_process";
import { promisify } from "node:util";

const exec = promisify(execFile);

export type ProcessIdentity = {
  pid: number;
  ppid: number;
  pgid: number;
  startTime: string;
  bootUuid: string;
};

let cachedBootUuid: string | undefined;

/** Read host boot UUID on macOS so recorded PIDs cannot collide across OS restarts or PID wrap. */
export async function hostBootUuid(): Promise<string> {
  if (cachedBootUuid) return cachedBootUuid;
  if (process.platform === "darwin") {
    try {
      const { stdout } = await exec("/usr/sbin/sysctl", ["-n", "kern.bootsessionuuid"], {
        timeout: 2_000,
        maxBuffer: 4 * 1024,
      });
      const uuid = stdout.trim();
      if (uuid) {
        cachedBootUuid = uuid;
        return uuid;
      }
    } catch {
      // Fallback below when sysctl is unavailable in constrained environment.
    }
  }
  cachedBootUuid = `host-${process.platform}`;
  return cachedBootUuid;
}

/** Capture (pid, ppid, pgid, startTime, bootUuid) for a live process, or undefined if already exited. */
export async function inspectProcessIdentity(pid: number): Promise<ProcessIdentity | undefined> {
  if (!Number.isSafeInteger(pid) || pid <= 0) return undefined;
  try {
    const { stdout } = await exec("/bin/ps", ["-ww", "-o", "ppid=,pgid=,lstart=", "-p", String(pid)], {
      env: { PATH: "/usr/bin:/bin", LANG: "C" },
      timeout: 2_000,
      maxBuffer: 16 * 1024,
    });
    const line = stdout.trim();
    if (!line) return undefined;
    const match = /^(\d+)\s+(\d+)\s+(.+)$/.exec(line);
    if (!match) return undefined;
    return {
      pid,
      ppid: Number(match[1]),
      pgid: Number(match[2]),
      startTime: match[3]!.trim(),
      bootUuid: await hostBootUuid(),
    };
  } catch {
    return undefined;
  }
}

/** Verify an observed PID still represents the same booted host, process group, and start time (anti-PID-reuse). */
export async function verifyOwnedProcess(recorded: ProcessIdentity): Promise<{
  alive: boolean;
  sameProcess: boolean;
  reason?: string;
}> {
  const bootNow = await hostBootUuid();
  if (bootNow !== recorded.bootUuid) {
    return { alive: false, sameProcess: false, reason: "boot-uuid-changed" };
  }
  const current = await inspectProcessIdentity(recorded.pid);
  if (!current) {
    return { alive: false, sameProcess: false, reason: "exited" };
  }
  const matches = current.pgid === recorded.pgid && current.startTime === recorded.startTime;
  if (!matches) {
    return { alive: true, sameProcess: false, reason: "pid-reused" };
  }
  return { alive: true, sameProcess: true };
}
