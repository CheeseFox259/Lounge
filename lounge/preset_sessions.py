from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path

from tools.presets import WORKTREE_SANDBOX

from . import access, capabilities, presets
from .changes import Change, file_record
from .contracts import HARNESSES, environment_receipt, identifier, sha256
from .files import File, checked_path, digest, inspect_file, json_object, payload, read_document
from .projects import git_checkout, home_operations
from .result import LoungeError, Result


def receipt_path(layout, task: str) -> str:
    return f"tasks/{presets.local_key(layout)}/{identifier(task)}.json"


def launch_scope(operations, task):
    return f"{operations.scope}:launch:{task}"


def read_receipt(layout, task: str, *, optional=False) -> tuple[str, File | None, dict | None]:
    name = receipt_path(layout, task)
    path = checked_path(layout.state, name)
    file = inspect_file(path)
    if file is None:
        if optional:
            return name, None, None
        raise LoungeError(3, f"No Environment Receipt for task {task!r}")
    try:
        value = environment_receipt(json_object(file.content))
    except ValueError as error:
        raise LoungeError(4, f"Invalid Environment Receipt at {path}: {error}") from error
    if value["taskId"] != task:
        raise LoungeError(4, "Environment Receipt does not match the requested task")
    acquired = value["capabilities"]
    if isinstance(acquired, list):
        for entry in acquired:
            if isinstance(entry, dict) and entry.get("id") in (capabilities.DOCX, capabilities.XLSX) and entry.get("invocationGuard"):
                entry.pop("adapterArgv", None)
    return name, file, value


def task_scope(layout, task, harness, item):
    scope_path = access.local_path(layout, "tasks", task)
    scope_file, scope = access.document_at(layout, scope_path)
    if scope is None:
        raise LoungeError(3, "Preset selection requires an approved task scope")
    scope = access.task_scope_record(scope)
    identity = item.value["id"]
    role = scope["role"]
    valid_roles = {identity, identity.split("/", 1)[1]} if item.owner == "product" else {identity}
    if role not in valid_roles or scope.get("presetRevision", item.revision) != item.revision:
        raise LoungeError(3, "The Preset and exact role revision must match the approved task scope")
    project, allowed, conditions = capabilities.task_context(layout, task, harness)
    allowed &= access.definition_permissions(item.value)
    if "read" not in allowed:
        raise LoungeError(3, "Preset and task scope must allow project reads")
    conditions.append(capabilities.local_condition(scope_path, scope_file))
    return scope, project, allowed, conditions


def selected_capabilities(layout, names, task, harness, project, allowed):
    if not names:
        return [], []
    registry, custom = capabilities.home_catalog(layout)
    entries = capabilities.catalog(layout, custom)
    result = {}
    conditions = [{"kind": "file", "owner": "home", "path": capabilities.REGISTRY,
                   "expected": file_record(registry)}]
    for name in names:
        _, definition, sources = capabilities.select(entries, name)
        identity = definition["id"]
        if identity in result:
            continue
        path, file, receipt = capabilities.receipt(layout, identity)
        expected = digest(payload(definition))
        current = receipt["acquisitions"].get(task)
        if (receipt["definitionDigest"] != expected or current is None or current["harness"] != harness
                or current["project"] != project.id):
            raise LoungeError(3, f"Acquire {identity} through Toolbox for this task before selecting the Preset")
        if not set(current["operations"]) <= allowed:
            raise LoungeError(3, f"Capability {identity} exceeds the selected Preset's permissions")
        acquisition, guards, _ = capabilities.acquire(layout, definition, task, harness, current["scriptAuthorized"],
                                                      current["inputs"], current["outputs"])
        if acquisition != current:
            raise LoungeError(4, f"Capability {identity} has route or dependency drift")
        conditions.extend([*sources, *capabilities.source_conditions(layout, definition), *guards,
                           capabilities.local_condition(path, file)])
        result[identity] = {**current, "definitionDigest": expected, "guardDigest": digest(payload(guards)),
                            "activation": "unknown", "invocation": "unknown"}
    return sorted(result.values(), key=lambda value: value["id"]), conditions


