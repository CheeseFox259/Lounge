from __future__ import annotations

from itertools import combinations
from pathlib import Path
import subprocess

from . import access
from .changes import Change, file_record
from .contracts import identifier, record, sha256
from .dependencies import dependency_state
from .files import File, checked_path, digest, digest_file, directory_identity, inspect_file, json_object, payload, relative
from .layout import Layout, guard_native, overlapping_paths
from .projects import Project, catalog_precondition, find, home_operations, indexes
from .result import LoungeError, Result
from .status import HARNESSES


REGISTRY = ".agent-lounge/capabilities.json"
DEFINITION_FIELDS = ("id title description owner source revision defaultExposure resources dependencies "
                     "inputs outputs strategies")
METHODS = ("native", "on-demand-read", "dynamic", "temporary-preset", "new-session", "independent-session")
DOCX = "agent-lounge/docx"
PDF = "agent-lounge/pdf-text"
XLSX = "agent-lounge/xlsx"
DOCUMENTS = {name: identity for identity in (DOCX, PDF, XLSX) for name in (identity, identity.split("/")[1])}


def capability_id(value: str) -> str:
    if not isinstance(value, str) or len(value.split("/")) != 2:
        raise LoungeError(4, "Capability identity must have the form namespace/name")
    names = value.split("/")
    for name in names:
        identifier(name, code=4)
    return value


def strings(value: object, field: str, *, empty: bool = False) -> list[str]:
    if not isinstance(value, list) or (not empty and not value) or any(
        not isinstance(item, str) or not item.strip() or any(char in item for char in ("\x00", "\r", "\n"))
        for item in value
    ):
        raise LoungeError(4, f"Invalid Capability {field}")
    return value


def definition(value: dict, *, product: bool = False) -> dict:
    value = record(value, DEFINITION_FIELDS, "Capability definition")
    capability_id(value["id"])
    if value["id"].casefold().startswith("agent-lounge/") != product:
        raise LoungeError(4, "The agent-lounge Capability namespace belongs to Product")
    strings([value[field] for field in ("title", "description", "owner", "source", "revision")], "metadata")
    if value["defaultExposure"] != "hidden":
        raise LoungeError(4, "Toolbox Capability must be hidden by default")
    for field in ("inputs", "outputs"):
        strings(value[field], field)
    for dependency in strings(value["dependencies"], "dependencies", empty=True):
        kind, _, name = dependency.partition(":")
        identifier(name, code=4)
        if kind not in ("command", "python-module") or (kind == "python-module" and not name.isidentifier()):
            raise LoungeError(4, f"Unsupported Capability dependency {dependency!r}")
    resources = value["resources"]
    if not isinstance(resources, dict) or not resources:
        raise LoungeError(4, "Capability requires at least one ResourceRef")
    for alias, resource in resources.items():
        identifier(alias, code=4)
        if not isinstance(resource, dict) or set(resource) != {"root", "path", "sha256"}:
            raise LoungeError(4, f"Invalid Capability ResourceRef {alias!r}")
        if resource["root"] not in (("product",) if product else ("home", "external")):
            raise LoungeError(4, f"Invalid ownership for Capability ResourceRef {alias!r}")
        path = strings([resource["path"]], "resource path")[0]
        relative(path[1:] if resource["root"] == "external" and path.startswith("/") else path)
        if resource["root"] == "external" and not path.startswith("/"):
            raise LoungeError(4, "An external ResourceRef needs an absolute path")
        sha256(resource["sha256"])
    strategies = value["strategies"]
    if not isinstance(strategies, list) or not strategies:
        raise LoungeError(4, "Capability needs at least one acquisition strategy")
    seen = set()
    for route in strategies:
        if not isinstance(route, dict) or set(route) != {"harness", "method", "resource", "command", "args", "operations"}:
            raise LoungeError(4, "Invalid Capability acquisition strategy")
        harness, method, resource = route["harness"], route["method"], route["resource"]
        if not all(isinstance(item, str) for item in (harness, method, resource)) or (
            harness not in HARNESSES or method not in METHODS or resource not in resources
        ):
            raise LoungeError(4, "Unknown Harness, acquisition strategy, or ResourceRef")
        operations = strings(route["operations"], "strategy operations")
        if len(set(operations)) != len(operations) or not {"read"} <= set(operations) <= {"read", "shell", "write"}:
            raise LoungeError(4, "Invalid Capability strategy permission scope")
        strategy_key = (harness, method, frozenset(operations))
        if strategy_key in seen:
            raise LoungeError(4, "Duplicate Capability acquisition strategy")
        seen.add(strategy_key)
        args = strings(route["args"], "strategy arguments", empty=True)
        if route["command"] is None:
            if args or operations != ["read"] or method not in ("native", "on-demand-read"):
                raise LoungeError(4, "A command-free Capability strategy must use native tools or on-demand reading")
        else:
            identifier(route["command"], code=4)
            if "shell" not in operations or args.count("{resource}") != 1:
                raise LoungeError(4, "Executable strategies need a fixed ResourceRef and shell permission")
            if not product and (args[0] != "{resource}" or "write" in operations):
                raise LoungeError(4, "An external script handoff requires the fixed script as its first argument and a read-only file scope")
    return value


