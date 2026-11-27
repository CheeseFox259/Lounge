from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

from tools import preset_share, presets as portable

from .changes import Change, file_record
from .contracts import record, sha256
from .files import File, checked_path, digest, inspect_file, json_object, payload, read_document
from .layout import Layout, guard_native, overlapping_paths
from .projects import home_operations
from .result import LoungeError, Result


USER_PRESETS = "presets/user"
PRODUCT_NAMESPACE = "agent-lounge/"


@dataclass(frozen=True)
class Definition:
    value: dict
    revision: str
    owner: str
    path: Path
    file: File

    def condition(self) -> dict:
        return source_condition(self.path, self.file)

    def reference(self) -> dict:
        return {"id": self.value["id"], "version": self.value["version"],
                "revision": self.revision, "owner": self.owner}


def checked_definition(value: dict, *, code: int = 4) -> dict:
    try:
        return portable.definition(value)
    except (ValueError, TypeError, KeyError) as error:
        raise LoungeError(code, str(error)) from error


def user_id(identity: str) -> str:
    if not portable.PRESET_ID.fullmatch(identity) or identity.startswith(PRODUCT_NAMESPACE):
        raise LoungeError(2, "Use a user Preset identity in the form namespace/name outside agent-lounge")
    return identity


def user_path(identity: str) -> str:
    return f"{USER_PRESETS}/{user_id(identity)}.json"


def read_user(layout: Layout, identity: str) -> tuple[File | None, dict]:
    path = checked_path(layout.home, user_path(identity))
    file = inspect_file(path)
    if file is None:
        return file, {"schemaVersion": 1, "id": identity, "current": None, "draft": None, "revisions": {}}
    try:
        data = record(json_object(file.content), "id current draft revisions", "user Preset")
        revisions = data["revisions"]
        if (data["id"] != identity or not isinstance(revisions, dict)
                or (data["current"] is not None and data["current"] not in revisions)):
            raise LoungeError(4, f"Invalid user Preset identity or revision at {path}")
        for revision, value in revisions.items():
            if checked_definition(value)["id"] != identity or portable.document_digest(value) != revision:
                raise LoungeError(4, f"User Preset revision drift at {path}")
        if data["draft"] is not None and checked_definition(data["draft"])["id"] != identity:
            raise LoungeError(4, f"User Preset draft identity differs at {path}")
    except (ValueError, TypeError) as error:
        raise LoungeError(4, f"Invalid user Preset at {path}: {error}") from error
    return file, data


def reference_path(layout: Layout, identity: str) -> Path:
    return checked_path(layout.product, f"presets/{identity.removeprefix(PRODUCT_NAMESPACE)}.json")


def user_identities(layout: Layout) -> list[str]:
    root = checked_path(layout.home, USER_PRESETS)
    return [path.relative_to(root).with_suffix("").as_posix()
            for path in sorted(root.glob("*/*.json"))]


def resolve(layout: Layout, identity: str, revision: str | None = None) -> Definition:
    if revision is not None:
        sha256(revision, code=2)
    if "/" not in identity:
        if not portable.PRESET_ID.fullmatch(f"agent-lounge/{identity}"):
            raise LoungeError(2, f"Invalid Preset identity {identity!r}")
        aliases = [name for name in user_identities(layout) if name.rsplit("/", 1)[-1] == identity]
        product_id = f"{PRODUCT_NAMESPACE}{identity}"
        if inspect_file(reference_path(layout, product_id)) is not None:
            aliases.append(product_id)
        if len(aliases) != 1:
            raise LoungeError(3, f"Preset alias {identity!r} must resolve to one identity")
        identity = aliases[0]
    if identity.startswith(PRODUCT_NAMESPACE):
        if not portable.PRESET_ID.fullmatch(identity):
            raise LoungeError(2, f"Invalid Preset identity {identity!r}")
        path = reference_path(layout, identity)
        file = inspect_file(path)
        if file is None:
            raise LoungeError(3, f"No Product Preset {identity!r}")
        try:
            value = checked_definition(json_object(file.content))
        except ValueError as error:
            raise LoungeError(4, f"Invalid Product Preset at {path}: {error}") from error
        current = portable.document_digest(value)
        if value["id"] != identity:
            raise LoungeError(4, f"Product Preset identity differs at {path}")
        if revision is not None and revision != current:
            raise LoungeError(3, f"Exact Product Preset revision {revision} is unavailable")
        return Definition(value, current, "product", path, file)
    file, data = read_user(layout, identity)
    selected = revision or data["current"]
    if file is None or selected is None or selected not in data["revisions"]:
        raise LoungeError(3, f"No saved Preset revision for {identity!r}")
    return Definition(data["revisions"][selected], selected, "home", checked_path(layout.home, user_path(identity)), file)


