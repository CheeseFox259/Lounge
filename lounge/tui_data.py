from __future__ import annotations

from difflib import unified_diff
import json
import time

from . import access, preset_sessions
from .changes import Operations, read_journal, restore_file
from .contracts import sha256
from .files import checked_path, json_object, read_document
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
    return saved_approval(layout, digest, f"home:{layout.home}")


def saved_approval(layout, digest: str, scope: str) -> dict:
    digest = sha256(digest, code=2)
    operations = Operations(layout.state, scope, {})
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


PROJECT_PLANS = {"project grant", "project revoke", "door scope", "door handoff", "door restore",
                 "preset use", "preset restore", "preset release", "capability use", "capability release"}


def project_plan_matches(layout, digest: str, plan: dict, project: str, tasks: set[str]) -> bool:
    intent = plan["intent"]
    command = intent.get("command")
    device_path = access.local_path(layout, "devices", project)
    if command in {"project grant", "project revoke"}:
        return any(step["owner"] == "local-state" and step["path"] == device_path for step in plan["steps"])
    if command in {"preset release", "capability release"}:
        _, stored = Operations(layout.state, plan["scope"], {}).saved_plan(digest)
        for step, (before, _) in zip(plan["steps"], stored, strict=True):
            if step["owner"] != "local-state" or before is None:
                continue
            receipt = json_object(restore_file(step["before"], before).content)
            if command == "preset release":
                return receipt["taskId"] == intent["task"] and receipt["project"]["id"] == project
            acquisition = receipt["acquisitions"].get(intent["task"])
            return acquisition is not None and acquisition["project"] == project
        return False
    if command in PROJECT_PLANS:
        device_prefix = device_path.rsplit("/", 1)[0] + "/"
        device_paths = {condition["path"] for condition in plan["preconditions"]
                        if condition.get("owner") == "local-state" and condition.get("path", "").startswith(device_prefix)}
        if device_paths or command == "door scope":
            return device_path in device_paths
    return command in PROJECT_PLANS and intent.get("task") in tasks


def workspace_target(layout, project: str | None, task: str | None, approval: str | None) -> dict:
    from .projects import find, indexes, projects

    target = {}
    operation = home_approval(layout, approval) if approval else None
    project_plan = operation is not None and operation["command"] in PROJECT_PLANS
    catalog = indexes(layout.home) if project or project_plan else {}
    scopes = task_list(layout).facts["tasks"] if task or project_plan else []
    if project:
        from pathlib import Path
        try:
            target["project"] = find(catalog, project).id
        except LoungeError as error:
            candidate = Path(project).expanduser()
            if error.code == 3 and candidate.exists():
                target["project"] = find(catalog, str(candidate.resolve())).id
            else:
                raise
    if task:
        scope = next((item for item in scopes if item["task"] == task), None)
        if scope is None:
            raise LoungeError(3, f"Unknown approved task scope: {task}")
        if target.get("project", scope["project"]) != scope["project"]:
            raise LoungeError(3, "任务范围与指定项目不匹配")
        target.update(project=scope["project"], scope=scope["task"])
    if operation:
        digest = operation["digest"]
        target["approval"] = digest
        if project_plan:
            matching = []
            for registration in projects(catalog):
                tasks = {item["task"] for item in scopes if item["project"] == registration.id}
                if project_plan_matches(layout, digest, operation["plan"], registration.id, tasks):
                    matching.append(registration.id)
            if not matching and not target.get("project") and operation["state"] != "awaiting":
                target["historical"] = True
                return target
            if len(matching) != 1 or target.get("project", matching[0]) != matching[0]:
                raise LoungeError(3, "此变更计划不属于当前项目")
            target["project"] = matching[0]
        elif target.get("project"):
            raise LoungeError(3, "请从 Home 审阅此资源计划")
    return target


def operation_list(layout, *, resources_only: bool = False, project: str | None = None) -> Result:
    directory = layout.state / "operations"
    operations = []
    tasks = {item["task"] for item in task_list(layout).facts["tasks"] if item["project"] == project} if project else set()
    for path in sorted(directory.glob("*.plan.json")):
        digest = path.name.removesuffix(".plan.json")
        saved = read_document(path)
        if not isinstance(saved, dict) or not isinstance(saved.get("plan"), dict):
            raise LoungeError(4, f"Invalid saved Change Plan: {path}")
        scope = saved["plan"].get("scope")
        if not isinstance(scope, str):
            raise LoungeError(4, f"Saved Change Plan has no scope: {path}")
        if resources_only and scope != f"home:{layout.home}":
            continue
        plan, _ = Operations(layout.state, scope, {}).saved_plan(digest)
        if resources_only and plan["intent"].get("command") in PROJECT_PLANS:
            continue
        if project and (scope != f"home:{layout.home}" or not project_plan_matches(layout, digest, plan, project, tasks)):
            continue
        operations.append(operation_record(directory, digest, plan))
    return Result({"operations": operations})


def project_access(layout, identity: str, *, by_id: bool = False) -> Result:
    from .projects import find, indexes
    catalog = indexes(layout.home)
    project = find(catalog, identity, by_id=by_id)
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