def file_condition(path: Path, file: File) -> dict:
    return {"kind": "absolute-file", "path": str(path), "expected": file_record(file)}


def resource_state(layout: Layout, resource: dict) -> tuple[Path, dict]:
    root, name = resource["root"], resource["path"]
    if root == "external":
        path = Path(name)
        guard_native(path.resolve())
        if any(overlapping_paths(path, area) for area in (layout.state, layout.cache, layout.data / "products")):
            raise LoungeError(4, f"External Capability resource overlaps managed state: {path}")
    else:
        path = checked_path(layout.product if root == "product" else layout.home, name)
    state = digest_file(path)
    if state is None:
        raise LoungeError(3, f"Capability resource missing: {path}")
    if state["sha256"] != resource["sha256"]:
        raise LoungeError(4, f"Capability resource differs from the fixed digest: {path}")
    return path, state


def source_conditions(layout: Layout, value: dict) -> list[dict]:
    return [{"kind": "absolute-file", "path": str(path), "expected": state} for path, state in (
        resource_state(layout, resource) for resource in value["resources"].values()
    )]


def load_definition(layout: Layout, name: str, *, validate_product: bool = False) -> tuple[Path, File, dict]:
    path = Path(name).expanduser().absolute()
    product = validate_product and path.name == "capability.json" and path.parent.parent == layout.product / "capabilities"
    if not product:
        guard_native(path.resolve())
    file = inspect_file(path)
    if file is None:
        raise LoungeError(3, f"Capability definition missing: {path}")
    return path, file, definition(read_json(file, path), product=product)


def read_json(file: File, path: Path) -> dict:
    try:
        return json_object(file.content)
    except (ValueError, UnicodeError) as error:
        raise LoungeError(4, f"Invalid JSON at {path}: {error}") from error


def home_catalog(layout: Layout) -> tuple[File | None, dict]:
    source = checked_path(layout.home, REGISTRY)
    file = inspect_file(source)
    values: dict = {}
    if file is not None:
        value = record(read_json(file, source), "capabilities", "Capability registry")
        if not isinstance(value["capabilities"], dict):
            raise LoungeError(4, "Invalid Capability registry")
        values = value["capabilities"]
        for identity, data in values.items():
            if definition(data)["id"] != identity:
                raise LoungeError(4, "Capability registry entry does not match its identity")
    return file, values


def catalog(layout: Layout, values: dict) -> dict[str, tuple[str, dict, list[dict]]]:
    entries = {name: ("home", value, []) for name, value in values.items()}
    for path in sorted(checked_path(layout.product, "capabilities").glob("*/capability.json")):
        file = inspect_file(path)
        if file is None:
            continue
        value = definition(read_json(file, path), product=True)
        if value["id"].split("/")[1] != path.parent.name or value["id"] in entries:
            raise LoungeError(4, f"Unexpected or duplicate Product Capability in {path}")
        entries[value["id"]] = ("product", value, [file_condition(path, file)])
    names: set[str] = set()
    for identity in entries:
        short_name = identity.split("/")[1].casefold()
        if short_name in names:
            raise LoungeError(4, f"Duplicate Capability name in the catalog: {identity}")
        names.add(short_name)
    return entries


