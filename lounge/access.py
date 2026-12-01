from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from .changes import Change, file_record
from .contracts import identifier, record
from .files import File, checked_path, digest, directory_identity, inspect_file, json_object, payload
from .layout import Layout, guard_native, overlapping_paths, path_key
from .projects import (Index, Project, catalog_precondition, find, home_operations, indexes, legacy_grant_references,
                       legacy_workspace, projects, safe_project)
from .result import LoungeError, Result


PROJECT_OPERATIONS = {"read", "write", "shell"}
PERMISSIONS = PROJECT_OPERATIONS | {"service"}
ROLES = {
    "minimal-coding": PROJECT_OPERATIONS,
    "daily-coding": PROJECT_OPERATIONS,
    "reviewer": {"read"},
    "frontend": PROJECT_OPERATIONS,
    "backend": PROJECT_OPERATIONS,
    "project-manager": {"read", "write"},
    "researcher": {"read", "shell"},
}


def local_path(layout: Layout, group: str, name: str) -> str:
    key = digest(str(layout.home).encode())
    return f"permissions/{key}/{group}/{identifier(name)}.json"


def task_scope_record(value: dict) -> dict:
    if isinstance(value, dict) and "presetRevision" in value:
        from .contracts import sha256
        sha256(value["presetRevision"])
        return record(value, "task project grant role harness operations presetRevision", "task scope")
    return record(value, "task project grant role harness operations", "task scope")


def definition_permissions(value: dict) -> set[str]:
    tools = set(value["capabilities"])
    allowed = {"read"} if tools & {"code.read", "code.search"} else set()
    if value["scope"]["write"] == "native-project-grants":
        if "code.edit" in tools:
            allowed.add("write")
        if "shell" in tools:
            allowed.add("shell")
    return allowed


def role_permissions(layout: Layout, role: str, revision: str | None = None) -> set[str]:
    if role in ROLES and revision is None:
        return ROLES[role]
    from .presets import resolve
    return definition_permissions(resolve(layout, role, revision).value)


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
        if not isinstance(grant, dict) or not {"id", "operations"} <= grant.keys() <= {"id", "operations", "location"}:
            raise LoungeError(4, "Invalid device grant")
        identifier(grant["id"], code=4)
        operations_list(grant["operations"])
        if "location" in grant:
            location = grant["location"]
            if (not isinstance(location, dict) or set(location) != {"device", "inode"}
                    or any(type(value) is not int or value < 0 for value in location.values())):
                raise LoungeError(4, "Invalid directory identity in device grant")
    return path, file, value["grants"]


def device_removals(layout: Layout, project: Project) -> list[Change]:
    path, before, _ = grants(layout, project)
    return [Change("local-state", path, before, None)] if before else []


def safe_grant_project(layout: Layout, project: Project, catalog: dict[str, Index]) -> dict:
    path = Path(project.path)
    guard_native(path)
    managed = (layout.product, layout.state, layout.cache, layout.data / "products")
    if any(overlapping_paths(path, area) for area in managed):
        raise LoungeError(4, f"Project directory overlaps Product or Local State: {path}")
    location = safe_project(layout, project)
    if location["kind"] == "container" or any(path_key(path) in path_key(Path(child.path)).parents for child in projects(catalog)):
        raise LoungeError(4, "Grant a specific registered child project, not a parent directory")
    return location


def location_condition(project: Project, location: dict) -> dict:
    return {"kind": "project-directory", "owner": "project", "path": project.path, "expected": location}


def grant_session_effects(verb: str) -> dict:
    return {"managedFutureLaunch": verb, "managedNew": "blocked" if verb == "revoke" else "requires-approved-task",
            "nativeNew": "unknown", "nativeActive": "unknown"}


