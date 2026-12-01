from __future__ import annotations

from difflib import unified_diff
import json
import time

from . import access, preset_sessions
from .changes import Operations, read_journal, restore_file
from .contracts import sha256
from .files import checked_path, read_document
from .result import LoungeError, Result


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


def operation_record(directory, digest: str, plan: dict) -> dict:
    log = read_journal(directory / f"{digest}.log.json", digest)
    state = log["state"] if log else "expired" if plan["expiresAt"] < time.time() else "awaiting"
    return {
        "digest": digest, "command": plan["intent"].get("command", "unknown"),
        "state": state, "expiresAt": plan["expiresAt"], "plan": plan,
    }


def home_approval(layout, digest: str) -> dict:
    from .projects import home_operations
    digest = sha256(digest, code=2)
    operations = home_operations(layout)
    plan, _ = operations.saved_plan(digest)
    if plan["scope"] != operations.scope:
        raise LoungeError(4, "This Change Plan belongs to a different scope")
    return operation_record(operations.directory, digest, plan)


def review_lines(file, name: str) -> list[str]:
    if file is None:
        return []
    text = file.content.decode(errors="replace")
    if name.endswith(".json"):
        try:
            text = json.dumps(json.loads(text), ensure_ascii=False, sort_keys=True, indent=2)
        except ValueError:
            pass
    return [line.replace("\r", "␍") for line in text.split("\n")]


def home_plan_diff(layout, operation: dict) -> list[str]:
    from .projects import home_operations
    operations = home_operations(layout)
    command, _, action = operation["command"].partition(" ")
    editable = {"project": {"add", "update", "remove"}, "bookshelf": {"add", "update", "remove"},
                "preset": {"create", "edit", "update", "save", "rollback"}}
    if operation["plan"].get("scope") != operations.scope or action not in editable.get(command, ()):
        return []
    plan, contents = operations.saved_plan(operation["digest"])
    lines = []
    for step, (before, after) in zip(plan["steps"], contents, strict=True):
        if step["owner"] != "home":
            continue
        old = restore_file(step["before"], before)
        new = restore_file(step["after"], after)
        name = step["path"]
        lines.extend(unified_diff(
            review_lines(old, name), review_lines(new, name),
            fromfile=name if old else "/dev/null", tofile=name if new else "/dev/null", lineterm="",
        ))
    return lines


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
        operations.append(operation_record(directory, digest, plan))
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
