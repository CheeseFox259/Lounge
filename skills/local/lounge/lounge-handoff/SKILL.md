---
name: lounge-handoff
description: Transfer work cleanly across Pi, Codex, or native terminals only after confirmed stop evidence and clean write-authority checks.
---

# Lounge Cross-Session Handoff

1. **Confirm prior writer stopped**: Never assume a suspended worker stopped cleanly. Require explicit `stopEvidence === "confirmed"` before moving exclusive write authority to another session or harness.
2. **Summarize verified state**: Anchor handoff briefs to exact commit SHA, dirty worktree path, executed commands with exit codes, and unresolved failure/blocker diagnostics—never copy unverified prose as fact.
3. **Isolate concurrent writers**: Keep each repository limited to one in-place active writer; concurrent work must stay in isolated worktrees.
4. **Human confirmation stays mandatory**: Handoff targets and permission scope transitions remain subject to human approval before execution.
