from __future__ import annotations

from . import capabilities, knowledge, presets, projects, status
from .inventory import resource_inventory


MODULES = ("Door", "Noticeboard", "Wardrobe", "Toolbox", "Workbench", "Bookshelf", "System")


def catalog(layout, module: int) -> list[dict]:
    if module == 1:
        result = []
        for project in projects.projects(projects.indexes(layout.home)):
            detail = projects.describe(project)
            result.append({"id": project.id, "title": project.id,
                           "subtitle": f"{project.lifecycle or 'unset'} · {detail['kind']}", "detail": detail})
        return result
    if module == 2:
        document = presets.list_presets(layout).facts
        definitions = {item["id"]: item for item in document["presets"]}
        entries = [{"id": item["id"], "title": item["id"].removeprefix("agent-lounge/"),
                    "subtitle": f"{item['owner']} · {item['revision'][:12]}", "detail": {
                        **item, "purpose": definitions[item["id"]]["purpose"],
                    }} for item in document["revisions"]]
        entries.extend({"id": identity, "title": identity, "subtitle": "DRAFT · not installed or selected",
                        "detail": {"draft": identity}} for identity in document["drafts"])
        return entries
    if module == 3:
        values = capabilities.discover(layout, None, show=False).facts["capabilities"]
        return [{"id": item["id"], "title": item["id"].removeprefix("agent-lounge/"),
                 "subtitle": f"{item['defaultExposure']} · {item['description']}", "detail": item}
                for item in values]
    if module == 4:
        values = resource_inventory(layout).facts["resources"]
        return [{"id": item["id"], "title": item["id"],
                 "subtitle": f"{item['owner']} · {item.get('revision') or item.get('sourceRevision') or 'unknown'}",
                 "detail": item} for item in values]
    if module == 5:
        return [{"id": name, "title": name, "subtitle": "Shared knowledge", "detail": {"note": name}}
                for name in knowledge.list_notes(layout).facts["notes"]]
    if module == 6:
        version = status.version().facts
        current = status.status(layout).facts
        return [{"id": "product", "title": f"Product {version['version']}",
                 "subtitle": f"source commit: {version['sourceCommit'] or 'working tree'}",
                 "detail": {"version": version, "status": current}}]
    raise ValueError(f"Unknown catalog module {module}")


def apply_operation(layout, operation: dict):
    from pathlib import Path
    from .product import installation_operations, lifecycle_intent
    from .projects import home_operations
    from .result import LoungeError
    plan = operation["plan"]
    if operation["state"] != "awaiting":
        raise LoungeError(3, f"Change Plan is {operation['state']}; preview it again before applying")
    if plan["scope"] == f"home:{layout.home}":
        return home_operations(layout).apply(plan["intent"], operation["digest"])
    if plan["scope"] == "installation":
        intent = lifecycle_intent(layout, operation["digest"], operation["command"])
        operations = installation_operations(layout, Path(intent["productRoot"]), Path(intent["launcher"]).parent)
        return operations.apply(intent, operation["digest"])
    raise LoungeError(3, f"This Change Plan requires its native owner workflow: {plan['scope']}")


def invoke(layout, arguments: list[str]):
    from .cli import build_parser, run
    argv = ["--home", str(layout.home), *(["--source"] if layout.source else []), *arguments]
    root, modules, aliases = build_parser()
    args = root.parse_args(argv)
    return run(args, root, modules, aliases)


