from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tempfile

if __package__:
    from .preset_bindings import binding_report
    from .presets import PROJECT_SANDBOXES, WORKTREE_SANDBOX, adapter_for, definition, document_digest
    from .skill_resources import require
else:
    from preset_bindings import binding_report
    from presets import PROJECT_SANDBOXES, WORKTREE_SANDBOX, adapter_for, definition, document_digest
    from skill_resources import require


MAX_BUNDLE = 1024 * 1024
MAX_RESOURCE = 64 * 1024
MAX_RESOURCES = 16
DIGEST = re.compile(r"[a-f0-9]{64}")
GIT_REVISION = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
IDENTITY = re.compile(r"[a-z][a-z0-9-]*(?:/[a-z][a-z0-9-]*)?")
REPOSITORY = re.compile(r"https://(?:[a-zA-Z0-9-]+\.)+[a-zA-Z0-9-]+(?:/[a-zA-Z0-9][a-zA-Z0-9_.-]*)+")
PRIVATE_PART = re.compile(r"(?:^|[._-])(?:auth|backup|credentials?|env|keychain|logs?|private|secrets?|sessions?|tokens?)(?:$|[._-])", re.I)
SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:sk-(?:proj-)?|gh[pousr]_|github_pat_|xox[baprs]-|AKIA|ASIA)[\w-]{8,}|"
    r"\b(?:[\w-]{0,64}[_-])?(?:api[ _-]?key|access[ _-]?key|auth[ _-]?token|credentials?|password|passwd|secret|token)"
    r"[\w-]{0,64}['\"]?\s*[:=]\s*['\"]?\S|"
    r"\bBearer\s+[A-Za-z0-9+/_.=-]{8,}|\bAuthorization\s*:\s*Basic\s+[A-Za-z0-9+/=]{8,}|"
    r"(?:https?|ssh)://[^/\s@]+@",
    re.I,
)
LOCAL_PATH = re.compile(
    r"(?<![\w:/])(?:~[\w.-]*/|\$(?:HOME\b|\{HOME\})/|"
    r"/(?:Users|home|root|private|var|tmp|mnt|Volumes|opt)\b|"
    r"/(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+|[A-Za-z]:[\\/]|\\\\)"
)
RESOURCE_FIELDS = {"id", "kind", "origin", "sha256", "dependencies"}
RESOURCE_EXTENSIONS = {"document": ".md", "install-script": ".sh"}
SCRIPT_HEADERS = {"#!/bin/sh", "#!/bin/bash", "#!/usr/bin/env sh", "#!/usr/bin/env bash"}


def exact_fields(value, fields: set[str], label: str) -> None:
    require(isinstance(value, dict) and value.keys() == fields, f"invalid {label} fields")


def matches(pattern, value) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    require(len(fields) == len(pairs), "duplicate JSON field")
    return fields


def load_json(content: bytes) -> dict:
    return json.loads(content.decode("utf-8"), object_pairs_hook=unique_fields)


def read_portable_file(root: Path, relative: PurePosixPath, limit: int) -> bytes:
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(root, directory_flags)
    try:
        for part in relative.parts[:-1]:
            child = os.open(part, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(relative.name, flags, dir_fd=directory), "rb") as stream:
            metadata = os.fstat(stream.fileno())
            require(stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1,
                    "expected an ordinary file without hard links")
            content = stream.read(limit + 1)
            require(len(content) <= limit, "portable file exceeds the size limit")
            return content
    finally:
        os.close(directory)


def local_document(path: Path) -> dict:
    return load_json(read_portable_file(path.parent.resolve(), PurePosixPath(path.name), MAX_BUNDLE))


def scan_text(value: str, label: str) -> None:
    require(not SECRET.search(value) and not LOCAL_PATH.search(value)
            and not any((ord(character) < 32 and character not in "\t\r\n")
                        or 127 <= ord(character) <= 159 for character in value),
            f"{label} contains a possible credential, local path, or control character")


def scan_values(value, label: str) -> None:
    if isinstance(value, str):
        scan_text(value, label)
    elif isinstance(value, dict):
        for item in value.values():
            scan_values(item, label)
    elif isinstance(value, list):
        for item in value:
            scan_values(item, label)


def portable_definition(value: dict) -> dict:
    definition(value)
    require(type(value["schemaVersion"]) is int, "invalid Preset schema version")
    scan_values(value, "Preset definition")
    return value


