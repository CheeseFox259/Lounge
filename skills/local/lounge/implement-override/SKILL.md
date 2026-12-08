---
name: implement-override
description: Agent Lounge local override for upstream implement workflows preserving git authorization and project tracker autonomy.
---

# Lounge Implementation Safety Override

This local policy overrides conflicting upstream implementation instructions inside Agent Lounge workspaces:

1. **Explicit git write authorization**: Never run `git commit`, `git push`, `git reset --hard`, or merge/delete branches unless explicitly authorized by the user for the current task. Leave verified edits in the active working tree cleanly.
2. **Target repository governance first**: Follow target project rules, test commands, domain docs, and tracker conventions (`.scratch/` or existing issue files) rather than forcing automatic tracker migrations or commits.
3. **Honest test reporting**: Report exact commands run after final edits, actual pass/fail/skip counts, and scope limitations without extrapolating unrun checks.
