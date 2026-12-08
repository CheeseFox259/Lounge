import type { DatabaseSync } from "node:sqlite";
import type { AgentTool, AgentToolParams } from "@earendil-works/pi-agent-core";
import { arr, int, obj, opt, str, unsafe } from "@earendil-works/pi-schema";
import { TaskError } from "../task-protocol.ts";

export type PlanMode = "direct" | "checklist" | "dag" | "completed" | "abandoned";
export type ChecklistItemStatus = "pending" | "in_progress" | "completed" | "skipped" | "blocked";
export type WorkItemStatus = "pending" | "ready" | "running" | "completed" | "failed" | "blocked" | "skipped";

export type ChecklistItem = {
  id: string;
  taskId: string;
  revision: number;
  order: number;
  title: string;
  status: ChecklistItemStatus;
  notes?: string;
  updatedAt: number;
};

export type WorkItemRecord = {
  id: string;
  taskId: string;
  planRevision: number;
  title: string;
  status: WorkItemStatus;
  deps: string[];
  ownerAgentId?: string;
  updatedAt: number;
};

export type EmergencePlanState = {
  mode: PlanMode;
  revision: number;
  summary: string;
  checklist: ChecklistItem[];
  workItems: WorkItemRecord[];
};

function assertAcyclicWorkItems(items: readonly { id: string; deps?: readonly string[] }[]): void {
  const byId = new Set(items.map((item) => item.id));
  for (const item of items) {
    for (const dep of item.deps ?? []) {
      if (!byId.has(dep)) {
        throw new TaskError(2, `Work item ${item.id} references unknown dependency: ${dep}`);
      }
    }
  }
  const state = new Map<string, 1 | 2>(); // 1 = visiting, 2 = done
  const edges = new Map(items.map((item) => [item.id, item.deps ?? []]));

  const visit = (id: string) => {
    const current = state.get(id);
    if (current === 1) {
      throw new TaskError(4, `Cyclic dependency detected involving work item: ${id}`);
    }
    if (current === 2) return;
    state.set(id, 1);
    for (const dep of edges.get(id) ?? []) visit(dep);
    state.set(id, 2);
  };

  for (const item of items) visit(item.id);
}

/**
 * Emergent planning store: zero planning overhead by default (`direct` mode with no DB rows),
 * optional lightweight checklist or dependency DAG when complexity emerges, and free de-escalation
 * with zero rigid E_PHASE_POLICY lockouts.
 */
export class EmergencePlanner {
  readonly #db: DatabaseSync;
  readonly #transaction: <T>(run: () => T) => T;

  constructor(db: DatabaseSync, transaction: <T>(run: () => T) => T) {
    this.#db = db;
    this.#transaction = transaction;
  }

