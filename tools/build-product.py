#!/usr/bin/env python3
"""Build an allowlisted Agent Lounge Product directory and optional checked archive."""
from __future__ import annotations

import argparse
import gzip
from io import BytesIO
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lounge.contracts import PRODUCT_GENERATORS, THIRD_PARTY_NOTICES, manifest
from lounge.files import File, digest, inspect_file, payload, write_file
from lounge.layout import DEVELOPMENT_VERSION
from lounge.result import LoungeError
from tools.presets import PACKAGED_SKILLS
from tools.product_runtime import macos_runtime, production_packages


PACKAGED_SKILL_FILES = {
    "skills/upstream/matt/LICENSE",
    "skills/upstream/matt/implement/agents/openai.yaml",
} | {
    f"skills/upstream/matt/{name}/{path}" for name, paths in PACKAGED_SKILLS.items() for path in paths
}
CUCKOO_ASSET = "runtime/assets/cuckoo/cuckoo-idle.rgba.gz"
CUCKOO_LEGACY_ASSETS = {"runtime/assets/cuckoo/char-icon-idle.rgba.gz",
                        "runtime/assets/cuckoo/cream-square-idle.rgba.gz"}
CUCKOO_ASSETS = CUCKOO_LEGACY_ASSETS | {CUCKOO_ASSET}
MODEL_FILES = {
    "runtime/model-protocol.ts", "runtime/lounge-models.ts", "runtime/pi-models.ts",
    "runtime/native-models.ts", "runtime/model-panel.ts",
}
NATIVE_TERMINAL_FILES = {"runtime/native-terminal-panel.ts", "lounge/native_terminal.py"}
WORKSPACE_FILES = {"runtime/task-timeline.ts", "runtime/native-cuckoo.ts"}
PROJECT_ENVIRONMENT_FILES = {"runtime/project-environment-panel.ts"}
EXPERIENCE_FILES = {
    "runtime/approval-panel.ts", "runtime/home-formatters.ts",
    "runtime/home-panel.ts", "runtime/lounge-cli.ts", "runtime/lounge-settings.ts",
    "runtime/review-panel.ts", "runtime/settings-panel.ts", "runtime/slash-commands.ts",
    "runtime/ui-components.ts", "runtime/ui-theme.ts", "runtime/workspace-info-panel.ts",
}
EXPLICIT_FILES = PACKAGED_SKILL_FILES | {
    "LICENSE", "bin/lounge", "templates/AGENTS.md", "templates/CLAUDE.md",
    "capabilities/xlsx/README.md", "capabilities/xlsx/capability.json", "capabilities/xlsx/read.py",
    "templates/knowledge/README.md", "templates/repos/README.md",
    "docs/install.md", "docs/third-party.md", "docs/lounge-cli.md", "docs/v1.0-g1-evidence.md",
    "docs/quickstart.md", "docs/support-matrix.md", "docs/changelog.md", "docs/tui.md",
    "capabilities/pdf-text/README.md", "capabilities/pdf-text/capability.json", "capabilities/pdf-text/extract.mjs",
    "capabilities/docx/README.md", "capabilities/docx/capability.json", "capabilities/docx/document.py",
    "harnesses/pi/pdf-text.ts", "harnesses/pi/preset-tool-scope.ts", "harnesses/pi/reviewer-scope.ts",
    "harnesses/antigravity/plugin.json", "harnesses/antigravity/LICENSE",
    "presets/minimal-coding.json", "presets/daily-coding.json", "presets/reviewer.json",
    "presets/backend.json", "docs/preset-backend.md",
    "presets/frontend.json", "docs/preset-frontend.md",
    "presets/project-manager.json", "docs/preset-project-manager.md",
    "presets/researcher.json", "docs/preset-researcher.md",
    "capabilities/source-register/README.md", "capabilities/source-register/capability.json",
    "tools/presets.py", "tools/preset_bindings.py", "tools/preset_share.py", "tools/preset-recovery.mjs", "tools/reviewer.py",
    "skills/upstream/matt.lock.json", "skills/resources/implement.json", "tools/skill_resources.py",
    "tools/skill_preview.py", "tools/skill_workbench.py", "tools/workbench-pi-probe.ts",
    "docs/task-sessions.md",
    "runtime/package.json", "runtime/package-lock.json",
    "runtime/home-tools.ts", "runtime/daemon-main.ts", "runtime/task-daemon.ts", "runtime/task-model.ts",
    "runtime/adapters/cli-capability-probe.ts",
    "runtime/adapters/capability-registry.ts",
    "runtime/adapters/process-tree.ts",
    "runtime/agent-mailbox.ts",
    "runtime/knowledge-fts.ts",
    "runtime/migrations/task-store-migrations.ts",
    "runtime/context/effective-env.ts",
    "runtime/context/emergence-planning.ts",
    "runtime/context/prompt-builder.ts",
    "skills/local/lounge/lounge-orchestrate/SKILL.md",
    "skills/local/lounge/lounge-handoff/SKILL.md",
    "skills/local/lounge/lounge-advisor/SKILL.md",
    "skills/local/lounge/lounge-committee/SKILL.md",
    "skills/local/lounge/parallel-review/SKILL.md",
    "skills/local/lounge/implement-override/SKILL.md",
    "runtime/task-protocol.ts", "runtime/task-repositories.ts", "runtime/task-rpc.ts", "runtime/task-store.ts", "runtime/task-tui.ts",
    "runtime/dispatch-panel.ts", "runtime/dispatch-pi.ts", "runtime/dispatch-pi-worker.ts", "runtime/dispatch-protocol.ts",
    "runtime/dispatch-pi-history.ts", "runtime/codex/history.ts",
    "runtime/dispatch-sandbox.ts", "runtime/dispatch-service.ts", "runtime/dispatch-store.ts",
    "runtime/terminal-cuckoo.ts", "runtime/assets/cuckoo/char-revision.txt",
    "runtime/assets/cuckoo/Char-LICENSE.txt",
    "runtime/dispatch-worktree.ts", "runtime/dispatch-codex.ts", "runtime/dispatch-handoff.ts",
    "runtime/integration-protocol.ts", "runtime/integration-store.ts", "runtime/integration-git.ts",
    "runtime/integration-service.ts",
    "runtime/delivery-protocol.ts", "runtime/delivery-store.ts", "runtime/delivery-service.ts",
    "runtime/codex/line-reader.ts", "runtime/codex/transport.ts", "runtime/codex/thread.ts",
    "runtime/codex/native-request-panel.ts", "runtime/codex/native-requests.ts", "runtime/codex/native-request-types.ts",
    "runtime/codex/turn.ts", "runtime/codex/types.ts", "runtime/codex/PASEO-LICENSE",
    "runtime/codex/manual-sessions.ts",
    "docs/codex-dispatch.md",
    "runtime/orchestration.ts", "runtime/orchestration-protocol.ts", "runtime/orchestration-tools.ts",
    "runtime/task-tool-capabilities.ts", "runtime/task-tool-executor.ts", "runtime/task-tool-model.ts", "runtime/task-tool-panel.ts", "runtime/task-tool-protocol.ts",
    "runtime/task-tool-service.ts", "runtime/task-tool-store.ts", "skills/local/task-tools/SKILL.md",
}
FIRST_PARTY = "MIT"
THIRD_PARTY_LICENSES = {
    **dict.fromkeys(PACKAGED_SKILL_FILES, "MIT"),
    "harnesses/antigravity/LICENSE": "MIT",
    "runtime/codex/line-reader.ts": "Apache-2.0",
    "runtime/codex/transport.ts": "Apache-2.0",
    "runtime/codex/PASEO-LICENSE": "Apache-2.0",
    "harnesses/antigravity/plugin.json": "MIT",
    **dict.fromkeys(CUCKOO_LEGACY_ASSETS, "MIT"),
    "runtime/assets/cuckoo/Char-LICENSE.txt": "MIT",
}


