from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

from presets import BUILT_INS, definition
from skill_resources import RESOURCE_ERRORS, folder_hash, inspect, load_resource, read_json, relative_path, require

CORE = {
    "ask-matt", "code-review", "codebase-design", "diagnosing-bugs",
    "domain-modeling", "grill-with-docs", "implement-spec", "implement",
    "improve-codebase-architecture", "pr", "prototype", "research", "retro",
    "setup-matt-pocock-skills", "tdd", "to-spec", "to-tickets", "triage",
    "wayfinder", "wizard", "grill-me", "grilling", "handoff", "teach",
    "to-questionnaire", "wait-what", "writing-for-agents",
}
EXTRAS = {"migrate-to-shoehorn", "setup-pre-commit", "setup-ts-deep-modules"}
LOCAL_RETAINED = {"resolving-merge-conflicts"}
PROJECT_STATUSES = {"active", "maintenance", "paused", "archived"}


def canonical(value: str) -> Path:
    return Path(value).expanduser().resolve()


def git_checkout(path: Path) -> tuple[Path, Path | None] | None:
    result = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir", "--git-common-dir"],
        capture_output=True,
        timeout=10,
    )
    if result.returncode != 0:
        return None
    root, directory, common = (Path(value).resolve() for value in os.fsdecode(result.stdout).rstrip("\n").split("\n"))
    return root, common if directory != common else None


def worktree_description(path: Path, common: Path) -> str:
    identity = f"main checkout unavailable (Git common directory {common})"
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "worktree", "list", "--porcelain", "-z"],
            capture_output=True,
            timeout=10,
        )
        if result.returncode != 0:
            return identity
        main, *linked = os.fsdecode(result.stdout).split("\0\0")
        location, *fields = main.split("\0")
        if location.startswith("worktree "):
            main_path = Path(location.removeprefix("worktree ")).resolve()
            if main_path.is_dir():
                if "bare" in fields:
                    identity = f"bare main project {main_path}"
                elif main_path != common:
                    identity = f"main project {main_path}"
        for record in linked:
            location, *fields = record.split("\0")
            if not location.startswith("worktree ") or Path(location.removeprefix("worktree ")).resolve() != path:
                continue
            for field in fields:
                if field.startswith("branch refs/heads/"):
                    return f"{identity} (branch {field.removeprefix('branch refs/heads/')})"
                if field == "detached":
                    return f"{identity} (detached HEAD)"
            break
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        pass
    return identity


def check_preset_and_capability_resources(root: Path, errors: list[str]) -> None:
    for name, source in BUILT_INS.items():
        try:
            preset = definition(read_json(relative_path(root, f"presets/{source.name}")))
            require(preset["id"] == f"agent-lounge/{name}", "unexpected built-in Preset identity")
        except RESOURCE_ERRORS as error:
            errors.append(f"built-in Preset {name}: {error}")
    for resource in ("capabilities/pdf-text/README.md", "capabilities/pdf-text/extract.mjs", "harnesses/pi/pdf-text.ts"):
        try:
            require(relative_path(root, resource).is_file(), f"missing Capability resource: {resource}")
        except RESOURCE_ERRORS as error:
            errors.append(str(error))