def selected_groups(layout, names, required, harness):
    if not names and not required:
        return [], []
    from . import workbench_groups
    from tools.skill_resources import RESOURCE_ERRORS
    directory = workbench_groups.workbench(layout)
    selected = set()
    rows = []
    conditions = []
    for identity in sorted(set(names)):
        sha256(identity, code=2)
        location = checked_path(directory, f"revisions/{identity}")
        try:
            manifest, files, verification = workbench_groups.installed_state(location, identity)
            runtimes = workbench_groups.installed_health(location, manifest, files, verification)
        except RESOURCE_ERRORS as error:
            raise LoungeError(4, f"Workbench revision {identity} has drifted: {error}") from error
        if harness not in runtimes:
            raise LoungeError(3, f"Workbench revision {identity} has no verified {harness} projection")
        group_ids = [group["id"] for group in manifest["groups"]]
        selected.update([identity, *group_ids])
        check = next(row for row in verification["nativeChecks"] if row["harness"] == harness)
        owner = workbench_groups.EDITIONS[harness]
        projection = workbench_groups.owner_target(location, owner)
        skills = {Path(name).parent.name: str(projection / name)
                  for name in workbench_groups.owner_files(files, owner) if Path(name).name == "SKILL.md"}
        rows.append({"kind": "compatibility-group", "revision": identity, "groups": manifest["groups"],
                     "verificationDigest": digest(payload(verification)), "state": "verified-prepared",
                     "nativeState": "unknown", "nativeCheck": check, "skills": skills})
        paths = [location / "manifest.json", location / "verification.json"]
        for owner in (workbench_groups.EDITIONS[name] for name in manifest["harnesses"]):
            paths.extend(workbench_groups.owner_target(location, owner) / name
                         for name in workbench_groups.owner_files(files, owner))
        for path in paths:
            file = inspect_file(path)
            if file is None:
                raise LoungeError(4, f"Workbench installed artifact changed after verification: {path}")
            conditions.append(presets.source_condition(path, file))
    if missing := set(required) - selected:
        raise LoungeError(3, f"Select an installed Workbench revision for {', '.join(sorted(missing))}")
    return rows, conditions


def with_workbench_lock(layout, receipt):
    if not any(entry.get("kind") == "compatibility-group" for entry in receipt["resources"]):
        return nullcontext()
    from .workbench_groups import locked, workbench
    return locked(workbench(layout))


def linked_worktree(project):
    root = Path(project.path)
    checkout = git_checkout(root)
    if checkout is None or checkout[0] != root or checkout[1] is None:
        raise LoungeError(3, "Register and approve the root of a separate linked Git worktree for this Preset")
    link = checked_path(root, ".git")
    registration = inspect_file(link)
    if registration is None:
        raise LoungeError(3, "The linked Git worktree registration is missing")
    condition = presets.source_condition(link, registration)
    worktree = {"commonGitDirectory": str(checkout[1]), "linkDigest": condition["expected"]["sha256"]}
    return worktree, condition


def environment(layout, item, *, task, harness, allow_fallback, allow_degraded, capability_names, group_names,
                native_revision, native_edit=False):
    from . import preset_native
    scope, project, allowed, conditions = task_scope(layout, task, harness, item)
    installed, installation_conditions = presets.prepared(layout, item, harness)
    if installed["strategy"] == "native-plan" and not native_edit:
        allowed &= {"read"}
    if installed["strategy"] == WORKTREE_SANDBOX:
        if capability_names or group_names or item.value.get("toolboxCapabilities") or item.value.get("compatibilityGroups"):
            raise LoungeError(3, "The linked-worktree sandbox requires separate routes for optional capabilities and tools")
        worktree, condition = linked_worktree(project)
        conditions.append(condition)
    acquired, capability_conditions = selected_capabilities(
        layout, [*item.value.get("toolboxCapabilities", []), *capability_names], task, harness, project, allowed,
    )
    groups, group_conditions = selected_groups(layout, group_names, item.value.get("compatibilityGroups", []), harness)
    route, route_conditions, requirements, degradations = preset_native.selection(
        layout, item, harness, installed, allowed, native_revision=native_revision,
        allow_fallback=allow_fallback, allow_degraded=allow_degraded, groups=groups, native_edit=native_edit,
    )
    if installed["strategy"] == WORKTREE_SANDBOX:
        route["worktree"] = worktree
        route["separateAuthorization"] = ["browser", "screenshots", "local-service", "additional-directories"]
    independent = route["strategy"] == "native-research"
    if independent:
        from .research import ARCHIVE, validate_selection
        validate_selection(acquired)
        if not any(entry["id"] == ARCHIVE for entry in acquired):
            degradations.append("Local sources only. Externally retrieved sources were not approved for this task.")
    conditions += [item.condition(), *installation_conditions, *capability_conditions, *group_conditions, *route_conditions]
    receipt = environment_receipt({
        "schemaVersion": 1, "taskId": task, "harness": harness, "frontend": "cli",
        "runtime": "unknown", "model": "unknown", "preset": item.reference(),
        "project": {"id": project.id, "path": project.path, "guidance": project.guidance},
        "permissions": {"role": scope["role"], "operations": sorted(allowed), "enforcement": "advisory",
                        "taskScopeDigest": digest(payload(scope))},
        "resources": [*groups, *({"id": name, "kind": "skill", "state": "declared"}
                                  for name in item.value.get("skillSummaries", []))],
        "customizations": [{"id": name, "state": "declared"} for name in item.value["customizations"]],
        "capabilities": acquired, "deviceRequirements": requirements, "degradations": degradations,
        "verification": {"state": "selected"},
        "recovery": {"strategy": "task-environment", "state": "selected", "nativeSession": None,
                     "roleKind": "independent-session" if independent else "main-agent", "selection": route,
                     "allowFallback": allow_fallback, "allowDegraded": allow_degraded},
        "evidence": {"declared": ["Preset definition and approved task scope"], "native": [],
                     "mechanical": ["Exact prepared Preset files", "Current project and device grant"]},
    })
    return receipt, conditions


