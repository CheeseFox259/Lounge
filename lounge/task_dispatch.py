"""Resolve existing Home authority for a managed dispatch without starting a Harness."""
from . import access, preset_native, preset_sessions, presets, projects
from .result import LoungeError, Result


def authority(layout, scope, role, project_id, harness):
    operations = projects.home_operations(layout)
    if not operations.directory.is_dir():
        raise LoungeError(3, "Approve a device grant and task scope in Home before dispatching")
    with operations.locked({operations.scope}, read_only=True):
        pending = operations.interrupted()
        if pending and pending["state"] not in {"completed", "rolled-back"}:
            raise LoungeError(3, "Recover the outstanding Home operation before dispatching")
        _, selected = access.document_at(layout, access.local_path(layout, "tasks", scope))
        if selected is None:
            raise LoungeError(3, f"Dispatch requires an approved {harness} task scope")
        selected = access.task_scope_record(selected)
        item = presets.resolve(layout, role, selected.get("presetRevision"))
        approved, project, allowed, conditions = preset_sessions.task_scope(layout, scope, harness, item)
        if (approved["project"], approved["role"]) != (project_id, role):
            raise LoungeError(4, "The approved scope must match this repository and exact role")
        location = projects.describe(project)
        if location["kind"] not in {"git", "worktree"}:
            raise LoungeError(3, "Dispatch requires a registration at the Git checkout root")
        conditions.append(item.condition())
        operations.check_preconditions(conditions)
    return Result({"authority": {
        "project": location, "preset": item.reference(), "roleInstructions": preset_native.role_prompt(item.value, ""),
        "scope": scope, "grant": approved["grant"], "operations": sorted(allowed), "conditions": conditions,
    }})
