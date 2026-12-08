/**
 * bookshelf-and-skills.mjs
 *
 * Isolated E3 Node v26.5.0 prototype verifying:
 * 1. QMD-inspired CJK whitespace/bigram normalization for SQLite FTS5 vs raw FTS5 recall.
 * 2. Project vs Home scope isolation + exclusion of unapproved candidate knowledge.
 * 3. Claude-Mem-inspired ContextBudget progressive shedding with secure redact=true default.
 * 4. Pi Mono ResourceLoader disable-model-invocation gating, YAML/XML frontmatter hardening,
 *    CompactedResult payload reduction, and fixed aggregate_benchmark delta sign vs old_skill.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { parseAndFilterSkillFrontmatter, buildAvailableSkillsCatalog } from './skill-frontmatter-helpers.mjs';
export { parseAndFilterSkillFrontmatter, buildAvailableSkillsCatalog };

/** Normalize contiguous CJK runs into single/bigram tokens so SQLite FTS5 unicode61 indexes Chinese phrases accurately. */
export function normalizeCjkForFTS(input) {
  const isCjk = (ch) => /[\u4e00-\u9fff]/.test(ch);
  const out = [];
  let run = '';
  const flushRun = () => {
    if (!run) return;
    if (run.length === 1) {
      out.push(run);
    } else {
      for (let i = 0; i < run.length; i += 1) {
        out.push(run[i]);
        if (i + 1 < run.length) {
          out.push(run.slice(i, i + 2));
        }
      }
    }
    run = '';
  };
  for (const ch of String(input)) {
    if (isCjk(ch)) {
      run += ch;
    } else {
      flushRun();
      out.push(ch);
    }
  }
  flushRun();
  return out.join(' ').replace(/\s+/g, ' ').trim();
}

/** Build FTS query string from normalized tokens (AND conjunction over unique tokens). */
export function buildCjkFtsQuery(query) {
  const normalized = normalizeCjkForFTS(query);
  const tokens = [...new Set(normalized.split(/\s+/).filter(Boolean))].map((t) => `"${t.replace(/"/g, '""')}"`);
  return tokens.join(' AND ');
}

/** Progressive context budget shedder with redaction enabled by default (fixing Claude-Mem default false). */
export function packContextWithinBudget(docs, { maxBytes = 600, redact = true } = {}) {
  const redactText = (txt) =>
    redact
      ? String(txt)
          .replace(/\b(sk-[A-Za-z0-9_-]{8,})\b/g, '[REDACTED_KEY]')
          .replace(/Bearer\s+[A-Za-z0-9._-]{8,}/gi, 'Bearer [REDACTED_TOKEN]')
      : String(txt);

  let tier = 'full';
  let packed = docs.map((d) => ({ id: d.id, scope: d.scope, citation: d.citation, content: redactText(d.body) }));
  if (Buffer.byteLength(JSON.stringify(packed), 'utf8') > maxBytes) {
    tier = 'facts';
    packed = docs.map((d) => ({ id: d.id, scope: d.scope, citation: d.citation, content: redactText(d.summary) }));
  }
  if (Buffer.byteLength(JSON.stringify(packed), 'utf8') > maxBytes) {
    tier = 'index';
    packed = docs.map((d) => ({ id: d.id, scope: d.scope, citation: d.citation }));
  }
  return { tier, bytes: Buffer.byteLength(JSON.stringify(packed), 'utf8'), items: packed };
}

/** Aggregate paired benchmark runs using explicit baseline label rather than alphabetical directory sort. */
export function computeBenchmarkDelta(runsByConfig, baseline = 'without_skill', candidate = 'with_skill') {
  const avg = (arr, field) => arr.reduce((sum, x) => sum + x[field], 0) / arr.length;
  const baseRuns = runsByConfig[baseline];
  const candRuns = runsByConfig[candidate];
  if (!baseRuns?.length || !candRuns?.length) {
    throw new Error('ERR_MISSING_PAIRED_ARMS');
  }
  return {
    baseline,
    candidate,
    passRateDelta: Number((avg(candRuns, 'passRate') - avg(baseRuns, 'passRate')).toFixed(4)),
    tokensDelta: Math.round(avg(candRuns, 'tokens') - avg(baseRuns, 'tokens')),
    timeSecondsDelta: Number((avg(candRuns, 'timeSeconds') - avg(baseRuns, 'timeSeconds')).toFixed(2)),
  };
}