def recheck(layout, receipt) -> tuple[dict, list[dict]]:
    recovery = receipt["recovery"]
    if recovery.get("strategy") != "task-environment" or not isinstance(recovery.get("selection"), dict):
        raise LoungeError(3, "Use the task's recorded native recovery procedure")
    reference = receipt["preset"]
    item = presets.resolve(layout, reference["id"], reference["revision"])
    observed, conditions = environment(
        layout, item, task=receipt["taskId"], harness=receipt["harness"], allow_fallback=recovery["allowFallback"],
        allow_degraded=recovery["allowDegraded"], capability_names=[row["id"] for row in receipt["capabilities"]],
        group_names=[row["revision"] for row in receipt["resources"] if row.get("kind") == "compatibility-group"],
        native_revision=recovery["selection"].get("nativeRevision"),
        native_edit=recovery["selection"]["strategy"] == "antigravity-edit",
    )
    exact = ("project", "permissions", "preset", "resources", "capabilities", "deviceRequirements", "degradations")
    if any(observed[key] != receipt[key] for key in exact) or observed["recovery"]["selection"] != recovery["selection"]:
        raise LoungeError(4, "The recorded environment changed. Prepare and select a new task environment explicitly.")
    if session := recovery.get("nativeSession"):
        from .preset_native import wardrobe_session
        if recovery["selection"]["strategy"] != "wardrobe" or wardrobe_session(
                recovery["selection"], session, receipt["project"]["path"]) != session:
            raise LoungeError(4, "The recorded native session changed")
    return observed, conditions


def selected_for_launch(layout, task, harness, project, role) -> dict | None:
    _, _, receipt = read_receipt(layout, task, optional=True)
    if receipt is None:
        return None
    if (receipt["harness"], receipt["project"]["id"], receipt["permissions"]["role"]) != (harness, project, role):
        raise LoungeError(3, "The Environment Receipt belongs to another task scope or Harness")
    if receipt["recovery"].get("state") == "released":
        raise LoungeError(3, "Restore the released task environment before launching")
    return receipt


