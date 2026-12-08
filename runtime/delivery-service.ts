import { randomUUID } from "node:crypto";
import { join } from "node:path";
import type { DeliveryAttempt, DeliveryOverview, DeliveryReceipt, DeliveryTarget } from "./delivery-protocol.ts";
import { createDispatchWorktree, gitCommand, gitDiagnostic, gitWorktreeStatus, privateRunDirectory,
  removeDispatchWorktree } from "./dispatch-worktree.ts";
import { advanceIntegrationRef, combineCommits, integrationGitDirectory, integrationRefIsOccupied, isAncestor,
  readIntegrationRef } from "./integration-git.ts";
import type { IntegrationReceipt, IntegrationTarget } from "./integration-protocol.ts";
import { runIntegrationChecks } from "./integration-service.ts";
import { TaskError, taskId, type Project } from "./task-protocol.ts";
import type { TaskStore } from "./task-store.ts";

type Options = {
  state: string;
  store: TaskStore;
  readRepository: (taskId: string, projectId: string) => Promise<Project>;
};

function targetKey({ gitDirectory, ref }: DeliveryTarget): string {
  return `${gitDirectory}\0${ref}`;
}

export class DeliveryService {
  readonly #options: Options;
  readonly #stop = new AbortController();
  readonly #running = new Map<string, Promise<void>>();
  readonly #recovery: Promise<void>;

  constructor(options: Options, recover = true) {
    this.#options = options;
    this.#recovery = recover ? this.#recover() : Promise.resolve();
  }

  async request(method: string, params: Record<string, unknown>): Promise<unknown> {
    const { store } = this.#options;
    const id = taskId(params.id);
    const project = params.project === undefined && (method === "delivery.list" || method === "delivery.cleanup")
      ? undefined : params.project;
    if ((project !== undefined || (method !== "delivery.list" && method !== "delivery.cleanup")) &&
        (typeof project !== "string" || !project.trim() || project.length > 128)) {
      throw new TaskError(2, "Choose a registered repository for this task");
    }
    await this.#recovery;
    this.#requireRunning();
    if (method === "delivery.list") {
      const members = typeof project === "string" ? [store.repository(id, project)] : store.repositories(id);
      return { repositories: await Promise.all(members.map(({ project }) => this.overview(id, project.id))),
        receipts: store.delivery.receipts(id, typeof project === "string" ? project : undefined) };
    }
    if (method === "delivery.cleanup") {
      return this.#cleanupWorktrees(id, typeof project === "string" ? project : undefined, Boolean(params.includeAbandoned));
    }
    if (typeof project !== "string") throw new TaskError(2, "Choose a repository");
    store.repository(id, project);
    if (method === "delivery.authorize") return { target: await this.#authorize(id, project, params.branch) };
    if (method === "delivery.revoke") return { revoked: store.delivery.revoke(id, project) };
    if (method === "delivery.submit") return { receipt: this.#submit(id, project, taskId(params.requestId),
      params.authorizationId === undefined ? undefined : taskId(params.authorizationId)) };
    throw new TaskError(2, "Unknown delivery request");
  }

  async overview(taskId: string, projectId: string): Promise<DeliveryOverview> {
    await this.#recovery;
    const { store } = this.#options;
    const target = store.delivery.target(taskId, projectId);
    const [receipt] = store.delivery.receipts(taskId, projectId, 1);
    let state: DeliveryOverview["state"] = "unauthorized";
    let diagnostic: string | undefined;
    if (target) {
      const source = store.integration.latestIntegrated(taskId, projectId);
      const outOfDate = receipt?.state === "delivered" && source?.candidateCommit !== receipt.sourceCommit;
      state = receipt?.target?.id === target.id && !outOfDate ? receipt.state : "waiting";
      if (state === "delivered" && receipt?.sourceCommit) {
        try {
          await this.#repository(target);
          const tip = await readIntegrationRef(target);
          if (!tip) throw new TaskError(4, "The authorized local delivery branch no longer exists");
          if (!await isAncestor(target.repository, receipt.sourceCommit, tip)) {
            throw new TaskError(4, "The delivery branch no longer contains the checked result");
          }
        } catch (error) {
          state = "blocked";
          diagnostic = gitDiagnostic(error);
        }
      }
    }
    return { projectId, target, state, diagnostic, ...(receipt && { receipt: { requestId: receipt.requestId,
      sourceCommit: receipt.sourceCommit, state: receipt.state, diagnostic: receipt.diagnostic } }) };
  }

