"""Build the closed macOS runtime included in a Product."""
from __future__ import annotations

from hashlib import file_digest
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile

from lounge.contracts import MACOS_NODE, NODE_SOURCE_SHA256, NODE_VERSION, PI_PROVIDER_MANIFEST
from lounge.files import File, digest, inspect_file, json_object
from lounge.result import LoungeError


def capture(*arguments: str | Path) -> str:
    return subprocess.check_output(arguments, text=True).strip()


def probe_node_sqlite_fts5(node: Path) -> None:
    result = subprocess.run(
        [
            str(node),
            "-e",
            "const { DatabaseSync } = require('node:sqlite'); "
            "const db = new DatabaseSync(':memory:'); "
            "db.exec('CREATE VIRTUAL TABLE fts_probe USING fts5(body)');",
        ],
        capture_output=True, text=True, check=False, timeout=10,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise LoungeError(4, f"Bundled Node runtime lacks required SQLite FTS5 support: {detail}")


def dependencies(binary: Path) -> list[str]:
    return [line.strip().split(" (compatibility version ", 1)[0]
            for line in capture("/usr/bin/otool", "-L", binary).splitlines()[1:]]


def relocate(binary: Path, library: Path, relative_library: str) -> None:
    linked = [name for name in dependencies(binary) if Path(name).name == library.name]
    if len(linked) != 1:
        raise LoungeError(4, f"{binary.name} does not load exactly one copy of {library.name}")
    options = ["-change", linked[0], relative_library]
    commands = capture("/usr/bin/otool", "-l", binary)
    rpaths = re.findall(r"cmd LC_RPATH\n\s+cmdsize \d+\n\s+path (.+) \(offset \d+\)", commands)
    for path in rpaths:
        if path.startswith("/") and not path.startswith(("/usr/lib/", "/System/Library/")):
            options.extend(("-delete_rpath", path))
    subprocess.run(["/usr/bin/install_name_tool", *options, binary], check=True)
    check_dependencies(binary, (relative_library,))


def check_dependencies(binary: Path, allowed: tuple[str, ...]) -> None:
    for link in dependencies(binary):
        if link not in allowed and not link.startswith(("/usr/lib/", "/System/Library/")):
            raise LoungeError(4, f"Unexpected dynamic dependency in {binary.name}: {link}")


def package_files(root: Path, staging: Path):
    for path in sorted(root.rglob("*")):
        if (any(part.startswith(".") or part == "node_modules" for part in path.relative_to(root).parts)
                and path.relative_to(staging).as_posix() != PI_PROVIDER_MANIFEST):
            continue
        if path.is_symlink():
            raise LoungeError(4, f"Unexpected link in runtime package: {path}")
        if path.is_file() and path.suffix != ".map":
            yield path


def production_packages(staging: Path, source: File, lock: File) -> tuple[dict[str, File], dict[str, str]]:
    runtime = staging / "runtime"
    (runtime / "package.json").write_bytes(source.content)
    (runtime / "package-lock.json").write_bytes(lock.content)
    subprocess.run(["npm", "ci", "--omit=dev", "--ignore-scripts", "--no-bin-links", "--no-audit", "--no-fund"],
                   cwd=runtime, stdout=os.sys.stderr, check=True)
    files, licenses = {}, {}
    for location, entry in sorted(json_object(lock.content)["packages"].items()):
        if not location or entry.get("dev"):
            continue
        package = runtime / location
        if not package.is_dir() and entry.get("optional"):
            continue
        version = json_object((package / "package.json").read_bytes()).get("version")
        if version != entry["version"] or not entry.get("integrity") or not entry.get("license"):
            raise LoungeError(4, f"Runtime package differs from the licensed lock entry: {location}")
        for path in package_files(package, staging):
            name = path.relative_to(staging).as_posix()
            files[name] = File(path.read_bytes())
            licenses[name] = entry["license"]
    return files, licenses


def verify_node_source(archive: Path, source: Path) -> str:
    with archive.open("rb") as stream:
        checksum = file_digest(stream, "sha256").hexdigest()
        if checksum != NODE_SOURCE_SHA256:
            raise LoungeError(4, f"Node {NODE_VERSION} source archive checksum differs from its pin")
        stream.seek(0)
        prefix = f"node-v{NODE_VERSION}/"
        with tarfile.open(fileobj=stream, mode="r|xz") as tree:
            for entry in tree:
                if entry.isdir():
                    continue
                if not entry.isfile() or not entry.name.startswith(prefix):
                    raise LoungeError(4, f"Unexpected entry in the pinned Node archive: {entry.name}")
                path = source / entry.name.removeprefix(prefix)
                if path.is_symlink() or not path.is_file() or path.stat().st_size != entry.size:
                    raise LoungeError(4, f"Node source differs from the pinned archive: {entry.name}")
                with path.open("rb") as actual, tree.extractfile(entry) as expected:
                    if file_digest(actual, "sha256").digest() != file_digest(expected, "sha256").digest():
                        raise LoungeError(4, f"Node source differs from the pinned archive: {entry.name}")
    return checksum


def macos_runtime(staging: Path, node_source: Path, node_archive: Path,
                  signing_identity: str, source: File, lock: File, pin: File,
                  ) -> tuple[dict[str, File], dict[str, str], dict]:
    node_source_checksum = verify_node_source(node_archive, node_source)
    node_output = node_source / "out/Release"
    libraries = list(node_output.glob("libnode.*.dylib"))
    if len(libraries) != 1 or not (node_output / "node").is_file():
        raise LoungeError(4, "Build the pinned Node source with --shared before packaging")
    library = libraries[0]
    upstream_node = node_output / "node"
    if capture(upstream_node, "--version") != f"v{NODE_VERSION}":
        raise LoungeError(4, f"macOS Product requires Node {NODE_VERSION}")
    char_revision = pin.content.decode().strip()
    frameworks = staging / "runtime/lib"
    frameworks.mkdir(parents=True)
    shared = frameworks / library.name
    shutil.copyfile(library, shared)
    library_id = f"@rpath/{shared.name}"
    subprocess.run(["/usr/bin/install_name_tool", "-id", library_id, shared], check=True)
    check_dependencies(shared, (library_id,))
    node = staging / MACOS_NODE
    node.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(upstream_node, node)
    node.chmod(0o755)
    relative_library = os.path.relpath(shared, node.parent)
    relocate(node, shared, f"@loader_path/{relative_library}")
    architecture = capture("/usr/bin/lipo", "-archs", node)
    if architecture not in {"arm64", "x86_64"}:
        raise LoungeError(4, f"Unsupported macOS runtime architecture: {architecture}")
    if capture("/usr/bin/lipo", "-archs", shared) != architecture:
        raise LoungeError(4, f"Unexpected architecture in {shared.name}")
    license_path = staging / "runtime/Node-LICENSE.txt"
    shutil.copyfile(node_source / "LICENSE", license_path)
    for item in (shared, node):
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", signing_identity, "--timestamp=none", item],
                       check=True)
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", item], check=True)
    if capture(node, "--version") != f"v{NODE_VERSION}":
        raise LoungeError(4, "Relocated Node runtime did not start")
    probe_node_sqlite_fts5(node)
    details = subprocess.run(["/usr/bin/codesign", "-dv", "--verbose=4", node], capture_output=True,
                             text=True, check=True).stderr
    signing = "adhoc" if re.search(r"^Signature=adhoc$", details, re.MULTILINE) else "identity"
    files, licenses = production_packages(staging, source, lock)
    for path in (shared, node, license_path):
        if path.is_symlink():
            raise LoungeError(4, f"Unexpected link in the signed macOS runtime: {path}")
        if path.is_file():
            name = path.relative_to(staging).as_posix()
            mode = 0o755 if path == node else 0o644
            files[name] = File(inspect_file(path).content, mode)
            licenses[name] = "LicenseRef-Node-Composite"
    description = {
        "architecture": architecture, "nodeVersion": NODE_VERSION, "nodeLibrary": shared.relative_to(staging).as_posix(),
        "nodeSourceSha256": node_source_checksum,
        "charRevision": char_revision, "npmLockSha256": digest(lock.content), "signing": signing,
    }
    return files, licenses, description
