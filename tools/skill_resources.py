from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path


SKILL = "implement"
UPSTREAM = "mattpocock/skills"
PI_COPY = f".pi/agent/skills/{SKILL}/SKILL.md"
CODEX_COPIES = (f".agents/skills/{SKILL}/SKILL.md", f".codex/skills/{SKILL}/SKILL.md")
RESOURCE_ERRORS = (KeyError, TypeError, ValueError, OSError, RuntimeError, subprocess.TimeoutExpired)
SCOPES = {
    frozenset(): "shared",
    frozenset({"harness"}): "harness",
    frozenset({"model"}): "model",
    frozenset({"harness", "model"}): "harness × model",
    frozenset({"project"}): "project",
    frozenset({"task"}): "task",
}


def folder_hash(path: Path) -> str:
    digest = hashlib.sha256()
    for entry in sorted(path.rglob("*"), key=lambda child: str(child.relative_to(path))):
        require(not entry.is_symlink(), f"skill contains a symbolic link: {entry.relative_to(path)}")
        if entry.is_file():
            digest.update(str(entry.relative_to(path)).encode())
            digest.update(entry.read_bytes())
    return digest.hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = {}
    for key, value in pairs:
        require(key not in fields, f"duplicate JSON field: {key}")
        fields[key] = value
    return fields


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(), object_pairs_hook=unique_fields)


def relative_path(root: Path, value: str) -> Path:
    relative = Path(value)
    require(not relative.is_absolute() and ".." not in relative.parts,
            f"escaping resource reference: {value}")
    path = root / relative
    require(path.resolve().is_relative_to(root), f"escaping resource reference: {value}")
    return path


def run_git_objects(repo: Path, *args: str) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0", GIT_ALLOW_PROTOCOL="")
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=10, env=env)


def git_resource(repo: Path, kind: str, source: str) -> bytes:
    result = run_git_objects(repo, "cat-file", kind, source)
    require(result.returncode == 0, f"Perfect Pi copy cannot be rebuilt from {source}")
    return result.stdout


def load_resource(root: Path, lock: dict, *, verify_workspace_link: bool = True,
                  perfect_pi_repo: Path | None = None, customizations: Path | None = None) -> tuple[dict, list]:
    entry = relative_path(root, f"skills/resources/{SKILL}.json")
    catalog = read_json(entry)
    require(set(catalog) == {"baseline", "perfectPi", "customizations"},
            "invalid skill resource fields")
    pin = lock["ref"]
    require(lock["source"] == UPSTREAM and re.fullmatch(r"[0-9a-f]{40}", pin) is not None
            and catalog["baseline"] == pin, "stale upstream resource baseline")
    source = relative_path(root, f"skills/upstream/matt/{SKILL}")
    require(source.resolve() == source and (source / "SKILL.md").is_file(),
            "missing or redirected pinned upstream skill")
    digest = lock["skills"][SKILL]["sha256"]
    require(folder_hash(source) == digest, "upstream skill hash differs from the pinned resource baseline")
    link = relative_path(root, f".agents/skills/{SKILL}")
    target = Path(f"../../skills/upstream/matt/{SKILL}")
    if verify_workspace_link:
        require(link.is_symlink() and link.readlink() == target and link.resolve() == source,
                f"workspace copy cannot be rebuilt from its relative link to {target}")

    pi = catalog["perfectPi"]
    require(set(pi) == {"revision", "base", "path", "sha256"}, "invalid Perfect Pi source fields")
    require(all(re.fullmatch(r"[0-9a-f]{40}", pi[field]) for field in ("revision", "base")),
            "invalid Perfect Pi baseline or revision")
    home = Path.home().resolve()
    authority = (perfect_pi_repo.expanduser().resolve() if perfect_pi_repo is not None
                 else relative_path(home, "perfect-pi"))
    require(authority.resolve() == authority and authority.is_dir(),
            f"Perfect Pi copy cannot be rebuilt without its local Git repository at {authority}")
    path = relative_path(authority, pi["path"]).relative_to(authority)
    require(path == Path(f"skills/{SKILL}/SKILL.md"), "invalid Perfect Pi skill source path")
    revision = pi["revision"]
    require(git_resource(authority, "-t", revision).strip() == b"commit",
            "Perfect Pi source revision is not a commit")
    components = git_resource(authority, "blob", f"{revision}:components.json")
    component = json.loads(components, object_pairs_hook=unique_fields)["skills"][SKILL]
    require(component["type"] == "override" and component["upstream"] == UPSTREAM
            and component["baseRef"] == pi["base"] and component["localPath"] == str(path),
            "stale Perfect Pi customization baseline or source")
    content = git_resource(authority, "blob", f"{revision}:{path}")
    require(hashlib.sha256(content).hexdigest() == pi["sha256"],
            "Perfect Pi copy cannot be rebuilt with the recorded content digest")

    sources = {
        "upstream": {"owner": UPSTREAM, "revision": pin, "sha256": digest,
                     "source": str(source.relative_to(root)),
                     "rebuild": str((link if verify_workspace_link else source).relative_to(root))},
        "perfect-pi": {"owner": "Perfect Pi", "revision": revision, "sha256": pi["sha256"],
                       "upstreamRevision": pi["base"],
                       "source": f"~/perfect-pi/{path}" if perfect_pi_repo is None else str(authority / path),
                       "rebuild": "Perfect Pi's managed SKILL.md at the pinned Git revision"},
    }
    changes = validate_customizations(catalog["customizations"], sources, pin)
    if customizations is not None:
        local = validate_customizations(read_json(customizations), sources, pin, reserved=(item["id"] for item in changes))
        changes = [*changes, *({**item, "source": str(customizations)} for item in local)]
    return sources, changes


