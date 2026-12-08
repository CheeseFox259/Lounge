/**
 * skill-frontmatter-helpers.mjs
 *
 * Shared YAML/Markdown frontmatter parser and XML escaping helpers used by
 * bookshelf-and-skills.mjs and tool-contract-benchmark.mjs without triggering
 * sibling top-level node:test registrations.
 */

/** Parse YAML-like SKILL.md frontmatter safely and escape description for XML prompt tags. */
export function parseAndFilterSkillFrontmatter(markdown) {
  const normalized = markdown.replace(/\r\n/g, '\n');
  const m = normalized.match(/^---\n([\s\S]*?)\n---\n([\s\S]*)$/);
  if (!m) {
    throw new Error('ERR_INVALID_FRONTMATTER');
  }
  const meta = {};
  for (const line of m[1].split('\n')) {
    if (!line.trim() || line.trim().startsWith('#')) continue;
    const kv = line.match(/^([a-z0-9-]+):\s*(.*)$/);
    if (!kv) {
      throw new Error(`ERR_FRONTMATTER_SYNTAX:${line}`);
    }
    meta[kv[1]] = kv[2].trim();
  }
  if (!meta.name || !meta.description) {
    throw new Error('ERR_MISSING_REQUIRED_FIELDS');
  }
  if (meta.description.length > 1024) {
    throw new Error('ERR_DESCRIPTION_TOO_LONG');
  }
  const escapedDesc = meta.description.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  return {
    name: meta.name,
    descriptionEscaped: escapedDesc,
    disableModelInvocation: meta['disable-model-invocation'] === 'true',
    body: m[2].trim(),
  };
}

/** Render Pi-style <available_skills> catalog hiding disable-model-invocation: true skills. */
export function buildAvailableSkillsCatalog(skills) {
  return skills
    .filter((s) => !s.disableModelInvocation)
    .map((s) => `<skill name="${s.name}">${s.descriptionEscaped}</skill>`)
    .join('\n');
}
