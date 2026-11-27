from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from .changes import Change, file_record
from .contracts import identifier, record
from .files import File, checked_path, digest, inspect_file, json_object, payload
from .layout import Layout
from .projects import Project, catalog_precondition, find, home_operations, indexes, legacy_workspace, safe_project
from .result import LoungeError, Result


PERMISSIONS = {"read", "write", "shell"}
ROLES = {
    "minimal-coding": PERMISSIONS,
    "daily-coding": PERMISSIONS,
    "reviewer": {"read"},
    "frontend": PERMISSIONS,
    "backend": PERMISSIONS,
    "project-manager": {"read", "write"},
    "researcher": {"read", "write"},
}


def local_path(layout: Layout, group: str, name: str) -> str:
    key = digest(str(layout.home).encode())
    return f"permissions/{key}/{group}/{identifier(name)}.json"


def document_at(layout: Layout, path: str) -> tuple[File | None, dict | None]:
    file = inspect_file(checked_path(layout.state, path))
    return file, json_object(file.content) if file else None


def operations_list(value: object) -> set[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item in PERMISSIONS for item in value):
        raise LoungeError(4, "Invalid operation in permission scope")
    if len(set(value)) != len(value):
        raise LoungeError(4, "Duplicate operation in permission scope")
    return set(value)


def grants(layout: Layout, project: Project) -> tuple[str, File | None, dict]:
    path = local_path(layout, "devices", project.id)
    file, value = document_at(layout, path)
    if value is None:
        return path, file, {}
    value = record(value, "project path grants", "device grants")
    if value["path"] != project.path or value["project"] != project.id or not isinstance(value["grants"], dict):
        raise LoungeError(4, "Device grant identity or path has drifted")
    for grant in value["grants"].values():
        if not isinstance(grant, dict) or set(grant) != {"id", "operations"}:
            raise LoungeError(4, "Invalid device grant")
        identifier(grant["id"], code=4)
        operations_list(grant["operations"])
    return path, file, value["grants"]


def device_removals(layout: Layout, project: Project) -> list[Change]:
    path, before, _ = grants(layout, project)
    return [Change("local-state", path, before, None)] if before else []


def change_grant(layout: Layout, verb: str, identity: str, harness: str, requested: list[str] | None,
                 *, approved: str | None, dry_run: bool) -> Result:
    operations = home_operations(layout)
    if verb == "revoke" and requested:
        raise LoungeError(2, "project revoke removes the grant and takes no operations")
    allowed = sorted(operations_list(requested or ["read"])) if verb == "grant" else []
    intent = {"command": f"project {verb}", "project": identity, "harness": harness, "operations": allowed}
    if approved:
        result = operations.apply(intent, approved)
        result.facts["sessionEffects"] = {"managedFutureLaunch": verb, "nativeNew": "unknown", "nativeActive": "unknown"}
        return result
    catalog = indexes(layout.home)
    project = find(catalog, identity)
    if verb == "grant" and safe_project(layout, project)["kind"] == "container":
        raise LoungeError(4, "Grant a specific registered child project, not a container")
    path, before, device = grants(layout, project)
    current = device.get(harness)
    if verb == "grant" and (current is None or current["operations"] != allowed):
        device[harness] = {"id": uuid4().hex, "operations": allowed}
    elif verb == "revoke":
        device.pop(harness, None)
    after = File(payload({"schemaVersion": 1, "project": project.id, "path": project.path,
                          "grants": device}), 0o600) if device else None
    return operations.preview(intent, [Change("local-state", path, before, after)], dry_run=dry_run,
                              permissions=(f"Device request for {harness}: {', '.join(allowed) or 'revoke'}",),
                              preconditions=(catalog_precondition(catalog, []),))


def scope(layout: Layout, task: str, project_id: str, harness: str, role: str, requested: list[str],
          *, approved: str | None, dry_run: bool) -> Result:
    path = local_path(layout, "tasks", task)
    allowed = sorted(operations_list(requested))
    intent = {"command": "door scope", "task": task, "project": project_id, "harness": harness,
              "role": role, "operations": allowed}
    operations = home_operations(layout)
    if approved:
        return operations.apply(intent, approved)
    catalog = indexes(layout.home)
    project = find(catalog, project_id)
    device_path, device_file, device = grants(layout, project)
    grant = device.get(harness)
    if grant is None or not set(allowed) <= set(grant["operations"]):
        raise LoungeError(3, "Task operations must fit within an approved device grant")
    before, _ = document_at(layout, path)
    after = File(payload({
        "schemaVersion": 1, "task": task, "project": project.id, "grant": grant["id"],
        "role": role, "harness": harness, "operations": allowed,
    }), 0o600)
    return operations.preview(intent, [Change("local-state", path, before, after)], dry_run=dry_run,
                              permissions=(f"Task {task} uses the {role} role",),
                              preconditions=(catalog_precondition(catalog, []), {
                                  "kind": "file", "owner": "local-state", "path": device_path,
                                  "expected": file_record(device_file),
                              }))


def evaluate(layout: Layout, project_id: str, harness: str, task: str, role: str) -> Result:
    project = find(indexes(layout.home), project_id)
    before, recorded = document_at(layout, local_path(layout, "tasks", task))
    _, _, grants_for_project = grants(layout, project)
    grant = grants_for_project.get(harness)
    device = operations_list(grant["operations"]) if grant else set()
    task_scope: set[str] = set()
    if before and recorded is not None:
        recorded = record(recorded, "task project grant role harness operations", "task scope")
        if recorded["task"] != task:
            raise LoungeError(4, "Task scope does not match its stored identity")
        if grant and (recorded["project"], recorded["grant"], recorded["harness"], recorded["role"]) == (
            project.id, grant["id"], harness, role,
        ):
            task_scope = operations_list(recorded["operations"])
    role_scope = ROLES[role]
    effective = device & task_scope & role_scope if Path(project.path).is_dir() else set()
    # These entries constrain managed launch requests. They provide no native enforcement observation.
    state = "advisory" if effective else "unknown"
    facts = {"registered": True, "device": sorted(device), "task": sorted(task_scope),
             "role": sorted(role_scope), "effectiveOperations": sorted(effective), "enforcement": state,
             "legacyWorkspaceGrant": project.path in legacy_workspace(layout)[1]}
    return Result({"permissions": facts}, ("nativeEnforcement",),
                  diagnostics=() if effective else ("Project, device, task, and role grant no requested operations.",),
                  code=0 if effective else 3)
