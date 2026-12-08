# Upstream Audit & Reuse Governance (`merge-22`)

This directory records the pinned upstream repository audit, SPDX license decisions, and clean-room boundaries for Agent Lounge `v0.3`.

## Artifacts
- [`source-lock.json`](source-lock.json): Consolidated pinned commits and observed license files across the offline audit caches (`.scratch/upstream-audit-cache` & `.scratch/open-source-portal-research/sources` in the primary Lounge checkout).
- [`reuse-matrix.md`](reuse-matrix.md): Classification of every audited upstream project into `ADOPT`, `PORT`, `ADAPT`, `FORK`, `KEEP`, `BUILD`, `DEFER`, and `REJECT`.
- [`../../evals/README.md`](../../evals/README.md): Reproducible Tier 0 / Tier 1 (`E3`) evaluation suite migrated from the upstream audit prototypes; explicitly excluded from Product packaging (`lounge/contracts.py`).

## Non-Negotiable License & Boundary Rules
1. Never copy source code, scripts, or prompts from license-restricted or unlicensed repositories (`mcp_agent_mail*` MIT+Rider, `oh-my-openagent` SUL-1.0, `basic-memory` AGPL-3.0, or repositories with no LICENSE files such as `herdsman`, `agent-manager-gstark`, `agent-skills-manager`, `skills-switch-tui`, `anthropics/skills/doc-coauthoring`).
2. External user-installed Agent CLIs (`pi`, `codex`, `claude`, `kimi`, `antigravity`) carry zero version admission gates (`RC-11` / `TECH-01`); only Lounge's own runtime SDK/assets (`@earendil-works/pi-*` `1.6.0`, bundled `Node 22.19.0`, `matt.lock.json`, `char-revision.txt`) remain pinned.
3. First-party MIT license holder (`Copyright (c) 2026 CheeseFox`) and root `LICENSE` are confirmed (`OWNER-03` resolved).