def select(entries: dict, name: str) -> tuple[str, dict, list[dict]]:
    found = [item for identity, item in entries.items() if name in (identity, identity.split("/")[1])]
    if len(found) != 1:
        raise LoungeError(3, f"Capability must identify one catalog entry: {name!r}")
    return found[0]


def validate(layout: Layout, name: str) -> Result:
    _, _, value = load_definition(layout, name, validate_product=True)
    source_conditions(layout, value)
    return Result({"definition": value, "sourceVerification": "fixed-digests-match"})


def registry_file(values: dict) -> File | None:
    return File(payload({"schemaVersion": 1, "capabilities": values}), 0o600) if values else None


def add(layout: Layout, name: str, *, approved: str | None, dry_run: bool) -> Result:
    operations = home_operations(layout)
    intent = {"command": "capability add", "definition": str(Path(name).expanduser().absolute())}
    if approved:
        return operations.apply(intent, approved)
    path, file, value = load_definition(layout, name)
    before, values = home_catalog(layout)
    identity = value["id"]
    entries = catalog(layout, values)
    for existing in entries:
        if existing == identity and values.get(identity) == value:
            continue
        if existing.split("/")[1].casefold() == identity.split("/")[1].casefold():
            raise LoungeError(4, f"Another Capability owns the name {identity.split('/')[1]!r}: {existing}")
    conditions = [file_condition(path, file), *source_conditions(layout, value)]
    values[identity] = value
    return operations.preview(intent, [Change("home", REGISTRY, before, registry_file(values))], dry_run=dry_run,
                              dependencies=value["dependencies"], preconditions=conditions)


def discover(layout: Layout, text: str | None, *, show: bool) -> Result:
    _, values = home_catalog(layout)
    entries = catalog(layout, values)
    if show:
        _, value, _ = select(entries, text or "")
        return Result({"capability": value})
    query = (text or "").casefold()
    return Result({"capabilities": [value for _, value, _ in entries.values()
                                    if any(query in value[field].casefold() for field in ("id", "title", "description"))]})


def local_condition(path: str, file: File | None) -> dict:
    return {"kind": "file", "owner": "local-state", "path": path, "expected": file_record(file)}


def receipt(layout: Layout, identity: str) -> tuple[str, File | None, dict]:
    key = digest(str(layout.home).encode())
    name = f"capabilities/{key}/{digest(identity.encode())}.json"
    path = checked_path(layout.state, name)
    file = inspect_file(path)
    data = {"schemaVersion": 1, "id": identity, "definitionDigest": None, "acquisitions": {}}
    if file is not None:
        data = record(read_json(file, path), "id definitionDigest acquisitions", "Capability receipt")
        if data["id"] != identity or not isinstance(data["acquisitions"], dict):
            raise LoungeError(4, "Capability receipt does not match its identity")
        sha256(data["definitionDigest"])
        for task, acquisition in data["acquisitions"].items():
            identifier(task, code=4)
            if not isinstance(acquisition, dict) or acquisition.get("task") != task or acquisition.get("id") != identity:
                raise LoungeError(4, "Invalid Capability acquisition receipt")
            if identity in (DOCX, XLSX) and acquisition.get("invocationGuard"):
                acquisition.pop("adapterArgv", None)
    return name, file, data


def route_dependencies(value: dict, route: dict) -> list[str]:
    command = route["command"]
    if command:
        return sorted(set(value["dependencies"]) | {f"command:{command}"})
    return value["dependencies"] if value["resources"][route["resource"]]["root"] != "product" else []


def dependencies_for(value: dict, route: dict) -> tuple[list[dict], list[str]]:
    observations = {name: dependency_state(name) for name in route_dependencies(value, route)}
    return ([{"kind": "dependency", "name": name, "expected": state} for name, state in observations.items()],
            [name for name, state in observations.items() if state is None])


def usable_dependencies(value: dict, harness: str | None = None) -> list[dict]:
    unavailable = set()
    for route in value["strategies"]:
        if harness is not None and route["harness"] != harness:
            continue
        effects, missing = dependencies_for(value, route)
        if not missing:
            return effects
        unavailable.update(missing)
    if not unavailable:
        raise LoungeError(3, f"No Capability acquisition route is declared for {harness}")
    raise LoungeError(3, f"Missing Capability dependencies: {', '.join(sorted(unavailable))}")


