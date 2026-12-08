import { execFile } from "node:child_process";
import { lstat, mkdir, readFile, realpath, rm } from "node:fs/promises";
import { join, relative, resolve } from "node:path";
import { promisify } from "node:util";
import { TaskError, type Project } from "./task-protocol.ts";
import type { WorkEvidence } from "./orchestration-protocol.ts";
import type { DispatchTarget, DispatchWorktreeIdentity } from "./dispatch-protocol.ts";

const exec = promisify(execFile);
const git = "/usr/bin/git";
const gitEnvironment = {
  PATH: "/usr/bin:/bin", LANG: "C", GIT_CONFIG_GLOBAL: "/dev/null", GIT_CONFIG_NOSYSTEM: "1",
  GIT_OPTIONAL_LOCKS: "0", GIT_NO_REPLACE_OBJECTS: "1", GIT_TERMINAL_PROMPT: "0", GIT_NO_LAZY_FETCH: "1",
};

async function command(root: string, args: string[]): Promise<string> {
  const { stdout } = await exec(git, ["-C", root, "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", ...args],
    { env: gitEnvironment, timeout: 8_000, maxBuffer: 4 * 1024 * 1024 });
  return stdout.trimEnd();
}

export { command as gitCommand };

export async function readGitHead(root: string): Promise<string | undefined> {
  try {
    if (await command(root, ["rev-parse", "--show-toplevel"]) !== root) return;
    return await command(root, ["symbolic-ref", "--quiet", "--short", "HEAD"]).catch(async () =>
      `detached ${(await command(root, ["rev-parse", "--short", "--verify", "HEAD"]))}`);
  } catch {
    return undefined;
  }
}

export async function readGitMergeHead(worktree: string): Promise<string | undefined> {
  const path = await command(worktree, ["rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD"]);
  return readFile(path, "utf8").then((head) => head.trim(), (error: NodeJS.ErrnoException) => {
    if (error.code === "ENOENT") return undefined;
    throw error;
  });
}

export async function inspectDispatchTarget(
  project: Project,
  ref: string,
  worktree: string,
  requireVacant = true,
  executionMode: "worktree" | "in-place" = "worktree",
): Promise<DispatchTarget> {
  const root = project.gitRoot;
  if (!root || root !== project.path || await realpath(root) !== root) {
    throw new TaskError(4, "Dispatch registration must match the current Git checkout root");
  }
  try {
    const actual = await command(root, ["rev-parse", "--show-toplevel"]);
    if (actual !== root) throw new Error("Checkout moved");
    const commit = await command(root, ["rev-parse", "--verify", "--end-of-options", `${ref}^{commit}`]);
    if (!/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(commit)) throw new Error("Invalid Git commit");
    const resolvedRef = await command(root, ["rev-parse", "--symbolic-full-name", "--verify", "--end-of-options", ref]);
    if (executionMode === "in-place") {
      return { project, ref, resolvedRef, commit, worktree: root, executionMode: "in-place" };
    }
    if (requireVacant && await lstat(worktree).then(() => true, (error: NodeJS.ErrnoException) => {
      if (error.code !== "ENOENT") throw error;
      return false;
    })) throw new Error("The planned worktree path is already occupied");
    return { project, ref, resolvedRef, commit, worktree };
  } catch (error) {
    throw new TaskError(4, `Could not bind Git starting point ${ref} and the planned worktree: ${gitDiagnostic(error)}`);
  }
}

export async function privateRunDirectory(path: string, reuse = false): Promise<void> {
  await mkdir(path, { mode: 0o700 }).catch((error: NodeJS.ErrnoException) => {
    if (!reuse || error.code !== "EEXIST") throw error;
  });
  const info = await lstat(path);
  if (!info.isDirectory() || info.uid !== process.getuid?.() || (info.mode & 0o077) || await realpath(path) !== path) {
    throw new TaskError(4, "The dispatch Local State directory is unsafe");
  }
}

async function filterOverrides(root: string): Promise<string[]> {
  const filters = await command(root, ["config", "--list", "--name-only"]);
  const drivers = new Set(filters.split("\n").map((key) => /^filter\.(.+)\.(?:process|smudge|clean|required)$/.exec(key)?.[1])
    .filter((name): name is string => Boolean(name)));
  return [...drivers].flatMap((name) => ["-c", `filter.${name}.process=`, "-c", `filter.${name}.smudge=`,
    "-c", `filter.${name}.clean=`,
    "-c", `filter.${name}.required=false`]);
}

export async function gitWorktreeStatus(root: string, submodules: "all" | "none" = "all"): Promise<string> {
  const flags = await filterOverrides(root);
  return command(root, [...flags, "status", "--porcelain=v1", "-z", "--untracked-files=all", `--ignore-submodules=${submodules}`]);
}

