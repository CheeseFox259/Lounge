/**
 * tool-contract-benchmark.mjs
 *
 * Isolated E3 prototype measuring concrete payload/schema byte deltas and parser edge cases:
 * 1. Lazy catalog + skill_read(enum) vs upfront full SKILL.md injection byte reduction.
 * 2. CompactedResult(threshold=20, preview=5) + ResponseFormat('concise' | 'detailed') byte savings.
 * 3. Frontmatter parser handling of embedded Markdown '---' horizontal rules in body vs frontmatter.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { parseAndFilterSkillFrontmatter } from './skill-frontmatter-helpers.mjs';

/** Measure UTF-8 bytes and deterministic ~4-char token estimate for JSON/text payloads. */
export function measurePayload(value) {
  const str = typeof value === 'string' ? value : JSON.stringify(value);
  const bytes = Buffer.byteLength(str, 'utf8');
  return { bytes, estTokens: Math.ceil(bytes / 4) };
}

/** Apply CompactedResult + ResponseFormat('concise' | 'detailed') shaping inspired by beads-mcp + Anthropic guidelines. */
export function formatWorkItemList(items, { format = 'concise', threshold = 20, previewCount = 5 } = {}) {
  const projectItem = (it) =>
    format === 'concise'
      ? { id: it.id, title: it.title, status: it.status, priority: it.priority }
      : it;

  const projected = items.map(projectItem);
  if (projected.length <= threshold) {
    return { truncated: false, totalCount: projected.length, items: projected };
  }
  return {
    truncated: true,
    totalCount: projected.length,
    previewCount,
    items: projected.slice(0, previewCount),
    hint: `Showing ${previewCount} of ${projected.length}. Pass status/query filters or format="detailed" for specific ids.`,
  };
}

/** Generate enum-constrained skill_read tool contract vs eager prompt injection. */
export function buildLazySkillCatalogAndSchema(skills) {
  const enabledNames = skills.filter((s) => !s.disableModelInvocation).map((s) => s.name);
  return {
    catalog: skills
      .filter((s) => !s.disableModelInvocation)
      .map((s) => `- ${s.name}: ${s.descriptionEscaped}`)
      .join('\n'),
    toolSchema: {
      name: 'skill_read',
      parameters: {
        type: 'object',
        properties: {
          name: { type: 'string', enum: enabledNames },
          response_format: { type: 'string', enum: ['concise', 'detailed'], default: 'concise' },
        },
        required: ['name'],
      },
    },
  };
}

test('CompactedResult + ResponseFormat("concise") cuts oversized list payload by >85%', () => {
  const syntheticItems = Array.from({ length: 50 }, (_, i) => ({
    id: `wi-${i + 1}`,
    title: `Implement verification harness step ${i + 1}`,
    status: i % 3 === 0 ? 'ready' : 'pending',
    priority: 2,
    description: 'Detailed architectural context, reproduction commands, and long historical changelog lines '.repeat(6),
    owner: 'agent-worker',
    labels: ['p1', 'orchestration', 'eval'],
    metadata: { createdBy: 'coordinator', createdAt: '2026-12-07T00:00:00Z' },
  }));

  const fullBytes = measurePayload(syntheticItems).bytes;
  const conciseCompacted = measurePayload(formatWorkItemList(syntheticItems, { format: 'concise' })).bytes;
  const reductionRatio = 1 - conciseCompacted / fullBytes;

  assert.ok(fullBytes > 25_000);
  assert.ok(conciseCompacted < 1_000);
  assert.ok(reductionRatio > 0.9, `Expected >90% reduction, got ${(reductionRatio * 100).toFixed(1)}%`);
});

test('Lazy skill catalog + skill_read(enum) saves >80% initial system bytes vs eager full-body injection', () => {
  const bodySample = '## Workflow\n1. Inspect files.\n2. Verify tests.\n'.repeat(35);
  const rawSkills = Array.from({ length: 12 }, (_, i) =>
    parseAndFilterSkillFrontmatter(
      `---\nname: skill-${i + 1}\ndescription: Focused workflow ${i + 1} for stage verification.\n---\n${bodySample}`
    )
  );
  const eagerBytes = measurePayload(rawSkills.map((s) => s.body).join('\n\n')).bytes;
  const lazyPayload = buildLazySkillCatalogAndSchema(rawSkills);
  const lazyBytes = measurePayload(lazyPayload).bytes;

  assert.equal(lazyPayload.toolSchema.parameters.properties.name.enum.length, 12);
  assert.ok(lazyBytes / eagerBytes < 0.2, `Expected <20% eager footprint, got ${((lazyBytes / eagerBytes) * 100).toFixed(1)}%`);
});

test('Frontmatter parser handles Markdown "---" horizontal rules in body without truncating closing fence', () => {
  const doc = `---\nname: review-diff\ndescription: Inspect git changes safely\n---\nSection 1\n\n---\n\nSection 2 after hr`;
  const parsed = parseAndFilterSkillFrontmatter(doc);
  assert.equal(parsed.name, 'review-diff');
  assert.match(parsed.body, /Section 2 after hr/);
});
