from __future__ import annotations

import shutil

from . import capabilities, knowledge, presets, projects, status
from .contracts import HARNESSES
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


def quick_starts(layout) -> list[dict]:
    from pathlib import Path
    installed = status.status(layout).facts["installation"]
    adapters = installed["adapters"] if installed else {}
    names = {"pi": "Pi", "codex": "Codex", "claude": "Claude Code", "kimi": "Kimi Code",
             "antigravity": "Antigravity"}
    entries = []
    for harness, command in HARNESSES.items():
        adapter = adapters.get(harness, {})
        executable = shutil.which(command)
        if adapter.get("state") == "installed":
            argv = [adapter["launcher"]]
        elif not executable:
            continue
        elif harness == "codex":
            script = layout.product / "harnesses" / "codex" / "lounge.sh"
            if not script.is_file():
                continue
            argv = ["/bin/bash", "-c", 'source "$1"; _AGENT_LOUNGE_CODEX_ROOT="$2"; codex',
                    "lounge", str(script), str(layout.home)]
        elif harness == "antigravity":
            argv = [str(Path(executable).resolve()), "--project", "Agent_Lounge", "--agent", "lounge"]
            manifest = layout.home / "repos" / "workspaces.txt"
            if manifest.is_file():
                for line in manifest.read_text().splitlines():
                    if line and not line.startswith("#"):
                        argv.extend(["--add-dir", line])
        else:
            argv = [str(Path(executable).resolve())]
        entries.append({"id": harness, "title": names[harness], "argv": argv, "cwd": str(layout.home)})
    return entries


def apply_operation(layout, operation: dict):
    from pathlib import Path
    from .product import installation_operations
    from .projects import home_operations
    from .result import LoungeError
    plan = operation["plan"]
    if operation["state"] != "awaiting":
        raise LoungeError(3, f"Change Plan is {operation['state']}; preview it again before applying")
    if plan["scope"] == f"home:{layout.home}":
        return home_operations(layout).apply(plan["intent"], operation["digest"])
    if plan["scope"] == "installation":
        intent = plan["intent"]
        operations = installation_operations(layout, Path(intent["productRoot"]), Path(intent["launcher"]).parent)
        return operations.apply(intent, operation["digest"])
    raise LoungeError(3, f"This Change Plan requires its native owner workflow: {plan['scope']}")


def invoke(layout, arguments: list[str]):
    from .cli import build_parser, run
    argv = ["--home", str(layout.home), *(["--source"] if layout.source else []), *arguments]
    root, modules, aliases = build_parser()
    args = root.parse_args(argv)
    return run(args, root, modules, aliases)


def form(layout, kind: str, values: dict):
    if kind == "project-add":
        arguments = ["project", "add", values["id"], "--path", values["path"]]
        for field, option in (("category", "--category"), ("name", "--name"),
                              ("lifecycle", "--lifecycle"), ("guidance", "--guidance")):
            if values.get(field):
                arguments.extend([option, values[field]])
        return invoke(layout, arguments)
    raise ValueError(f"Unknown TUI form {kind}")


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
        for operation in operations:
            argv.extend(["--operation", operation])
        steps.append({"id": "grant", "label": f"Device grant: {harness} {','.join(operations)}",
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


def managed_launch(layout, values: dict) -> dict:
    arguments = [str(layout.product / "bin" / "lounge"), "--home", str(layout.home),
                 *(["--source"] if layout.source else []), "door", "launch", values["harness"],
                 "--project", values["project"], "--task", values["task"], "--preset", values["preset"]]
    capture = values["mode"] == "single"
    if capture:
        arguments.extend(["--prompt", values["goal"], "--json"])
    return {"kind": "native", "title": values["task"], "argv": arguments,
            "cwd": str(layout.home), "capture": capture}


def existing_task_launch(layout, task: str) -> dict:
    from .preset_sessions import read_receipt
    from .result import LoungeError
    _, _, receipt = read_receipt(layout, task)
    if receipt["recovery"]["state"] == "released":
        raise LoungeError(3, "Restore the released task environment before launching")
    return managed_launch(layout, {
        "task": task, "harness": receipt["harness"], "project": receipt["project"]["id"],
        "preset": receipt["preset"]["id"], "mode": "interactive", "goal": "",
    })
