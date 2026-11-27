from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

if __package__:
    from .skill_resources import read_json, require
    from .preset_bindings import binding_report
else:
    from skill_resources import read_json, require
    from preset_bindings import binding_report


ROOT = Path(__file__).resolve().parents[1]
BUILT_INS = {path.stem: path for path in (ROOT / "presets").glob("*.json")}
PI_ADAPTER = "preset-tool-scope.ts"
PI_TEMPLATE = re.compile(r"/\* Preset environment \*/ \{.*?\n  \}", re.DOTALL)
PI_TOOLS = {"code.read": ("read",), "code.search": ("grep", "find", "ls"),
            "code.edit": ("edit", "write"), "shell": ("bash",)}
FIELDS = {
    "schemaVersion", "id", "name", "version", "purpose", "capabilities", "customizations",
    "modelPreference", "compatibility", "deviceRequirements", "scope", "role",
}
PRESET_ID = re.compile(r"[a-z][a-z0-9-]*/[a-z][a-z0-9-]*")
VERSION = re.compile(r"\d+\.\d+\.\d+")
OPTIONAL_FIELDS = {"derivedFrom", "skillSummaries", "extensions", "toolboxCapabilities", "compatibilityGroups", "adapters"}
WORKTREE_SANDBOX = "native-worktree-sandbox"
PROJECT_SANDBOXES = {"native-project-sandbox", WORKTREE_SANDBOX}
ADAPTERS = {"pi": {"wardrobe"}, "codex": {"native-coding", *PROJECT_SANDBOXES}, "claude": {"native-coding", "native-research"},
            "kimi": {"native-coding"}, "antigravity": {"native-plan"}}
PACKAGED_SKILLS = {
    "implement": ("SKILL.md",),
    "tdd": ("SKILL.md", "tests.md", "mocking.md"),
    "code-review": ("SKILL.md",),
    "diagnosing-bugs": ("SKILL.md", "scripts/hitl-loop.template.sh"),
    "grill-with-docs": ("SKILL.md",),
    "grilling": ("SKILL.md",),
    "domain-modeling": ("SKILL.md", "GLOSSARY-FORMAT.md", "ADR-FORMAT.md"),
    "to-spec": ("SKILL.md",),
    "to-tickets": ("SKILL.md",),
}


def document_digest(value: dict) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def ordered_names(values) -> bool:
    return isinstance(values, list) and all(text(value) for value in values) and len(set(values)) == len(values)


def adapter_for(value: dict, harness: str) -> str | None:
    adapters = value.get("adapters", {})
    dedicated_routes = {WORKTREE_SANDBOX, "native-research"}
    default = "wardrobe" if harness == "pi" and dedicated_routes.isdisjoint(adapters.values()) else None
    return adapters.get(harness, default)


