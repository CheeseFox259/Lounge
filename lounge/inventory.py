from __future__ import annotations

import platform
from pathlib import Path

from tools import skill_resources

from .contracts import sha256
from .files import checked_path, digest, inspect_file, read_document
from .g1_resources import antigravity_desktop, device_dependencies, fixture_tools, owner_resources
from .layout import Layout
from .result import LoungeError, Result
from .status import live_harnesses


def managed_files(layout: Layout) -> list[dict]:
    assets = (
        ("agent-lounge/pdf-text", "capability", "capabilities/pdf-text/extract.mjs",
         "shared", "explicit", ("command:pdftotext", "command:node")),
        ("agent-lounge/pi-pdf-text", "extension", "harnesses/pi/pdf-text.ts",
         "pi", "explicit", ("agent-lounge/pdf-text",)),
        ("agent-lounge/pi-preset-tool-scope", "extension", "harnesses/pi/preset-tool-scope.ts",
         "pi", "explicit", ()),
        ("agent-lounge/pi-reviewer-scope", "extension", "harnesses/pi/reviewer-scope.ts",
         "pi", "explicit", ()),
        ("agent-lounge/antigravity-plugin", "adapter", "harnesses/antigravity/plugin.json",
         "antigravity", "unknown", ()),
    )
    rows = []
    for identity, kind, path, scope, visibility, needs in assets:
        location = checked_path(layout.product, path)
        file = inspect_file(location)
        if file is None:
            continue
        rows.append({
            "id": identity, "kind": kind, "owner": "Agent Lounge", "source": path,
            "revision": digest(file.content), "derivedFrom": None, "location": str(location),
            "scope": scope, "visibility": visibility,
            "dependencies": list(needs), "classification": "shared-managed" if scope == "shared" else "harness-specific",
            "verification": "file-digest", "recovery": "rebuild from fixed Product Manifest",
            "redistribution": "release-review",
            "license": "MIT" if identity == "agent-lounge/antigravity-plugin" else "unverified",
        })
    return rows


def upstream_skills(layout: Layout) -> list[dict]:
    lock = read_document(layout.product / "skills/upstream/matt.lock.json")
    if lock is None:
        return []
    if lock.get("source") != "mattpocock/skills" or not isinstance(lock.get("skills"), dict):
        raise LoungeError(4, "Invalid pinned skill inventory")
    rows = []
    for name, pin in sorted(lock["skills"].items()):
        location = checked_path(layout.product, f"skills/upstream/matt/{name}/SKILL.md")
        rows.append({
            "id": f"matt/{name}", "kind": "skill", "owner": "Matt Pocock",
            "source": f"{lock['source']}/{name}", "revision": lock["ref"],
            "treeDigest": sha256(pin["sha256"]), "derivedFrom": None,
            "location": str(location) if location.is_file() else None,
            "scope": "shared", "visibility": "unknown", "dependencies": [],
            "classification": "shared-managed" if location.is_file() else "external-reference",
            "verification": "pinned-inventory", "recovery": "rebuild the corresponding upstream revision",
            "license": "MIT", "redistribution": "preserve upstream MIT notice if bundled",
        })
    return rows


def customization_inventory(layout: Layout) -> list[dict]:
    reference = layout.product / "skills/resources/implement.json"
    resource = read_document(reference)
    if resource is None:
        return []
    perfect = resource["perfectPi"]
    rows = []
    for item in resource["customizations"]:
        rows.append({
            "id": f"agent-lounge/{item['id']}", "kind": "customization", "owner": "Perfect Pi",
            "source": f"Perfect Pi:{perfect['path']}", "revision": perfect["revision"], "treeDigest": perfect["sha256"],
            "derivedFrom": perfect["base"], "location": str(reference), "scope": item["scope"], "visibility": "unknown",
            "dependencies": ["matt/implement"], "classification": "external-reference",
            "verification": "fixed-derived-source", "recovery": "restore the pinned Perfect Pi reference",
            "license": "unverified", "redistribution": "reference-only",
        })
    return rows


def inspect_resource(layout: Layout, args) -> Result:
    if args.id not in {skill_resources.SKILL, f"matt/{skill_resources.SKILL}"}:
        raise LoungeError(3, f"No scoped Customization catalog for {args.id}")
    try:
        report = skill_resources.inspect_resource(
            layout.product, harness=args.harness, model_preference=args.model_preference,
            project=args.project, task=args.task,
            native_report=args.native_report.expanduser().resolve() if args.native_report else None,
            verify_workspace_link=layout.source, perfect_pi_repo=args.perfect_pi_repo,
            customizations=args.customizations.expanduser().resolve() if args.customizations else None,
        )
    except skill_resources.RESOURCE_ERRORS as error:
        raise LoungeError(4, f"Cannot inspect the pinned Customization catalog: {error}") from error
    conflicts = report["resolved"]["conflicts"]
    native = report["native"]
    unknowns = tuple(f"native.{field}" for field in ("model", "writableRoots", "visibility", "activation")
                     if native[field] in (None, "unknown"))
    return Result({"inspection": report}, unknowns, code=4 if conflicts else 0,
                  diagnostics=("Resolve conflicting Customization keys before selecting an implementation",) if conflicts else ())