def project_environment(layout, identity: str) -> Result:
    permissions = project_access(layout, identity, by_id=True).facts
    tasks = [task for task in task_list(layout).facts["tasks"] if task["project"] == permissions["project"]]
    return Result({**permissions, "tasks": tasks})


def _checked_operation(layout, digest: str, project: str | None) -> dict:
    operation = home_approval(layout, digest)
    if project:
        from .projects import find, indexes
        project_id = find(indexes(layout.home), project, by_id=True).id
        tasks = {item["task"] for item in task_list(layout).facts["tasks"] if item["project"] == project_id}
        if operation["command"] not in PROJECT_PLANS or not project_plan_matches(
                layout, operation["digest"], operation["plan"], project_id, tasks):
            raise LoungeError(3, "此变更计划不属于当前项目。")
    return operation


def approval_detail(layout, digest: str, project: str | None = None) -> Result:
    operation = _checked_operation(layout, digest, project)
    try:
        diff = home_plan_diff(layout, operation)
    except (LoungeError, OSError) as error:
        diff = [f"无法读取已保存变更: {error}"]
        operation = {**operation, "state": "unavailable"}
    return Result({"operation": operation, "diff": diff})


def approval_apply(layout, digest: str, project: str | None = None) -> Result:
    from .tui_client import apply_operation
    operation = _checked_operation(layout, digest, project)
    result = apply_operation(layout, operation)
    updated = saved_approval(layout, operation["digest"], operation["plan"]["scope"])
    try:
        diff = home_plan_diff(layout, updated)
    except (LoungeError, OSError):
        diff = []
    intent = updated["plan"].get("intent", {})
    command = intent.get("command") if isinstance(intent, dict) else None
    return Result({
        "operation": updated, "diff": diff, "code": result.code,
        "diagnostics": result.diagnostics, "facts": result.facts,
        "rebootRequired": bool(result.code == 0 and command in {"upgrade", "uninstall"}),
    })


def module_snapshot(layout, module: int, item_id: str | None = None) -> Result:
    from . import knowledge, tui_actions, tui_client
    if module not in (1, 2, 3, 4, 5, 6):
        raise LoungeError(2, f"无效的 Home 模块: {module}")
    entries = tui_client.catalog(layout, module)
    facts: dict = {
        "module": module, "name": tui_client.MODULES[module],
        "entries": entries, "globalActions": tui_actions.global_actions(module),
    }
    if item_id is not None:
        entry = next((item for item in entries if item["id"] == item_id), None)
        if entry is None:
            raise LoungeError(3, f"找不到条目：{item_id}")
        detail = entry["detail"]
        if module == 1:
            detail = {**detail, "access": project_access(layout, entry["id"], by_id=True).facts}
        elif module == 5:
            detail = knowledge.show_note(layout, entry["id"]).facts
        facts["selected"] = {
            "entry": entry, "detail": detail,
            "actions": tui_actions.object_actions(module, entry),
        }
    return Result(facts)


def module_action(layout, module: int, action_id: str, values: dict, *,
                  item_id: str | None = None, apply_digest: str | None = None) -> Result:
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from . import tui_actions, tui_client

    entry = (next((item for item in tui_client.catalog(layout, module) if item["id"] == item_id), {"id": item_id})
             if item_id and module in (1, 2, 3, 4, 5, 6) else {})
    with TemporaryDirectory(prefix="lounge-draft-") as temporary:
        if isinstance(values.get("draftText"), str):
            draft = Path(temporary) / "draft.md"
            draft.write_text(values["draftText"], encoding="utf-8")
            values = {**values, "draft": str(draft)}
        try:
            argv = tui_actions.arguments(action_id, entry, values)
        except (ValueError, KeyError) as error:
            raise LoungeError(2, f"操作参数无效：{error}") from error
        if apply_digest:
            argv = [*argv, "--apply", sha256(apply_digest, code=2)]
        result = tui_client.invoke(layout, argv)
    plan = result.facts.get("plan")
    if plan and plan.get("approvable"):
        if "intent" in plan and "scope" in plan:
            operation = saved_approval(layout, plan["digest"], plan["scope"])
            project_target = workspace_target(layout, None, None, operation["digest"]) if operation["command"] in PROJECT_PLANS else None
            diff = [] if project_target else home_plan_diff(layout, operation)
        else:
            project_target = None
            diff = []
            operation = {
                "digest": plan["digest"], "command": " ".join(argv[:2]), "state": "awaiting",
                "expiresAt": plan.get("expiresAt", "not applicable"), "customArgv": argv,
                "plan": {
                    "intent": plan.get("intent", plan), "expiresAt": plan.get("expiresAt", "not applicable"),
                    "preconditions": plan.get("preconditions", []), "steps": plan.get("steps", []),
                    "permissions": plan.get("permissions", []), "externalEffects": plan.get("externalEffects", []),
                },
            }
        return Result({"kind": "approval", "operation": operation, "diff": diff, "projectTarget": project_target})
    if plan:
        return Result({"kind": "noop", "diagnostics": result.diagnostics or ["无需变更"]})
    return Result({"kind": "result", "code": result.code, "facts": result.facts,
                   "diagnostics": result.diagnostics, "unknowns": result.unknowns})