def definition(value: dict) -> dict:
    require(isinstance(value, dict) and FIELDS <= value.keys() <= FIELDS | OPTIONAL_FIELDS,
            "unknown or missing Preset fields")
    require(type(value["schemaVersion"]) is int and value["schemaVersion"] == 1, "unsupported Preset schema")
    require(text(value["id"]) and PRESET_ID.fullmatch(value["id"]), "expected a namespace/name Preset identity")
    require(text(value["version"]) and VERSION.fullmatch(value["version"]), "expected a three-part Preset version")
    require(text(value["name"]) and text(value["purpose"]), "name and purpose are required")
    capabilities = value["capabilities"]
    require(ordered_names(capabilities) and set(capabilities) <= PI_TOOLS.keys(), "unsupported Capability list")
    require(ordered_names(value["customizations"]), "invalid Customization list")
    require("skillSummaries" not in value or ordered_names(value["skillSummaries"]),
            "invalid skill summary allowlist")
    for field in ("extensions", "toolboxCapabilities", "compatibilityGroups"):
        values = value.get(field, [])
        require(ordered_names(values) and all(PRESET_ID.fullmatch(item) or
                    (field == "compatibilityGroups" and re.fullmatch(r"[0-9a-f]{64}", item)) for item in values),
                f"invalid {field} list")
    adapters = value.get("adapters", {})
    require(isinstance(adapters, dict) and adapters.keys() <= ADAPTERS.keys()
            and all(isinstance(strategy, str) and strategy in ADAPTERS[harness]
                    for harness, strategy in adapters.items()), "invalid Preset adapters")
    require(WORKTREE_SANDBOX not in adapters.values() or adapters == {"codex": WORKTREE_SANDBOX},
            "the linked-worktree sandbox must be the sole Preset adapter")
    require(value["modelPreference"] is None or text(value["modelPreference"]), "invalid model preference")
    compatibility = value["compatibility"]
    require(isinstance(compatibility, dict) and compatibility.keys() == {"pi"}
            and text(compatibility["pi"]) and re.fullmatch(r">=\d+\.\d+\.\d+", compatibility["pi"]),
            "expected a minimum Pi version")
    role = value["role"]
    require(isinstance(role, dict) and role.keys() == {"instructions", "inputs", "output", "completion"}
            and ordered_names(role["instructions"]) and ordered_names(role["inputs"])
            and text(role["output"]) and text(role["completion"]), "invalid role contract")
    scope = value["scope"]
    require(isinstance(scope, dict) and scope.keys() == {"write", "delegation"}
            and scope["write"] in ("none", "native-project-grants")
            and scope["delegation"] in ("none", "explicit-authorization"), "invalid Preset scope")
    require(scope["write"] != "none" or not {"code.edit", "shell"}.intersection(capabilities),
            "a read-only Preset cannot grant editing or shell tools")
    requirements = value["deviceRequirements"]
    require(isinstance(requirements, list), "expected device requirements")
    for item in requirements:
        fields = {"id", "purpose", "required"}
        require(isinstance(item, dict) and fields <= item.keys() <= fields | {"kind"}
                and isinstance(item["id"], str) and re.fullmatch(r"[a-z][a-z0-9-]*", item["id"])
                and text(item["purpose"]) and isinstance(item["required"], bool)
                and ("kind" not in item or item["kind"] == "command"), "invalid device requirement")
    require(len({item["id"] for item in requirements}) == len(requirements), "duplicate device requirement")
    if "derivedFrom" in value:
        source = value["derivedFrom"]
        require(isinstance(source, dict) and source.keys() == {"id", "digest", "capabilities"}
                and isinstance(source["id"], str) and PRESET_ID.fullmatch(source["id"])
                and isinstance(source["digest"], str) and re.fullmatch(r"[0-9a-f]{64}", source["digest"])
                and ordered_names(source["capabilities"]) and set(source["capabilities"]) <= PI_TOOLS.keys(),
                "invalid derived Preset source")
    return value


def write_json(path: Path, data: dict) -> None:
    with path.open("x", encoding="utf-8") as document:
        json.dump(data, document, indent=2, ensure_ascii=False)
        document.write("\n")


def blank(identity: str, name: str) -> dict:
    value = {
        "schemaVersion": 1, "id": identity, "name": name, "version": "1.0.0",
        "purpose": "Describe the purpose of this Preset.", "capabilities": [], "customizations": [],
        "skillSummaries": [], "modelPreference": None, "compatibility": {"pi": ">=1.6.0"},
        "deviceRequirements": [], "scope": {"write": "none", "delegation": "none"},
        "role": {"instructions": [], "inputs": [], "output": "Define the expected result.",
                 "completion": "Define the completion standard."},
    }
    return definition(value)


def derived(value: dict, identity: str, name: str | None) -> dict:
    require(identity != value["id"], "copying a Preset requires a new identity")
    source = {"id": value["id"], "digest": document_digest(value), "capabilities": value["capabilities"]}
    return definition({**value, "id": identity, "name": name or value["name"], "version": "1.0.0", "derivedFrom": source})


def draft(args: argparse.Namespace) -> dict:
    if args.source == "blank":
        require(args.identity and args.name, "provide --id and --name for a blank draft")
        value = blank(args.identity, args.name)
    else:
        source = definition(read_json(BUILT_INS.get(args.source, Path(args.source))))
        value = {**source, "derivedFrom": {"id": source["id"], "digest": document_digest(source),
                                         "capabilities": source["capabilities"]}}
        if args.identity:
            require(args.identity != source["id"], "copying a Preset requires a new identity")
            value.update(id=args.identity, version="1.0.0")
        if args.name:
            value["name"] = args.name
    write_json(args.draft, definition(value))
    return {"status": "DRAFT", "draft": str(args.draft), "presetId": value["id"]}