test('QMD CJK normalization rescues Chinese phrase FTS5 recall while enforcing scope & approval isolation', () => {
  const db = new DatabaseSync(':memory:');
  db.exec(`
    CREATE TABLE docs (
      id TEXT PRIMARY KEY,
      scope TEXT NOT NULL,
      status TEXT NOT NULL,
      citation TEXT NOT NULL,
      raw_body TEXT NOT NULL,
      fts_body TEXT NOT NULL
    );
    CREATE VIRTUAL TABLE docs_raw_fts USING fts5(id UNINDEXED, body);
    CREATE VIRTUAL TABLE docs_norm_fts USING fts5(id UNINDEXED, body);
  `);

  const fixtures = [
    {
      id: 'k-home-1',
      scope: 'home:shared',
      status: 'approved',
      citation: 'docs/adr/0004.md#L1-L40',
      raw_body: 'Agent Lounge 使用独立 worktree 实现多智能体跨仓库交接与派遣审批。',
    },
    {
      id: 'k-proj-a',
      scope: 'project:proj-a',
      status: 'approved',
      citation: 'proj-a/docs/auth.md#L10',
      raw_body: 'Project A 密钥 sk-secret1234567890 用于测试环境跨仓库交接。',
    },
    {
      id: 'k-candidate',
      scope: 'home:shared',
      status: 'candidate',
      citation: 'candidates/draft.md#L1',
      raw_body: '未审批草稿也提到跨仓库交接。',
    },
  ];

  for (const d of fixtures) {
    const norm = normalizeCjkForFTS(d.raw_body);
    db.prepare('INSERT INTO docs VALUES (?, ?, ?, ?, ?, ?)').run(d.id, d.scope, d.status, d.citation, d.raw_body, norm);
    db.prepare('INSERT INTO docs_raw_fts VALUES (?, ?)').run(d.id, d.raw_body);
    db.prepare('INSERT INTO docs_norm_fts VALUES (?, ?)').run(d.id, norm);
  }

  // Raw FTS5 misses substring phrase "跨仓库交接" inside longer unspaced Chinese sentence
  const rawHits = db.prepare('SELECT id FROM docs_raw_fts WHERE docs_raw_fts MATCH ?').all('"跨仓库交接"');
  assert.equal(rawHits.length, 0);

  // Normalized FTS5 + strict scope & status=approved query hits ONLY k-home-1 for target project proj-b
  const normHits = db
    .prepare(`
      SELECT d.id, d.scope, d.citation
      FROM docs_norm_fts f
      JOIN docs d ON d.id = f.id
      WHERE docs_norm_fts MATCH ?
        AND d.scope IN ('home:shared', 'project:proj-b')
        AND d.status = 'approved'
    `)
    .all(buildCjkFtsQuery('跨仓库交接'));

  assert.deepEqual(
    normHits.map((r) => r.id),
    ['k-home-1']
  );
});

