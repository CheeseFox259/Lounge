from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
import shlex
import sys

from . import adapters
from .changes import Change, Operations, file_record
from .contracts import HOME_TEMPLATES, install_receipt, manifest
from .files import File, checked_path, digest, inspect_file, json_object, payload, read_document
from .layout import Layout, guard_native, overlapping_paths
from .result import LoungeError, Result


MANIFEST = "product-manifest.json"
RECEIPT = "install-receipt.json"


def receipt(state: Path) -> dict | None:
    value = read_document(state / RECEIPT)
    return install_receipt(value) if value is not None else None


def verify_bundle_tree(root: Path, expected: set[str]) -> None:
    if root.resolve() != root:
        raise LoungeError(4, f"Symbolic link in Product directory {root}")
    if root.exists() and not root.is_dir():
        raise LoungeError(4, f"Expected a Product directory at {root}")
    directories = {parent.as_posix() for name in expected for parent in PurePosixPath(name).parents}
    for directory, children, files in os.walk(root):
        base = Path(directory).relative_to(root)

        for name in sorted(children):
            relative_name = (base / name).as_posix()
            checked_path(root, relative_name)
            if relative_name not in directories:
                raise LoungeError(4, f"Unlisted Product directory: {relative_name}")
        for name in sorted(files):
            relative_name = (base / name).as_posix()
            checked_path(root, relative_name)
            if relative_name not in expected:
                raise LoungeError(4, f"Unlisted Product file: {relative_name}")


def read_bundle(root: Path) -> tuple[dict, File, dict[str, File]]:
    manifest_file = inspect_file(root / MANIFEST)
    if manifest_file is None:
        raise LoungeError(3, f"Product Manifest missing from {root}")
    try:
        document = manifest(json_object(manifest_file.content))
    except (ValueError, UnicodeError) as error:
        raise LoungeError(4, f"Invalid Product Manifest in {root}: {error}") from error
    if manifest_file.content != payload(document):
        raise LoungeError(4, f"Product Manifest does not use its canonical encoding: {root / MANIFEST}")
    if sys.platform not in document["platforms"] or sys.version_info < (3, 11):
        raise LoungeError(3, "This Product bundle requires macOS and Python 3.11 or newer")
    verify_bundle_tree(root, {MANIFEST, *(entry["path"] for entry in document["files"])})
    files = {}
    for entry in document["files"]:
        name = entry["path"]
        source = inspect_file(checked_path(root, name))
        if source is None or source.state() != {"sha256": entry["sha256"], "mode": entry["mode"]}:
            raise LoungeError(4, f"Bundle content or mode does not match Product Manifest: {name}")
        files[name] = source
    return document, File(manifest_file.content), files


def launcher(product: Path) -> File:
    command = shlex.quote(str(product / "bin/lounge"))
    return File(f'#!/bin/sh\nexec {command} "$@"\n'.encode(), 0o755)


def selected_directory(path: Path) -> Path:
    absolute = Path(os.path.abspath(path.expanduser()))
    for alias in (Path("/tmp"), Path("/var")):
        if absolute.is_relative_to(alias) and alias.resolve() == Path("/private") / alias.name:
            absolute = Path("/private") / absolute.relative_to("/")
            break
    if absolute == Path("/") or absolute.resolve() != absolute:
        raise LoungeError(4, f"Symbolic link or filesystem root cannot be a managed directory: {path}")
    if absolute.exists() and not absolute.is_dir():
        raise LoungeError(4, f"Expected a directory at {path}")
    return absolute


def check_locations(layout: Layout, root: Path, bin_dir: Path) -> None:
    guard_native(bin_dir)
    guard_native(root)
    protected = (layout.home, layout.state, layout.cache, layout.data / "products")
    for directory in protected:
        if overlapping_paths(bin_dir, directory):
            raise LoungeError(4, f"Executable directory overlaps a managed root: {directory}")
    for directory in (*protected, bin_dir):
        if overlapping_paths(root, directory):
            raise LoungeError(4, f"Bundle directory overlaps an installation destination: {directory}")