export async function verifyDispatchWorktree(target: DispatchTarget): Promise<DispatchWorktreeIdentity> {
  const { worktree, project } = target;
  const root = project.gitRoot!;
  try {
    const [path, checkout, common, sourceCommon, metadata, registered, gitDirectory, info] = await Promise.all([
      realpath(worktree),
      command(worktree, ["rev-parse", "--show-toplevel"]),
      command(worktree, ["rev-parse", "--path-format=absolute", "--git-common-dir"]),
      command(root, ["rev-parse", "--path-format=absolute", "--git-common-dir"]),
      lstat(join(worktree, ".git")),
      command(root, ["worktree", "list", "--porcelain", "-z"]),
      command(worktree, ["rev-parse", "--absolute-git-dir"]),
      lstat(worktree),
    ]);
    const inPlace = target.executionMode === "in-place";
    const validGit = inPlace ? (metadata.isDirectory() || metadata.isFile()) : (metadata.isFile() && metadata.nlink === 1);
    if (path !== worktree || checkout !== worktree || resolve(common) !== resolve(sourceCommon)
        || (project.worktree?.commonGitDirectory && resolve(common) !== project.worktree.commonGitDirectory)
        || (!inPlace && !registered.split("\0").includes(`worktree ${worktree}`)) || !validGit) {
      throw new Error("Git returned a different registered checkout");
    }
    return { gitDirectory, device: info.dev, inode: info.ino };
  } catch (error) {
    throw new TaskError(4, `The original dispatch worktree moved or is unavailable. ${gitDiagnostic(error)}`);
  }
}

export async function createDispatchWorktree(target: DispatchTarget): Promise<void> {
  const root = target.project.gitRoot!;
  // A checkout may execute configured smudge/process filters. Disable every such driver
  // as well as hooks and fsmonitor. Repository config is consulted for Git itself.
  const overrides = await filterOverrides(root);
  await command(root, [...overrides, "-c", "submodule.recurse=false", "worktree", "add", "--detach", "--",
    target.worktree, target.commit]);
  const [actual, head, common, sourceCommon, metadata] = await Promise.all([
    realpath(target.worktree),
    command(target.worktree, ["rev-parse", "HEAD"]),
    command(target.worktree, ["rev-parse", "--path-format=absolute", "--git-common-dir"]),
    command(root, ["rev-parse", "--path-format=absolute", "--git-common-dir"]),
    lstat(join(target.worktree, ".git")),
  ]);
  if (actual !== target.worktree || head !== target.commit || resolve(common) !== resolve(sourceCommon) || !metadata.isFile()) {
    throw new TaskError(4, "Created worktree did not match the approved checkout and commit");
  }
}

export async function inspectWorkEvidence(target: DispatchTarget): Promise<NonNullable<WorkEvidence["git"]>> {
  const { worktree } = target;
  const root = target.project.gitRoot!;
  const [actual, top, common, sourceCommon, metadata] = await Promise.all([
    realpath(worktree),
    command(worktree, ["rev-parse", "--show-toplevel"]),
    command(worktree, ["rev-parse", "--path-format=absolute", "--git-common-dir"]),
    command(root, ["rev-parse", "--path-format=absolute", "--git-common-dir"]),
    lstat(join(worktree, ".git")),
  ]);
  const inPlace = target.executionMode === "in-place";
  const validGit = inPlace ? (metadata.isDirectory() || metadata.isFile()) : metadata.isFile();
  if (actual !== worktree || top !== worktree || resolve(common) !== resolve(sourceCommon) || !validGit) {
    throw new TaskError(4, "Result worktree no longer matches the approved repository");
  }
  const [headCommit, status, merging] = await Promise.all([
    command(worktree, ["rev-parse", "--verify", "HEAD^{commit}"]),
    gitWorktreeStatus(worktree),
    readGitMergeHead(worktree),
  ]);
  if (!/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(headCommit)) throw new TaskError(4, "Invalid result commit");
  return { headCommit, clean: status === "" && merging === undefined };
}

export async function removeDispatchWorktree(root: string, worktree: string, allowedRoots: readonly string[]): Promise<boolean> {
  const resolvedRoot = await realpath(root).catch(() => root);
  const resolvedWorktree = await realpath(worktree).catch(() => undefined);
  if (!resolvedWorktree || resolvedWorktree === resolvedRoot) return false;
  const insideAllowed = allowedRoots.some((base) => {
    const rel = relative(base, resolvedWorktree);
    return rel !== "" && !rel.startsWith("..") && !rel.startsWith("/");
  });
  if (!insideAllowed) return false;
  await command(resolvedRoot, ["worktree", "remove", "--force", resolvedWorktree]).catch(async () => {
    await rm(resolvedWorktree, { recursive: true, force: true });
  });
  await command(resolvedRoot, ["worktree", "prune"]).catch(() => {});
  return true;
}

export function assertStoppedBeforeTransfer(dispatch: { state: string; stopEvidence?: string }): void {
  if (dispatch.state === "running") {
    throw new TaskError(4, "The recorded dispatch attempt is unavailable or still running");
  }
  if (dispatch.stopEvidence === "tool-processes-unconfirmed") {
    throw new TaskError(4, "Shell processes could not be confirmed stopped for this dispatch");
  }
}

export async function assertCleanUnmergedCheckout(target: DispatchTarget): Promise<{
  identity: DispatchWorktreeIdentity;
  evidence: NonNullable<WorkEvidence["git"]>;
}> {
  const [identity, evidence] = await Promise.all([
    verifyDispatchWorktree(target),
    inspectWorkEvidence(target),
  ]);
  if (!evidence.clean) {
    throw new TaskError(4, "The approved checkout has uncommitted changes or an unresolved merge");
  }
  return { identity, evidence };
}

export function gitDiagnostic(error: unknown): string {
  if (!(error instanceof Error)) return "Git failed";
  const failure = error as { stderr?: string };
  return (failure.stderr?.trim() || error.message).slice(0, 1000);
}
