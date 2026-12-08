import { createHash, randomUUID } from "node:crypto";
import { lstatSync, mkdirSync, readdirSync, readFileSync, realpathSync } from "node:fs";
import { basename, extname, isAbsolute, join, relative, sep } from "node:path";
import { DatabaseSync } from "node:sqlite";
import type { AgentTool, AgentToolParams } from "@earendil-works/pi-agent-core";
import { arr, bool, int, obj, opt, str, unsafe } from "@earendil-works/pi-schema";
import { boundDiagnostic, maskSecrets } from "./agent-mailbox.ts";
import { TaskError } from "./task-protocol.ts";

export type KnowledgeScope = "project" | "home";

export type KnowledgeDocumentInput = {
  scope: KnowledgeScope;
  projectId?: string;
  relPath: string;
  title?: string;
  content: string;
  approved?: boolean;
};

export type KnowledgeSearchHit = {
  docId: string;
  scope: KnowledgeScope;
  projectId?: string;
  relPath: string;
  title: string;
  snippet: string;
  score: number;
  sourceSha256: string;
};

export type ContextBudgetMode = "full" | "facts" | "index";

export type ContextBudgetResult = {
  mode: ContextBudgetMode;
  redacted: boolean;
  totalMatches: number;
  returnedCount: number;
  truncated: boolean;
  text: string;
  hits: KnowledgeSearchHit[];
};

export type KnowledgeCandidateStatus = "candidate" | "staged_change_plan" | "applied" | "rejected";

export type KnowledgeCandidateRecord = {
  id: string;
  taskId: string;
  targetScope: KnowledgeScope;
  projectId?: string;
  targetPath: string;
  title: string;
  summary: string;
  contentMarkdown: string;
  evidenceRefs: string[];
  status: KnowledgeCandidateStatus;
  createdAt: number;
  updatedAt: number;
};

const MAX_KNOWLEDGE_FILE_BYTES = 512 * 1024;
const SKIP_DIRS = new Set([".git", "node_modules", ".scratch", "dist", "build", "__pycache__", ".pytest_cache"]);

/**
 * Normalize mixed CJK and ASCII text into FTS5-friendly space-separated tokens.
 * Contiguous CJK runs become overlapping 2-character bigrams (plus 1-char tokens when length is 1)
 * so standard SQLite `unicode61` FTS5 recalls Chinese/Japanese/Korean phrases without native extensions.
 */
export function normalizeCjkForFTS(input: string): string {
  const tokens: string[] = [];
  const text = String(input);
  const segments = text.match(
    /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]+|[A-Za-z0-9_.-]+/gu,
  );
  if (!segments) return "";
  for (const segment of segments) {
    if (/^[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]+$/u.test(segment)) {
      const chars = Array.from(segment);
      if (chars.length === 1) {
        tokens.push(chars[0]!);
      } else {
        for (let i = 0; i < chars.length - 1; i += 1) {
          tokens.push(`${chars[i]!}${chars[i + 1]!}`);
        }
      }
      continue;
    }
    const lower = segment.toLowerCase();
    tokens.push(lower);
    const subparts = lower.split(/[._/-]+/).filter((part) => part.length > 0 && part !== lower);
    for (const part of subparts) {
      tokens.push(part);
    }
  }
  return tokens.join(" ");
}

export function buildFtsMatchQuery(rawQuery: string): string {
  const normalized = normalizeCjkForFTS(rawQuery);
  const uniqueTokens = [...new Set(normalized.split(/\s+/).filter(Boolean))].slice(0, 24);
  if (uniqueTokens.length === 0) return "";
  return uniqueTokens.map((token) => `"${token.replace(/"/g, "\"\"")}"`).join(" ");
}