def task_context(layout: Layout, task: str, harness: str) -> tuple[Project, set[str], list[dict]]:
    scope_path = access.local_path(layout, "tasks", task)
    scope_file, scope = access.document_at(layout, scope_path)
    if scope is None:
        raise LoungeError(3, "Capability acquisition requires an approved task scope")
    scope = access.task_scope_record(scope)
    role = scope["role"]
    if scope["task"] != task or scope["harness"] != harness or not isinstance(role, str):
        raise LoungeError(3, "Capability Harness or role does not match the approved task scope")
    projects = indexes(layout.home)
    project = find(projects, scope["project"])
    access.safe_grant_project(layout, project, projects)
    permission = access.permission_facts(layout, project, harness, task, role)
    allowed = access.PERMISSIONS.intersection(permission["effectiveOperations"])
    if "read" not in allowed or permission["deviceBinding"] != "current":
        raise LoungeError(3, "Capability acquisition requires read access under a current task and device grant")
    device_path, device_file, grants = access.grants(layout, project)
    grant = grants.get(harness)
    location = directory_identity(Path(project.path))
    if (grant is None or scope["grant"] != grant["id"] or location is None or location != grant.get("location") or
            not allowed <= set(grant["operations"])):
        raise LoungeError(4, "Capability task or device grant changed during review")
    conditions = [catalog_precondition(projects, []), access.location_condition(project, location),
                  local_condition(scope_path, scope_file), local_condition(device_path, device_file)]
    return project, allowed, conditions


def choose_route(value: dict, harness: str, allowed: set[str], allow_script: bool,
                 needs_output: bool) -> tuple[dict, list[dict]]:
    candidates = sorted((route for route in value["strategies"] if route["harness"] == harness),
                        key=lambda route: (METHODS.index(route["method"]), len(route["operations"])))
    reasons = []
    for route in candidates:
        if ("write" in route["operations"]) != needs_output:
            reasons.append(f"{route['method']} {'needs --output' if not needs_output else 'has no write route'}")
            continue
        if not set(route["operations"]) <= allowed:
            reasons.append(f"{route['method']} exceeds approved task and role permissions")
            continue
        if route["command"] and not allow_script:
            reasons.append(f"{route['method']} needs explicit --allow-script approval")
            continue
        conditions, missing = dependencies_for(value, route)
        if missing:
            reasons.append(f"{route['method']} needs {', '.join(missing)}")
            continue
        return route, conditions
    details = ". ".join(reasons) or "No acquisition route is declared for this Harness"
    raise LoungeError(3, details)


def document_conditions(project: Project, inputs: list[str], outputs: list[str]) -> list[dict]:
    conditions = []
    root = Path(project.path)
    for name in inputs:
        path = checked_path(root, name)
        state = digest_file(path)
        if state is None:
            raise LoungeError(3, f"Capability input is missing: {name}")
        conditions.append({"kind": "absolute-file", "path": str(path), "expected": state})
    output_paths = [checked_path(root, name) for name in outputs]
    if any(overlapping_paths(first, second) for first, second in combinations(output_paths, 2)):
        raise LoungeError(4, "Capability output paths overlap")
    for path in output_paths:
        if path.exists():
            raise LoungeError(4, f"Capability output already exists: {path.relative_to(root)}")
        parent = directory_identity(path.parent)
        if parent is None:
            raise LoungeError(3, f"Capability output parent directory is missing: {path.parent.relative_to(root)}")
        conditions.append({"kind": "project-directory", "owner": "project", "path": str(path.parent), "expected": parent})
        conditions.append({"kind": "absolute-file", "path": str(path), "expected": None})
    return conditions


def adapter_arguments(path: Path, route: dict, dependencies: list[dict]) -> list[str] | None:
    command = route["command"]
    if command is None:
        return None
    executable = next(item["expected"]["location"] for item in dependencies if item["name"] == f"command:{command}")
    return [executable, *(str(path) if argument == "{resource}" else argument for argument in route["args"])]


