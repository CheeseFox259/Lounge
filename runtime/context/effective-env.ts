import { lstatSync, readFileSync, realpathSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import type { AgentTool } from "@earendil-works/pi-agent-core";
import { loadSkillsFromDir, type ResourceDiagnostic, type Skill } from "@earendil-works/pi-coding-agent";
import { obj, opt, str, unsafe } from "@earendil-works/pi-schema";

export const SCOPE_PRECEDENCE = [
  "builtin",
  "product",
  "home-shared",
  "project-local",
  "role-preset",
  "task-override",
] as const;

export type ScopeSource = (typeof SCOPE_PRECEDENCE)[number];
export type EnforcementLevel = "enforced" | "advisory" | "unsupported";

export type SkillRoot = { scope: ScopeSource; dir: string };

export type DeclaredMcpServer = { name: string; approved: boolean; reason?: string };

export type ResolvedSkill = Skill & { scope: ScopeSource };

export type BlockedCapability = {
  kind: "skill" | "tool" | "mcp";
  name: string;
  scope?: ScopeSource;
  reason: string;
};

export type FailedCapability = {
  kind: "skill" | "tool" | "mcp";
  name: string;
  path?: string;
  diagnostic: string;
};

export type CapabilityEnforcement = {
  tools: EnforcementLevel;
  skills: EnforcementLevel;
  mcp: EnforcementLevel;
  notes: string[];
};

export type EffectiveEnvironmentSummary = {
  harness: string;
  role?: string;
  declaredSkills: string[];
  resolvedSkills: string[];
  loadedSkills: string[];
  visibleSkills: string[];
  declaredTools: string[];
  loadedTools: string[];
  declaredMcp: string[];
  loadedMcp: string[];
  blocked: BlockedCapability[];
  failed: FailedCapability[];
  enforcement: CapabilityEnforcement;
};

export type EffectiveEnvironment = {
  harness: string;
  role?: string;
  declared: { skills: string[]; tools: string[]; mcpServers: string[]; instructions: string[] };
  resolved: { skills: ResolvedSkill[]; tools: string[]; mcpServers: string[]; instructions: string[] };
  loaded: { skills: ResolvedSkill[]; tools: string[]; mcpServers: string[]; diagnostics: string[]; rawDiagnostics: ResourceDiagnostic[] };
  visible: { skills: ResolvedSkill[]; tools: string[] };
  blocked: BlockedCapability[];
  failed: FailedCapability[];
  capabilityEnforcement: CapabilityEnforcement;
  summary: EffectiveEnvironmentSummary;
};

export type ResolveEffectiveEnvOptions = {
  harness: string;
  role?: string;
  declaredTools: readonly string[];
  allowedTools: readonly string[];
  skillRoots?: readonly SkillRoot[];
  allowedSkillRoots?: readonly string[];
  declaredMcp?: readonly DeclaredMcpServer[];
  instructions?: readonly string[];
  loadSkillsIntoRuntime?: boolean;
};

const MAX_DESCRIPTION_LEN = 1024;
const MAX_SKILL_READ_BYTES = 24 * 1024;

export function escapeXml(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&apos;");
}

/** Verify candidate resolves strictly within rootDir without symlink traversal outside rootDir. */
export function safeResolveWithin(rootDir: string, candidatePath: string): string | undefined {
  try {
    const canonicalRoot = realpathSync(rootDir);
    const resolvedTarget = resolve(canonicalRoot, candidatePath);
    const canonicalTarget = realpathSync(resolvedTarget);
    if (canonicalTarget === canonicalRoot || canonicalTarget.startsWith(`${canonicalRoot}/`)) {
      return canonicalTarget;
    }
    return undefined;
  } catch {
    return undefined;
  }
}

export type ParsedFrontmatter = {
  name: string;
  description: string;
  descriptionEscaped: string;
  disableModelInvocation: boolean;
  body: string;
};

/** Parse SKILL.md frontmatter cleanly without letting horizontal `---` in Markdown body truncate content. */
export function parseSkillFrontmatterSafe(markdown: string): ParsedFrontmatter {
  const normalized = markdown.replace(/\r\n/g, "\n");
  const open = normalized.startsWith("---\n");
  if (!open) throw new Error("SKILL.md missing opening YAML frontmatter delimiter");
  const closeIdx = normalized.indexOf("\n---\n", 4);
  if (closeIdx < 0) throw new Error("SKILL.md missing closing YAML frontmatter delimiter");
  const header = normalized.slice(4, closeIdx);
  const body = normalized.slice(closeIdx + 5).trim();
  const meta: Record<string, string> = {};
  for (const line of header.split("\n")) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const match = line.match(/^([a-z0-9-]+):\s*(.*)$/);
    if (!match) continue;
    meta[match[1]!] = match[2]!.trim().replace(/^["']|["']$/g, "");
  }
  const name = meta.name?.trim();
  const description = meta.description?.trim();
  if (!name || !description) {
    throw new Error("SKILL.md requires non-empty frontmatter name and description");
  }
  if (description.length > MAX_DESCRIPTION_LEN) {
    throw new Error(`SKILL.md description exceeds ${MAX_DESCRIPTION_LEN} characters`);
  }
  return {
    name,
    description,
    descriptionEscaped: escapeXml(description),
    disableModelInvocation: meta["disable-model-invocation"] === "true",
    body,
  };
}

function defaultEnforcement(harness: string, hasLoadedSkills: boolean, hasMcp: boolean): CapabilityEnforcement {
  if (harness === "pi") {
    return {
      tools: "enforced",
      skills: hasLoadedSkills ? "enforced" : "advisory",
      mcp: hasMcp ? "advisory" : "unsupported",
      notes: [
        "Pi Worker runs inside WorktreeSandbox with host-enforced customTools.",
        hasLoadedSkills
          ? "Skills are injected through Pi ResourceLoader.getSkills()."
          : "No approved runtime skills loaded for this execution.",
      ],
    };
  }
  if (harness === "codex") {
    return {
      tools: "enforced",
      skills: "advisory",
      mcp: "enforced",
      notes: [
        "Codex runtime isolation relies on app-server sandbox flags and disabled multi_agent features.",
      ],
    };
  }
  return {
    tools: "advisory",
    skills: "advisory",
    mcp: hasMcp ? "advisory" : "unsupported",
    notes: [`Harness ${harness} runs via native process boundaries; tool enforcement may be advisory.`],
  };
}

function scopeRank(scope: ScopeSource): number {
  return SCOPE_PRECEDENCE.indexOf(scope);
}

export function resolveEffectiveEnvironment(options: ResolveEffectiveEnvOptions): EffectiveEnvironment {
  const blocked: BlockedCapability[] = [];
  const failed: FailedCapability[] = [];
  const rawDiagnostics: ResourceDiagnostic[] = [];
  const declaredTools = [...new Set(options.declaredTools)];
  const allowedSet = new Set(options.allowedTools);
  const resolvedTools = declaredTools.filter((tool) => {
    if (allowedSet.has(tool)) return true;
    blocked.push({ kind: "tool", name: tool, reason: "outside approved scope operations" });
    return false;
  });

  const declaredMcp = [...new Set((options.declaredMcp ?? []).map((m) => m.name))];
  const resolvedMcp: string[] = [];
  for (const server of options.declaredMcp ?? []) {
    if (server.approved) {
      resolvedMcp.push(server.name);
    } else {
      blocked.push({
        kind: "mcp",
        name: server.name,
        reason: server.reason ?? "MCP server not approved by device or task scope",
      });
    }
  }

  const allowedRootsCanonical = (options.allowedSkillRoots ?? [])
    .map((root) => safeResolveWithin(root, "."))
    .filter((v): v is string => Boolean(v));

  const orderedRoots = [...(options.skillRoots ?? [])].sort((a, b) => scopeRank(a.scope) - scopeRank(b.scope));
  const declaredSkillNames = new Set<string>();
  const resolvedByName = new Map<string, ResolvedSkill>();

  for (const { scope, dir } of orderedRoots) {
    const dirCanonical = safeResolveWithin(dir, ".");
    if (!dirCanonical) {
      failed.push({ kind: "skill", name: dir, path: dir, diagnostic: `Skill directory missing or unreadable (${scope})` });
      continue;
    }
    if (allowedRootsCanonical.length > 0 && !allowedRootsCanonical.some((root) => safeResolveWithin(root, dirCanonical))) {
      blocked.push({ kind: "skill", name: dir, scope, reason: "skill directory outside allowed skill roots" });
      continue;
    }
    const { skills, diagnostics } = loadSkillsFromDir({ dir: dirCanonical, source: scope });
    rawDiagnostics.push(...diagnostics);
    for (const diag of diagnostics) {
      failed.push({ kind: "skill", name: diag.path ?? dir, path: diag.path, diagnostic: diag.message });
    }
    for (const skill of skills) {
      declaredSkillNames.add(skill.name);
      const validFile = safeResolveWithin(dirCanonical, skill.filePath);
      if (!validFile) {
        blocked.push({
          kind: "skill",
          name: skill.name,
          scope,
          reason: "skill file escapes approved directory via symlink",
        });
        continue;
      }
      try {
        const raw = readFileSync(validFile, "utf8");
        const parsed = parseSkillFrontmatterSafe(raw);
        resolvedByName.set(skill.name, {
          ...skill,
          filePath: validFile,
          baseDir: dirname(validFile),
          description: parsed.description,
          disableModelInvocation: parsed.disableModelInvocation || skill.disableModelInvocation,
          scope,
        });
      } catch (error) {
        failed.push({
          kind: "skill",
          name: skill.name,
          path: validFile,
          diagnostic: error instanceof Error ? error.message : String(error),
        });
      }
    }
  }

  const resolvedSkills = [...resolvedByName.values()].sort((a, b) => a.name.localeCompare(b.name));
  const loadIntoRuntime = options.loadSkillsIntoRuntime ?? true;
  const loadedSkills = loadIntoRuntime ? resolvedSkills : [];
  if (!loadIntoRuntime) {
    for (const skill of resolvedSkills) {
      blocked.push({
        kind: "skill",
        name: skill.name,
        scope: skill.scope,
        reason: `runtime harness ${options.harness} does not natively mount Lounge skills`,
      });
    }
  }

  const visibleSkills: ResolvedSkill[] = [];
  for (const skill of loadedSkills) {
    if (skill.disableModelInvocation) {
      blocked.push({
        kind: "skill",
        name: skill.name,
        scope: skill.scope,
        reason: "disable-model-invocation: true",
      });
      continue;
    }
    visibleSkills.push(skill);
  }

  const enforcement = defaultEnforcement(options.harness, loadedSkills.length > 0, resolvedMcp.length > 0);
  const summary: EffectiveEnvironmentSummary = {
    harness: options.harness,
    ...(options.role && { role: options.role }),
    declaredSkills: [...declaredSkillNames].sort(),
    resolvedSkills: resolvedSkills.map((s) => s.name),
    loadedSkills: loadedSkills.map((s) => s.name),
    visibleSkills: visibleSkills.map((s) => s.name),
    declaredTools,
    loadedTools: resolvedTools,
    declaredMcp,
    loadedMcp: options.loadSkillsIntoRuntime === false ? [] : resolvedMcp,
    blocked,
    failed,
    enforcement,
  };

  return {
    harness: options.harness,
    ...(options.role && { role: options.role }),
    declared: {
      skills: summary.declaredSkills,
      tools: declaredTools,
      mcpServers: declaredMcp,
      instructions: [...(options.instructions ?? [])],
    },
    resolved: {
      skills: resolvedSkills,
      tools: resolvedTools,
      mcpServers: resolvedMcp,
      instructions: [...(options.instructions ?? [])],
    },
    loaded: {
      skills: loadedSkills,
      tools: resolvedTools,
      mcpServers: summary.loadedMcp,
      diagnostics: failed.map((f) => f.diagnostic),
      rawDiagnostics,
    },
    visible: {
      skills: visibleSkills,
      tools: resolvedTools,
    },
    blocked,
    failed,
    capabilityEnforcement: enforcement,
    summary,
  };
}

export function renderAvailableSkillsXml(skills: readonly ResolvedSkill[]): string {
  if (skills.length === 0) return "";
  const items = [...skills]
    .filter((s) => !s.disableModelInvocation)
    .sort((a, b) => a.name.localeCompare(b.name))
    .map((s) => `  <skill name="${escapeXml(s.name)}" scope="${s.scope}">\n    <description>${escapeXml(s.description)}</description>\n  </skill>`)
    .join("\n");
  return items ? `<available_skills>\n${items}\n</available_skills>` : "";
}

/** Coordinator read-only skill loader restricted strictly to visible resolved skills and their base directory. */
export function createCoordinatorSkillReadTool(env: EffectiveEnvironment): AgentTool<any, unknown> | undefined {
  const visible = env.visible.skills;
  if (visible.length === 0) return undefined;
  const byName = new Map(visible.map((s) => [s.name, s]));
  const nameEnum = visible.map((s) => s.name) as [string, ...string[]];

  return {
    name: "skill_read",
    label: "skill_read",
    description:
      "Load detailed workflow instructions or a bounded reference file from one visible Lounge skill listed in <available_skills>.",
    parameters: obj({
      name: unsafe<string>({ type: "string", enum: nameEnum }),
      file: opt(str()),
      response_format: opt(unsafe<"concise" | "detailed">({ type: "string", enum: ["concise", "detailed"] })),
    }),
    execute: async (_id, args: { name: string; file?: string; response_format?: "concise" | "detailed" }) => {
      const skill = byName.get(args.name);
      if (!skill) {
        const message = `Skill not visible or blocked: ${args.name}`;
        return {
          content: [{ type: "text", text: JSON.stringify({ error: message }) }],
          details: { error: message, blocked: true },
        };
      }
      const relativeTarget = args.file?.trim() || "SKILL.md";
      const safePath = safeResolveWithin(skill.baseDir, relativeTarget);
      if (!safePath) {
        const message = `Path escapes skill root: ${relativeTarget}`;
        return {
          content: [{ type: "text", text: JSON.stringify({ error: message }) }],
          details: { error: message, blocked: true },
        };
      }
      const stat = lstatSync(safePath, { throwIfNoEntry: false });
      if (!stat || !stat.isFile()) {
        const message = `Skill file not found: ${relativeTarget}`;
        return {
          content: [{ type: "text", text: JSON.stringify({ error: message }) }],
          details: { error: message, blocked: true },
        };
      }
      const raw = readFileSync(safePath, "utf8");
      const content = raw.length > MAX_SKILL_READ_BYTES
        ? `${raw.slice(0, MAX_SKILL_READ_BYTES)}\n[truncated at ${MAX_SKILL_READ_BYTES} chars]`
        : raw;
      const body = args.response_format === "concise" && relativeTarget === "SKILL.md"
        ? parseSkillFrontmatterSafe(raw).body.slice(0, 6_000)
        : content;
      const payload = {
        skill: skill.name,
        scope: skill.scope,
        file: relativeTarget,
        bytes: Buffer.byteLength(body, "utf8"),
        content: body,
      };
      return {
        content: [{ type: "text", text: JSON.stringify(payload) }],
        details: payload,
      };
    },
  };
}