def task_preparation(layout, values: dict) -> dict:
    from . import access, preset_sessions
    from .projects import find, indexes
    from .result import LoungeError
    project = find(indexes(layout.home), values["project"])
    task, harness, role = values["task"], values["harness"], values["preset"]
    operations = [item.strip() for item in values["operations"].split(",") if item.strip()]
    if not operations or any(item not in access.TASK_SCOPE_OPERATIONS for item in operations):
        allowed = ", ".join(sorted(access.TASK_SCOPE_OPERATIONS))
        raise LoungeError(2, f"Operations must be a comma-separated selection of {allowed}")
    steps = [{"id": "registration", "label": f"Project registration: {project.id}", "state": "EXISTS"}]
    _, _, device = access.grants(layout, project)
    grant = device.get(harness)
    grant_ok = (grant is not None and access.grant_binding(project, grant) == "current"
                and set(operations) <= set(grant["operations"]))
    if not grant_ok:
        argv = ["project", "grant", project.id, "--harness", harness]
        granted = set(operations)
        if grant is not None and access.grant_binding(project, grant) == "current":
            granted.update(grant["operations"])
        for operation in sorted(granted):
            argv.extend(["--operation", operation])
        steps.append({"id": "grant", "label": f"Device grant: {harness} {','.join(sorted(granted))}",
                      "state": "NEEDED", "argv": argv})
        steps.extend({"id": name, "label": label, "state": "PENDING"} for name, label in
                     (("scope", "Task scope"), ("install", "Preset installation"), ("environment", "Environment Receipt")))
        return {"steps": steps, "ready": False}
    steps.append({"id": "grant", "label": f"Device grant: {harness}", "state": "EXISTS"})
    scope_path = access.local_path(layout, "tasks", task)
    _, scope = access.document_at(layout, scope_path)
    expected = (project.id, grant["id"], harness, role)
    scope_ok = scope is not None and (scope["project"], scope["grant"], scope["harness"], scope["role"]) == expected \
        and set(scope["operations"]) == set(operations)
    if scope is not None and not scope_ok:
        raise LoungeError(4, "The task already has a different approved scope; choose another task ID")
    if not scope_ok:
        argv = ["door", "scope", task, "--project", project.id, "--harness", harness, "--role", role]
        for operation in operations:
            argv.extend(["--operation", operation])
        steps.append({"id": "scope", "label": "Task scope", "state": "NEEDED", "argv": argv})
        steps.extend({"id": name, "label": label, "state": "PENDING"} for name, label in
                     (("install", "Preset installation"), ("environment", "Environment Receipt")))
        return {"steps": steps, "ready": False}
    steps.append({"id": "scope", "label": "Task scope", "state": "EXISTS"})
    item = presets.resolve(layout, role)
    try:
        presets.prepared(layout, item, harness)
        installed = True
    except LoungeError as error:
        if error.code != 3:
            raise
        installed = False
    if not installed:
        steps.append({"id": "install", "label": f"Preset installation: {item.revision}",
                      "state": "NEEDED", "argv": ["preset", "install", role, "--harness", harness]})
        steps.append({"id": "environment", "label": "Environment Receipt", "state": "PENDING"})
        return {"steps": steps, "ready": False}
    steps.append({"id": "install", "label": f"Preset installation: {item.revision}", "state": "EXISTS"})
    _, _, receipt = preset_sessions.read_receipt(layout, task, optional=True)
    if receipt is not None:
        if (receipt["project"]["id"] != project.id or receipt["harness"] != harness
                or receipt["preset"]["revision"] != item.revision):
            raise LoungeError(4, "The task already has a different Environment Receipt; choose another task ID")
        if receipt["recovery"]["state"] == "released":
            steps.append({"id": "environment", "label": "Restore released Environment Receipt", "state": "NEEDED",
                          "argv": ["preset", "restore", task]})
            return {"steps": steps, "ready": False}
        steps.append({"id": "environment", "label": "Environment Receipt", "state": "EXISTS"})
        return {"steps": steps, "ready": True}
    argv = ["preset", "use", role, "--harness", harness, "--task", task]
    if values.get("fallback") == "yes":
        argv.append("--allow-fallback")
    steps.append({"id": "environment", "label": "Environment Receipt", "state": "NEEDED", "argv": argv})
    return {"steps": steps, "ready": False}


def environment_operation(layout, args):
    from . import access
    from .projects import find, indexes
    from .result import LoungeError, Result
    from .tui_data import home_approval, project_plan_matches

    project = find(indexes(layout.home), args.project, by_id=True)
    _, scope = access.document_at(layout, access.local_path(layout, "tasks", args.scope))
    if scope is not None:
        scope = access.task_scope_record(scope)
        if scope["project"] != project.id:
            raise LoungeError(4, "此任务范围属于其他项目")

    kind = args.action_kind
    if kind in {"check", "prepare"}:
        if not scope and not all((args.harness, args.preset, args.operations)):
            raise LoungeError(2, "请填写 Harness、Preset 和任务操作")
        if scope and args.harness and (args.harness != scope["harness"] or args.preset != scope["role"]
                                      or {part.strip() for part in (args.operations or "").split(",") if part.strip()}
                                      != set(scope["operations"])):
            raise LoungeError(4, "该范围已有不同的授权，请更换范围 ID 或从环境列表打开")
        values = {
            "project": project.id, "task": args.scope,
            "harness": scope["harness"] if scope else args.harness,
            "preset": scope["role"] if scope else args.preset,
            "operations": ",".join(scope["operations"]) if scope else args.operations,
            "fallback": "yes" if args.allow_fallback else "no",
        }
        if not scope:
            presets.resolve(layout, values["preset"])
        preparation = task_preparation(layout, values)
        if kind == "check":
            return Result({"preparation": preparation})
        if preparation["ready"]:
            raise LoungeError(4, "环境已准备，请刷新当前状态")
        command = next(step["argv"] for step in preparation["steps"] if step["state"] == "NEEDED")
    elif scope is None:
        raise LoungeError(3, "找不到该项目的任务范围")
    elif kind == "handoff":
        if not args.summary or not args.to:
            raise LoungeError(2, "请提供已审阅的摘要文件和接收 Harness")
        command = ["door", "handoff", args.scope, f"--from={args.summary}", f"--to={args.to}",
                   f"--from-frontend={args.from_frontend}", f"--to-frontend={args.to_frontend}"]
    else:
        command = ["preset", kind, args.scope]

    if args.approve:
        operation = home_approval(layout, args.approve)
        plan = operation["plan"]
        if operation["command"] != " ".join(command[:2]) or (
            operation["command"] != "preset install"
            and not project_plan_matches(layout, args.approve, plan, project.id, {args.scope})
        ):
            raise LoungeError(4, "变更计划与当前项目操作不匹配，请重新审阅")
        command.extend(["--apply", args.approve])
    return invoke(layout, command)
