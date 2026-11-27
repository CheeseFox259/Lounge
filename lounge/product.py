from __future__ import annotations

from pathlib import Path
import shlex
import sys

from .changes import Change, Operations, file_record
from .contracts import install_receipt, manifest
from .files import File, checked_path, digest, inspect_file, payload, read_document
from .layout import Layout, guard_native
from .result import LoungeError, Result


MANIFEST = "product-manifest.json"
RECEIPT = "install-receipt.json"


def receipt(state: Path) -> dict | None:
    value = read_document(state / RECEIPT)
    return install_receipt(value) if value is not None else None


def read_bundle(root: Path) -> tuple[dict, File, dict[str, File]]:
    value = read_document(root / MANIFEST)
    if value is None:
        raise LoungeError(3, f"Product Manifest missing from {root}")
    document = manifest(value)
    if sys.platform not in document["platforms"] or sys.version_info < (3, 11):
        raise LoungeError(3, "This Product bundle requires macOS and Python 3.11 or newer")
    files = {}
    for entry in document["files"]:
        name = entry["path"]
        source = inspect_file(checked_path(root, name))
        if source is None or digest(source.content) != entry["sha256"]:
            raise LoungeError(4, f"Bundle content does not match Product Manifest: {name}")
        files[name] = File(source.content, entry["mode"])
    return document, File(payload(document)), files


def launcher(product: Path) -> File:
    command = shlex.quote(str(product / "bin/lounge"))
    return File(f'#!/bin/sh\nexec {command} "$@"\n'.encode(), 0o755)


def check_locations(layout: Layout, root: Path, bin_dir: Path) -> None:
    guard_native(bin_dir)
    protected = (layout.home, layout.state, layout.cache, layout.data / "products")
    for directory in protected:
        if bin_dir == directory or directory in bin_dir.parents or bin_dir in directory.parents:
            raise LoungeError(4, f"Executable directory overlaps a managed root: {directory}")
    if root == layout.home or layout.home in root.parents or root in layout.home.parents:
        raise LoungeError(4, "Bundle directory must be separate from Home")


def install(layout: Layout, bundle: Path | None, bin_dir: Path | None, harnesses: list[str] | None,
            *, dry_run: bool, approved: str | None) -> Result:
    if layout.source:
        raise LoungeError(3, "Install from a fixed bundle without --source")
    if bundle is None or bin_dir is None:
        raise LoungeError(2, "install requires --from and --bin-dir")
    if harnesses:
        raise LoungeError(3, "Installation of native adapters requires the corresponding integration work package")
    root = bundle.expanduser().resolve()
    bin_dir = bin_dir.expanduser().resolve()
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
    if approved:
        return operations.apply(intent, approved)
    previous = receipt(layout.state)
    if previous and (
        previous["home"] != str(layout.home) or previous["launcher"] != str(target)
        or previous["manifestDigest"] != manifest_digest or previous["product"] != str(product)
    ):
        raise LoungeError(4, "A different Product, Home, or launcher is installed. Use the upgrade path.")
    changes = []
    files[MANIFEST] = manifest_file
    for name, file in files.items():
        before = inspect_file(checked_path(product, name))
        if before is not None and (previous is None or before != file):
            raise LoungeError(4, f"Product path already exists with unapproved content: {name}")
        changes.append(Change("product", name, before, file))
    before = inspect_file(target)
    if before is not None and (previous is None or before != entry):
        raise LoungeError(4, f"Launcher already exists with unapproved content: {target}")
    for template in (entry for entry in document["files"] if entry["kind"] == "home-template"):
        original = template["path"]
        name = original.removeprefix("templates/")
        location = checked_path(layout.home, name)
        if inspect_file(location) is None:
            changes.append(Change("home", name, None, files[original]))
    changes.append(Change("launcher", "lounge", before, entry))
    value = {
        "schemaVersion": 1, "version": document["version"], "manifestDigest": manifest_digest,
        "home": str(layout.home), "product": str(product), "launcher": str(target), "launcherState": entry.state(),
        "files": {name: file.state() for name, file in files.items()}, "migrationVersion": document["migrationVersion"],
        "adapters": {}, "verification": {"files": "verified-on-apply", "native": "unknown"},
        "previousProduct": None, "backups": [],
    }
    if previous is not None and value != previous:
        raise LoungeError(4, "Existing Install Receipt does not match the Product bundle")
    before_receipt = File(payload(previous), 0o600) if previous else None
    changes.append(Change("local-state", RECEIPT, before_receipt, File(payload(value), 0o600)))
    return operations.preview(intent, changes, dry_run=dry_run, dependencies=("Python >=3.11",))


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
    return {"state": "drift" if differences else "healthy", "differences": differences}
