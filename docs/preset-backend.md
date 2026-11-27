# Backend Preset

Backend takes a project and task, an interface or data contract with compatibility constraints, and the project checks to run. Its result records the implementation, valid and rejected inputs, behavior preserved for existing callers, and checks actually run. The task can use project read, edit, search, and shell capabilities after separate device and task approval. Start services, use a database or network, install dependencies, or add writable directories only with separate approval through the responsible native or external workflow.

## Select and run

Review `lounge preset review backend`. Install the reference revision for Codex using `lounge preset install backend --harness codex`. For each command that produces a Change Plan, review its steps and rerun it with `--apply DIGEST` using the returned digest. Installation only prepares Local State.

Register the intended worktree with `lounge project add api --path "$WORKTREE" --category applications`. Approve both the device grant and the task scope using the operations you actually need. The Codex Backend route uses all three operations in the following example.

```sh
lounge project grant api --harness codex --operation read --operation write --operation shell
lounge door scope api-task --project api --harness codex --role backend --operation read --operation write --operation shell
lounge preset use backend --task api-task --harness codex --allow-fallback
lounge door launch codex --project api --task api-task --preset backend --prompt "$TASK_BRIEF" --json
lounge status --task api-task --effective --json
```

The Codex route starts a noninteractive native session for one explicit prompt. It requires an installed and authenticated Codex CLI. It uses native `workspace-write` with the task worktree as the working directory, excludes extra and temporary write roots, and disables tool network, approvals, MCP extensions, apps, hooks and delegation for that invocation. Reads use Codex's native behavior. Worktree-local services, databases and dependencies still require separate approval. Codex handles authentication and model selection. Runtime evidence applies to the measured CLI version and launch path. The role declares the TDD skill summary and includes test-first instructions in the prompt. The effective environment reports the skill summary as unprojected on this route.

## Restore or share

Use `lounge preset release api-task` to release the Environment Receipt. `lounge preset restore api-task` checks the revision, route, and current grant before restoring the same environment. This starts a fresh native prompt on the next launch because the Backend route is ephemeral. If a binding or prepared revision changes, repair the exact revision or review a new task selection.

To share a team variant, use `lounge preset create team/backend-api --from backend`, `lounge preset save team/backend-api`, and `lounge preset export team/backend-api --output backend.json`. Review and approve the plans as above. The recipient previews `lounge preset import backend.json` and approves the inactive import separately. The bundle carries the role and its adapter declaration. Device grants, filesystem paths, authentication, and native sessions stay on the originating device. Review Codex availability and approve a new task on the receiving device before launch.