def list_presets(layout: Layout) -> Result:
    references = [resolve(layout, f"{PRODUCT_NAMESPACE}{path.stem}")
                  for path in sorted(checked_path(layout.product, "presets").glob("*.json"))]
    drafts = []
    for identity in user_identities(layout):
        _, data = read_user(layout, identity)
        if data["current"] is not None:
            references.append(resolve(layout, identity, data["current"]))
        if data["draft"] is not None:
            drafts.append(identity)
    return Result({"presets": [item.value for item in references], "revisions": [item.reference() for item in references],
                   "drafts": drafts})


def source_condition(path: Path, file: File) -> dict:
    return {"kind": "absolute-file", "path": str(path), "expected": file.state()}


def source_file(path: Path) -> tuple[Path, File, dict]:
    path = path.expanduser().resolve()
    file = inspect_file(path)
    if file is None:
        raise LoungeError(3, f"Input file is missing: {path}")
    try:
        return path, file, json_object(file.content)
    except (ValueError, UnicodeError) as error:
        raise LoungeError(4, f"Invalid input document at {path}: {error}") from error


def local_key(layout: Layout) -> str:
    return digest(str(layout.home).encode())


def local_path(layout: Layout, name: str) -> str:
    return f"wardrobe/{local_key(layout)}/{name}"


def review(value: dict, baseline: dict | None = None) -> dict:
    fields = sorted(set(value) | set(baseline or {}))
    changes = {key: {"before": (baseline or {}).get(key), "after": value.get(key)}
               for key in fields if (baseline or {}).get(key) != value.get(key)}
    pi = portable.review(value)
    return {"candidate": value, "digest": portable.document_digest(value), "changes": changes,
            "pi": pi, "nativeState": "unverified"}


def show(layout: Layout, args) -> Result:
    item = resolve(layout, args.id, args.revision)
    facts = {"preset": item.value, "revision": item.revision, "owner": item.owner}
    if item.owner == "home":
        _, data = read_user(layout, item.value["id"])
        facts["revisions"] = [{"revision": key, "version": data["revisions"][key]["version"],
                               "current": key == data["current"]} for key in sorted(data["revisions"])]
    return Result(facts)


def editable_revision(layout: Layout, args) -> Result:
    if args.action == "review" and (args.id.startswith(PRODUCT_NAMESPACE) or "/" not in args.id):
        return Result({"review": review(resolve(layout, args.id, args.revision).value)})
    _, data = read_user(layout, args.id)
    current = data["revisions"].get(data["current"])
    draft = data["draft"]
    if args.action == "review" and (args.revision or draft is None):
        return Result({"review": review(resolve(layout, args.id, args.revision).value)})
    if draft is None:
        raise LoungeError(3, f"No saved draft for {args.id!r}. Use preset create or preset edit.")
    if args.action == "draft":
        return Result({"draft": draft, "digest": portable.document_digest(draft)})
    return Result({"review": review(draft, current)})


def create_draft(layout: Layout, args) -> tuple[dict, list[dict]]:
    source = args.definition or "blank"
    if source == "blank":
        if not args.name:
            raise LoungeError(2, "A blank draft requires --name")
        return portable.blank(args.id, args.name), []
    if source == "current":
        from .preset_sessions import read_receipt
        if args.task is None:
            raise LoungeError(2, "Use --task to identify an existing managed environment")
        path, file, receipt = read_receipt(layout, args.task)
        selected = receipt["preset"]
        item = resolve(layout, selected["id"], selected["revision"])
        value = portable.derived(item.value, args.id, args.name)
        value["toolboxCapabilities"] = [entry["id"] for entry in receipt["capabilities"]]
        value["compatibilityGroups"] = [entry["revision"] for entry in receipt["resources"]
                                        if entry.get("kind") == "compatibility-group"]
        return value, [source_condition(checked_path(layout.state, path), file), item.condition()]
    if source.startswith((".", "/", "~")) or source.endswith(".json"):
        path, file, value = source_file(Path(source))
        return portable.derived(checked_definition(value), args.id, args.name), [source_condition(path, file)]
    item = resolve(layout, source, args.revision)
    return portable.derived(item.value, args.id, args.name), [item.condition()]


