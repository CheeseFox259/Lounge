#!/usr/bin/env python3
"""Build an allowlisted Agent Lounge Product directory."""
from __future__ import annotations

import argparse
from pathlib import Path, PurePosixPath
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lounge.contracts import manifest
from lounge.files import File, digest, inspect_file, payload, write_file
from lounge.layout import DEVELOPMENT_VERSION
from lounge.result import LoungeError


EXPLICIT_FILES = {
    "bin/lounge", "templates/AGENTS.md", "templates/knowledge/README.md",
    "capabilities/pdf-text/README.md", "capabilities/pdf-text/capability.json", "capabilities/pdf-text/extract.mjs",
    "harnesses/pi/pdf-text.ts", "harnesses/pi/preset-tool-scope.ts", "harnesses/pi/reviewer-scope.ts",
    "harnesses/antigravity/plugin.json", "presets/minimal-coding.json", "presets/reviewer.json",
    "skills/upstream/matt.lock.json", "skills/resources/implement.json", "tools/skill_resources.py",
}
FIRST_PARTY = "LicenseRef-Agent-Lounge-Unspecified"


def included(name: str) -> bool:
    path = PurePosixPath(name)
    return name in EXPLICIT_FILES or (path.parent.as_posix() == "lounge" and path.suffix == ".py")


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(ROOT), *args])


def product_files(ref: str | None) -> dict[str, File]:
    if ref is None:
        names = EXPLICIT_FILES | {file.relative_to(ROOT).as_posix() for file in (ROOT / "lounge").glob("*.py")}
        files = {}
        for name in sorted(names):
            file = inspect_file(ROOT / name)
            if file is None:
                raise LoungeError(4, f"Missing allowed Product file {name}")
            files[name] = File(file.content, 0o755 if name == "bin/lounge" else 0o644)
        return files
    files = {}
    for entry in git("ls-tree", "-rz", ref, "--", *sorted(EXPLICIT_FILES), "lounge").split(b"\0"):
        if not entry:
            continue
        meta, name = entry.decode().split("\t", 1)
        mode, kind, blob = meta.split()
        if not included(name):
            continue
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise LoungeError(4, f"Unexpected Product file type {name}")
        files[name] = File(git("cat-file", "blob", blob), int(mode[-3:], 8))
    if not EXPLICIT_FILES <= files.keys():
        raise LoungeError(4, "The selected revision is missing allowed Product files")
    return files


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--version", default=DEVELOPMENT_VERSION)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--ref", help="build from files in this Git revision")
    source.add_argument("--working-tree", action="store_true", help="build an unpinned development bundle")
    args = parser.parse_args()
    try:
        if args.working_tree and not args.version.endswith("-dev"):
            raise LoungeError(2, "An unpinned bundle requires a development version")
        ref = git("rev-parse", "--verify", "--end-of-options", f"{args.ref}^{{commit}}").decode().strip() if args.ref else None
        files = product_files(ref)
        document = manifest({
            "schemaVersion": 1, "version": args.version, "sourceCommit": ref, "platforms": ["darwin"],
            "python": ">=3.11", "entrypoint": "bin/lounge", "verification": ["doctor", "version"],
            "migrationVersion": 1,
            "files": [{"path": name, "kind": "home-template" if name.startswith("templates/") else "product",
                       **file.state(), "license": FIRST_PARTY} for name, file in sorted(files.items())],
        })
        data = payload(document)
        supplied = args.output.expanduser()
        output = supplied.parent.resolve() / supplied.name
        output.mkdir(parents=True)
        for name, file in files.items():
            write_file(output / name, file)
        write_file(output / "product-manifest.json", File(data))
        print(digest(data))
        return 0
    except (LoungeError, OSError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
