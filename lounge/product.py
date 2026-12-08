from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
import platform
import shlex
import stat
from struct import unpack_from
import subprocess
import sys

from . import adapters
from .changes import Change, Operations, file_record
from .contracts import CHAR_PIN, HOME_TEMPLATES, MACOS_APP, MACOS_DESKTOP, MACOS_NODE, install_receipt, macos_has_desktop, manifest, sha256
from .files import File, checked_path, digest, inspect_file, json_object, payload, read_document, regular_file
from .layout import Layout, guard_native, overlapping_paths
from .result import LoungeError, Result


MANIFEST = "product-manifest.json"
RECEIPT = "install-receipt.json"
# The build accepts thin 64-bit binaries for these two architectures.
MACH_O_CPU = {"arm64": (0x0100000c, 0), "x86_64": (0x01000007, 3)}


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
    if runtime := document.get("macosRuntime"):
        expected_pin = f"{runtime['charRevision']}\n".encode("ascii")
        pins = [CHAR_PIN]
        if macos_has_desktop(runtime):
            pins.append(f"{MACOS_APP}/Contents/Resources/Char-revision.txt")
        if any(files[name].content != expected_pin for name in pins):
            raise LoungeError(4, "Char resources do not match the Product Manifest revision")
        verify_macos_runtime(root, runtime)
    return document, File(manifest_file.content), files


def verify_macos_runtime(root: Path, runtime: dict) -> None:
    if sys.platform != "darwin" or platform.machine() != runtime["architecture"]:
        raise LoungeError(3, f"This Product requires macOS {runtime['architecture']}")
    expected = (0xfeedfacf, *MACH_O_CPU[runtime["architecture"]])
    desktop = macos_has_desktop(runtime)
    for name in (MACOS_NODE, runtime["nodeLibrary"], *([MACOS_DESKTOP] if desktop else [])):
        target = checked_path(root, name)
        with regular_file(target) as opened:
            header = opened[0].read(32) if opened is not None else b""
        if len(header) != 32 or unpack_from("<III", header) != expected:
            raise LoungeError(4, f"Runtime architecture does not match Product Manifest: {target}")
    for name in (MACOS_NODE, MACOS_APP if desktop else runtime["nodeLibrary"]):
        target = checked_path(root, name)
        macos_tool("/usr/bin/codesign", "--verify", "--deep", "--strict", target)
        details = macos_tool("/usr/bin/codesign", "-dv", "--verbose=4", target).stderr
        signing = "adhoc" if "Signature=adhoc" in details.splitlines() else "identity"
        if signing != runtime["signing"]:
            raise LoungeError(4, f"Runtime signature does not match Product Manifest: {target}")


def macos_tool(*arguments: str | Path) -> subprocess.CompletedProcess:
    result = subprocess.run(arguments, capture_output=True, text=True, check=False)
    if result.returncode:
        diagnostic = result.stderr.strip() or result.stdout.strip()
        raise LoungeError(4, f"macOS runtime verification failed for {arguments[-1]}: {diagnostic}")
    return result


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


def protected_directories(layout: Layout) -> tuple[Path, ...]:
    return layout.home, layout.state, layout.cache, layout.data / "products"


def check_launcher_directory(layout: Layout, bin_dir: Path) -> None:
    guard_native(bin_dir)
    for directory in protected_directories(layout):
        if overlapping_paths(bin_dir, directory):
            raise LoungeError(4, f"Executable directory overlaps a managed root: {directory}")