def included(name: str) -> bool:
    path = PurePosixPath(name)
    return (name in EXPLICIT_FILES or name in MODEL_FILES or name in NATIVE_TERMINAL_FILES or name in WORKSPACE_FILES
            or name in PROJECT_ENVIRONMENT_FILES or name in EXPERIENCE_FILES
            or name in CUCKOO_ASSETS
            or (path.parent.as_posix() == "lounge" and path.suffix == ".py"))


def git(*args: str) -> bytes:
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    return subprocess.check_output(["git", "-C", str(ROOT), *args], env=env)


def product_files(ref: str | None) -> dict[str, File]:
    if ref is None:
        names = EXPLICIT_FILES | MODEL_FILES | NATIVE_TERMINAL_FILES | WORKSPACE_FILES | PROJECT_ENVIRONMENT_FILES | EXPERIENCE_FILES | {CUCKOO_ASSET} | {
            file.relative_to(ROOT).as_posix() for file in (ROOT / "lounge").glob("*.py")
        }
        files = {}
        for name in sorted(names):
            file = inspect_file(ROOT / name)
            if file is None:
                raise LoungeError(4, f"Missing allowed Product file {name}")
            files[name] = File(file.content, 0o755 if name == "bin/lounge" else 0o644)
        return files
    files = {}
    allowed = EXPLICIT_FILES | MODEL_FILES | NATIVE_TERMINAL_FILES | WORKSPACE_FILES | PROJECT_ENVIRONMENT_FILES | EXPERIENCE_FILES | CUCKOO_ASSETS
    for entry in git("ls-tree", "-rz", ref, "--", *sorted(allowed), "lounge").split(b"\0"):
        if not entry:
            continue
        meta, name = entry.decode().split("\t", 1)
        mode, kind, blob = meta.split()
        if not included(name):
            continue
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise LoungeError(4, f"Unexpected Product file type {name}")
        files[name] = File(git("cat-file", "blob", blob), int(mode[-3:], 8))
    if (not EXPLICIT_FILES <= files.keys() or len(files.keys() & CUCKOO_ASSETS) != 1
            or any(files.keys() & group and not group <= files.keys() for group in (MODEL_FILES, NATIVE_TERMINAL_FILES, WORKSPACE_FILES))):
        raise LoungeError(4, "The selected revision is missing allowed Product files")
    return files