def acquire(layout: Layout, value: dict, task: str, harness: str, allow_script: bool,
            inputs: list[str], outputs: list[str]) -> tuple[dict, list[dict], list[str] | None]:
    project, allowed, conditions = task_context(layout, task, harness)
    route, dependencies = choose_route(value, harness, allowed, allow_script, bool(outputs))
    path, source_state = resource_state(layout, value["resources"][route["resource"]])
    identity = value["id"]
    if identity == DOCX and (not (inputs or outputs) or len(inputs) > 1 or len(outputs) > 1
                            or any(Path(name).suffix.lower() != ".docx" for name in [*inputs, *outputs])):
        raise LoungeError(2, "DOCX requires at most one .docx input and one .docx output, and at least one path")
    if identity == PDF and (len(inputs) != 1 or Path(inputs[0]).suffix.lower() != ".pdf"):
        raise LoungeError(2, "PDF extraction requires exactly one .pdf input")
    if identity == XLSX and (len(inputs) != 1 or Path(inputs[0]).suffix.lower() != ".xlsx"):
        raise LoungeError(2, "XLSX requires exactly one .xlsx input")
    documents = document_conditions(project, inputs, outputs)
    argv = adapter_arguments(path, route, dependencies)
    acquisition = {"id": identity, "task": task, "harness": harness, "project": project.id, "projectPath": project.path,
                   "method": route["method"], "resource": str(path), "argv": argv, "operations": route["operations"],
                   "inputs": inputs, "outputs": outputs, "scriptAuthorized": argv is not None, "nativeState": "unknown"}
    if argv and not identity.startswith("agent-lounge/"):
        acquisition["executionPolicy"] = "manual-external"
    if argv and identity in DOCUMENTS:
        scope_path = access.local_path(layout, "tasks", task)
        scope_conditions = [condition for condition in conditions if condition["kind"] == "project-directory"
                            or condition.get("path") == scope_path]
        operation = "write" if outputs else "read"
        approval = digest(payload({"definition": value, "resource": source_state, "scope": scope_conditions,
                                   "documents": documents, "dependencies": dependencies}))
        invocation = [str(checked_path(layout.product, "bin/lounge")), "--home", str(layout.home), "--json",
                      *(["--source"] if layout.source else []), "capability", "invoke", identity,
                      "--task", task, "--harness", harness, "--operation", operation, "--approval", approval]
        if identity == PDF and harness == "pi":
            handoff = payload({"input": inputs[0], "argv": invocation}).decode()
            invocation = ["/usr/bin/env", f"LOUNGE_PDF_HANDOFF={handoff}", *argv]
            extractor, _ = resource_state(layout, value["resources"]["extractor"])
            node = next(item["expected"]["location"] for item in dependencies if item["name"] == "command:node")
            argv = [node, str(extractor)]
        acquisition.update(invocationGuard=approval, argv=invocation)
    return acquisition, [*conditions, *documents, *dependencies], argv