def main() -> int:
    root = Path(sys.argv[1]).resolve()
    if len(sys.argv) > 2:
        return inspect(root, sys.argv[2:])
    errors: list[str] = []

    workspace_file = root / "repos/workspaces.txt"
    workspaces = [canonical(line) for line in workspace_file.read_text().splitlines() if line and not line.startswith("#")]
    workspace_set = set(workspaces)
    if len(workspaces) != len(workspace_set):
        errors.append("repos/workspaces.txt contains duplicate paths")

    forbidden = {Path("/"), root, Path.home().resolve(), (Path.home() / "Codefield").resolve()}
    for path in sorted(workspace_set):
        if path in forbidden:
            errors.append(f"broad directory grant is not allowed: {path}")
        if not path.is_dir():
            errors.append(f"workspace does not exist: {path}")

    indexed: set[Path] = set()
    legacy_indexed: set[Path] = set()
    for index in (root / "repos").glob("*.md"):
        for section in re.split(r"(?=^## )", index.read_text(), flags=re.MULTILINE):
            lines = section.splitlines()
            paths = [
                canonical(line.split("`")[1])
                for line in lines
                if line.startswith("- 路径：`") and line.endswith("`")
            ]
            indexed.update(paths)
            if not any(line.startswith("- 登记 ID：") for line in lines):
                legacy_indexed.update(paths)
            statuses = [line for line in lines if line.startswith("- 状态：")]
            if not statuses:
                continue
            location = f"{index.relative_to(root)} ({lines[0].removeprefix('## ')})"
            if len(paths) != 1 or len(statuses) != 1:
                errors.append(f"project status requires one pointer and one status field: {location}")
                continue
            status = re.fullmatch(r"- 状态：\s*`([^`]+)`\s*", statuses[0])
            if status is None or status[1] not in PROJECT_STATUSES:
                errors.append(f"invalid project status in {location}: {statuses[0]}")

    for path in sorted(legacy_indexed - workspace_set):
        errors.append(f"indexed project is missing from directory grants: {path}")
    support = {canonical("~/Codefield/Consummate_Codex"), canonical("~/Codefield/worktrees")}
    for path in sorted(workspace_set - indexed - support):
        errors.append(f"granted directory has no project pointer: {path}")

    worktrees: list[str] = []
    for path in sorted(indexed):
        if not path.is_dir():
            errors.append(f"indexed project does not exist: {path}")
            continue
        checkout = git_checkout(path)
        if checkout is not None:
            actual_root, common = checkout
            if actual_root != path:
                errors.append(f"pointer should use the Git root {actual_root}: {path}")
            elif common is not None:
                worktrees.append(f"linked worktree {path} -> {worktree_description(path, common)}")
            continue
        for child in path.iterdir():
            if child.is_dir() and (child / ".git").exists() and child.resolve() not in indexed:
                errors.append(f"nested Git repository is not indexed: {child}")

    configured = {}
    try:
        claude = json.loads((root / ".claude/settings.json").read_text())
        configured["Claude"] = {canonical(p) for p in claude["permissions"]["additionalDirectories"]}
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        errors.append(f"Claude settings are invalid: {error}")
    try:
        codex = tomllib.loads((root / ".codex/config.toml").read_text())
        configured["Codex"] = {canonical(p) for p in codex["sandbox_workspace_write"]["writable_roots"]}
        if codex.get("sandbox_mode") != "workspace-write":
            errors.append("Codex must retain workspace-write sandbox mode")
    except (KeyError, TypeError, tomllib.TOMLDecodeError) as error:
        errors.append(f"Codex settings are invalid: {error}")
    try:
        kimi = tomllib.loads((root / ".kimi-code/local.toml").read_text())
        configured["Kimi"] = {canonical(p) for p in kimi["workspace"]["additional_dir"]}
    except (KeyError, TypeError, tomllib.TOMLDecodeError) as error:
        errors.append(f"Kimi settings are invalid: {error}")
    for agent, paths in configured.items():
        if paths != workspace_set:
            missing = sorted(str(p) for p in workspace_set - paths)
            extra = sorted(str(p) for p in paths - workspace_set)
            errors.append(f"{agent} directory grants differ from workspaces; missing={missing}, extra={extra}")

    try:
        lock = read_json(relative_path(root, "skills/upstream/matt.lock.json"))
        if lock.get("source") != "mattpocock/skills":
            errors.append("unexpected skill upstream source")
        if not re.fullmatch(r"[0-9a-f]{40}", lock.get("ref", "")):
            errors.append("skill upstream ref must be a full commit SHA")
        if set(lock.get("core", [])) != CORE:
            errors.append("stable skill core differs from the approved 27-skill set")
        if set(lock.get("extras", [])) != EXTRAS:
            errors.append("upstream extras differ from the approved set")
        if set(lock.get("localRetained", [])) != LOCAL_RETAINED:
            errors.append("local retained skills differ from the approved set")
        if set(lock.get("skills", {})) != CORE | EXTRAS:
            errors.append("skill lock entries differ from core plus extras")
        for name in sorted(CORE | EXTRAS):
            try:
                skill = relative_path(root, f"skills/upstream/matt/{name}")
                if skill.resolve() != skill or not (skill / "SKILL.md").is_file():
                    raise ValueError("missing or redirected upstream skill")
                actual = folder_hash(skill)
            except (ValueError, OSError, RuntimeError) as error:
                errors.append(f"upstream skill {name}: {error}")
                continue
            expected = lock.get("skills", {}).get(name, {}).get("sha256")
            if actual != expected:
                errors.append(f"upstream skill hash differs from lock: {name}")
        try:
            load_resource(root, lock)
        except RESOURCE_ERRORS as error:
            errors.append(f"skill resource health: {error}")
    except (KeyError, TypeError, ValueError, OSError, RuntimeError) as error:
        errors.append(f"skill lock is invalid: {error}")

    check_preset_and_capability_resources(root, errors)

    links = root / ".agents/skills"
    expected_skills = CORE | EXTRAS | LOCAL_RETAINED
    actual_skills = {path.name for path in links.iterdir()} if links.is_dir() else set()
    if actual_skills != expected_skills:
        errors.append("combined skill links differ from upstream plus local skills")
    for name in sorted(expected_skills):
        link = links / name
        if not link.is_symlink() or not (link / "SKILL.md").is_file():
            errors.append(f"invalid combined skill link: {name}")
            continue
        if root / "skills" not in link.resolve().parents:
            errors.append(f"skill link escapes the shared skill roots: {name}")
        if not (root / ".claude/skills" / name / "SKILL.md").is_file():
            errors.append(f"Claude cannot discover combined skill: {name}")

    plugin = root / ".agents/plugins/agent-lounge"
    if plugin.resolve() != root / "harnesses/antigravity":
        errors.append("workspace Antigravity plugin does not point at its harness")
    public_skills = root / "harnesses/antigravity/skills"
    if not public_skills.is_symlink() or public_skills.resolve() != root / "skills/upstream/matt":
        errors.append("Antigravity must reference rather than own public skills")
    try:
        json.loads((plugin / "plugin.json").read_text())
    except json.JSONDecodeError as error:
        errors.append(f"Antigravity plugin manifest is invalid: {error}")

    shared_knowledge_path = "docs/retro-ownership.md"
    agent_guide = root / "AGENTS.md"
    navigation_links = re.findall(
        r"^- +\[[^\]\n]+\]\(([^)\n]+)\)",
        agent_guide.read_text() if agent_guide.is_file() else "",
        re.MULTILINE,
    )
    if navigation_links.count(shared_knowledge_path) != 1:
        errors.append(f"AGENTS.md must link once to {shared_knowledge_path}")
    guide_path = root / shared_knowledge_path
    resolved_guide = guide_path.resolve()
    if resolved_guide != guide_path:
        errors.append(
            f"shared knowledge guide must live at {shared_knowledge_path}; "
            f"resolves to {resolved_guide}"
        )

    for relative in ("README.md", "skills/README.md", shared_knowledge_path):
        if not (root / relative).is_file():
            errors.append(f"missing rebuild or ownership documentation: {relative}")

    if errors:
        for error in errors:
            print(f"FAIL: {error}", file=sys.stderr)
        return 1
    print(f"OK: {len(indexed)} project pointers and {len(workspace_set)} scoped directories")
    for worktree in worktrees:
        print(f"INFO: {worktree}")
    print(f"OK: {len(CORE)} core, {len(EXTRAS)} extra, and {len(LOCAL_RETAINED)} local skill")
    print("OK: built-in Preset definitions and Capability resources")
    print("OK: directory grants, nested Git discovery, links, hashes, resource ownership, and documentation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