def install(layout: Layout, bundle: Path | None, bin_dir: Path | None, harnesses: list[str] | None,
            *, dry_run: bool, approved: str | None) -> Result:
    if layout.source:
        raise LoungeError(3, "Install from a fixed bundle without --source")
    if bundle is None or bin_dir is None:
        raise LoungeError(2, "install requires --from and --bin-dir")
    root = selected_directory(bundle)
    bin_dir = selected_directory(bin_dir)
    check_locations(layout, root, bin_dir)
    document, manifest_file, files = read_bundle(root)
    manifest_digest = digest(manifest_file.content)
    product = layout.data / "products" / f"{document['version']}-{manifest_digest}"
    entry = launcher(product)
    target = bin_dir / "lounge"
    roots = {"product": product, "home": layout.home, "local-state": layout.state, "launcher": bin_dir}
    operations = Operations(layout.state, "installation", roots)
    intent = {"command": "install", "bundle": str(root), "manifestDigest": manifest_digest,
              "home": str(layout.home), "launcher": str(target), "productRoot": str(product)}
    if harnesses and "generators" not in document:
        raise LoungeError(3, "This Product Manifest does not declare Harness launcher generators")
    selected = adapters.dependencies(harnesses)
    if selected:
        intent["harnesses"] = selected
    if approved:
        return describe_adapters(operations.apply(intent, approved), selected)
    previous = receipt(layout.state)
    if previous and (
        previous["home"] != str(layout.home) or previous["launcher"] != str(target)
        or previous["manifestDigest"] != manifest_digest or previous["product"] != str(product)
    ):
        raise LoungeError(4, "A different Product, Home, or launcher is installed. Use the upgrade path.")
    changes = []
    files[MANIFEST] = manifest_file
    verify_bundle_tree(product, set(files))
    for name, file in files.items():
        before = inspect_file(checked_path(product, name))
        if before is not None and (previous is None or before != file):
            raise LoungeError(4, f"Product path already exists with unapproved content: {name}")
        changes.append(Change("product", name, before, file))
    before = inspect_file(target)
    if before is not None and (previous is None or before != entry):
        raise LoungeError(4, f"Launcher already exists with unapproved content: {target}")
    configured, adapter_changes = adapters.plan_adapters(
        layout.home, bin_dir, selected, previous["adapters"] if previous else {},
    )
    for template in (entry for entry in document["files"] if entry["kind"] == "home-template"):
        original = template["path"]
        name = original.removeprefix("templates/")
        harness = HOME_TEMPLATES[name]
        if harness and configured.get(harness, {}).get("state") != "installed":
            continue
        if previous and (not harness or previous["adapters"].get(harness, {}).get("state") == "installed"):
            continue
        location = checked_path(layout.home, name)
        if inspect_file(location) is None:
            changes.append(Change("home", name, None, files[original]))
    changes.extend(adapter_changes)
    changes.append(Change("launcher", "lounge", before, entry))
    value = {
        "schemaVersion": 1, "version": document["version"], "manifestDigest": manifest_digest,
        "home": str(layout.home), "product": str(product), "launcher": str(target), "launcherState": entry.state(),
        "files": {name: file.state() for name, file in files.items()}, "migrationVersion": document["migrationVersion"],
        "adapters": configured, "verification": {"files": "verified-on-apply", "native": "unknown"},
        "previousProduct": previous["previousProduct"] if previous else None,
        "backups": previous["backups"] if previous else [],
    }
    before_receipt = File(payload(previous), 0o600) if previous else None
    if previous is not None:
        if any(previous[field] != value[field] for field in ("version", "files", "launcherState", "migrationVersion")):
            raise LoungeError(4, "Existing Install Receipt does not match the Product bundle")
        if value != previous:
            backup = f"backups/install-receipts/{digest(before_receipt.content)}.json"
            existing = inspect_file(checked_path(layout.state, backup))
            if existing is not None and existing != before_receipt:
                raise LoungeError(4, f"Install Receipt backup has drifted: {backup}")
            changes.insert(0, Change("local-state", backup, existing, before_receipt))
            value["backups"] = [*value["backups"], backup]
    changes.append(Change("local-state", RECEIPT, before_receipt, File(payload(value), 0o600)))
    preconditions = (
        {"kind": "file", "owner": change.owner, "path": change.name, "expected": file_record(change.before)}
        for change in changes if change.before == change.after
    )
    dependencies = ["Python >=3.11"]
    dependencies.extend(f"{harness} CLI: {path or 'missing; skipped'}" for harness, path in selected.items())
    return describe_adapters(operations.preview(intent, changes, dry_run=dry_run, dependencies=dependencies,
                                                preconditions=preconditions), selected)


def describe_adapters(result: Result, selected: dict) -> Result:
    if selected:
        result.facts["harnessDependencies"] = selected
        result.diagnostics += tuple(f"{name} CLI is missing; its adapter was skipped."
                                    for name, executable in selected.items() if executable is None)
    return result


def check_install_inputs(intent: dict) -> None:
    root = selected_directory(Path(intent["bundle"]))
    _, manifest_file, _ = read_bundle(root)
    if digest(manifest_file.content) != intent["manifestDigest"]:
        raise LoungeError(4, "The Product Manifest has changed since approval")
    recorded = intent.get("harnesses", {})
    if adapters.dependencies(list(recorded)) != recorded:
        raise LoungeError(4, "A selected Harness dependency has changed since approval")


def installation_health(layout: Layout, installed: dict) -> dict:
    product = Path(installed["product"])
    if (product.parent != layout.data / "products"
            or product.name != f"{installed['version']}-{installed['manifestDigest']}"):
        raise LoungeError(4, "Install Receipt Product is outside the local Product directory")
    manifest_path = checked_path(product, MANIFEST)
    manifest_file = inspect_file(manifest_path)
    if manifest_file is None or digest(manifest_file.content) != installed["manifestDigest"]:
        return {"state": "drift", "differences": [str(manifest_path)]}
    raw = read_document(manifest_path)
    if raw is None:
        return {"state": "drift", "differences": [str(manifest_path)]}
    document = manifest(raw)
    expected_files = {entry["path"]: {"sha256": entry["sha256"], "mode": entry["mode"]} for entry in document["files"]}
    expected_files[MANIFEST] = File(payload(document)).state()
    if document["version"] != installed["version"] or expected_files != installed["files"]:
        raise LoungeError(4, "Install Receipt ownership inventory does not match Product Manifest")
    if launcher(product).state() != installed["launcherState"]:
        raise LoungeError(4, "Install Receipt launcher differs from the managed entrypoint")
    differences = []
    for name, expected in installed["files"].items():
        file = inspect_file(checked_path(product, name))
        if file_record(file) != expected:
            differences.append(str(product / name))
    location = Path(installed["launcher"])
    guard_native(location)
    if file_record(inspect_file(location)) != installed["launcherState"]:
        differences.append(str(location))
    adapter_status = adapters.adapter_health(layout.home, location.parent, installed["adapters"], differences)
    return {"state": "drift" if differences else "healthy", "differences": differences,
            "adapters": adapter_status}