def pi_review(value: dict) -> tuple[dict, bytes]:
    capabilities = value["capabilities"]
    original = value.get("derivedFrom", {}).get("capabilities", [])
    preset = {key: value[key] for key in ("id", "name", "version", "purpose")}
    minimal = "agent-lounge/minimal-coding" in (value["id"], value.get("derivedFrom", {}).get("id"))
    skill_summaries = value.get("skillSummaries", [] if minimal else None)
    mapping = {capability: PI_TOOLS[capability] for capability in capabilities}
    environment = {"preset": preset, "definitionDigest": document_digest(value),
                   "revisionPolicy": "exact", "skillSummaries": skill_summaries, "capabilities": mapping,
                   "customizations": value["customizations"], "scope": value["scope"],
                   "deviceRequirements": value["deviceRequirements"]}
    template = (ROOT / "harnesses/pi" / PI_ADAPTER).read_text(encoding="utf-8")
    source, count = PI_TEMPLATE.subn(lambda _: json.dumps(environment), template)
    require(count == 1, "Pi tool scope template must have one environment definition")
    adapter_bytes = source.encode()
    adapter = {"path": PI_ADAPTER, "sha256": hashlib.sha256(adapter_bytes).hexdigest()}
    skill_assets = {name: hashlib.sha256(source).hexdigest() for name, source in pi_skill_assets(value).items()}
    return {
        "preset": preset,
        "digest": document_digest({"definition": value, "adapter": adapter, "skillAssets": skill_assets}),
        "adapter": adapter, "scope": value["scope"], "mode": "exact",
        "addedCapabilities": sorted(set(capabilities) - set(original)),
        "removedCapabilities": sorted(set(original) - set(capabilities)),
        "tools": [tool for tools in mapping.values() for tool in tools],
        "skillSummaries": skill_summaries, "skillAssets": skill_assets,
        "customizations": value["customizations"], "modelPreference": value["modelPreference"],
        "deviceRequirements": value["deviceRequirements"], "compatibility": value["compatibility"],
        "verification": ["Review the native import plan", "Start a clean Pi session and verify actual active tools"],
        "risks": ["Pi owns project discovery and native filesystem authorization"],
    }, adapter_bytes


def review(value: dict) -> dict:
    if adapter_for(value, "pi") is None:
        return {"status": "UNSUPPORTED", "reason": "This Preset declares no supported Pi adapter"}
    return pi_review(value)[0]


def pi_skill_assets(value: dict) -> dict[str, bytes]:
    names = [name for name in value.get("skillSummaries", []) if name in PACKAGED_SKILLS]
    root = ROOT / "skills/upstream/matt"
    files = {f"skills/{name}/{path}": (root / name / path).read_bytes()
             for name in names for path in PACKAGED_SKILLS[name]}
    if files:
        files["THIRD_PARTY_LICENSE.txt"] = (root / "LICENSE").read_bytes()
    return files


def pi_package(value: dict) -> tuple[dict, dict]:
    require(adapter_for(value, "pi") == "wardrobe", "this Preset declares no supported Pi adapter")
    report, adapter_bytes = pi_review(value)
    require(report["tools"], "select at least one Capability before preparing a Pi Preset")
    require(not value["customizations"], "explicit Customization resolution is required before Pi import")
    role = value["role"]
    skills = pi_skill_assets(value)
    require(all(hashlib.sha256(content).hexdigest() == report["skillAssets"].get(path)
                for path, content in skills.items()) and skills.keys() == report["skillAssets"].keys(),
            "Native skill assets changed during review")
    preset = {key: value[key] for key in ("schemaVersion", "id", "name", "version", "compatibility")}
    preset.update(packages={"self": {"source": "."}}, resources=[
        {"package": "self", "kind": "extensions", "include": [PI_ADAPTER]},
    ], persona={"append": [
        *role["instructions"], f"Required input: {', '.join(role['inputs'])}.", role["output"], role["completion"],
    ]})
    selected_skills = [name for name in skills if name.endswith("/SKILL.md")]
    if selected_skills:
        preset["resources"].append({"package": "self", "kind": "skills", "include": selected_skills})
    manifest = {
        "name": value["id"].replace("/", "-"), "version": value["version"], "private": True, "type": "module",
        "pi": {"extensions": [PI_ADAPTER]},
        "wardrobe": {"agent": {"schemaVersion": 1, "files": [], "settings": {"defaultTools": report["tools"]}}},
    }
    native_bindings = [{"id": item["id"], "name": item["purpose"], "required": item["required"], "kind": item["kind"]}
                       for item in value["deviceRequirements"] if item.get("kind") == "command"]
    if native_bindings:
        manifest["wardrobe"]["deviceBindings"] = native_bindings
    package = {"profile.json": value, "preset.json": preset, "package.json": manifest, PI_ADAPTER: adapter_bytes, **skills}
    return report, package