def check_locations(layout: Layout, root: Path, bin_dir: Path) -> None:
    check_launcher_directory(layout, bin_dir)
    guard_native(root)
    for directory in (*protected_directories(layout), bin_dir):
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
    operations = installation_operations(layout, product, bin_dir)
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
    cached = retained_installation(layout, product, manifest_digest, files) if previous is None else None
    for name, file in files.items():
        before = inspect_file(checked_path(product, name))
        if before is not None and (not (previous or cached) or before != file):
            raise LoungeError(4, f"Product path already exists with unapproved content: {name}")
        changes.append(Change("product", name, before, file))
    before = inspect_file(target)
    if before is not None and (previous is None or before != entry):
        raise LoungeError(4, f"Launcher already exists with unapproved content: {target}")
    configured, adapter_changes = adapters.plan_adapters(
        layout.home, bin_dir, selected, previous["adapters"] if previous else {},
    )
    existing_home = previous or (cached if cached and cached["home"] == str(layout.home) else None)
    for template in (entry for entry in document["files"] if entry["kind"] == "home-template"):
        original = template["path"]
        name = original.removeprefix("templates/")
        harness = HOME_TEMPLATES[name]
        if harness and configured.get(harness, {}).get("state") != "installed":
            continue
        if existing_home and (not harness or existing_home["adapters"].get(harness, {}).get("state") == "installed"):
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
            backup = backup_receipt(layout, before_receipt)
            changes.insert(0, backup)
            value["backups"] = [*value["backups"], backup.name]
    changes.append(Change("local-state", RECEIPT, before_receipt, File(payload(value), 0o600)))
    preconditions = [
        {"kind": "file", "owner": change.owner, "path": change.name, "expected": file_record(change.before)}
        for change in changes if change.before == change.after
    ]
    if cached:
        preconditions.append({"kind": "file", "owner": "local-state", "path": retained_receipt_name(manifest_digest),
                              "expected": File(payload(cached), 0o600).state()})
    dependencies = ["Python >=3.11"]
    dependencies.extend(f"{harness} CLI: {path or 'missing; skipped'}" for harness, path in selected.items())
    return describe_adapters(operations.preview(intent, changes, dry_run=dry_run, dependencies=dependencies,
                                                preconditions=preconditions), selected)


def installation_operations(layout: Layout, product: Path, bin_dir: Path) -> Operations:
    return Operations(layout.state, "installation", {
        "product": product, "home": layout.home, "local-state": layout.state, "launcher": bin_dir,
    })


def backup_receipt(layout: Layout, file: File) -> Change:
    name = f"backups/install-receipts/{digest(file.content)}.json"
    before = inspect_file(checked_path(layout.state, name))
    if before is not None and before != file:
        raise LoungeError(4, f"Install Receipt backup has drifted: {name}")
    return Change("local-state", name, before, file)


def lifecycle_installation(layout: Layout) -> dict | None:
    if layout.source:
        raise LoungeError(3, "Run the Product lifecycle command without --source")
    installed = receipt(layout.state)
    if installed and installed["home"] != str(layout.home):
        raise LoungeError(4, "The Install Receipt belongs to another Home")
    return installed


def lifecycle_intent(layout: Layout, approved: str, command: str) -> dict:
    if layout.source:
        raise LoungeError(3, "Run the Product lifecycle command without --source")
    plan, _ = Operations(layout.state, "installation", {}).saved_plan(sha256(approved, code=2))
    intent = plan["intent"]
    if (plan["scope"] != "installation" or intent.get("command") != command
            or intent.get("home") != str(layout.home)):
        raise LoungeError(4, "Change Plan belongs to another operation or Home")
    return intent


