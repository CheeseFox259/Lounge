import { randomUUID } from "node:crypto";
import { closeSync, constants, fsyncSync, fstatSync, openSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { basename, dirname, isAbsolute, join, resolve } from "node:path";
import { TaskError } from "./task-protocol.ts";

export const MIN_SIDEBAR_WIDTH = 24;
export const MAX_SIDEBAR_WIDTH = 80;
export const DEFAULT_SIDEBAR_WIDTH = 38;

export type LoungeSettings = {
  sidebarWidth: number;
  homePath?: string;
};

export function defaultLoungeSettings(): LoungeSettings {
  return {
    sidebarWidth: DEFAULT_SIDEBAR_WIDTH,
  };
}

/** Normalize potentially partial/stale LoungeSettings into valid bounded defaults. */
export function normalizeLoungeSettings(raw: Partial<LoungeSettings> | undefined): LoungeSettings {
  const defaults = defaultLoungeSettings();
  return {
    sidebarWidth: clampInteger(raw?.sidebarWidth, defaults.sidebarWidth, MIN_SIDEBAR_WIDTH, MAX_SIDEBAR_WIDTH),
    ...(typeof raw?.homePath === "string" && isAbsolute(raw.homePath) ? { homePath: resolve(raw.homePath) } : {}),
  };
}

function clampInteger(value: unknown, fallback: number, min: number, max: number): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value)) return fallback;
  return Math.max(min, Math.min(max, value));
}

function validateInteger(value: unknown, fallback: number, min: number, max: number, label: string): number {
  if (value === undefined) return fallback;
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < min || value > max) {
    throw new TaskError(2, `${label}必须是 ${min} 到 ${max} 之间的整数`);
  }
  return value;
}

export function settingsStateRoot(state: string): string {
  const resolved = resolve(state);
  return basename(dirname(resolved)) === "lounge-tasks" ? dirname(dirname(resolved)) : resolved;
}

/** Read Lounge settings from Local State without mutating disk when missing. */
export function loadLoungeSettings(state: string): LoungeSettings {
  const path = join(settingsStateRoot(state), "lounge-settings.json");
  const defaults = defaultLoungeSettings();
  let descriptor: number | undefined;
  try {
    descriptor = openSync(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    const stat = fstatSync(descriptor);
    if (!stat.isFile() || stat.uid !== process.getuid?.() || stat.nlink !== 1 || (stat.mode & 0o077) || stat.size > 65_536) {
      throw new Error("Unsafe Lounge settings file");
    }
    const raw = JSON.parse(readFileSync(descriptor, "utf8")) as Record<string, unknown>;
    return {
      sidebarWidth: clampInteger(raw.sidebarWidth, defaults.sidebarWidth, MIN_SIDEBAR_WIDTH, MAX_SIDEBAR_WIDTH),
      ...(typeof raw.homePath === "string" && isAbsolute(raw.homePath) ? { homePath: resolve(raw.homePath) } : {}),
    };
  } catch (error) {
    if (descriptor === undefined && (error as NodeJS.ErrnoException).code === "ENOENT") return defaults;
    throw new TaskError(3, "无法安全读取 Lounge 本机设置");
  } finally {
    if (descriptor !== undefined) closeSync(descriptor);
  }
}

/** Atomically persist Lounge settings in Local State with 0600 permissions. */
export function saveLoungeSettings(state: string, patch: Partial<LoungeSettings>): LoungeSettings {
  const current = loadLoungeSettings(state);
  const next: LoungeSettings = {
    sidebarWidth: validateInteger(patch.sidebarWidth, current.sidebarWidth, MIN_SIDEBAR_WIDTH, MAX_SIDEBAR_WIDTH, "侧栏宽度"),
    ...(patch.homePath !== undefined
      ? (patch.homePath ? { homePath: resolve(patch.homePath) } : {})
      : current.homePath ? { homePath: current.homePath } : {}),
  };
  const path = join(settingsStateRoot(state), "lounge-settings.json");
  const staging = `${path}.${randomUUID()}`;
  let descriptor: number | undefined;
  try {
    descriptor = openSync(staging, "wx", 0o600);
    writeFileSync(descriptor, JSON.stringify(next));
    fsyncSync(descriptor);
    renameSync(staging, path);
    return next;
  } catch {
    throw new TaskError(3, "无法保存 Lounge 本机设置");
  } finally {
    if (descriptor !== undefined) {
      closeSync(descriptor);
      rmSync(staging, { force: true });
    }
  }
}