def preset_definitions(layout: Layout) -> list[dict]:
    root = checked_path(layout.product, "presets")
    definitions = []
    for path in sorted(root.glob("*.json")):
        document = read_document(path)
        if document is not None:
            definitions.append(document)
    return definitions


def resource_inventory(layout: Layout, *, live: bool = False) -> Result:
    resources = (upstream_skills(layout) + customization_inventory(layout) + managed_files(layout)
                 + owner_resources(live=live) + fixture_tools() + device_dependencies())
    presets = preset_definitions(layout)
    references = {
        definition["id"]: set(definition.get("skillSummaries", ())) | set(definition.get("capabilities", ()))
        | set(definition.get("customizations", ()))
        for definition in presets
    }
    role_resources = {"agent-lounge/pi-preset-tool-scope": "agent-lounge/minimal-coding",
                      "agent-lounge/pi-reviewer-scope": "agent-lounge/reviewer"}
    for resource in resources:
        identity = resource["id"]
        aliases = {identity}
        if identity.startswith(("matt/", "agent-lounge/")):
            aliases.add(identity.rsplit("/", 1)[1])
        related = {preset for preset, entries in references.items() if aliases & entries}
        if identity in role_resources and role_resources[identity] in references:
            related.add(role_resources[identity])
        resource["presets"] = sorted(related)
        resource.setdefault("targetPresets", [])
    ids = {resource["id"] for resource in resources}
    groups = [
        {"id": "perfect-pi/implementation-workflow", "resources": [
            "perfect-pi/implement", "perfect-pi/tdd", "perfect-pi/code-review", "agent-lounge/perfect-pi-workflow"]},
        {"id": "perfect-pi/model-habits",
         "resources": ["perfect-pi/model-habits", "perfect-pi/minimax-m3.1-flash-preview"]},
        {"id": "matt/implementation-workflow", "resources": ["matt/implement", "matt/tdd", "matt/code-review"]},
        {"id": "agent-lounge/pi-pdf", "resources": ["agent-lounge/pdf-text", "agent-lounge/pi-pdf-text"]},
    ]
    facts = {
        "resources": resources,
        "compatibilityGroups": [
            {**group, "combinedVerification": "unverified"} for group in groups if set(group["resources"]) <= ids
        ],
        "device": {"os": platform.system(), "architecture": platform.machine(), "python": platform.python_version()},
    }
    if live:
        facts["runtime"] = live_harnesses()
        facts["desktopRuntime"] = antigravity_desktop()
    return Result(facts, ("nativeResourceVisibility", "nativeMcp", "nativeModelCustomizations"))


def show_resource(layout: Layout, identity: str) -> Result:
    resources = resource_inventory(layout).facts["resources"]
    matches = [resource for resource in resources if resource["id"] == identity]
    if not matches:
        raise LoungeError(3, f"Unknown resource {identity!r}")
    return Result({"resource": matches[0]})


def check_resource(layout: Layout, identity: str) -> Result:
    resource = show_resource(layout, identity).facts["resource"]
    location = resource["location"]
    if resource["verification"] == "file-digest":
        return Result({"resource": resource, "localVerification": "observed-digest"}, ("effectiveVisibility",))
    if resource["verification"] == "pinned-inventory" and location is not None:
        actual = skill_resources.folder_hash(Path(location).parent)
        if actual != resource["treeDigest"]:
            return Result({"resource": resource, "localVerification": "drift", "treeDigest": actual},
                          diagnostics=("Resource files differ from the approved upstream pin.",), code=4)
        return Result({"resource": resource, "localVerification": "pinned-tree-matches"}, ("effectiveVisibility",))
    return Result({"resource": resource, "localVerification": "external-reference"},
                  ("externalSourceVerification", "effectiveVisibility"))


def presets(layout: Layout, identity: str | None = None) -> Result:
    definitions = preset_definitions(layout)
    if identity is None:
        return Result({"presets": definitions})
    match = [item for item in definitions if identity in (item["id"], item["id"].split("/")[-1])]
    if len(match) != 1:
        raise LoungeError(3, f"Preset must identify one reference definition: {identity!r}")
    return Result({"preset": match[0]})


def capabilities(layout: Layout, text: str | None, *, show: bool) -> Result:
    entries = [resource for resource in managed_files(layout) if resource["kind"] == "capability"]
    if not show:
        query = (text or "").casefold()
        return Result({"capabilities": [entry for entry in entries if query in entry["id"].casefold()]})
    match = [entry for entry in entries if text in (entry["id"], entry["id"].split("/")[-1])]
    if len(match) != 1:
        raise LoungeError(3, f"Capability must identify an explicit catalog entry: {text!r}")
    return Result({"capability": match[0]})