def upgrade(layout: Layout, bundle: Path | None, *, dry_run: bool, approved: str | None) -> Result:
    if bundle is None:
        raise LoungeError(2, "upgrade requires --from")
    previous = None if approved else lifecycle_installation(layout)
    if approved:
        saved = lifecycle_intent(layout, approved, "upgrade")
        target = Path(saved["launcher"])
        previous_digest = saved["previousManifestDigest"]
    elif previous:
        target = Path(previous["launcher"])
        previous_digest = previous["manifestDigest"]
    else:
        raise LoungeError(3, "No installed Product. Install a fixed bundle first.")
    bin_dir = selected_directory(target.parent)
    if target != bin_dir / "lounge":
        raise LoungeError(4, "Install Receipt does not identify a managed Product launcher")
    root = selected_directory(bundle)
    check_locations(layout, root, bin_dir)
    document, manifest_file, files = read_bundle(root)
    manifest_digest = digest(manifest_file.content)
    product = layout.data / "products" / f"{document['version']}-{manifest_digest}"
    operations = installation_operations(layout, product, bin_dir)
    intent = {"command": "upgrade", "bundle": str(root), "manifestDigest": manifest_digest,
              "previousManifestDigest": previous_digest, "home": str(layout.home),
              "launcher": str(target), "productRoot": str(product)}
    if approved:
        return operations.apply(intent, approved)
    assert previous is not None
    health = installation_health(layout, previous)
    if health["state"] != "healthy":
        raise LoungeError(4, "Upgrade conflicts with modified or missing Product entries: "
                          + ", ".join(health["differences"]))
    if manifest_digest == previous_digest:
        return operations.preview(intent, [], dry_run=dry_run)

    before_receipt = File(payload(previous), 0o600)
    backup = backup_receipt(layout, before_receipt)
    changes = [backup]
    files[MANIFEST] = manifest_file
    for name, file in files.items():
        location = checked_path(product, name)
        if inspect_file(location) is not None:
            raise LoungeError(4, f"Upgrade target already exists without an active Install Receipt: {location}")
        changes.append(Change("product", name, None, file))
    entry = launcher(product)
    current = {**previous, "version": document["version"], "manifestDigest": manifest_digest,
               "product": str(product), "launcherState": entry.state(), "migrationVersion": document["migrationVersion"],
               "files": {name: file.state() for name, file in files.items()}, "previousProduct": previous_digest,
               "backups": [*previous["backups"], backup.name],
               "verification": {"files": "verified-on-apply", "native": "unknown"}}
    changes.append(Change("launcher", target.name, launcher(Path(previous["product"])), entry))
    changes.append(Change("local-state", RECEIPT, before_receipt, File(payload(current), 0o600)))
    preconditions = [
        {"kind": "absolute-file", "path": str(Path(previous["product"]) / name), "expected": state}
        for name, state in previous["files"].items()
    ]
    preconditions.extend(
        {"kind": "absolute-file", "path": str(root / name), "expected": file.state()}
        for name, file in files.items()
    )
    preconditions.extend(
        {"kind": "file", "owner": "launcher", "path": Path(adapter["launcher"]).name,
         "expected": adapter["launcherState"]}
        for adapter in previous["adapters"].values() if adapter["state"] == "installed"
    )
    if backup.before == backup.after:
        preconditions.append({"kind": "file", "owner": "local-state", "path": backup.name,
                              "expected": file_record(backup.before)})
    return operations.preview(intent, changes, dry_run=dry_run, dependencies=("Python >=3.11",),
                              preconditions=preconditions)


def retained_receipt_name(manifest_digest: str) -> str:
    return f"retained-products/{sha256(manifest_digest)}.json"


def retained_installation(layout: Layout, product: Path, manifest_digest: str, files: dict[str, File]) -> dict | None:
    path = checked_path(layout.state, retained_receipt_name(manifest_digest))
    value = read_document(path)
    if value is None:
        return None
    retained = install_receipt(value)
    if (retained["product"] != str(product) or retained["manifestDigest"] != manifest_digest
            or retained["files"] != {name: file.state() for name, file in files.items()}):
        raise LoungeError(4, "Retained Install Receipt does not match the Product bundle")
    return retained


