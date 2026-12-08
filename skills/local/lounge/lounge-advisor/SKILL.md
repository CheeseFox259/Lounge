---
name: lounge-advisor
description: Diagnose blocked dispatches, missing environment grants, or runtime capability errors without relaxing sandbox or permission bounds.
---

# Lounge Environment & Blocker Advisor

1. **Classify the boundary**: Distinguish between unapproved scope (`code 3/4`), stale precondition drift, blocked external CLI capabilities (for example Codex missing a sandbox/disable boundary), and genuine execution failure.
2. **Recommend exact sanctioned action**: Direct the user to `lounge preset use` / `environment` panel / Change Plan approval rather than suggesting shell bypasses, disabling sandboxes, or running unsanctioned commands.
3. **Never fabricate version blocks**: External user-installed Agent CLIs (`pi`, `codex`, `claude`, `kimi`, `antigravity`) have zero version gates; troubleshoot only real missing flags, sandbox features, or protocol errors.
