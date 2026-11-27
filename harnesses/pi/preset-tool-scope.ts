import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { VERSION } from "@earendil-works/pi-coding-agent";
import { getCurrentTools } from "@earendil-works/pi-ai";
import { accessSync, constants, statSync } from "node:fs";
import { isAbsolute, delimiter, join } from "node:path";

interface PresetEnvironment {
  preset: { id: string; name: string; version: string; purpose: string };
  definitionDigest: string;
  revisionPolicy: "exact";
  skillSummaries: string[] | null;
  capabilities: Record<string, string[]>;
  customizations: string[];
  deviceRequirements: { id: string; purpose: string; required: boolean; kind?: string }[];
  scope: { write: string; delegation: string };
}

function commandAvailable(value: string | undefined): boolean {
  if (!value) return false;
  const candidates = isAbsolute(value) ? [value] : (process.env.PATH ?? "").split(delimiter).map(path => join(path, value));
  for (const candidate of candidates) {
    try {
      if (!statSync(candidate).isFile()) continue;
      accessSync(candidate, constants.X_OK);
      return true;
    } catch { /* Check the next PATH entry. */ }
  }
  return false;
}

function bindingVariable(id: string): string {
  return `WARDROBE_DEVICE_${id.toUpperCase().replaceAll("-", "_")}`;
}

export default function presetToolScope(pi: ExtensionAPI) {
  const definition: PresetEnvironment = /* Preset environment */ {
    preset: { id: "", name: "", version: "", purpose: "" },
    definitionDigest: "",
    revisionPolicy: "exact", skillSummaries: null,
    capabilities: {}, customizations: [], deviceRequirements: [], scope: { write: "", delegation: "" },
  };
  const allowed = new Set(Object.values(definition.capabilities).flat());
  const summaries = definition.skillSummaries === null ? null : new Set(definition.skillSummaries);
  const launchBindings = new Set(definition.deviceRequirements.filter(({ id }) => process.env[bindingVariable(id)])
    .map(({ id }) => id));
  let modelContext: { sessionId: string; model: string; tools: Set<string> } | undefined;

  pi.on("tool_execution_start", ({ toolName }) => {
    if (!allowed.has(toolName)) return;
    pi.appendEntry("lounge.capability-called", { toolName });
  });

  function restrictActiveTools() {
    const active = pi.getActiveTools();
    const scoped = active.filter((name) => allowed.has(name));
    if (scoped.length !== active.length) pi.setActiveTools(scoped);
  }

  pi.on("session_start", () => {
    modelContext = undefined;
    restrictActiveTools();
  });
  pi.on("before_agent_start", (event) => {
    restrictActiveTools();
    event.systemPromptOptions.selectedTools = event.systemPromptOptions.selectedTools.filter(
      (name) => allowed.has(name),
    );
    if (summaries !== null) {
      event.systemPromptOptions.skills = event.systemPromptOptions.skills.filter(({ name }) => summaries.has(name));
    }
  });
  pi.on("context_with_system", ({ messages }, ctx) => {
    if (ctx.model) {
      modelContext = { sessionId: ctx.sessionManager.getSessionId(), model: `${ctx.model.provider}/${ctx.model.id}`,
        tools: new Set(getCurrentTools(messages).map(({ name }) => name)) };
    }
  });
  pi.on("tool_call", ({ toolName }) => {
    if (!allowed.has(toolName)) return { block: true, reason: "Tool is outside this Preset's Capability list." };
  });

  pi.registerCommand("lounge-environment", {
    description: "Inspect the active Agent Lounge Preset environment",
    handler: async (_args, ctx) => {
      const activeTools = pi.getActiveTools();
      const registeredTools = new Set(pi.getAllTools().map(({ name }) => name));
      const model = ctx.model ? `${ctx.model.provider}/${ctx.model.id}` : "unknown";
      const observed = modelContext && modelContext.sessionId === ctx.sessionManager.getSessionId()
        && modelContext.model === model ? modelContext : undefined;
      const entries = ctx.sessionManager.getBranch().filter(entry => entry.type === "custom");
      const priorCalls = entries
        .filter(entry => entry.customType === "lounge.capability-called")
        .map(entry => (entry.data as { toolName?: string } | undefined)?.toolName)
        .filter((name): name is string => typeof name === "string");
      const revision = process.env.WARDROBE_NATIVE_PROFILE ?? null;
      const nativeEntry = entries.findLast(entry => entry.customType === "wardrobe.preset");
      const nativePreset = nativeEntry?.data as { profile?: string; revision?: string } | undefined;
      const sessionRevision = nativePreset?.profile === revision ? nativePreset?.revision ?? null : null;
      const verified = revision ? entries.findLast(entry => {
        if (entry.customType !== "wardrobe.native-result") return false;
        const result = entry.data as { ok?: boolean; state?: string; profile?: string } | undefined;
        return result?.ok === true && result.state === "verified" && result.profile === revision;
      }) : undefined;
      const branch = async (args: string[]) => {
        const result = await pi.exec("git", ["-C", ctx.cwd, ...args], { cwd: ctx.cwd, timeout: 2000 });
        return result.code === 0 ? result.stdout.trim() || null : null;
      };
      const [projectRoot, gitBranch, worktree] = await Promise.all([
        branch(["rev-parse", "--show-toplevel"]),
        branch(["branch", "--show-current"]),
        branch(["rev-parse", "--show-prefix"]),
      ]);
      const report = {
        harness: { name: "Pi", frontend: ctx.mode },
        runtime: { pi: VERSION, node: process.version },
        project: { cwd: ctx.cwd, root: projectRoot, gitBranch, worktreePrefix: worktree },
        model,
        preset: { definition: definition.preset, revision, revisionPolicy: definition.revisionPolicy,
          selectionMode: sessionRevision && process.env.WARDROBE_NATIVE_RESUME ? "session-binding" : "unknown", sessionRevision,
          skillSummaries: definition.skillSummaries },
        toolVisibility: { source: observed ? "pi-context_with_system" : "unknown", model: observed?.model ?? null },
        customizations: definition.customizations,
        resources: Object.entries(definition.capabilities).map(([id, tools]) => {
          const states = tools.map(tool => ({
            name: tool,
            registered: registeredTools.has(tool),
            visible: observed?.tools.has(tool) ?? "unknown",
            active: activeTools.includes(tool),
            called: priorCalls.includes(tool),
          }));
          return {
            capability: id,
            installed: "unknown",
            registered: states.some(tool => tool.registered),
            visible: observed ? states.some(tool => tool.visible === true) : "unknown",
            active: states.some(tool => tool.active),
            called: states.some(tool => tool.called),
            tools: states,
          };
        }),
        verification: verified ? { state: "recorded", receipt: { source: "wardrobe.verify", revision, at: verified.timestamp } }
          : { state: "unknown", receipt: null },
        permissions: { projectTrusted: ctx.isProjectTrusted(), presetScope: definition.scope, otherGrants: "unknown" },
        deviceRequirements: definition.deviceRequirements.map(({ id, required, kind }) => {
          const value = process.env[bindingVariable(id)];
          return {
            id, required,
            state: kind !== "command" ? "unsupported" : commandAvailable(value) ? "available" : "missing",
            boundAtLaunch: launchBindings.has(id),
          };
        }),
      };
      pi.appendEntry("lounge.environment", report);
      ctx.ui.notify(JSON.stringify(report, null, 2), "info");
    },
  });
}