def resource_metadata(value: dict, *, includes_content: bool) -> PurePosixPath:
    exact_fields(value, RESOURCE_FIELDS | ({"content"} if includes_content else set()), "public resource")
    require(matches(IDENTITY, value["id"]), "invalid public resource identity")
    extension = RESOURCE_EXTENSIONS.get(value["kind"])
    require(extension is not None, "unsupported public resource kind")
    require(matches(DIGEST, value["sha256"]), "expected an exact public resource SHA-256")
    dependencies = value["dependencies"]
    require(isinstance(dependencies, list) and all(matches(IDENTITY, item) for item in dependencies)
            and len(set(dependencies)) == len(dependencies), "invalid public resource dependencies")
    origin = value["origin"]
    exact_fields(origin, {"repository", "revision", "path"}, "public resource origin")
    require(matches(REPOSITORY, origin["repository"])
            and matches(GIT_REVISION, origin["revision"]),
            "public resource origin needs a clean HTTPS repository and an exact Git revision")
    scan_text(origin["repository"], "public resource origin")
    path = origin["path"]
    require(isinstance(path, str), "invalid public resource path")
    parts = path.split("/")
    require(len(parts) > 1 and parts[0] == "public"
            and all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", part)
                    and not PRIVATE_PART.search(part) for part in parts)
            and path.endswith(extension), "resource path must name an allowed file under public/")
    return PurePosixPath(path)


def index_resources(resources, *, includes_content: bool) -> dict:
    require(isinstance(resources, list) and len(resources) <= MAX_RESOURCES, "invalid number of public resources")
    indexed = {}
    paths = set()
    for resource in resources:
        path = resource_metadata(resource, includes_content=includes_content)
        identity = resource["id"]
        require(identity not in indexed and str(path).casefold() not in paths, "duplicate public resource or path")
        indexed[identity] = resource
        paths.add(str(path).casefold())
        if includes_content:
            content = resource["content"]
            require(isinstance(content, str), "public resources must be UTF-8 text")
            encoded = content.encode("utf-8")
            require(len(encoded) <= MAX_RESOURCE and hashlib.sha256(encoded).hexdigest() == resource["sha256"],
                    "public resource exceeds its size limit or differs from its SHA-256")
            first, _, remainder = content.partition("\n")
            scan_text(remainder if resource["kind"] == "install-script" and first in SCRIPT_HEADERS else content,
                      "public resource")
    return indexed


def selected_resources(roots: list[str], indexed: dict) -> dict:
    selected = {}

    def include(identity: str, trail: frozenset) -> None:
        require(identity not in trail, "circular public resource dependency")
        require(identity in indexed, "unlisted public resource or dependency")
        if identity in selected:
            return
        resource = indexed[identity]
        for dependency in resource["dependencies"]:
            include(dependency, trail | {identity})
        selected[identity] = resource

    for identity in roots:
        include(identity, frozenset())
    return selected


def validated_bundle(bundle: dict) -> dict:
    exact_fields(bundle, {"schemaVersion", "definition", "definitionDigest", "resources"}, "bundle")
    require(type(bundle["schemaVersion"]) is int and bundle["schemaVersion"] == 1, "unsupported bundle schema")
    value = portable_definition(bundle["definition"])
    require(bundle["definitionDigest"] == document_digest(value), "Preset definition differs from its SHA-256")
    indexed = index_resources(bundle["resources"], includes_content=True)
    require(selected_resources(value["customizations"], indexed).keys() == indexed.keys(),
            "bundle contains resources outside the Preset selection")
    return bundle


