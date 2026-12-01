from __future__ import annotations

from . import access, projects
from .files import digest
from .layout import Layout
from .result import LoungeError, Result


def scope_evidence(layout: Layout, repository: str, scope_id: str) -> Result:
    catalog = projects.indexes(layout.home)
    project = projects.find(catalog, repository, by_id=True)
    file, value = access.document_at(layout, access.local_path(layout, "tasks", scope_id))
    if file is None or value is None:
        raise LoungeError(3, f"No approved task scope: {scope_id}")
    scope = access.task_scope_record(value)
    if (scope["task"], scope["project"]) != (scope_id, project.id):
        raise LoungeError(4, f"Scope {scope_id} is not bound to repository {project.id}")
    access.safe_grant_project(layout, project, catalog)
    permissions = access.permission_facts(layout, project, scope["harness"], scope_id, scope["role"])
    # Recheck the bytes read by the authority provider before publishing a claim about them.
    rechecked, _ = access.document_at(layout, access.local_path(layout, "tasks", scope_id))
    if rechecked != file:
        raise LoungeError(4, f"Scope changed while reading: {scope_id}")
    binding = permissions["deviceBinding"]
    effective = permissions["effectiveOperations"] if binding == "current" else []
    state = "current" if effective else "drifted" if binding == "drift" else "blocked"
    return Result({"scopeEvidence": {
        "id": scope_id, "projectId": project.id, "harness": scope["harness"], "role": scope["role"],
        "operations": scope["operations"], "recordDigest": digest(file.content),
        "state": state, "effectiveOperations": effective,
        "enforcement": permissions["enforcement"] if effective else "unknown",
    }})