def validate_customizations(customizations: list, implementations: dict, pin: str, *, reserved=()) -> list:
    identities = set(implementations).union(reserved)
    require(isinstance(customizations, list), "customizations must be an array")
    for change in customizations:
        fields = {"id", "scope", "baseline", "changes"}
        require(isinstance(change, dict) and fields <= change.keys() <= fields | {"restrictWrites"},
                "invalid customization fields")
        identity = change["id"]
        require(isinstance(identity, str) and bool(identity), "customization identity must be a nonempty string")
        require(identity not in identities, f"duplicate resource or customization identity: {identity}")
        identities.add(identity)
        require(change["baseline"] == pin, f"stale customization baseline: {identity}")
        scope = change["scope"]
        require(isinstance(scope, dict) and frozenset(scope) in SCOPES
                and all(isinstance(value, str) and value for value in scope.values()),
                f"invalid customization scope: {identity}")
        changes = change["changes"]
        require(isinstance(changes, dict) and all(key and isinstance(value, str) and value
                                                  for key, value in changes.items()),
                f"invalid changes: {identity}")
        require(bool(changes) or "restrictWrites" in change, f"empty customization: {identity}")
        if "restrictWrites" in change:
            write_roots(change["restrictWrites"], identity)
        if "implementation" in changes:
            require(changes["implementation"] in implementations, f"unknown implementation in {identity}")
            require("project" not in scope and "task" not in scope,
                    f"project and task customizations cannot replace a skill implementation: {identity}")
    return customizations


def observed_copy(relative: str, digest: str | None = None) -> dict:
    try:
        path = relative_path(Path.home().resolve(), relative)
        if not path.is_file():
            return {"path": f"~/{relative}", "status": "absent"}
        observed = hashlib.sha256(path.read_bytes()).hexdigest()
    except (ValueError, OSError, RuntimeError):
        return {"path": f"~/{relative}", "status": "unknown"}
    status = "present" if digest is None else "matches" if observed == digest else "different"
    return {"path": f"~/{relative}", "status": status, "sha256": observed}


def write_roots(values: list[str], source: str) -> set[Path]:
    require(isinstance(values, list) and all(isinstance(value, str) and Path(value).is_absolute()
                                             for value in values),
            f"{source} writable roots must be an array of absolute paths")
    return {Path(value).resolve() for value in values}


def read_native_report(path: Path | None) -> dict:
    report = {} if path is None else read_json(path)
    require(isinstance(report, dict) and report.keys() <= {"model", "writableRoots"},
            "native report accepts model and writableRoots fields")
    model = report.get("model")
    require(model is None or isinstance(model, str) and bool(model), "invalid native report model")
    roots = report.get("writableRoots")
    return {
        "source": "unknown" if path is None else "caller-supplied-native-report",
        "model": model if model != "unknown" else None,
        "writableRoots": None if roots is None else sorted(map(str, write_roots(roots, "native report"))),
        "visibility": "unknown",
        "activation": "unknown",
    }