function extractTitle(content: string, relPath: string): string {
  const heading = content.match(/^#\s+(.+)$/m);
  return (heading?.[1] ?? basename(relPath, extname(relPath))).trim().slice(0, 160);
}

function sha256Text(text: string): string {
  return createHash("sha256").update(text, "utf8").digest("hex");
}

function isSafeMarkdownInside(rootReal: string, filePath: string): string | undefined {
  let info;
  try {
    info = lstatSync(filePath);
  } catch {
    return undefined;
  }
  if (info.isSymbolicLink() || !info.isFile() || info.size > MAX_KNOWLEDGE_FILE_BYTES) {
    return undefined;
  }
  let resolved;
  try {
    resolved = realpathSync(filePath);
  } catch {
    return undefined;
  }
  if (resolved !== rootReal && !resolved.startsWith(`${rootReal}${sep}`)) {
    return undefined;
  }
  const rel = relative(rootReal, resolved);
  if (!rel || isAbsolute(rel) || rel.split(sep).some((part) => part === ".." || part === "")) {
    return undefined;
  }
  return rel.split(sep).join("/");
}

function collectMarkdownFiles(rootDir: string, options?: { subdirs?: readonly string[]; maxFiles?: number }): {
  relPath: string;
  content: string;
}[] {
  let rootReal: string;
  try {
    const info = lstatSync(rootDir);
    if (info.isSymbolicLink() || !info.isDirectory()) return [];
    rootReal = realpathSync(rootDir);
  } catch {
    return [];
  }

  const maxFiles = options?.maxFiles ?? 400;
  const collected: { relPath: string; content: string }[] = [];
  const seen = new Set<string>();

  const tryAddFile = (candidatePath: string) => {
    if (collected.length >= maxFiles) return;
    if (extname(candidatePath).toLowerCase() !== ".md") return;
    const rel = isSafeMarkdownInside(rootReal, candidatePath);
    if (!rel || seen.has(rel)) return;
    seen.add(rel);
    try {
      const text = readFileSync(join(rootReal, rel), "utf8");
      collected.push({ relPath: rel, content: text });
    } catch {
      // Ignore unreadable individual markdown files.
    }
  };

  const walkDir = (dirPath: string, depth: number) => {
    if (collected.length >= maxFiles || depth > 6) return;
    let entries;
    try {
      entries = readdirSync(dirPath, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      if (collected.length >= maxFiles) return;
      if (entry.isSymbolicLink()) continue;
      if (entry.isDirectory()) {
        if (!SKIP_DIRS.has(entry.name) && !entry.name.startsWith(".")) {
          walkDir(join(dirPath, entry.name), depth + 1);
        }
        continue;
      }
      if (entry.isFile()) {
        tryAddFile(join(dirPath, entry.name));
      }
    }
  };

  const subdirs = options?.subdirs;
  if (!subdirs || subdirs.length === 0) {
    walkDir(rootReal, 0);
  } else {
    for (const entry of subdirs) {
      if (entry === ".") {
        for (const rootDoc of ["AGENTS.md", "CLAUDE.md", "GLOSSARY.md", "README.md"]) {
          tryAddFile(join(rootReal, rootDoc));
        }
      } else {
        const subPath = join(rootReal, entry);
        try {
          const info = lstatSync(subPath);
          if (!info.isSymbolicLink() && info.isDirectory()) walkDir(subPath, 1);
        } catch {
          // Optional subdir missing.
        }
      }
    }
  }
  return collected;
}

const INDEX_SCHEMA_SQL = `
  CREATE TABLE IF NOT EXISTS knowledge_doc (
    doc_id TEXT PRIMARY KEY,
    scope TEXT NOT NULL CHECK (scope IN ('project', 'home')),
    project_id TEXT,
    rel_path TEXT NOT NULL,
    title TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    approved INTEGER NOT NULL DEFAULT 1,
    body_text TEXT NOT NULL,
    indexed_tokens TEXT NOT NULL,
    updated_at INTEGER NOT NULL
  ) STRICT;
  CREATE INDEX IF NOT EXISTS knowledge_doc_scope ON knowledge_doc(scope, project_id, approved);
  CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
    doc_id UNINDEXED,
    scope UNINDEXED,
    project_id UNINDEXED,
    title,
    indexed_tokens,
    tokenize='unicode61'
  );
`;

export function formatWithContextBudget(
  hits: readonly KnowledgeSearchHit[],
  options: { maxChars?: number; redact?: boolean; responseFormat?: "concise" | "detailed" } = {},
): ContextBudgetResult {
  const maxChars = Math.max(256, options.maxChars ?? 8_000);
  const redact = options.redact !== false;
  const responseFormat = options.responseFormat ?? "detailed";
  const sanitize = (value: string) => (redact ? maskSecrets(value) : value);

  const sanitizedHits = hits.map((hit) => ({
    ...hit,
    title: sanitize(hit.title),
    snippet: sanitize(hit.snippet),
  }));

  const modes: ContextBudgetMode[] = responseFormat === "concise"
    ? ["facts", "index"]
    : ["full", "facts", "index"];

  for (const mode of modes) {
    const rendered = sanitizedHits.map((hit, idx) => {
      const scopeTag = hit.scope === "home" ? "home" : `project:${hit.projectId ?? ""}`;
      if (mode === "full") {
        return `[${idx + 1}] (${scopeTag}) ${hit.relPath} — ${hit.title}\n${hit.snippet}`;
      }
      if (mode === "facts") {
        return `[${idx + 1}] (${scopeTag}) ${hit.relPath}: ${boundDiagnostic(hit.snippet.replace(/\s+/g, " "), 220)}`;
      }
      return `[${idx + 1}] (${scopeTag}) ${hit.relPath} — ${hit.title}`;
    });

    const chosen: string[] = [];
    let length = 0;
    for (const block of rendered) {
      const sepLen = chosen.length > 0 ? 2 : 0;
      if (length + sepLen + block.length > maxChars) break;
      chosen.push(block);
      length += sepLen + block.length;
    }

    if (chosen.length === sanitizedHits.length || mode === "index") {
      const finalText = chosen.length > 0
        ? chosen.join("\n\n")
        : sanitizedHits.length > 0
          ? boundDiagnostic(rendered[0]!, maxChars)
          : "";
      const returnedCount = chosen.length > 0 ? chosen.length : (sanitizedHits.length > 0 ? 1 : 0);
      return {
        mode,
        redacted: redact,
        totalMatches: sanitizedHits.length,
        returnedCount,
        truncated: returnedCount < sanitizedHits.length || finalText.length < (rendered[0]?.length ?? 0),
        text: finalText,
        hits: sanitizedHits.slice(0, returnedCount),
      };
    }
  }

  return {
    mode: "index",
    redacted: redact,
    totalMatches: sanitizedHits.length,
    returnedCount: 0,
    truncated: sanitizedHits.length > 0,
    text: "",
    hits: [],
  };
}

/**
 * Rebuildable Local State SQLite FTS5 knowledge index.
 * Source Markdown lives strictly in registered project roots and `<home>/knowledge/`; SQLite only holds
 * a derived, wipeable search cache enforced by server-side scope + authorization filters.
 */
export class KnowledgeSearchIndex {
  readonly #db: DatabaseSync;

  constructor(dbPath = ":memory:") {
    if (dbPath !== ":memory:") {
      const parent = join(dbPath, "..");
      mkdirSync(parent, { recursive: true, mode: 0o700 });
    }
    this.#db = new DatabaseSync(dbPath);
    this.#db.exec(`PRAGMA journal_mode = WAL; PRAGMA synchronous = NORMAL; ${INDEX_SCHEMA_SQL}`);
  }

  close(): void {
    this.#db.close();
  }

  clearScope(scope: KnowledgeScope, projectId?: string): void {
    this.#db.exec("BEGIN IMMEDIATE");
    try {
      if (scope === "home") {
        this.#db.prepare("DELETE FROM knowledge_fts WHERE scope = 'home'").run();
        this.#db.prepare("DELETE FROM knowledge_doc WHERE scope = 'home'").run();
      } else if (projectId !== undefined) {
        this.#db.prepare("DELETE FROM knowledge_fts WHERE scope = 'project' AND project_id = ?").run(projectId);
        this.#db.prepare("DELETE FROM knowledge_doc WHERE scope = 'project' AND project_id = ?").run(projectId);
      } else {
        this.#db.prepare("DELETE FROM knowledge_fts WHERE scope = 'project'").run();
        this.#db.prepare("DELETE FROM knowledge_doc WHERE scope = 'project'").run();
      }
      this.#db.exec("COMMIT");
    } catch (error) {
      this.#db.exec("ROLLBACK");
      throw error;
    }
  }

  upsertDocuments(docs: readonly KnowledgeDocumentInput[]): number {
    this.#db.exec("BEGIN IMMEDIATE");
    try {
      const delFts = this.#db.prepare("DELETE FROM knowledge_fts WHERE doc_id = ?");
      const insDoc = this.#db.prepare(`
        INSERT INTO knowledge_doc(doc_id, scope, project_id, rel_path, title, source_sha256, approved, body_text, indexed_tokens, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(doc_id) DO UPDATE SET
          scope = excluded.scope,
          project_id = excluded.project_id,
          rel_path = excluded.rel_path,
          title = excluded.title,
          source_sha256 = excluded.source_sha256,
          approved = excluded.approved,
          body_text = excluded.body_text,
          indexed_tokens = excluded.indexed_tokens,
          updated_at = excluded.updated_at
      `);
      const insFts = this.#db.prepare(
        "INSERT INTO knowledge_fts(doc_id, scope, project_id, title, indexed_tokens) VALUES (?, ?, ?, ?, ?)",
      );
      const now = Date.now();
      let count = 0;
      for (const doc of docs) {
        if (doc.scope === "project" && !doc.projectId) {
          throw new TaskError(4, `Project knowledge document requires projectId: ${doc.relPath}`);
        }
        const projectId = doc.scope === "home" ? null : doc.projectId!;
        const docId = `${doc.scope}:${projectId ?? ""}:${doc.relPath}`;
        const title = doc.title ?? extractTitle(doc.content, doc.relPath);
        const tokens = normalizeCjkForFTS(`${title}\n${doc.relPath}\n${doc.content}`);
        const approved = doc.approved === false ? 0 : 1;
        insDoc.run(
          docId, doc.scope, projectId, doc.relPath, title, sha256Text(doc.content),
          approved, doc.content, tokens, now,
        );
        delFts.run(docId);
        insFts.run(docId, doc.scope, projectId, normalizeCjkForFTS(title), tokens);
        count += 1;
      }
      this.#db.exec("COMMIT");
      return count;
    } catch (error) {
      this.#db.exec("ROLLBACK");
      throw error;
    }
  }

  indexProjectRoot(projectId: string, rootDir: string): number {
    const files = collectMarkdownFiles(rootDir, { subdirs: [".", "docs", "knowledge"] });
    this.clearScope("project", projectId);
    return this.upsertDocuments(files.map((f) => ({
      scope: "project",
      projectId,
      relPath: f.relPath,
      content: f.content,
      approved: true,
    })));
  }

  indexHomeRoot(homeDir: string): number {
    const knowledgeDir = join(homeDir, "knowledge");
    const files = collectMarkdownFiles(knowledgeDir);
    this.clearScope("home");
    return this.upsertDocuments(files.map((f) => ({
      scope: "home",
      relPath: `knowledge/${f.relPath}`,
      content: f.content,
      approved: true,
    })));
  }

  search(
    query: string,
    auth: {
      scope: "project" | "home" | "all";
      authorizedProjectIds?: readonly string[];
      limit?: number;
      maxChars?: number;
      redact?: boolean;
      responseFormat?: "concise" | "detailed";
    },
  ): ContextBudgetResult {
    const matchExpr = buildFtsMatchQuery(query);
    if (!matchExpr) {
      return formatWithContextBudget([], {
        maxChars: auth.maxChars,
        redact: auth.redact,
        responseFormat: auth.responseFormat,
      });
    }

    const allowedProjects = [...new Set((auth.authorizedProjectIds ?? []).filter(Boolean))];
    if (auth.scope === "project" && allowedProjects.length === 0) {
      return formatWithContextBudget([], {
        maxChars: auth.maxChars,
        redact: auth.redact,
        responseFormat: auth.responseFormat,
      });
    }

    const limit = Math.max(1, Math.min(auth.limit ?? 12, 50));
    const params: (string | number)[] = [matchExpr];
    let scopeSql = "";
    if (auth.scope === "home") {
      scopeSql = "d.scope = 'home'";
    } else if (auth.scope === "project") {
      const placeholders = allowedProjects.map(() => "?").join(", ");
      scopeSql = `d.scope = 'project' AND d.project_id IN (${placeholders})`;
      params.push(...allowedProjects);
    } else if (allowedProjects.length > 0) {
      const placeholders = allowedProjects.map(() => "?").join(", ");
      scopeSql = `(d.scope = 'home' OR (d.scope = 'project' AND d.project_id IN (${placeholders})))`;
      params.push(...allowedProjects);
    } else {
      scopeSql = "d.scope = 'home'";
    }
    params.push(limit);

    const rows = this.#db.prepare(`
      SELECT
        d.doc_id, d.scope, d.project_id, d.rel_path, d.title, d.source_sha256, d.body_text,
        bm25(knowledge_fts) AS rank
      FROM knowledge_fts
      JOIN knowledge_doc d ON d.doc_id = knowledge_fts.doc_id
      WHERE knowledge_fts MATCH ?
        AND d.approved = 1
        AND ${scopeSql}
      ORDER BY rank ASC, d.updated_at DESC
      LIMIT ?
    `).all(...params) as Array<{
      doc_id: string;
      scope: KnowledgeScope;
      project_id: string | null;
      rel_path: string;
      title: string;
      source_sha256: string;
      body_text: string;
      rank: number;
    }>;

    const hits: KnowledgeSearchHit[] = rows.map((row) => ({
      docId: row.doc_id,
      scope: row.scope,
      ...(row.project_id ? { projectId: row.project_id } : {}),
      relPath: row.rel_path,
      title: row.title,
      snippet: row.body_text.trim().slice(0, 600),
      score: Math.abs(row.rank),
      sourceSha256: row.source_sha256,
    }));

    return formatWithContextBudget(hits, {
      maxChars: auth.maxChars,
      redact: auth.redact,
      responseFormat: auth.responseFormat,
    });
  }
}

/**
 * Explicit KnowledgeCandidate proposal staging in TaskStore v4.
 * Candidates never auto-write shared AGENTS.md / GLOSSARY.md / Home Bookshelf files.
 */
export class KnowledgeCandidateStore {
  readonly #db: DatabaseSync;
  readonly #transaction: <T>(run: () => T) => T;

  constructor(db: DatabaseSync, transaction: <T>(run: () => T) => T) {
    this.#db = db;
    this.#transaction = transaction;
  }

  stageCandidate(input: {
    taskId: string;
    targetScope: KnowledgeScope;
    projectId?: string;
    targetPath: string;
    title: string;
    summary: string;
    contentMarkdown: string;
    evidenceRefs: readonly string[];
  }): KnowledgeCandidateRecord {
    const evidenceRefs = [...new Set(input.evidenceRefs.map((ref) => ref.trim()).filter(Boolean))];
    if (evidenceRefs.length === 0) {
      throw new TaskError(2, "Knowledge candidate requires at least one verified evidence reference");
    }
    const cleanPath = input.targetPath.trim().replace(/^\/+/, "");
    if (!cleanPath || cleanPath.includes("..") || !cleanPath.endsWith(".md")) {
      throw new TaskError(2, `Knowledge candidate targetPath must be a safe relative .md path: ${input.targetPath}`);
    }
    if (input.targetScope === "project" && !input.projectId) {
      throw new TaskError(2, "Project knowledge candidate requires projectId");
    }

    return this.#transaction(() => {
      const now = Date.now();
      const record: KnowledgeCandidateRecord = {
        id: `kc-${randomUUID().slice(0, 12)}`,
        taskId: input.taskId,
        targetScope: input.targetScope,
        ...(input.projectId && { projectId: input.projectId }),
        targetPath: cleanPath,
        title: maskSecrets(input.title.trim()),
        summary: maskSecrets(input.summary.trim()),
        contentMarkdown: maskSecrets(input.contentMarkdown),
        evidenceRefs,
        status: "candidate",
        createdAt: now,
        updatedAt: now,
      };
      this.#db.prepare(`
        INSERT INTO knowledge_candidate(
          id, task_id, target_scope, project_id, target_path, title, summary, content_markdown, evidence_refs_json, status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      `).run(
        record.id, record.taskId, record.targetScope, record.projectId ?? null, record.targetPath,
        record.title, record.summary, record.contentMarkdown, JSON.stringify(record.evidenceRefs),
        record.status, record.createdAt, record.updatedAt,
      );
      return record;
    });
  }

  listCandidates(taskId: string): KnowledgeCandidateRecord[] {
    const rows = this.#db.prepare(`
      SELECT id, task_id, target_scope, project_id, target_path, title, summary, content_markdown, evidence_refs_json, status, created_at, updated_at
      FROM knowledge_candidate WHERE task_id = ? ORDER BY created_at DESC
    `).all(taskId) as Array<{
      id: string; task_id: string; target_scope: KnowledgeScope; project_id: string | null;
      target_path: string; title: string; summary: string; content_markdown: string;
      evidence_refs_json: string; status: KnowledgeCandidateStatus; created_at: number; updated_at: number;
    }>;
    return rows.map((row) => ({
      id: row.id,
      taskId: row.task_id,
      targetScope: row.target_scope,
      ...(row.project_id ? { projectId: row.project_id } : {}),
      targetPath: row.target_path,
      title: row.title,
      summary: row.summary,
      contentMarkdown: row.content_markdown,
      evidenceRefs: JSON.parse(row.evidence_refs_json) as string[],
      status: row.status,
      createdAt: row.created_at,
      updatedAt: row.updated_at,
    }));
  }

  updateStatus(taskId: string, candidateId: string, status: KnowledgeCandidateStatus): KnowledgeCandidateRecord {
    return this.#transaction(() => {
      const updatedAt = Date.now();
      const info = this.#db.prepare(
        "UPDATE knowledge_candidate SET status = ?, updated_at = ? WHERE task_id = ? AND id = ?",
      ).run(status, updatedAt, taskId, candidateId);
      if (Number(info.changes) === 0) {
        throw new TaskError(3, `Unknown knowledge candidate: ${candidateId}`);
      }
      const match = this.listCandidates(taskId).find((item) => item.id === candidateId);
      if (!match) throw new TaskError(3, `Unknown knowledge candidate: ${candidateId}`);
      return match;
    });
  }
}

export function searchScopedKnowledge(options: {
  home: string;
  state: string;
  query: string;
  scope?: "project" | "home" | "all";
  projects: readonly { id: string; path: string }[];
  maxChars?: number;
  redact?: boolean;
  responseFormat?: "concise" | "detailed";
}): ContextBudgetResult {
  const index = new KnowledgeSearchIndex(join(options.state, "knowledge-index.sqlite"));
  try {
    const scope = options.scope ?? "all";
    if (scope === "home" || scope === "all") {
      index.indexHomeRoot(options.home);
    }
    if (scope === "project" || scope === "all") {
      for (const project of options.projects) {
        index.indexProjectRoot(project.id, project.path);
      }
    }
    return index.search(options.query, {
      scope,
      authorizedProjectIds: options.projects.map((p) => p.id),
      maxChars: options.maxChars,
      redact: options.redact,
      responseFormat: options.responseFormat,
    });
  } finally {
    index.close();
  }
}

export function knowledgeModelTools(options: {
  store: {
    repositories: (taskId: string) => readonly { project: { id: string; path: string; kind?: string } }[];
    candidates: KnowledgeCandidateStore;
  };
  home: string;
  state: string;
  taskId: string;
}): AgentTool<any, unknown>[] {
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
      "lounge_knowledge_search",
      "Search indexed Markdown notes across authorized project repositories and Home shared knowledge using FTS5 with secret redaction.",
      obj({
        query: str(),
        scope: opt(unsafe<string>({ type: "string", enum: ["project", "home", "all"] })),
        maxChars: opt(int({ minimum: 256, maximum: 24000 })),
        responseFormat: opt(unsafe<string>({ type: "string", enum: ["concise", "detailed"] })),
        redact: opt(bool()),
      }),
      (args) => {
        const authorizedProjects = options.store
          .repositories(options.taskId)
          .map((m) => m.project)
          .filter((p) => p.kind !== "home");
        return searchScopedKnowledge({
          home: options.home,
          state: options.state,
          query: String(args.query ?? ""),
          scope: (args.scope as "project" | "home" | "all" | undefined) ?? "all",
          projects: authorizedProjects,
          ...(typeof args.maxChars === "number" ? { maxChars: args.maxChars } : {}),
          ...(typeof args.redact === "boolean" ? { redact: args.redact } : {}),
          ...(args.responseFormat === "concise" || args.responseFormat === "detailed"
            ? { responseFormat: args.responseFormat }
            : {}),
        });
      },
    ),
    tool(
      "lounge_knowledge_propose",
      "Stage an explicit KnowledgeCandidate proposal from verified task evidence without writing directly to Home or project files.",
      obj({
        targetScope: unsafe<string>({ type: "string", enum: ["project", "home"] }),
        projectId: opt(str()),
        targetPath: str(),
        title: str(),
        summary: str(),
        contentMarkdown: str(),
        evidenceRefs: arr(str()),
      }),
      (args) => ({
        candidate: options.store.candidates.stageCandidate({
          taskId: options.taskId,
          targetScope: args.targetScope as KnowledgeScope,
          ...(typeof args.projectId === "string" && args.projectId ? { projectId: args.projectId } : {}),
          targetPath: String(args.targetPath ?? ""),
          title: String(args.title ?? ""),
          summary: String(args.summary ?? ""),
          contentMarkdown: String(args.contentMarkdown ?? ""),
          evidenceRefs: Array.isArray(args.evidenceRefs) ? args.evidenceRefs.map(String) : [],
        }),
        nextStep: "Staged only. Home updates require home_knowledge_preview + user confirmation; project docs require explicit change review.",
      }),
    ),
    tool(
      "lounge_knowledge_candidates",
      "List explicitly staged KnowledgeCandidate proposals for this task.",
      obj({}),
      () => ({ candidates: options.store.candidates.listCandidates(options.taskId) }),
    ),
  ];
}