def atomic_document(path: Path, value: dict) -> None:
    content = (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    require(len(content) <= MAX_BUNDLE, "portable document exceeds the size limit")
    with tempfile.TemporaryDirectory(prefix=".preset-share-", dir=path.parent) as temporary:
        stage = Path(temporary) / "document"
        with os.fdopen(os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(content)
        os.link(stage, path)


def portable_bundle(value: dict, catalog_path: Path | None = None) -> dict:
    value = portable_definition(value)
    public = {}
    if catalog_path:
        catalog = local_document(catalog_path)
        exact_fields(catalog, {"schemaVersion", "resources"}, "public resource catalog")
        require(type(catalog["schemaVersion"]) is int and catalog["schemaVersion"] == 1,
                "unsupported public resource catalog schema")
        public = index_resources(catalog["resources"], includes_content=False)
    selected = selected_resources(value["customizations"], public)
    resources = [
        {**resource, "content": read_portable_file(catalog_path.parent.resolve(),
                                                   PurePosixPath(resource["origin"]["path"]),
                                                   MAX_RESOURCE).decode("utf-8")}
        for resource in selected.values()
    ]
    return validated_bundle({"schemaVersion": 1, "definition": value,
                             "definitionDigest": document_digest(value), "resources": resources})


def export_bundle(args: argparse.Namespace) -> dict:
    value = local_document(args.definition)
    bundle = portable_bundle(value, args.catalog)
    atomic_document(args.bundle, bundle)
    return {"status": "EXPORTED", "presetId": value["id"], "bundleDigest": document_digest(bundle)}


def preview_bundle(bundle: dict, harness: str, bindings: list[dict]) -> dict:
    value = bundle["definition"]
    summaries = [{key: resource[key] for key in sorted(RESOURCE_FIELDS)} for resource in bundle["resources"]]
    scripts = [resource for resource in bundle["resources"] if resource["kind"] == "install-script"]
    strategy = adapter_for(value, harness)
    supported = strategy == "wardrobe" or strategy in PROJECT_SANDBOXES
    adapted = list(value["capabilities"]) if supported else []
    missing = [item["id"] for item in bindings if item["required"] and item["state"] != "available"]
    degraded = [item["id"] for item in bindings if not item["required"] and item["state"] != "available"]
    pending = ["Native runtime, permissions and binding verification"]
    if strategy in PROJECT_SANDBOXES:
        pending.append("Task-scoped native project sandbox and explicit fallback approval")
    if strategy == WORKTREE_SANDBOX:
        pending.append("Linked Git worktree and separate authorization for browser, screenshots and local service")
    if not supported:
        missing.extend([f"{harness} portable Preset adapter", *value["capabilities"]])
    if value["customizations"] and strategy == "wardrobe":
        missing.extend(f"Customization activation: {name}" for name in value["customizations"])
    if value["modelPreference"]:
        pending.append("Native model preference")
    if "skillSummaries" in value:
        pending.append("Native skill summary allowlist")
    if scripts:
        pending.append("Installation scripts require a separate execution decision")
    native_start = "blocked" if missing else "degraded-awaiting-approval" if degraded else "pending-verification"
    report = {
        "status": "REVIEW", "nativeStart": native_start,
        "preset": {key: value[key] for key in ("id", "name", "version")},
        "definition": value,
        "definitionDigest": bundle["definitionDigest"], "bundleDigest": document_digest(bundle),
        "resourceChanges": {"baseline": "new inactive candidate", "added": summaries, "removed": []},
        "installScripts": scripts, "deviceBindings": bindings,
        "compatibility": {"harness": harness, "constraints": value["compatibility"], "adapted": adapted,
                          "degraded": degraded, "missing": missing, "pendingVerification": pending},
    }
    return {**report, "reviewDigest": document_digest(report)}


def import_bundle(bundle: dict, report: dict, args: argparse.Namespace) -> dict:
    require(args.reviewed == report["reviewDigest"], "preview changed or approval does not match")
    args.destination.mkdir(mode=0o700)
    profile = args.destination / "profile.json"
    artifact = args.destination / "bundle.json"
    try:
        atomic_document(profile, bundle["definition"])
        atomic_document(artifact, bundle)
    except (OSError, ValueError):
        profile.unlink(missing_ok=True)
        artifact.unlink(missing_ok=True)
        args.destination.rmdir()
        raise
    return {"status": "IMPORTED_INACTIVE", "presetId": bundle["definition"]["id"],
            "nativeStart": report["nativeStart"], "reviewDigest": report["reviewDigest"],
            "compatibility": report["compatibility"],
            "verification": {"status": "PENDING", "harness": report["compatibility"]["harness"],
                             "receipt": None}}


def main() -> int:
    parser = argparse.ArgumentParser(description="Review and transfer inactive portable Preset bundles.")
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export")
    export.add_argument("definition", type=Path)
    export.add_argument("bundle", type=Path)
    export.add_argument("--catalog", type=Path)
    for command in ("preview", "import"):
        action = commands.add_parser(command)
        action.add_argument("bundle", type=Path)
        action.add_argument("--harness", choices=("pi", "codex", "kimi", "claude", "antigravity"), required=True)
        action.add_argument("--wardrobe-bindings", type=Path)
        if command == "import":
            action.add_argument("destination", type=Path)
            action.add_argument("--reviewed", required=True)
    args = parser.parse_args()
    try:
        if args.command == "export":
            result = export_bundle(args)
        else:
            bundle = validated_bundle(local_document(args.bundle))
            bindings = binding_report(bundle["definition"], args.harness, args.wardrobe_bindings)
            report = preview_bundle(bundle, args.harness, bindings)
            result = report if args.command == "preview" else import_bundle(bundle, report, args)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except OSError:
        error = "cannot safely access an input or create the requested output"
    except (ValueError, TypeError, KeyError, RecursionError) as invalid:
        error = str(invalid)
    print(json.dumps({"status": "BLOCKED", "diagnostics": [error]}, ensure_ascii=False), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