def uninstall(layout: Layout, *, dry_run: bool, approved: str | None) -> Result:
    if approved:
        intent = lifecycle_intent(layout, approved, "uninstall")
        result = operation_for_intent(layout, intent).apply(intent, approved)
        result.facts["preservedEntries"] = intent["preservedEntries"]
        return result
    installed = lifecycle_installation(layout)
    if installed is None:
        return Result({"installation": "absent", "preservedEntries": []})
    product = Path(installed["product"])
    target = Path(installed["launcher"])
    intent = {"command": "uninstall", "home": str(layout.home), "manifestDigest": installed["manifestDigest"],
              "launcher": str(target), "productRoot": str(product), "preservedEntries": []}
    operations = operation_for_intent(layout, intent)
    if not installation_ownership(layout, installed):
        raise LoungeError(4, "Uninstall cannot verify ownership from the installed Product Manifest")
    entries = {}
    for harness, adapter in installed["adapters"].items():
        if adapter["state"] == "installed":
            path = target.parent / f"lounge-{harness}"
            entries[path] = adapters.verified_adapter(layout.home, path, adapter)
    entries[target] = launcher(product)

    receipt_file = File(payload(installed), 0o600)
    retained_name = retained_receipt_name(installed["manifestDigest"])
    retained = inspect_file(checked_path(layout.state, retained_name))
    if retained is not None:
        previous = install_receipt(json_object(retained.content))
        if any(previous[field] != installed[field] for field in ("product", "manifestDigest", "files")):
            raise LoungeError(4, "Retained Install Receipt ownership has changed")
    changes = [Change("local-state", retained_name, retained, receipt_file)]
    for path, expected in entries.items():
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISREG(mode) and inspect_file(path) == expected:
            changes.append(Change("launcher", path.name, expected, None))
        else:
            intent["preservedEntries"].append(str(path))
    changes.append(Change("local-state", RECEIPT, receipt_file, None))
    preconditions = [{"kind": "file", "owner": "product", "path": MANIFEST, "expected": installed["files"][MANIFEST]}]
    if retained == receipt_file:
        preconditions.append({"kind": "file", "owner": "local-state", "path": retained_name,
                              "expected": receipt_file.state()})
    result = operations.preview(intent, changes, dry_run=dry_run, preconditions=preconditions)
    result.facts["preservedEntries"] = intent["preservedEntries"]
    return result


def operation_for_intent(layout: Layout, intent: dict) -> Operations:
    root = Path(intent["productRoot"])
    target = Path(intent["launcher"])
    if (root.parent != layout.data / "products" or not root.name.endswith(f"-{sha256(intent['manifestDigest'])}")
            or target.name != "lounge" or target.parent != selected_directory(target.parent)):
        raise LoungeError(4, "Operation Product or launcher is outside the managed roots")
    check_launcher_directory(layout, target.parent)
    return installation_operations(layout, root, target.parent)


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


def installation_ownership(layout: Layout, installed: dict) -> bool:
    product = Path(installed["product"])
    if (product.parent != layout.data / "products"
            or product.name != f"{installed['version']}-{installed['manifestDigest']}"):
        raise LoungeError(4, "Install Receipt Product is outside the local Product directory")
    manifest_path = checked_path(product, MANIFEST)
    manifest_file = inspect_file(manifest_path)
    if file_record(manifest_file) != installed["files"].get(MANIFEST):
        return False
    if manifest_file is None or digest(manifest_file.content) != installed["manifestDigest"]:
        return False
    document = manifest(json_object(manifest_file.content))
    expected_files = {entry["path"]: {"sha256": entry["sha256"], "mode": entry["mode"]} for entry in document["files"]}
    expected_files[MANIFEST] = File(payload(document)).state()
    if document["version"] != installed["version"] or expected_files != installed["files"]:
        raise LoungeError(4, "Install Receipt ownership inventory does not match Product Manifest")
    if launcher(product).state() != installed["launcherState"]:
        raise LoungeError(4, "Install Receipt launcher differs from the managed entrypoint")
    return True


def installation_health(layout: Layout, installed: dict) -> dict:
    product = Path(installed["product"])
    if not installation_ownership(layout, installed):
        return {"state": "drift", "differences": [str(product / MANIFEST)]}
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