def revision_change(layout: Layout, args) -> Result:
    target = user_path(args.id)
    operations = home_operations(layout)
    action = args.action
    source = getattr(args, "definition", None)
    intent = {"command": f"preset {action}", "id": args.id, "revision": args.revision,
              "source": str(source) if source is not None else None, "name": getattr(args, "name", None),
              "task": getattr(args, "task", None)}
    if args.apply:
        result = operations.apply(intent, args.apply)
        if result.code == 0 and action in {"save", "rollback"}:
            result.facts["preset"] = resolve(layout, args.id).reference()
        return result
    before, data = read_user(layout, args.id)
    conditions = []
    permissions = ()
    if action == "create":
        if before is not None:
            raise LoungeError(4, "Preset identity already exists. Use preset edit to continue.")
        data["draft"], conditions = create_draft(layout, args)
    elif action in ("edit", "update"):
        if before is None:
            raise LoungeError(3, "Create the Preset draft first")
        if action == "update" and data["current"] is None:
            raise LoungeError(3, "Save an initial Preset revision before updating it")
        if source is not None:
            path, file, value = source_file(Path(source))
            if checked_definition(value)["id"] != args.id:
                raise LoungeError(4, "Edited definition must preserve its identity")
            data["draft"] = value
            conditions.append(source_condition(path, file))
        elif action == "edit" and data["draft"] is None and data["current"] is not None:
            data["draft"] = data["revisions"][data["current"]]
        else:
            raise LoungeError(2, "Provide --from PATH or reopen a saved revision without an existing draft")
    elif action == "save":
        value = data["draft"]
        if value is None:
            raise LoungeError(3, "No draft is ready to save")
        revision = portable.document_digest(value)
        data["revisions"][revision] = value
        data.update(current=revision, draft=None)
    elif action == "rollback":
        if not args.revision:
            raise LoungeError(2, "Rollback requires an exact --revision")
        item = resolve(layout, args.id, args.revision)
        data["current"] = item.revision
        permissions = ("Select a previous Home definition without modifying prepared or native environments",)
    else:
        raise LoungeError(2, f"Unknown Preset revision action {action}")
    result = operations.preview(intent, [Change("home", target, before, File(payload(data), 0o600))],
                                dry_run=args.dry_run, permissions=permissions, preconditions=conditions)
    candidate = data["draft"] or data["revisions"].get(data["current"])
    if candidate:
        current = read_user(layout, args.id)[1]
        result.facts["review"] = review(candidate, current["revisions"].get(current["current"]))
    return result


def is_independent_reviewer(value: dict) -> bool:
    return (value["scope"] == {"write": "none", "delegation": "none"}
            and {"code.read"} <= set(value["capabilities"]) <= {"code.read", "code.search"}
            and not any(value.get(field) for field in ("customizations", "extensions", "adapters", "toolboxCapabilities",
                                                      "compatibilityGroups", "skillSummaries"))
            and not any(item["required"] for item in value["deviceRequirements"]))


def installation_files(layout: Layout, item: Definition, harness: str) -> dict[str, File]:
    prefix = local_path(layout, f"installed/{item.value['id']}/{item.revision}/{harness}")
    default_route = "wardrobe" if harness == "pi" else None
    if "native-research" in item.value.get("adapters", {}).values():
        default_route = None
    if harness in {"codex", "claude", "kimi"} and is_independent_reviewer(item.value):
        default_route = "independent-review"
    selected_route = item.value.get("adapters", {}).get(harness, default_route)
    if selected_route is None:
        raise LoungeError(3, f"This Preset declares no {harness} adapter")
    details = {"schemaVersion": 1, "preset": item.reference(), "harness": harness, "strategy": selected_route,
               "nativeState": "pending-native-install" if selected_route == "wardrobe" else "not-started"}
    files = {}
    if selected_route == "wardrobe":
        try:
            plan, package = portable.pi_package(item.value)
        except ValueError as error:
            raise LoungeError(3, str(error)) from error
        details["adapterDigest"] = plan["digest"]
        details["packageDirectory"] = str(layout.state / prefix / "package")
        files.update({f"{prefix}/package/{name}": File(data if isinstance(data, bytes) else payload(data), 0o600)
                      for name, data in package.items()})
    files[f"{prefix}/installation.json"] = File(payload(details), 0o600)
    return files


