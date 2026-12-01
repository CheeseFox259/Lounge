import { execFile } from "node:child_process";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { promisify } from "node:util";
import type { AgentTool, AgentToolParams } from "@earendil-works/pi-agent-core";
import { obj, oneOf, opt, str } from "@earendil-works/pi-schema";
import { TaskError } from "./task-protocol.ts";
import type { HomePlan } from "./task-protocol.ts";

type CliLocation = { cli: string; home: string; source: boolean };
type CliDocument = {
  schemaVersion: 1;
  status: string;
  facts: Record<string, unknown>;
  unknowns: string[];
  diagnostics: string[];
  nextActions: string[];
};
type SavedPlan = { digest: string; scope: string; approvable: boolean; intent: { command: string } };

const exec = promisify(execFile);

export function homeCli({ cli, home, source }: CliLocation) {
  return async (args: string[], signal?: AbortSignal): Promise<CliDocument> => {
    let output: string;
    try {
      ({ stdout: output } = await exec(cli, ["--home", home, ...(source ? ["--source"] : []), "--json", ...args], {
        signal, timeout: 12_000, maxBuffer: 4 * 1024 * 1024,
      }));
    } catch (error) {
      const failed = error as { stdout?: unknown; code?: unknown };
      if (typeof failed.stdout !== "string" || !failed.stdout || typeof failed.code !== "number") {
        throw new TaskError(3, "Unable to query the selected Home with the Lounge CLI.");
      }
      output = failed.stdout;
    }
    return JSON.parse(output) as CliDocument;
  };
}

type HomeCli = ReturnType<typeof homeCli>;

export function readHomeFact<T>(document: CliDocument, fact: string): T {
  if (document.status !== "ok") {
    const codes: Record<string, number> = { failed: 1, "usage-error": 2, blocked: 3, conflict: 4, partial: 5 };
    throw new TaskError(codes[document.status] ?? 3, document.diagnostics[0] ?? "Unable to read Home.");
  }
  return document.facts[fact] as T;
}

function tool<S extends object>(name: string, description: string, parameters: S,
  call: (args: AgentToolParams<S>, signal?: AbortSignal) => Promise<CliDocument>,
): AgentTool<S, CliDocument> {
  return {
    name, label: name, description, parameters,
    execute: async (_toolCallId, args, signal) => {
      const document = await call(args, signal);
      return {
        content: [{ type: "text", text: JSON.stringify(document) }],
        details: document,
        isError: document.status !== "ok",
      };
    },
  };
}

function option(flag: string, value?: string): string[] {
  return value === undefined ? [] : [`--${flag}=${value}`];
}

function canApprove(document: CliDocument, home: string): SavedPlan | undefined {
  const plan = document.facts.plan as SavedPlan | undefined;
  if (document.status === "ok" && plan?.approvable && plan.scope === `home:${home}`) return plan;
}

function invalid(diagnostic: string): CliDocument {
  return { schemaVersion: 1, status: "usage-error", facts: {}, unknowns: [], diagnostics: [diagnostic], nextActions: [] };
}

export function homeTools(run: HomeCli, home: string, state: string, publish: (plan: HomePlan) => void) {
  async function preview(args: string[], signal?: AbortSignal): Promise<CliDocument> {
    const document = await run(args, signal);
    const plan = canApprove(document, home);
    if (plan) publish({ digest: plan.digest, command: plan.intent.command });
    return document;
  }

  async function withCandidate(
    module: string, action: string, id: string, flags: string[], candidate: { name: string; text: string },
    signal?: AbortSignal,
  ): Promise<CliDocument> {
    const directory = await mkdtemp(join(state, "home-candidate-"));
    const path = join(directory, candidate.name);
    let saved = false;
    try {
      await writeFile(path, candidate.text, { flag: "wx", mode: 0o600, signal });
      const document = await run([module, action, ...flags, ...option("from", path), "--", id], signal);
      const plan = canApprove(document, home);
      if (plan) {
        saved = true;
        publish({ digest: plan.digest, command: plan.intent.command });
      }
      return document;
    } finally {
      // The existing planner checks the original candidate again at apply time.
      if (!saved) await rm(directory, { recursive: true, force: true });
    }
  }

  return [
    tool("home_project_read", "List project registrations or read the location and guidance for one registered ID.",
      obj({ id: opt(str()) }),
      ({ id }, signal) => run(id === undefined ? ["project", "list"] : ["project", "show", "--by-id", "--", id], signal)),
    tool("home_project_preview", "Prepare a reviewable Home plan to add, update or remove a project registration. The user applies it from the approval screen.",
      obj({
        action: oneOf(["add", "update", "remove"]), id: str(), path: opt(str()),
        category: opt(str()), name: opt(str()), lifecycle: opt(oneOf(["active", "maintenance", "paused", "archived"])),
        guidance: opt(str()),
      }),
      ({ action, id, path, category, name, lifecycle, guidance }, signal) => preview(
        ["project", action, ...option("path", path), ...option("category", category), ...option("name", name),
          ...option("lifecycle", lifecycle), ...option("guidance", guidance), "--", id], signal)),
    tool("home_knowledge_read", "List Bookshelf notes or read one note by its registered Markdown path.",
      obj({ id: opt(str()) }),
      ({ id }, signal) => run(id === undefined ? ["bookshelf", "list"] : ["bookshelf", "show", "--", id], signal)),
    tool("home_knowledge_preview", "Prepare a Bookshelf Change Plan. For add or update, supply the complete Markdown.",
      obj({ action: oneOf(["add", "update", "remove"]), id: str(), markdown: opt(str()) }),
      ({ action, id, markdown }, signal) => markdown !== undefined && action !== "remove"
        ? withCandidate("bookshelf", action, id, [], { name: "note.md", text: markdown }, signal)
        : preview(["bookshelf", action, "--", id], signal)),
    tool("home_preset_read", "List Presets, show a definition, recover a draft, or review the draft or a revision.",
      obj({ action: oneOf(["list", "show", "draft", "review"]), id: opt(str()), revision: opt(str()) }),
      ({ action, id, revision }, signal) => run(
        ["preset", action, ...option("revision", revision), ...(id === undefined ? [] : ["--", id])], signal)),
    tool("home_preset_preview",
      "Prepare a Home plan to create, edit, update, save or roll back a Preset. "
        + "For create, use a complete definition as JSON text, a sourcePreset ID (or 'current' with task), "
        + "or a blank draft with a name. Edit and update accept complete definition JSON text. "
        + "Saving requires an existing draft and rollback requires an exact revision.",
      obj({
        action: oneOf(["create", "edit", "update", "save", "rollback"]), id: str(),
        definition: opt(str()), sourcePreset: opt(str()), name: opt(str()), revision: opt(str()), task: opt(str()),
      }),
      async ({ action, id, definition, sourcePreset, name, revision, task }, signal) => {
        if (sourcePreset !== undefined && (definition !== undefined || action !== "create"
          || !/^[a-zA-Z0-9_-]+(?:\/[a-zA-Z0-9_-]+)*$/.test(sourcePreset))) {
          return invalid("Use sourcePreset only when creating a draft and supply a Preset identity or 'current'.");
        }
        const flags = [...option("name", name), ...option("revision", revision), ...option("task", task)];
        if (definition !== undefined) {
          return withCandidate("preset", action, id, flags, { name: "preset.json", text: definition }, signal);
        }
        return preview(["preset", action, ...flags, ...option("from", sourcePreset), "--", id], signal);
      }),
  ];
}