def invoke_document(layout: Layout, name: str, task: str, harness: str, operation: str, approval: str, *,
                    paragraphs: list[str], sheet: str | None, cells: str | None, sum_cells: bool) -> Result:
    identity = DOCUMENTS.get(name)
    if identity is None:
        raise LoungeError(2, "Managed invocation is available for PDF, DOCX, and XLSX")
    title = "PDF" if identity == PDF else identity.rsplit("/", 1)[1].upper()
    identifier(task)
    sha256(approval, code=2)
    operations = home_operations(layout)
    if not operations.directory.is_dir():
        raise LoungeError(3, f"Acquire {title} for this task before invoking it")
    with operations.locked({operations.scope}, read_only=True):
        pending = operations.interrupted()
        if pending and pending["state"] not in {"completed", "rolled-back"}:
            raise LoungeError(3, f"Recover unfinished Home changes before invoking {title}")
        _, value, sources = select(catalog(layout, {}), identity)
        _, _, data = receipt(layout, identity)
        current = data["acquisitions"].get(task)
        if (data["definitionDigest"] != digest(payload(value)) or current is None or current["harness"] != harness
                or not current.get("invocationGuard")):
            raise LoungeError(3, f"Acquire {title} for this task and Harness before invoking it")
        if operation != ("write" if current["outputs"] else "read"):
            raise LoungeError(3, f"The approved {title} handoff does not grant the {operation} operation")
        if approval != current["invocationGuard"]:
            raise LoungeError(4, f"This {title} handoff is no longer current. Use the exact argv from the current acquisition.")
        if identity == DOCX and (bool(paragraphs) != (operation == "write") or sheet is not None or cells is not None or sum_cells):
            raise LoungeError(2, "The only DOCX option is --text, which is required for writes")
        if identity == PDF and (paragraphs or sheet is not None or cells is not None or sum_cells):
            raise LoungeError(2, "PDF extraction uses the file from the approved handoff and accepts no extra options")
        if identity == XLSX and (paragraphs or (sheet is None) != (cells is None) or (sum_cells and sheet is None)):
            raise LoungeError(2, "XLSX accepts --sheet and --range together, with optional --sum")
        inputs, outputs = current["inputs"], current["outputs"]
        approved, conditions, arguments = acquire(layout, value, task, harness, current["scriptAuthorized"], inputs, outputs)
        if approved != current or arguments is None:
            raise LoungeError(4, f"The approved {title} files, task, or dependencies changed. Review a new handoff.")
        operations.check_preconditions([*sources, *source_conditions(layout, value), *conditions])
        root = Path(approved["projectPath"])
        expected = {condition["path"]: condition["expected"] for condition in conditions
                    if condition["kind"] in {"absolute-file", "project-directory"}}
        context = {"root": expected[str(root)]}
        if inputs:
            context["input"] = expected[str(root / inputs[0])]
        if identity == PDF:
            arguments.extend([inputs[0], f"--approved-sha256={context['input']['sha256']}"])
        elif identity == DOCX:
            if inputs:
                arguments.append(f"--input={inputs[0]}")
            if outputs:
                context["outputParent"] = expected[str((root / outputs[0]).parent)]
                arguments.append(f"--output={outputs[0]}")
            arguments.extend(f"--text={text}" for text in paragraphs)
        elif sheet is not None:
            arguments.extend([f"--sheet={sheet}", f"--range={cells}", *(["--sum"] if sum_cells else [])])
        if identity != PDF:
            arguments.append(f"--managed-context={payload(context).decode()}")
        if identity == XLSX:
            arguments.extend(["--", inputs[0]])
        process = subprocess.Popen(arguments, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE)
    with process:
        try:
            stdout, stderr = process.communicate(timeout=30)
        except subprocess.TimeoutExpired as error:
            process.kill()
            process.communicate()
            raise LoungeError(3, f"{title} adapter exceeded its time limit") from error
    if process.returncode:
        code = process.returncode if process.returncode in {2, 3, 4} else 1
        raise LoungeError(code, stderr.decode(errors="replace").strip() or f"{title} adapter failed")
    try:
        document = {"text": stdout.decode("utf-8")} if identity == PDF else json_object(stdout)
        return Result({"document": document})
    except (ValueError, UnicodeError) as error:
        raise LoungeError(1, f"{title} adapter did not return a document result") from error


def installation(layout: Layout, action: str, name: str, source: Path | None, *, dry_run: bool,
                 approved: str | None) -> Result:
    operations = home_operations(layout)
    intent = {"command": f"capability {action}", "id": name,
              "definition": str(source.expanduser().absolute()) if source else None}
    if approved:
        return operations.apply(intent, approved)
    home_file, values = home_catalog(layout)
    origin, value, conditions = select(catalog(layout, values), name)
    state_path, before, data = receipt(layout, value["id"])
    changes = []
    if action in ("remove", "update"):
        if data["acquisitions"]:
            raise LoungeError(3, "Release recorded Capability acquisitions before modifying its registration")
        if origin == "home":
            if action == "remove":
                del values[value["id"]]
            else:
                if source is None:
                    raise LoungeError(2, "capability update requires --from DEFINITION")
                path, source_file, candidate = load_definition(layout, str(source))
                if candidate["id"] != value["id"]:
                    raise LoungeError(4, "Updated Capability must preserve the registered identity")
                value = candidate
                values[value["id"]] = value
                conditions.append(file_condition(path, source_file))
            next_home = registry_file(values)
            if next_home != home_file:
                changes.append(Change("home", REGISTRY, home_file, next_home))
        elif action == "update":
            raise LoungeError(3, "Product Capability revisions are updated by upgrading Product")
    if not changes:
        conditions.append({"kind": "file", "owner": "home", "path": REGISTRY, "expected": file_record(home_file)})
    if action != "remove":
        conditions.extend(source_conditions(layout, value))
    if action in ("install", "repair", "update") and (action != "update" or before is not None):
        current = digest(payload(value))
        if action != "update" and data["definitionDigest"] not in (None, current):
            raise LoungeError(4, "Prepared Capability revision drifted. Review an update or remove and prepare again.")
        conditions.extend(usable_dependencies(value))
        data["definitionDigest"] = current
    if action == "remove" or data["definitionDigest"] is None:
        after = None
    else:
        after = File(payload(data), 0o600)
    changes.append(Change("local-state", state_path, before, after))
    return operations.preview(intent, changes, dry_run=dry_run, dependencies=value["dependencies"], preconditions=conditions)