def archive_bytes(files: dict[str, File]) -> bytes:
    buffer = BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buffer, mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w") as archive:
            for name, file in sorted(files.items()):
                entry = tarfile.TarInfo(name)
                entry.size = len(file.content)
                entry.mode = file.mode
                archive.addfile(entry, BytesIO(file.content))
    return buffer.getvalue()


def output_path(supplied: Path) -> Path:
    expanded = supplied.expanduser()
    return expanded.parent.resolve() / expanded.name


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--version", default=DEVELOPMENT_VERSION)
    parser.add_argument("--archive", type=Path, help="also write a reproducible tar.gz and a SHA-256 sidecar")
    parser.add_argument("--macos", action="store_true", help="include the signed macOS terminal runtime")
    parser.add_argument("--node-packages", action="store_true", help="include locked production runtime/node_modules for system Node")
    parser.add_argument("--node-source", type=Path, help="pinned Node source configured and built with --shared")
    parser.add_argument("--node-archive", type=Path, help="official Node source archive used for the shared build")
    parser.add_argument("--signing-identity", default="-", help="codesign identity for the native runtime")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--ref", help="build from files in this Git revision")
    source.add_argument("--working-tree", action="store_true", help="build an unpinned development bundle")
    args = parser.parse_args()
    try:
        if args.working_tree and not args.version.endswith("-dev"):
            raise LoungeError(2, "An unpinned bundle requires a development version")
        ref = git("rev-parse", "--verify", "--end-of-options", f"{args.ref}^{{commit}}").decode().strip() if args.ref else None
        files = product_files(ref)
        runtime = None
        runtime_licenses = {}
        if args.macos:
            if sys.platform != "darwin" or args.node_source is None or args.node_archive is None:
                raise LoungeError(2, "--macos requires macOS, --node-source and --node-archive")
            with TemporaryDirectory(prefix="lounge-build-") as temp:
                runtime_files, runtime_licenses, runtime = macos_runtime(
                    Path(temp).resolve(), args.node_source.resolve(),
                    args.node_archive.resolve(), args.signing_identity,
                    files["runtime/package.json"], files["runtime/package-lock.json"],
                    files["runtime/assets/cuckoo/char-revision.txt"],
                )
            files.update(runtime_files)
        elif args.node_packages:
            with TemporaryDirectory(prefix="lounge-npm-") as temp:
                staging = Path(temp).resolve()
                (staging / "runtime").mkdir(parents=True, exist_ok=True)
                runtime_files, runtime_licenses = production_packages(
                    staging, files["runtime/package.json"], files["runtime/package-lock.json"],
                )
            files.update(runtime_files)
        document = manifest({
            "schemaVersion": 1, "version": args.version, "sourceCommit": ref, "platforms": ["darwin"],
            "python": ">=3.11", "entrypoint": "bin/lounge", "verification": ["doctor", "version"],
            "migrationVersion": 1, "generators": PRODUCT_GENERATORS, "thirdPartyNotices": THIRD_PARTY_NOTICES,
            "files": [{"path": name, "kind": "home-template" if name.startswith("templates/") else "product",
                       **file.state(), "license": runtime_licenses.get(name, THIRD_PARTY_LICENSES.get(name, FIRST_PARTY))}
                      for name, file in sorted(files.items())],
            **({"macosRuntime": runtime} if runtime else {}),
        })
        data = payload(document)
        files["product-manifest.json"] = File(data)
        output = output_path(args.output)
        archive = output_path(args.archive) if args.archive else None
        if archive:
            checksum = archive.with_name(f"{archive.name}.sha256")
            if archive.suffixes[-2:] != [".tar", ".gz"] or any(char.isspace() for char in archive.name):
                raise LoungeError(2, "Archive must have a .tar.gz name without whitespace")
            for artifact in (archive, checksum):
                if (artifact == output or output in artifact.parents or artifact.exists() or artifact.is_symlink()):
                    raise LoungeError(4, f"Archive output overlaps the bundle or already exists: {artifact}")
        output.mkdir(parents=True)
        for name, file in sorted(files.items()):
            write_file(output / name, file)
        if archive:
            content = archive_bytes(files)
            write_file(archive, File(content))
            write_file(checksum, File(f"{digest(content)}  {archive.name}\n".encode()))
        print(digest(data))
        return 0
    except (LoungeError, OSError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
