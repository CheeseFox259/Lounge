---
name: parallel-review
description: Run independent parallel read-only code and spec review across project changes with strict file:line evidence citations.
---

# Parallel Read-Only Review

1. **Read-only isolation**: Inspect repository code and tests inside read-only sandbox boundaries; never modify project files during independent review.
2. **Dual review axes**: Check both repository engineering standards (`AGENTS.md`, `code_quality`, security boundaries) and originating issue/spec acceptance criteria.
3. **Grounded findings only**: Cite exact `file:line`, observed behavior, and concrete failure impact for each defect. Explicitly report clean areas and untested gaps without inflating unverified claims.