def prepared(layout: Layout, item: Definition, harness: str) -> tuple[dict, list[dict]]:
    files = installation_files(layout, item, harness)
    conditions = []
    for name, expected in files.items():
        path = checked_path(layout.state, name)
        actual = inspect_file(path)
        if actual != expected:
            action = "repair" if actual else "install"
            raise LoungeError(4 if actual else 3, f"Run preset {action} for {item.value['id']} on {harness}")
        conditions.append(source_condition(path, actual))
    return json_object(files[next(name for name in files if name.endswith("/installation.json"))].content), conditions


def change_installation(layout: Layout, args) -> Result:
    if args.harness is None:
        raise LoungeError(2, f"preset {args.action} requires --harness")
    operations = home_operations(layout)
    intent = {"command": f"preset {args.action}", "id": args.id, "revision": args.revision, "harness": args.harness}
    selected = args.revision
    if args.apply:
        plan, _ = operations.saved_plan(sha256(args.apply, code=2))
        result = operations.apply(intent, args.apply)
        if result.code:
            return result
        for step in plan["steps"]:
            if step["path"].endswith("/installation.json"):
                selected = step["path"].split("/")[-3]
                break
    item = resolve(layout, args.id, selected)
    files = installation_files(layout, item, args.harness)
    changes = [Change("local-state", path, inspect_file(checked_path(layout.state, path)), content)
               for path, content in files.items()]
    if not args.apply:
        if args.action == "install" and any(change.before not in (None, change.after) for change in changes):
            raise LoungeError(4, "Prepared Preset files drifted. Review a repair to recover the exact revision.")
        if args.action == "repair" and not args.revision:
            raise LoungeError(2, "Repair requires an exact --revision")
        result = operations.preview(intent, changes, dry_run=args.dry_run, preconditions=[item.condition()])
    result.facts["installation"] = json_object(next(file for path, file in files.items()
                                                     if path.endswith("/installation.json")).content)
    if args.harness == "pi" and (args.apply or not result.facts["plan"]["steps"]):
        result.next_actions += (f"In Pi Wardrobe, run /wardrobe import {json.dumps(result.facts['installation']['packageDirectory'])}",)
    return result


def export(layout: Layout, args) -> Result:
    item = resolve(layout, args.id, args.revision)
    if args.output is None:
        raise LoungeError(2, "preset export requires --output PATH")
    destination = args.output.expanduser().absolute()
    if destination.resolve() != destination:
        raise LoungeError(4, "Export destination must use a direct path")
    guard_native(destination)
    protected = (layout.product, layout.state, layout.data / "products", layout.cache)
    if any(overlapping_paths(destination, root) for root in protected) and not destination.is_relative_to(layout.home):
        raise LoungeError(3, "Choose an export destination outside managed Product and Local State")
    if overlapping_paths(destination, checked_path(layout.home, USER_PRESETS)):
        raise LoungeError(3, "Choose an export destination outside managed Preset definitions")
    try:
        bundle = preset_share.portable_bundle(item.value, args.catalog)
        key = portable.document_digest(bundle)
        plan = {"schemaVersion": 1, "action": "preset export", "preset": item.reference(),
                "destination": str(destination), "bundleDigest": key, "externalEffects": []}
        approval = digest(payload(plan))
        if args.apply:
            if sha256(args.apply, code=2) != approval:
                raise LoungeError(4, "Portable bundle or destination changed since preview")
            preset_share.atomic_document(destination, bundle)
            return Result({"export": {"destination": str(destination), "bundleDigest": key}})
        if destination.exists():
            raise LoungeError(4, "Export destination already exists")
        return Result({"plan": {**plan, "digest": approval, "approvable": not args.dry_run}},
                      next_actions=() if args.dry_run else (f"Rerun the same command with --apply {approval}",))
    except ValueError as error:
        raise LoungeError(4, str(error)) from error