def prepare_pi(value: dict, destination: Path, approved: str, *, allow_degraded: bool = False,
               wardrobe_bindings: Path | None = None) -> dict:
    report, package = pi_package(value)
    require(approved == report["digest"], "Preset changed since review")
    bindings = binding_report(value, "pi", wardrobe_bindings)
    require(not any(item["required"] and item["state"] == "unsupported" for item in bindings),
            "Pi cannot enforce a required device declaration without a supported kind")
    require(allow_degraded or all(item["required"] for item in bindings),
            "review optional device bindings and pass --allow-degraded to accept their possible absence")
    require(not destination.exists() and not destination.is_symlink(), "package directory already exists")
    with tempfile.TemporaryDirectory(prefix=".preset-", dir=destination.parent) as temporary:
        stage = Path(temporary) / "package"
        stage.mkdir()
        for name, content in package.items():
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                target.write_bytes(content)
            else:
                write_json(target, content)
        stage.rename(destination)
    return {"status": "PREPARED", "packageDirectory": str(destination), "digest": report["digest"],
            "nativeStart": "blocked" if any(item["required"] and item["state"] != "available" for item in bindings)
            else "pending-verification", "deviceBindings": bindings,
            "nextCommand": f"/wardrobe import {json.dumps(str(destination.resolve()))}"}


def suggest(args: argparse.Namespace) -> dict:
    preferences = []
    for project in args.project:
        resolved = project.resolve(strict=True)
        source = resolved / ".agent-lounge/preset.json"
        if not source.exists():
            continue
        value = read_json(source)
        require(isinstance(value, dict) and value.keys() == {"preset"}
                and isinstance(value["preset"], str) and PRESET_ID.fullmatch(value["preset"]),
                "invalid project Preset preference")
        preferences.append({"project": str(resolved), "preset": value["preset"], "source": str(source)})
    if args.preset:
        require(PRESET_ID.fullmatch(args.preset), "invalid task Preset")
        return {"status": "EXPLICIT", "preset": args.preset, "source": "task-preset",
                "preferences": preferences, "environmentChanged": False}
    selected = sorted({item["preset"] for item in preferences})
    conflict = len(selected) > 1
    status = "CONFLICT" if conflict else "SUGGESTION" if selected else "NO_PREFERENCE"
    return {"status": status, "preset": selected[0] if len(selected) == 1 else None,
            "source": "project-preference" if len(selected) == 1 else None,
            "preferences": preferences, "environmentChanged": False}


def main() -> int:
    parser = argparse.ArgumentParser(description="Draft and review portable Agent Lounge Presets.")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("draft")
    create.add_argument("draft", type=Path)
    create.add_argument("--from", dest="source", required=True)
    create.add_argument("--id", dest="identity")
    create.add_argument("--name")
    inspect = commands.add_parser("review")
    inspect.add_argument("draft", type=Path)
    native = commands.add_parser("prepare-pi")
    native.add_argument("draft", type=Path)
    native.add_argument("output", type=Path)
    native.add_argument("--reviewed", required=True)
    native.add_argument("--allow-degraded", action="store_true")
    native.add_argument("--wardrobe-bindings", type=Path)
    suggestion = commands.add_parser("suggest")
    suggestion.add_argument("--project", type=Path, action="append", required=True)
    suggestion.add_argument("--preset")
    args = parser.parse_args()
    try:
        if args.command == "draft":
            result = draft(args)
        elif args.command == "suggest":
            result = suggest(args)
        else:
            value = definition(read_json(args.draft))
            result = review(value) if args.command == "review" else prepare_pi(
                value, args.output, args.reviewed, allow_degraded=args.allow_degraded,
                wardrobe_bindings=args.wardrobe_bindings,
            )
        print(json.dumps(result, ensure_ascii=False))
        return 1 if result.get("status") == "CONFLICT" else 0
    except (ValueError, OSError, TypeError, KeyError) as error:
        print(json.dumps({"status": "BLOCKED", "diagnostics": [str(error)]}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
