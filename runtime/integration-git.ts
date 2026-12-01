import { realpath } from "node:fs/promises";
import type { IntegrationTarget } from "./integration-protocol.ts";
import { gitCommand } from "./dispatch-worktree.ts";
import { TaskError, type Project } from "./task-protocol.ts";

type GitRef = Pick<IntegrationTarget, "repository" | "ref">;

const oidPattern = /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/;
function oid(value: string): string {
  if (!oidPattern.test(value)) throw new Error("Git returned an invalid object ID");
  return value;
}

function exitCode(error: unknown): number | undefined {
  return (error as { code?: number })?.code;
}

export async function integrationGitDirectory(project: Project): Promise<string> {
  const { path, gitRoot } = project;
  if (!gitRoot || path !== gitRoot || await gitCommand(gitRoot, ["rev-parse", "--show-toplevel"]) !== gitRoot) {
    throw new TaskError(4, "Integration requires the registered Git checkout root");
  }
  const directory = await realpath(await gitCommand(gitRoot, ["rev-parse", "--path-format=absolute", "--git-common-dir"]));
  if (project.worktree?.commonGitDirectory && project.worktree.commonGitDirectory !== directory) {
    throw new TaskError(4, "The repository's common Git directory changed");
  }
  return directory;
}

export async function readIntegrationRef({ repository, ref }: GitRef): Promise<string | null> {
  try {
    await gitCommand(repository, ["show-ref", "--exists", ref]);
  } catch (error) {
    if (exitCode(error) === 2) return null;
    throw error;
  }
  const symbolic = await gitCommand(repository, ["symbolic-ref", "--quiet", ref]).then(() => true, (error: unknown) => {
    if (exitCode(error) === 1) return false;
    throw error;
  });
  if (symbolic) throw new TaskError(4, `Git branch is a symbolic reference: ${ref}`);
  return oid(await gitCommand(repository, ["rev-parse", "--verify", "--end-of-options", `${ref}^{commit}`]));
}

export async function integrationRefIsOccupied({ repository, ref }: GitRef): Promise<boolean> {
  const worktrees = await gitCommand(repository, ["worktree", "list", "--porcelain", "-z"]);
  return worktrees.split("\0").includes(`branch ${ref}`);
}

export async function isAncestor(repository: string, ancestor: string, tip: string): Promise<boolean> {
  return gitCommand(repository, ["merge-base", "--is-ancestor", oid(ancestor), oid(tip)]).then(() => true, (error: unknown) => {
    if (exitCode(error) === 1) return false;
    throw error;
  });
}

export type Combination = { commit: string } | { conflictTree: string; conflictPaths: string[] };

export async function combineCommits(repository: string, targetCommit: string, sourceCommit: string): Promise<Combination> {
  if (await isAncestor(repository, targetCommit, sourceCommit)) return { commit: sourceCommit };
  if (await isAncestor(repository, sourceCommit, targetCommit)) return { commit: targetCommit };

  // A repository can configure external merge drivers. A custom driver must never run in the daemon.
  const config = await gitCommand(repository, ["config", "--name-only", "--list"]);
  const drivers = config.split("\n").filter((key) => /^merge\..+\.driver$/.test(key));
  const overrides = [...new Set(drivers)].flatMap((key) => ["-c", `${key}=/usr/bin/false`]);
  let tree: string;
  try {
    const output = await gitCommand(repository, [...overrides, "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z",
      targetCommit, sourceCommit]);
    tree = output.split("\0", 1)[0]!;
  } catch (error) {
    if (exitCode(error) !== 1) throw error;
    const [conflictTree, ...conflictPaths] = (error as { stdout: string }).stdout.split("\0");
    return { conflictTree: oid(conflictTree!), conflictPaths: conflictPaths.filter(Boolean) };
  }
  const commit = await gitCommand(repository, ["-c", "user.name=Lounge Integration", "-c", "user.email=lounge@localhost",
    "-c", "commit.gpgSign=false", "commit-tree", oid(tree), "-p", targetCommit, "-p", sourceCommit,
    "-m", "Integrate Lounge work result"]);
  return { commit: oid(commit) };
}

export async function advanceIntegrationRef({ repository, ref }: GitRef, old: string | null,
  candidate: string, message = "Lounge checked integration"): Promise<void> {
  await gitCommand(repository, ["update-ref", "--no-deref", "-m", message, ref, oid(candidate),
    old === null ? "0".repeat(candidate.length) : oid(old)]);
}
