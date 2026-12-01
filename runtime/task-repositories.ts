import type { Project, RepositoryMembership, RepositoryScope, RepositoryView } from "./task-protocol.ts";
import { TaskError } from "./task-protocol.ts";

type ReadProject = (id: string) => Promise<Project>;
type ReadScope = (projectId: string, scopeId: string) => Promise<RepositoryScope>;

async function projectEvidence(membership: RepositoryMembership, readProject: ReadProject) {
  const registered = membership.project;
  try {
    const live = await readProject(registered.id);
    if (live.kind === "missing") return { state: "unavailable", diagnostic: "Registered project directory is missing" } as const;
    if (live.path !== registered.path || live.gitRoot !== registered.gitRoot ||
        live.worktree?.commonGitDirectory !== registered.worktree?.commonGitDirectory) {
      return { state: "drifted", diagnostic: "Registered repository location changed" } as const;
    }
    return { state: "registered", project: live } as const;
  } catch (error) {
    return { state: "unavailable", diagnostic: error instanceof Error ? error.message : "Unable to read the project" } as const;
  }
}

export async function repositoryView(
  membership: RepositoryMembership, readProject: ReadProject, readScope: ReadScope,
): Promise<RepositoryView> {
  const status = await projectEvidence(membership, readProject);
  const scopes = await Promise.all(membership.scopes.map(async (scope): Promise<RepositoryScope> => {
    if (status.state !== "registered") {
      return { ...scope, state: "blocked", effectiveOperations: [], enforcement: "unknown", diagnostic: status.diagnostic };
    }
    try {
      const live = await readScope(membership.project.id, scope.id);
      if (live.recordDigest === scope.recordDigest) return live;
      return { ...scope, state: "drifted", effectiveOperations: [], enforcement: "unknown",
        diagnostic: "Approved scope changed since it was linked" };
    } catch (error) {
      return { ...scope, state: "blocked", effectiveOperations: [], enforcement: "unknown",
        diagnostic: error instanceof Error ? error.message : "Unable to read the scope" };
    }
  }));
  return { project: membership.project, ...status, scopes };
}

export function requireCurrentScope(evidence: RepositoryScope): void {
  if (evidence.state !== "current") {
    throw new TaskError(3, `Scope ${evidence.id} has no current effective permissions for ${evidence.projectId}`);
  }
}
