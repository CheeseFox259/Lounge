from __future__ import annotations

from . import access, preset_sessions
from .changes import Operations, read_journal
from .files import checked_path, read_document
from .result import LoungeError, Result
import time


def task_list(layout) -> Result:
    root = checked_path(layout.state, access.local_path(layout, "tasks", "scope.json")).parent
    tasks = []
    for path in sorted(root.glob("*.json")):
        value = read_document(path)
        if value is None:
            raise LoungeError(4, f"Task scope disappeared while reading: {path}")
        scope = access.task_scope_record(value)
        if scope["task"] != path.stem:
            raise LoungeError(4, f"Task scope identity does not match its record: {path}")
        _, _, receipt = preset_sessions.read_receipt(layout, scope["task"], optional=True)
        environment = None if receipt is None else {
            "preset": receipt["preset"],
            "runtime": receipt["runtime"],
            "model": receipt["model"],
            "verification": receipt["verification"],
            "recovery": receipt["recovery"]["state"],
        }
        tasks.append({
            "task": scope["task"], "project": scope["project"], "harness": scope["harness"],
            "role": scope["role"], "operations": scope["operations"], "environment": environment,
        })
    return Result({"tasks": tasks})


def operation_list(layout) -> Result:
    directory = layout.state / "operations"
    operations = []
    for path in sorted(directory.glob("*.plan.json")):
        digest = path.name.removesuffix(".plan.json")
        saved = read_document(path)
        if not isinstance(saved, dict) or not isinstance(saved.get("plan"), dict):
            raise LoungeError(4, f"Invalid saved Change Plan: {path}")
        scope = saved["plan"].get("scope")
        if not isinstance(scope, str):
            raise LoungeError(4, f"Saved Change Plan has no scope: {path}")
        plan, _ = Operations(layout.state, scope, {}).saved_plan(digest)
        log_path = directory / f"{digest}.log.json"
        log = read_journal(log_path, digest) if log_path.exists() else None
        state = log["state"] if log else "expired" if plan["expiresAt"] < time.time() else "awaiting"
        operations.append({
            "digest": digest, "command": plan["intent"].get("command", "unknown"),
            "state": state, "expiresAt": plan["expiresAt"], "plan": plan,
        })
    return Result({"operations": operations})


def project_access(layout, identity: str) -> Result:
    from .projects import find, indexes
    catalog = indexes(layout.home)
    project = find(catalog, identity)
    _, _, device = access.grants(layout, project)
    grants = [{
        "harness": harness, "operations": grant["operations"],
        "binding": access.grant_binding(project, grant),
    } for harness, grant in sorted(device.items())]
    root = checked_path(layout.state, access.local_path(layout, "tasks", "scope.json")).parent
    tasks = []
    for path in sorted(root.glob("*.json")):
        scope = access.task_scope_record(read_document(path))
        if scope["project"] != project.id:
            continue
        tasks.append({"task": scope["task"], "harness": scope["harness"],
                      "role": scope["role"], "operations": scope["operations"]})
    return Result({"project": project.id, "grants": grants, "tasks": tasks})