  async close(): Promise<void> {
    this.#stop.abort();
    await Promise.allSettled([this.#recovery, ...this.#running.values()]);
  }

  async #authorize(taskId: string, projectId: string, input: unknown): Promise<DeliveryTarget> {
    if (typeof input !== "string" || !input || input.length > 255 || input.includes("\0")) {
      throw new TaskError(2, "Choose the name of an existing local branch");
    }
    const prefix = "refs/heads/";
    const branch = input.startsWith(prefix) ? input.slice(prefix.length) : input;
    if (branch.startsWith("refs/") || branch.startsWith("-") || branch.startsWith("lounge/integration/")) {
      throw new TaskError(2, "Choose an existing local delivery branch outside Lounge's integration refs");
    }
    const ref = `${prefix}${branch}`;
    const project = await this.#options.readRepository(taskId, projectId);
    const gitDirectory = await integrationGitDirectory(project);
    const repository = project.gitRoot!;
    try {
      await gitCommand(repository, ["check-ref-format", ref]);
    } catch {
      throw new TaskError(2, "Choose a valid local Git branch");
    }
    if (!await readIntegrationRef({ repository, ref })) throw new TaskError(4, "The local delivery branch does not exist");
    this.#requireRunning();
    return this.#options.store.delivery.authorize({ id: randomUUID(), taskId, projectId, repository, gitDirectory,
      ref, authorizedAt: Date.now() });
  }

  #submit(taskId: string, projectId: string, requestId: string, authorizationId?: string): DeliveryReceipt {
    const { delivery } = this.#options.store;
    const prior = delivery.request(taskId, requestId);
    if (prior) {
      if (prior.projectId !== projectId || prior.authorizationId !== authorizationId) {
        throw new TaskError(4, "Delivery request ID is already bound to another repository or authorization");
      }
      return prior;
    }
    const target = delivery.target(taskId, projectId);
    if (authorizationId && target?.id !== authorizationId) {
      throw new TaskError(4, "The delivery authorization changed. Review the current branch before retrying.");
    }
    if (target && this.#running.has(targetKey(target))) {
      throw new TaskError(4, "Another delivery for this Git branch is in progress. Submit the request again later.");
    }
    const receipt: DeliveryReceipt = { requestId, taskId, projectId, target, authorizationId, attempts: [], at: Date.now(),
      state: target ? "checking" : "unauthorized",
      diagnostic: target ? undefined : "No final delivery branch is authorized for this task repository." };
    delivery.begin(receipt);
    if (target) {
      const key = targetKey(target);
      const run = this.#deliver(target, receipt).catch((error) => console.error("Unable to record delivery result", error))
        .finally(() => { this.#running.delete(key); });
      this.#running.set(key, run);
    }
    return receipt;
  }

  async #repository(target: DeliveryTarget): Promise<Project> {
    const project = await this.#options.readRepository(target.taskId, target.projectId);
    if (project.gitRoot !== target.repository || await integrationGitDirectory(project) !== target.gitDirectory) {
      throw new TaskError(4, "The authorized delivery repository changed");
    }
    return project;
  }

  #checkAuthorization(target: DeliveryTarget): void {
    if (this.#options.store.delivery.target(target.taskId, target.projectId)?.id !== target.id) {
      throw new TaskError(4, "Final delivery authorization was revoked or changed");
    }
  }

  async #branchTip(target: DeliveryTarget): Promise<string> {
    if (await gitWorktreeStatus(target.repository, "none")) {
      throw new TaskError(4, "The registered worktree has uncommitted changes");
    }
    const tip = await readIntegrationRef(target);
    if (!tip) throw new TaskError(4, "The authorized local delivery branch no longer exists");
    if (await integrationRefIsOccupied(target)) throw new TaskError(4, "The delivery branch is checked out in a worktree");
    return tip;
  }

  async #source(target: DeliveryTarget): Promise<{ integration: IntegrationTarget; receipt: IntegrationReceipt; commit: string }> {
    const { store } = this.#options;
    const integration = store.integration.target(target.taskId, target.projectId);
    const receipt = store.integration.latestIntegrated(target.taskId, target.projectId);
    if (!integration || integration.gitDirectory !== target.gitDirectory || integration.repository !== target.repository ||
        !receipt?.candidateCommit || receipt.observedCommit !== receipt.candidateCommit ||
        receipt.candidateChecks?.length !== integration.checks.length ||
        !receipt.candidateChecks.every(({ command, exitCode }, index) => command === integration.checks[index] && exitCode === 0)) {
      throw new TaskError(4, "No checked integration result is available for this repository");
    }
    if (await readIntegrationRef(integration) !== receipt.candidateCommit) {
      throw new TaskError(4, "The integration reference does not match the latest checked result");
    }
    return { integration, receipt, commit: receipt.candidateCommit };
  }

  async #deliver(target: DeliveryTarget, initial: DeliveryReceipt): Promise<void> {
    const { store, state } = this.#options;
    let receipt = initial;
    const save = (change: Partial<DeliveryReceipt>) => { receipt = store.delivery.update(receipt, change); };
    try {
      const project = await this.#repository(target);
      this.#checkAuthorization(target);
      const source = await this.#source(target);
      save({ sourceCommit: source.commit, integrationRef: source.integration.ref, integrationSequence: source.receipt.sequence });
      const parent = join(state, "delivery");
      await privateRunDirectory(parent, true);
      const directory = join(parent, randomUUID());
      await privateRunDirectory(directory);
      for (let attemptNumber = 1; attemptNumber <= 3; attemptNumber++) {
        this.#requireRunning();
        this.#checkAuthorization(target);
        const previousCommit = await this.#branchTip(target);
        let attempt: DeliveryAttempt = { previousCommit };
        const priorAttempts = receipt.attempts;
        const recordAttempt = (change: Partial<DeliveryAttempt>) => {
          attempt = { ...attempt, ...change };
          save({ attempts: [...priorAttempts, attempt] });
        };
        recordAttempt({});
        const combination = await combineCommits(target.repository, previousCommit, source.commit);
        if ("conflictPaths" in combination) {
          const observedCommit = await this.#branchTip(target);
          recordAttempt({ ...combination, observedCommit });
          if (observedCommit !== previousCommit) continue;
          save({ state: "conflict", diagnostic: "The checked integration and delivery branch have Git merge conflicts" });
          return;
        }
        const candidateCommit = combination.commit;
        const worktree = join(directory, String(attemptNumber));
        recordAttempt({ candidateCommit, worktree });
        const checkout = { project, ref: target.ref, resolvedRef: target.ref, commit: candidateCommit, worktree };
        await createDispatchWorktree(checkout);
        const passed = await runIntegrationChecks(checkout, source.integration.checks,
          this.#stop.signal, (checks) => recordAttempt({ checks }));
        await this.#repository(target);
        const currentSource = await this.#source(target);
        if (currentSource.commit !== source.commit) throw new TaskError(4, "The checked integration changed during delivery. Submit a new request.");
        const observedCommit = await this.#branchTip(target);
        recordAttempt({ observedCommit });
        this.#requireRunning();
        this.#checkAuthorization(target);
        if (observedCommit !== previousCommit) continue;
        if (!passed) {
          save({ state: "check-failed", diagnostic: "Checks failed for the combined delivery candidate" });
          return;
        }
        if (candidateCommit === previousCommit) {
          save({ state: "delivered" });
          return;
        }
        save({ state: "advancing" });
        let observed: string | null;
        try {
          await advanceIntegrationRef(target, previousCommit, candidateCommit, `Lounge delivery ${target.taskId}/${receipt.requestId}`);
          observed = candidateCommit;
        } catch (error) {
          try {
            observed = await readIntegrationRef(target);
          } catch (readError) {
            save({ state: "unknown", diagnostic: `Could not verify Git delivery: ${gitDiagnostic(readError)}` });
            return;
          }
          if (observed === previousCommit) throw error;
        }
        recordAttempt({ observedCommit: observed });
        if (observed === candidateCommit) {
          save({ state: "delivered" });
          return;
        }
        if (!observed) {
          save({ state: "blocked", diagnostic: "The delivery branch disappeared before Git could advance it" });
          return;
        }
        save({ state: "checking" });
      }
      save({ state: "target-moved", diagnostic: "The delivery branch repeatedly moved during checks. Submit a new request to retry." });
    } catch (error) {
      const diagnostic = gitDiagnostic(error);
      const revoked = store.delivery.target(target.taskId, target.projectId)?.id !== target.id;
      save({ state: this.#stop.signal.aborted ? "interrupted" : revoked ? "unauthorized" : "blocked", diagnostic });
    }
  }

  async #recover(): Promise<void> {
    const { delivery } = this.#options.store;
    for (const receipt of delivery.advancing()) {
      const target = receipt.target!;
      const attempt = receipt.attempts.at(-1)!;
      try {
        await this.#repository(target);
        const observedCommit = await readIntegrationRef(target);
        const attempts = [...receipt.attempts.slice(0, -1), { ...attempt, observedCommit }];
        if (observedCommit === attempt.candidateCommit) {
          delivery.update(receipt, { state: "delivered", attempts });
        } else if (observedCommit === attempt.previousCommit) {
          delivery.update(receipt, { state: "interrupted", attempts, diagnostic: "Stopped before Git delivery. Submit a new request to retry." });
        } else {
          delivery.update(receipt, { state: "unknown", attempts, diagnostic: "The delivery branch moved before the prior write could be verified." });
        }
      } catch (error) {
        delivery.update(receipt, { state: "unknown", diagnostic: `Could not verify Git delivery: ${gitDiagnostic(error)}` });
      }
    }
  }

  async #cleanupWorktrees(taskId: string, projectId?: string, includeAbandoned = false): Promise<{
    removed: string[];
    skipped: string[];
  }> {
    const { store, state } = this.#options;
    const members = projectId ? [store.repository(taskId, projectId)] : store.repositories(taskId);
    const overviews = new Map<string, DeliveryOverview>(
      (await Promise.all(members.map(async ({ project }) => [project.id, await this.overview(taskId, project.id)] as const))),
    );
    const allowedRoots = [join(state, "dispatch"), join(state, "delivery"), join(state, "integration")];
    const removed: string[] = [];
    const skipped: string[] = [];
    const dispatches = store.dispatches.list(taskId)
      .filter((d) => !projectId || d.target.project.id === projectId);
    for (const d of dispatches) {
      if (d.target.executionMode === "in-place") continue;
      if (["pending", "running"].includes(d.state)) {
        skipped.push(d.target.worktree);
        continue;
      }
      const handoff = store.dispatches.handoff(taskId, d.id);
      if (handoff && ["waiting", "review"].includes(handoff.state)) {
        skipped.push(d.target.worktree);
        continue;
      }
      const delivered = overviews.get(d.target.project.id)?.state === "delivered";
      const disposable = ["denied", "stale"].includes(d.state) || delivered
        || (includeAbandoned && ["complete", "interrupted", "failed", "blocked", "unknown"].includes(d.state));
      if (!disposable) {
        skipped.push(d.target.worktree);
        continue;
      }
      const root = d.target.project.gitRoot ?? d.target.project.path;
      if (await removeDispatchWorktree(root, d.target.worktree, allowedRoots)) removed.push(d.target.worktree);
    }
    for (const r of store.delivery.receipts(taskId, projectId)) {
      if (["checking", "advancing"].includes(r.state)) continue;
      const root = r.target?.repository;
      if (!root) continue;
      for (const attempt of r.attempts) {
        if (attempt.worktree && await removeDispatchWorktree(root, attempt.worktree, allowedRoots)) {
          removed.push(attempt.worktree);
        }
      }
    }
    return { removed: [...new Set(removed)], skipped: [...new Set(skipped)] };
  }

  #requireRunning(): void {
    if (this.#stop.signal.aborted) throw new TaskError(3, "Lounge daemon is stopping");
  }
}