test('ContextBudget redacts secrets by default and gracefully sheds payload from full -> facts -> index', () => {
  const docs = [
    {
      id: 'd1',
      scope: 'project:a',
      citation: 'a.md#L1',
      summary: 'Short summary',
      body: 'Very long technical body repeating details with token Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig and key sk-abcdef1234567890 ' + 'x'.repeat(550),
    },
    {
      id: 'd2',
      scope: 'project:a',
      citation: 'b.md#L1',
      summary: 'Another short summary',
      body: 'Second huge document body ' + 'y'.repeat(550),
    },
  ];
  const shedToFacts = packContextWithinBudget(docs, { maxBytes: 400 });
  assert.equal(shedToFacts.tier, 'facts');
  assert.ok(shedToFacts.bytes <= 400);

  const shedToIndex = packContextWithinBudget(docs, { maxBytes: 160 });
  assert.equal(shedToIndex.tier, 'index');
  assert.ok(shedToIndex.bytes <= 160);

  const redactedFull = packContextWithinBudget([docs[0]], { maxBytes: 2000 });
  assert.equal(redactedFull.tier, 'full');
  assert.doesNotMatch(redactedFull.items[0].content, /sk-abcdef1234567890/);
  assert.match(redactedFull.items[0].content, /\[REDACTED_KEY\]/);
  assert.match(redactedFull.items[0].content, /\[REDACTED_TOKEN\]/);
});

test('ResourceLoader hides disable-model-invocation skills while escaping XML injection in descriptions', () => {
  const s1 = parseAndFilterSkillFrontmatter('---\nname: code-review\ndescription: Review <script> & diffs\n---\nBody A');
  const s2 = parseAndFilterSkillFrontmatter('---\nname: release-prod\ndescription: Deploy\ndisable-model-invocation: true\n---\nBody B');
  const catalog = buildAvailableSkillsCatalog([s1, s2]);
  assert.match(catalog, /code-review/);
  assert.match(catalog, /&lt;script&gt; &amp; diffs/);
  assert.doesNotMatch(catalog, /release-prod/);
  // Explicit invocation still has access to parsed body
  assert.equal(s2.body, 'Body B');
});

test('Explicit baseline pairing fixes aggregate_benchmark old_skill alphabetical sign inversion', () => {
  // Alphabetically 'old_skill' < 'with_skill' -> upstream bug put old_skill as improvement; explicit baseline keeps +0.40 lift
  const delta = computeBenchmarkDelta(
    {
      old_skill: [{ passRate: 0.4, tokens: 2000, timeSeconds: 10.0 }],
      with_skill: [{ passRate: 0.8, tokens: 3000, timeSeconds: 15.0 }],
    },
    'old_skill',
    'with_skill'
  );
  assert.equal(delta.passRateDelta, 0.4);
  assert.equal(delta.tokensDelta, 1000);
  assert.equal(delta.timeSecondsDelta, 5.0);
});

test('[EV-HK-01] Production MIT KnowledgeSearchIndex achieves parity with QMD CJK/scope/redaction offline', async () => {
  const { KnowledgeSearchIndex } = await import('../../runtime/knowledge-fts.ts');
  const index = new KnowledgeSearchIndex(':memory:');
  try {
    index.upsertDocuments([
      {
        scope: 'home',
        relPath: 'knowledge/handoff.md',
        content: '# 跨仓库交接\n注意先停止旧进程，Bearer supersecrettoken123',
        approved: true,
      },
      {
        scope: 'project',
        projectId: 'proj-a',
        relPath: 'docs/secret.md',
        content: '# 跨仓库交接\nProject A confidential note',
        approved: true,
      },
      {
        scope: 'project',
        projectId: 'proj-b',
        relPath: 'docs/draft.md',
        content: '# 跨仓库交接\nUnapproved candidate should never appear in normal search',
        approved: false,
      },
    ]);
    const t0 = performance.now();
    const res = index.search('跨仓库交接', { scope: 'all', authorizedProjectIds: ['proj-b'] });
    const elapsedMs = performance.now() - t0;
    assert.equal(res.hits.length, 1);
    assert.equal(res.hits[0].relPath, 'knowledge/handoff.md');
    assert.equal(res.redacted, true);
    assert.match(res.text, /\[REDACTED_TOKEN\]/);
    assert.doesNotMatch(res.text, /supersecrettoken123/);
    assert.ok(elapsedMs < 250, `Expected local FTS5 search <250ms, saw ${elapsedMs}ms`);
  } finally {
    index.close();
  }
});
