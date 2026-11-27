# Frontend Preset

Frontend takes an interface goal, an approved linked Git worktree, the design constraints and acceptance interactions, and the project checks. The return to the main task includes the patch, check results, and the evidence from the actual page. Cover relevant viewport sizes and accessibility behaviors such as keyboard operation and focus. Include any pending check and its reproduction steps in the handoff.

## Preview and run

Use `lounge preset review frontend` to inspect the reference definition and `lounge preset install frontend --harness codex` to prepare its revision. Each operation that returns a Change Plan needs review and the same command repeated with `--apply DIGEST`. The task, project grant, and Preset selection have separate plans.

```sh
git worktree add -b ui-task "$WORKTREE"
lounge project add ui --path "$WORKTREE" --category applications
lounge project grant ui --harness codex --operation read --operation write --operation shell
lounge door scope ui-task --project ui --harness codex --role frontend --operation read --operation write --operation shell
lounge preset use frontend --task ui-task --harness codex --allow-fallback
lounge door launch codex --project ui --task ui-task --preset frontend --prompt "$TASK_BRIEF" --json
lounge status --task ui-task --effective --json
```

Register the linked worktree root itself. Frontend verifies its registration during selection, recovery, and launch. The route requires an authenticated Codex CLI and runs a fresh noninteractive task. Codex `workspace-write` excludes extra and temporary write roots. This invocation disables tool network, browser and computer-use integrations, apps, plugins, hooks, MCP servers, and delegation. The task uses its own prompt and the worktree's guidance. Reads follow the native sandbox's behavior.

Browser, screenshots, local service, and any additional directory each need separate authorization. The Frontend session returns the preview command, URL, and steps. With those authorizations, the main task starts the project preview, exercises the interaction in its retained browser, saves evidence to an approved path, and stops the preview service. The main task reviews and integrates the worktree patch using the project's Git workflow. Frontend currently offers this route for Codex CLI, and `preset review` and the import preview identify unsupported adapters.

## Recover and share

Use `lounge preset release ui-task` to release the environment and `lounge preset restore ui-task` to recheck the exact revision, linked worktree, and current permissions. The next launch starts a fresh Codex prompt with the restored environment. If the worktree registration or other bound inputs change, review a new task selection.

Use `lounge preset create team/ui --from frontend`, `lounge preset save team/ui`, and `lounge preset export team/ui --output frontend.json` to share a derived revision. The recipient previews `lounge preset import frontend.json` and approves the inactive import. The bundle contains the role and its adapter declaration. The recipient provides its own Codex installation and authentication, linked worktree, task permissions, and separately approved verification tools.