def use_or_release(layout: Layout, action: str, name: str, task: str, harness: str, *, allow_script: bool,
                   inputs: list[str], outputs: list[str], approved: str | None, dry_run: bool) -> Result:
    if len(set(inputs)) != len(inputs):
        raise LoungeError(2, "Pass each project-relative Capability input only once")
    operations = home_operations(layout)
    intent = {"command": f"capability {action}", "id": name, "task": task, "harness": harness,
              "allowScript": allow_script, "inputs": inputs, "outputs": outputs}
    if approved:
        result = operations.apply(intent, approved)
        if action == "use" and result.code == 0:
            plan, _ = operations.saved_plan(approved)
            operations.check_preconditions(plan["preconditions"])
            result.facts["acquisition"] = observation(layout, name, task=task, harness=harness)["acquisitionRecord"]
        if action == "release" and result.code == 0:
            result.facts["restoration"] = {"managedAcquisition": "released", "nativeRuntime": "unknown",
                                           "previousContext": "preserved"}
        return result
    home_file, values = home_catalog(layout)
    _, value, conditions = select(catalog(layout, values), name)
    state_path, before, data = receipt(layout, value["id"])
    conditions.append({"kind": "file", "owner": "home", "path": REGISTRY, "expected": file_record(home_file)})
    acquisition = data["acquisitions"].get(task)
    if acquisition is not None and acquisition["harness"] != harness:
        raise LoungeError(4, "Recorded Capability acquisition belongs to another Harness")
    dependencies = []
    permissions = []
    if action == "release":
        data["acquisitions"].pop(task, None)
    else:
        if data["definitionDigest"] != digest(payload(value)):
            raise LoungeError(3, "Prepare this exact Capability revision with lounge capability install")
        conditions.extend(source_conditions(layout, value))
        requested, guard, _ = acquire(layout, value, task, harness, allow_script, inputs, outputs)
        if acquisition is not None and acquisition != requested:
            raise LoungeError(3, "Release the previous Capability acquisition before changing its route")
        acquisition = requested
        data["acquisitions"][task] = acquisition
        conditions.extend(guard)
        dependencies = [item["name"] for item in guard if item["kind"] == "dependency"]
        permissions = [f"Task {task}: {operation}" for operation in acquisition["operations"]]
        if acquisition["scriptAuthorized"]:
            permissions.append(f"Explicit script handoff: {acquisition['resource']}")
    after = File(payload(data), 0o600) if before else None
    result = operations.preview(intent, [Change("local-state", state_path, before, after)], dry_run=dry_run,
                                dependencies=dependencies, permissions=permissions, preconditions=conditions)
    if action == "use":
        result.facts["proposedAcquisition"] = acquisition
    return result


def observation(layout: Layout, name: str, *, task: str | None = None, harness: str | None = None) -> dict:
    _, values = home_catalog(layout)
    origin, value, _ = select(catalog(layout, values), name)
    _, file, data = receipt(layout, value["id"])
    try:
        source_conditions(layout, value)
        usable_dependencies(value, harness)
        availability = "source-verified"
        details = None
    except LoungeError as error:
        availability = "blocked" if error.code == 3 else "drift"
        details = str(error)
    exact = data["definitionDigest"] == digest(payload(value))
    acquisition = data["acquisitions"].get(task) if task else None
    if acquisition is not None and harness is not None and acquisition["harness"] != harness:
        acquisition = None
    return {"id": value["id"], "registration": origin, "defaultExposure": value["defaultExposure"],
            "installation": "prepared" if exact else "drift" if file else "absent", "visibility": "unknown",
            "activation": "unknown", "invocation": "unknown", "availability": availability,
            "availabilityDetails": details,
            "acquisition": "recorded" if acquisition else "absent" if task else "unknown",
            "acquisitionRecord": acquisition}