def change_grant(layout: Layout, verb: str, identity: str, harness: str, requested: list[str] | None,
                 *, approved: str | None, dry_run: bool) -> Result:
    operations = home_operations(layout)
    if verb == "revoke" and requested:
        raise LoungeError(2, "project revoke removes the grant and takes no operations")
    allowed = sorted(operations_list(requested or ["read"])) if verb == "grant" else []
    intent = {"command": f"project {verb}", "project": identity, "harness": harness, "operations": allowed}
    if approved:
        result = operations.apply(intent, approved)
        if result.code == 0:
            result.facts["sessionEffects"] = grant_session_effects(verb)
            result.unknowns += ("nativeNew", "nativeActive")
        return result
    catalog = indexes(layout.home)
    project = find(catalog, identity)
    conditions = [catalog_precondition(catalog, [])]
    path, before, device = grants(layout, project)
    current = device.get(harness)
    if verb == "grant":
        safe_grant_project(layout, project, catalog)
        location = directory_identity(Path(project.path))
        if location is None:
            raise LoungeError(3, f"Project directory is missing: {project.path}")
        conditions.append(location_condition(project, location))
        if current is None or current["operations"] != allowed or current.get("location") != location:
            device[harness] = {"id": uuid4().hex, "operations": allowed, "location": location}
    else:
        device.pop(harness, None)
    after = File(payload({"schemaVersion": 1, "project": project.id, "path": project.path,
                          "grants": device}), 0o600) if device else None
    result = operations.preview(intent, [Change("local-state", path, before, after)], dry_run=dry_run,
                                permissions=(f"Device request for {harness}: {', '.join(allowed) or 'revoke'}",),
                                preconditions=conditions)
    result.facts["plannedSessionEffects"] = grant_session_effects(verb)
    if verb == "revoke":
        try:
            _, references = legacy_grant_references(layout, project)
        except (LoungeError, OSError, UnicodeError):
            result.unknowns += ("retainedHomeGrants",)
            result.next_actions += ("Inspect the Home's native directory settings for independent grants.",)
            return result
        result.facts["retainedHomeGrants"] = references
        result.next_actions += tuple(f"Revoke the independent directory grant in {name} using its native settings." for name in references)
    return result


def grant_binding(project: Project, grant: dict | None) -> str:
    if grant is None:
        return "none"
    if "location" not in grant:
        return "legacy"
    return "current" if directory_identity(Path(project.path)) == grant["location"] else "drift"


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
    conditions = [catalog_precondition(catalog, []), {
        "kind": "file", "owner": "local-state", "path": device_path, "expected": file_record(device_file),
    }]
    if "location" in grant:
        conditions.append(location_condition(project, grant["location"]))
    before, _ = document_at(layout, path)
    value = {
        "schemaVersion": 1, "task": task, "project": project.id, "grant": grant["id"],
        "role": role, "harness": harness, "operations": allowed,
    }
    if role not in ROLES:
        from .presets import resolve
        item = resolve(layout, role)
        if role != item.value["id"]:
            raise LoungeError(2, "Use the complete namespaced Preset identity for a custom task role")
        value["presetRevision"] = item.revision
        conditions.append(item.condition())
    after = File(payload(value), 0o600)
    return operations.preview(intent, [Change("local-state", path, before, after)], dry_run=dry_run,
                              permissions=(f"Task {task} uses the {role} role",),
                              preconditions=conditions)


def evaluate(layout: Layout, project_id: str, harness: str, task: str, role: str) -> Result:
    project = find(indexes(layout.home), project_id)
    facts = permission_facts(layout, project, harness, task, role)
    facts["legacyWorkspaceGrant"] = path_key(Path(project.path)) in legacy_workspace(layout)[1]
    effective = facts["effectiveOperations"]
    return Result({"permissions": facts}, ("nativeEnforcement",),
                  diagnostics=() if effective else ("Project, device, task, and role grant no requested operations.",),
                  code=0 if effective else 3)


def permission_facts(layout: Layout, project: Project, harness: str, task: str, role: str) -> dict:
    before, recorded = document_at(layout, local_path(layout, "tasks", task))
    _, _, grants_for_project = grants(layout, project)
    grant = grants_for_project.get(harness)
    binding = grant_binding(project, grant)
    device = operations_list(grant["operations"]) if grant else set()
    task_scope: set[str] = set()
    preset_revision = None
    if before and recorded is not None:
        recorded = task_scope_record(recorded)
        if recorded["task"] != task:
            raise LoungeError(4, "Task scope does not match its stored identity")
        if grant and (recorded["project"], recorded["grant"], recorded["harness"], recorded["role"]) == (
            project.id, grant["id"], harness, role,
        ):
            task_scope = operations_list(recorded["operations"])
            preset_revision = recorded.get("presetRevision")
    role_scope = role_permissions(layout, role, preset_revision)
    if "read" in role_scope and "service" in (task_scope | device):
        # Service is a managed task tool permission. It never installs a native tool.
        role_scope = role_scope | {"service"}
    effective = device & task_scope & role_scope if binding != "drift" and Path(project.path).is_dir() else set()
    # These entries constrain managed launch requests. They provide no native enforcement observation.
    state = "advisory" if effective else "unknown"
    return {"registered": True, "device": sorted(device), "deviceBinding": binding, "task": sorted(task_scope),
            "role": sorted(role_scope), "effectiveOperations": sorted(effective), "enforcement": state}
