# Project Manager Preset

Project Manager turns requirements into a project specification with numbered user stories and a set of vertical tickets. Each ticket delivers a demonstrable user outcome, contains acceptance checks, and names the direct dependencies that genuinely gate its work. When requirements or the proposed breakdown need agreement, resolve those decisions before writing the affected artifacts.

Provide the requirements, settled decisions, and explicit approved destinations for the specification and tickets. The role follows the selected project's tracker conventions. Approve the project glossary or ADR paths separately if a term or hard-to-reverse decision warrants a record. Project-specific knowledge belongs to the project. The role can suggest an improvement to a reusable method for separate review in Home.

## Select and run

For each command that produces a Change Plan, review the plan and rerun it with the returned `--apply DIGEST`. The direct Pi route requires Pi 1.6.0 or later and an authenticated native model. Set `PLANNING_BRIEF` to the requirements, approved artifact paths, and any advance approval to write a settled breakdown.

```sh
lounge preset review project-manager
lounge preset install project-manager --harness pi
lounge project add roadmap --path "$PROJECT" --guidance AGENTS.md
lounge project grant roadmap --harness pi --operation read --operation write
lounge door scope roadmap-plan --project roadmap --harness pi --role project-manager --operation read --operation write
lounge preset use project-manager --task roadmap-plan --harness pi --allow-fallback
lounge door launch pi --project roadmap --task roadmap-plan --preset project-manager --prompt "$PLANNING_BRIEF" --json
lounge status --task roadmap-plan --effective --json
```

Pi restricts the direct session to read, search, edit, and write tools. The role's artifact path and business-code limits depend on the task instructions and whatever filesystem restrictions the operator already has in place. The role uses local files and drafts and leaves remote publication and implementation to separate tasks. The planning skill documents are packaged for this Preset. Pi may hide manual-only skills from the model's default skill summaries.

To work through open decisions interactively, omit `--prompt` and `--json`. Provide the requirements and any artifact approval in the native session.

## Restore and share

`lounge preset release roadmap-plan` releases the selection. `lounge preset restore roadmap-plan` rechecks the exact Preset revision, route, and current grant. A subsequent direct Pi launch starts a fresh native session with the restored environment.

Create a portable team revision with `lounge preset create team/roadmap --from project-manager`, `lounge preset save team/roadmap`, and `lounge preset export team/roadmap --output roadmap.json`. The recipient can preview and approve `lounge preset import roadmap.json` to record the revision as inactive. The bundle carries the Preset's role and declarations. The recipient supplies the project, writable artifact locations, and native authentication and approves the task separately.