def intersect_roots(authorized: set[Path], constraints: set[Path]) -> set[Path]:
    overlap = set()
    for root in authorized:
        for constraint in constraints:
            if constraint.is_relative_to(root):
                overlap.add(constraint)
            elif root.is_relative_to(constraint):
                overlap.add(root)
    return overlap


def compose(customizations: list, context: dict, native_roots: list[str] | None) -> dict:
    resolutions = []
    proposals: dict[str, dict[str, list[str]]] = {}
    effective_roots = None if native_roots is None else {Path(path) for path in native_roots}
    for change in customizations:
        scope = change["scope"]
        identity = change["id"]
        mismatches = [key for key, value in scope.items() if context[key] != value]
        resolutions.append({
            "id": identity,
            "scope": SCOPES[frozenset(scope)],
            "selector": scope,
            "status": "excluded" if mismatches else "applicable",
            "mismatchedOrUnknown": mismatches,
            "baseline": change["baseline"],
            "changes": change["changes"],
            **({"restrictWrites": change["restrictWrites"]} if "restrictWrites" in change else {}),
        })
        if mismatches:
            continue
        for key, value in change["changes"].items():
            proposals.setdefault(key, {}).setdefault(value, []).append(identity)
        if "restrictWrites" in change and effective_roots is not None:
            restricted = write_roots(change["restrictWrites"], identity)
            effective_roots = intersect_roots(effective_roots, restricted)

    conflicts = [
        {"key": key, "values": values, "impact": "implementation selection withheld",
         "resolution": "adjust selectors to choose one value or make the changes use separate keys"}
        for key, values in proposals.items() if len(values) > 1
    ]
    changes = {key: next(iter(values)) for key, values in proposals.items() if len(values) == 1}
    return {
        "state": "conflicted" if conflicts else "resolved",
        "implementations": [] if conflicts else [changes.get("implementation", "upstream")],
        "customizations": resolutions,
        "changes": changes,
        "conflicts": conflicts,
        "writableRoots": None if effective_roots is None else sorted(map(str, effective_roots)),
    }


def inspect_resource(root: Path, *, harness: str, model_preference: str | None, project: str | None,
                     task: str | None, native_report: Path | None, verify_workspace_link: bool = True,
                     perfect_pi_repo: Path | None = None, customizations: Path | None = None) -> dict:
    lock = read_json(relative_path(root, "skills/upstream/matt.lock.json"))
    sources, changes = load_resource(root, lock, verify_workspace_link=verify_workspace_link,
                                     perfect_pi_repo=perfect_pi_repo, customizations=customizations)
    native = read_native_report(native_report)
    resolved = compose(changes, {"harness": harness, "model": native["model"], "project": project, "task": task},
                       native["writableRoots"])
    for entry, change in zip(resolved["customizations"], changes):
        entry["source"] = change.get("source", f"skills/resources/{SKILL}.json")
    copies = ([observed_copy(PI_COPY, sources["perfect-pi"]["sha256"])] if harness == "pi"
              else [observed_copy(path) for path in CODEX_COPIES])
    return {"skill": SKILL, "harness": harness, "project": project, "task": task,
            "modelPreference": model_preference, "sources": sources, "observedCopies": copies,
            "resolved": resolved, "native": native}


def inspect(root: Path, args: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Inspect one Lounge skill without changing native state.")
    parser.add_argument("--inspect-skill", choices=[SKILL], required=True)
    parser.add_argument("--harness", choices=["pi", "codex"], required=True)
    parser.add_argument("--model-preference")
    parser.add_argument("--project")
    parser.add_argument("--task")
    parser.add_argument("--native-report", type=Path)
    context = parser.parse_args(args)
    try:
        report = inspect_resource(root, harness=context.harness, model_preference=context.model_preference,
                                  project=context.project, task=context.task, native_report=context.native_report)
    except RESOURCE_ERRORS as error:
        print(f"FAIL: {SKILL}: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 1 if report["resolved"]["conflicts"] else 0