  getState(taskId: string): EmergencePlanState {
    const latest = this.#db.prepare(`
      SELECT revision, status, summary FROM plan_revision
      WHERE task_id = ? ORDER BY revision DESC LIMIT 1
    `).get(taskId) as { revision: number; status: PlanMode; summary: string } | undefined;

    if (!latest) {
      return { mode: "direct", revision: 0, summary: "", checklist: [], workItems: [] };
    }

    const checklistRows = this.#db.prepare(`
      SELECT id, task_id, revision, item_order, title, status, notes, updated_at
      FROM task_checklist WHERE task_id = ? AND revision = ? ORDER BY item_order ASC
    `).all(taskId, latest.revision) as Array<{
      id: string; task_id: string; revision: number; item_order: number; title: string;
      status: ChecklistItemStatus; notes: string | null; updated_at: number;
    }>;

    const workItemRows = this.#db.prepare(`
      SELECT id, task_id, plan_revision, title, status, deps_json, owner_agent_id, updated_at
      FROM work_item_revision WHERE task_id = ? AND plan_revision = ? ORDER BY rowid ASC
    `).all(taskId, latest.revision) as Array<{
      id: string; task_id: string; plan_revision: number; title: string; status: WorkItemStatus;
      deps_json: string; owner_agent_id: string | null; updated_at: number;
    }>;

    return {
      mode: latest.status,
      revision: latest.revision,
      summary: latest.summary,
      checklist: checklistRows.map((row) => ({
        id: row.id,
        taskId: row.task_id,
        revision: row.revision,
        order: row.item_order,
        title: row.title,
        status: row.status,
        ...(row.notes !== null && { notes: row.notes }),
        updatedAt: row.updated_at,
      })),
      workItems: workItemRows.map((row) => ({
        id: row.id,
        taskId: row.task_id,
        planRevision: row.plan_revision,
        title: row.title,
        status: row.status,
        deps: JSON.parse(row.deps_json) as string[],
        ...(row.owner_agent_id !== null && { ownerAgentId: row.owner_agent_id }),
        updatedAt: row.updated_at,
      })),
    };
  }

  setChecklist(
    taskId: string,
    items: readonly { id: string; title: string; status: ChecklistItemStatus; notes?: string }[],
    options: { summary?: string; expectedRevision?: number } = {},
  ): EmergencePlanState {
    return this.#transaction(() => {
      const current = this.getState(taskId);
      if (options.expectedRevision !== undefined && options.expectedRevision !== current.revision) {
        throw new TaskError(4, `Concurrent plan revision conflict (expected ${options.expectedRevision}, actual ${current.revision})`);
      }
      const nextRev = current.revision + 1;
      const now = Date.now();
      const allSettled = items.length > 0 && items.every((item) => item.status === "completed" || item.status === "skipped");
      const mode: PlanMode = items.length === 0 ? "direct" : allSettled ? "completed" : "checklist";
      this.#db.prepare(
        "INSERT INTO plan_revision(task_id, revision, status, summary, updated_at) VALUES (?, ?, ?, ?, ?)",
      ).run(taskId, nextRev, mode, options.summary ?? current.summary ?? "", now);

      const ins = this.#db.prepare(`
        INSERT INTO task_checklist(id, task_id, revision, item_order, title, status, notes, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
      `);
      items.forEach((item, index) => {
        ins.run(`${taskId}:${nextRev}:${item.id}`, taskId, nextRev, index, item.title, item.status, item.notes ?? null, now);
      });
      return this.getState(taskId);
    });
  }

  /** Escalate cleanly into a dependency-aware DAG and promote unblocked leaves to `ready`. */
  setWorkItems(
    taskId: string,
    items: readonly { id: string; title: string; status?: WorkItemStatus; deps?: readonly string[]; ownerAgentId?: string }[],
    options: { summary?: string; expectedRevision?: number } = {},
  ): EmergencePlanState {
    assertAcyclicWorkItems(items);
    return this.#transaction(() => {
      const current = this.getState(taskId);
      if (options.expectedRevision !== undefined && options.expectedRevision !== current.revision) {
        throw new TaskError(4, `Concurrent plan revision conflict (expected ${options.expectedRevision}, actual ${current.revision})`);
      }
      const nextRev = current.revision + 1;
      const now = Date.now();
      this.#db.prepare(
        "INSERT INTO plan_revision(task_id, revision, status, summary, updated_at) VALUES (?, ?, ?, ?, ?)",
      ).run(taskId, nextRev, items.length === 0 ? "direct" : "dag", options.summary ?? current.summary ?? "", now);

      const ins = this.#db.prepare(`
        INSERT INTO work_item_revision(id, task_id, plan_revision, title, status, deps_json, owner_agent_id, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
      `);
      for (const item of items) {
        ins.run(
          item.id, taskId, nextRev, item.title, item.status ?? "pending",
          JSON.stringify([...(item.deps ?? [])]), item.ownerAgentId ?? null, now,
        );
      }
      this.#promoteReadyWorkItemsLocked(taskId, nextRev);
      return this.getState(taskId);
    });
  }

  updateWorkItemStatus(taskId: string, itemId: string, status: WorkItemStatus): EmergencePlanState {
    return this.#transaction(() => {
      const current = this.getState(taskId);
      if (current.revision === 0) {
        throw new TaskError(3, `Task ${taskId} has no active structured plan`);
      }
      const now = Date.now();
      const info = this.#db.prepare(
        "UPDATE work_item_revision SET status = ?, updated_at = ? WHERE task_id = ? AND plan_revision = ? AND id = ?",
      ).run(status, now, taskId, current.revision, itemId);
      if (Number(info.changes) === 0) {
        throw new TaskError(3, `Unknown work item ${itemId} in revision ${current.revision}`);
      }
      this.#promoteReadyWorkItemsLocked(taskId, current.revision);
      return this.getState(taskId);
    });
  }

  /** Free de-escalation back to direct execution with zero phase-policy lockout. */
  deescalateToDirect(taskId: string, options: { summary?: string; expectedRevision?: number } = {}): EmergencePlanState {
    return this.setChecklist(taskId, [], {
      summary: options.summary ?? "De-escalated to direct execution",
      expectedRevision: options.expectedRevision,
    });
  }

  /** Orca-style SQL `json_each(deps_json)` readiness promotion inside SQLite. */
  #promoteReadyWorkItemsLocked(taskId: string, planRevision: number): number {
    const info = this.#db.prepare(`
      UPDATE work_item_revision
      SET status = 'ready', updated_at = ?
      WHERE task_id = ?
        AND plan_revision = ?
        AND status = 'pending'
        AND NOT EXISTS (
          SELECT 1
          FROM json_each(work_item_revision.deps_json) AS d
          LEFT JOIN work_item_revision AS dep
            ON dep.id = d.value
            AND dep.task_id = work_item_revision.task_id
            AND dep.plan_revision = work_item_revision.plan_revision
          WHERE dep.id IS NULL OR dep.status != 'completed'
        )
    `).run(Date.now(), taskId, planRevision);
    return Number(info.changes);
  }
}

export function emergenceModelTools(planner: EmergencePlanner, taskId: string): AgentTool<any, unknown>[] {
  function tool<S extends object>(
    name: string,
    description: string,
    parameters: S,
    run: (args: Record<string, unknown>) => unknown,
  ): AgentTool<S, unknown> {
    return {
      name,
      label: name,
      description,
      parameters,
      execute: async (_id, args: AgentToolParams<S>) => {
        const result = run(args as Record<string, unknown>);
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: result };
      },
    };
  }

  return [
    tool(
      "lounge_plan_state",
      "Read the current optional plan revision, checklist, and work items for this task.",
      obj({}),
      () => planner.getState(taskId),
    ),
    tool(
      "lounge_update_checklist",
      "Optionally adopt or update a lightweight checklist for emergent complexity, or pass an empty items array to de-escalate back to direct execution.",
      obj({
        summary: opt(str()),
        expectedRevision: opt(int({ minimum: 0 })),
        items: arr(obj({
          id: str(),
          title: str(),
          status: unsafe<string>({ type: "string", enum: ["pending", "in_progress", "completed", "skipped", "blocked"] }),
          notes: opt(str()),
        })),
      }),
      (args) => planner.setChecklist(
        taskId,
        ((args.items as Array<{ id: string; title: string; status: ChecklistItemStatus; notes?: string }>) ?? []),
        {
          ...(typeof args.summary === "string" ? { summary: args.summary } : {}),
          ...(typeof args.expectedRevision === "number" ? { expectedRevision: args.expectedRevision } : {}),
        },
      ),
    ),
    tool(
      "lounge_plan_work_items",
      "Escalate or revise a dependency-aware DAG of work items when emergent multi-step coordination is needed.",
      obj({
        summary: opt(str()),
        expectedRevision: opt(int({ minimum: 0 })),
        items: arr(obj({
          id: str(),
          title: str(),
          status: opt(unsafe<string>({ type: "string", enum: ["pending", "ready", "running", "completed", "failed", "blocked", "skipped"] })),
          deps: opt(arr(str())),
          ownerAgentId: opt(str()),
        })),
      }),
      (args) => planner.setWorkItems(
        taskId,
        ((args.items as Array<{ id: string; title: string; status?: WorkItemStatus; deps?: string[]; ownerAgentId?: string }>) ?? []),
        {
          ...(typeof args.summary === "string" ? { summary: args.summary } : {}),
          ...(typeof args.expectedRevision === "number" ? { expectedRevision: args.expectedRevision } : {}),
        },
      ),
    ),
  ];
}