def task_selection(layout, args) -> Result:
    action = args.action
    task = args.task
    name, before, current = read_receipt(layout, task, optional=action == "use")
    request = {"id": getattr(args, "id", None), "revision": getattr(args, "revision", None),
               "harness": args.harness, "fallback": getattr(args, "allow_fallback", False),
               "degraded": getattr(args, "allow_degraded", False), "capabilities": getattr(args, "capability", []),
               "groups": getattr(args, "group", []), "nativeRevision": getattr(args, "native_revision", None)}
    if getattr(args, "native_edit", False):
        request["nativeEdit"] = True
    intent = {"command": f"{args.command} {action}", "task": task, **request}
    operations = home_operations(layout)
    if args.apply:
        lock = nullcontext()
        if action != "release":
            plan, stored = operations.read_plan(sha256(args.apply, code=2), intent)
            if plan["steps"]:
                from .changes import restore_file
                planned = json_object(restore_file(plan["steps"][0]["after"], stored[0][1]).content)
                lock = with_workbench_lock(layout, planned)
        with lock, operations.locked({launch_scope(operations, task)}):
            result = operations.apply(intent, args.apply)
        if result.code == 0:
            result.facts["environment"] = read_receipt(layout, task)[2]
        return result
    conditions = []
    if action == "use":
        if args.harness is None:
            raise LoungeError(2, "preset use requires --harness")
        if current is not None:
            raise LoungeError(3, "This task already has an Environment Receipt. Restore it or choose a new task ID.")
        if args.id == "default":
            pointer_path = checked_path(layout.state, presets.local_path(layout, f"defaults/{args.harness}.json"))
            pointer_file = inspect_file(pointer_path)
            if pointer_file is None:
                raise LoungeError(3, "No managed default Preset for this Harness")
            if args.revision:
                raise LoungeError(2, "A managed default already selects an exact revision")
            pointer = json_object(pointer_file.content)["preset"]
            item = presets.resolve(layout, pointer["id"], pointer["revision"])
            conditions.append(presets.source_condition(pointer_path, pointer_file))
        else:
            item = presets.resolve(layout, args.id, args.revision)
        selected, checks = environment(
            layout, item, task=task, harness=args.harness, allow_fallback=args.allow_fallback,
            allow_degraded=args.allow_degraded, capability_names=args.capability, group_names=args.group,
            native_revision=args.native_revision, native_edit=args.native_edit,
        )
        conditions.extend(checks)
    else:
        if args.harness and current["harness"] != args.harness:
            raise LoungeError(3, "The recorded task uses a different Harness")
        selected = current
        if action == "restore":
            if current["recovery"].get("strategy") == "independent-review":
                from .reviewer import review_restore_checks
                conditions = review_restore_checks(layout, current)
                selected["recovery"]["state"] = "ready-for-review"
            else:
                _, conditions = recheck(layout, current)
                selected["recovery"]["state"] = "selected"
        else:
            selected["recovery"]["state"] = "released"
    result = operations.preview(intent, [Change("local-state", name, before, File(payload(selected), 0o600))],
                                dry_run=args.dry_run, preconditions=conditions,
                                permissions=("Record a task-scoped Preset selection",))
    result.facts["environment"] = selected
    return result


def removal_references(layout, item) -> tuple[list[str], list[dict]]:
    identity, revision = item.value["id"], item.revision
    references = []
    conditions = []
    for name, label in ((f"tasks/{presets.local_key(layout)}", "task Environment Receipt"),
                        (f"permissions/{presets.local_key(layout)}/tasks", "approved task scope"),
                        (presets.local_path(layout, "defaults"), "managed default")):
        root = checked_path(layout.state, name)
        entries = {}
        for path in root.glob("*.json"):
            file = inspect_file(path)
            if file is None:
                raise LoungeError(4, f"Concurrent reference change at {path}")
            value = json_object(file.content)
            entries[path.name] = file.state()
            reference = value.get("preset") or {}
            if ((reference.get("id"), reference.get("revision")) == (identity, revision)
                    or (value.get("role"), value.get("presetRevision")) == (identity, revision)):
                references.append(f"{label} {path.stem}")
        conditions.append({"kind": "markdown-index", "owner": "local-state", "path": name,
                           "omit": [], "pattern": "*.json", "expected": entries})
    return references, conditions


def remove(layout, args) -> Result:
    identity = presets.user_id(args.id)
    operations = home_operations(layout)
    intent = {"command": "preset remove", "id": identity, "revision": args.revision}
    if args.apply:
        return operations.apply(intent, args.apply)
    before, data = presets.read_user(layout, identity)
    if before is None:
        raise LoungeError(3, f"No Home Preset {identity!r}")
    conditions = []
    if args.revision is None:
        if data["revisions"]:
            raise LoungeError(2, "Name one exact --revision to remove a saved Preset")
        after = None
    else:
        item = presets.resolve(layout, identity, args.revision)
        references, conditions = removal_references(layout, item)
        if references:
            raise LoungeError(3, f"Revision is referenced by {', '.join(references)}")
        if data["draft"] and data["draft"].get("derivedFrom", {}).get("digest") == item.revision:
            raise LoungeError(3, "The current draft references this revision")
        if data["current"] == item.revision and len(data["revisions"]) > 1:
            raise LoungeError(3, "Select a different saved revision before removing the current one")
        data["revisions"].pop(item.revision)
        if data["current"] == item.revision:
            data["current"] = None
        after = File(payload(data), 0o600) if data["revisions"] or data["draft"] else None
    result = operations.preview(intent, [Change("home", presets.user_path(identity), before, after)],
                                dry_run=args.dry_run, preconditions=conditions)
    result.facts["nativeCleanup"] = "native-owner"
    return result


def session_operation(layout, args) -> Result:
    if args.action in {"use", "release", "restore"}:
        return task_selection(layout, args)
    if args.action == "remove":
        return remove(layout, args)
    raise LoungeError(2, f"Unknown Preset task action {args.action}")