def import_inactive(layout: Layout, args) -> Result:
    path, file, value = source_file(Path(args.bundle))
    try:
        bundle = preset_share.validated_bundle(value)
    except (ValueError, KeyError, TypeError) as error:
        raise LoungeError(4, str(error)) from error
    definition = bundle["definition"]
    identity = user_id(definition["id"])
    revision = bundle["definitionDigest"]
    operations = home_operations(layout)
    intent = {"command": "preset import", "source": str(path), "id": identity, "revision": revision}
    if args.apply:
        result = operations.apply(intent, args.apply)
        if result.code == 0:
            result.facts.update(preset=resolve(layout, identity, revision).reference(), nativeState="inactive")
        return result
    before, data = read_user(layout, identity)
    if data["current"] is not None and revision not in data["revisions"]:
        raise LoungeError(4, "A different Preset already uses this identity. Review it as a user update.")
    if data["draft"] is not None:
        raise LoungeError(4, "The imported identity has an existing draft")
    data["revisions"][revision] = definition
    data["current"] = data["current"] or revision
    changes = [Change("home", user_path(identity), before, File(payload(data), 0o600))]
    if bundle["resources"]:
        name = f"presets/bundles/{identity}/{revision}.json"
        prior = inspect_file(checked_path(layout.home, name))
        after = File(payload(bundle), 0o600)
        if prior not in (after, None):
            raise LoungeError(4, "Existing portable resource bundle differs")
        changes.append(Change("home", name, prior, after))
    result = operations.preview(intent, changes, dry_run=args.dry_run, preconditions=[source_condition(path, file)])
    result.facts["import"] = {"definition": definition, "resources": bundle["resources"], "nativeState": "inactive"}
    return result


def default(layout: Layout, args) -> Result:
    if args.harness is None:
        raise LoungeError(2, "preset default requires --harness")
    if args.harness == "pi":
        if args.id is None:
            return Result({"default": None, "owner": "pi-wardrobe"}, ("nativeStartupDefault",),
                          next_actions=("Use /wardrobe default inside Pi to inspect the native startup default.",))
        item = resolve(layout, args.id, args.revision)
        if args.apply:
            raise LoungeError(3, "Pi startup defaults must be changed in Pi Wardrobe")
        return Result({"preset": item.reference(), "owner": "pi-wardrobe", "nativeState": "unchanged"},
                      next_actions=(f"In Pi Wardrobe, run /wardrobe default {item.value['id']} or select an exact native revision.",))
    name = local_path(layout, f"defaults/{args.harness}.json")
    path = checked_path(layout.state, name)
    before = inspect_file(path)
    if args.id is None:
        if args.apply:
            raise LoungeError(2, "Provide a Preset identity or 'clear' to change the default")
        return Result({"default": read_document(path), "owner": "lounge-task"})
    intent = {"command": "preset default", "id": args.id, "revision": args.revision, "harness": args.harness}
    operations = home_operations(layout)
    if args.apply:
        result = operations.apply(intent, args.apply)
        if result.code == 0:
            result.facts["default"] = read_document(path)
        return result
    conditions = []
    after = None
    if args.id != "clear":
        item = resolve(layout, args.id, args.revision)
        _, conditions = prepared(layout, item, args.harness)
        conditions.append(item.condition())
        after = File(payload({"schemaVersion": 1, "preset": item.reference()}), 0o600)
    return operations.preview(intent, [Change("local-state", name, before, after)], dry_run=args.dry_run,
                              permissions=("Set the default for future Lounge task selections",), preconditions=conditions)


def run(layout: Layout, args) -> Result:
    action = args.action
    if action == "list":
        return list_presets(layout)
    if action == "show":
        return show(layout, args)
    if action in {"draft", "review"}:
        return editable_revision(layout, args)
    if action in {"create", "edit", "save", "update", "rollback"}:
        return revision_change(layout, args)
    if action in {"install", "repair"}:
        return change_installation(layout, args)
    if action == "export":
        return export(layout, args)
    if action == "import":
        return import_inactive(layout, args)
    if action == "default":
        return default(layout, args)
    from .preset_sessions import session_operation
    return session_operation(layout, args)
