from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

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


def canonical(value: str) -> Path:
    return Path(value).expanduser().resolve()


def folder_hash(path: Path) -> str:
    digest = hashlib.sha256()
    files = sorted((p for p in path.rglob("*") if p.is_file()), key=lambda p: str(p.relative_to(path)))
    for file in files:
        digest.update(str(file.relative_to(path)).encode())
        digest.update(file.read_bytes())
    return digest.hexdigest()


def git_root(path: Path) -> Path | None:
    result = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    return Path(result.stdout.strip()).resolve() if result.returncode == 0 else None


def main() -> int:
    root = Path(sys.argv[1]).resolve()
    errors: list[str] = []

    workspace_file = root / "repos/workspaces.txt"
    workspaces = [canonical(line) for line in workspace_file.read_text().splitlines() if line and not line.startswith("#")]
    workspace_set = set(workspaces)
    if len(workspaces) != len(workspace_set):
        errors.append("repos/workspaces.txt contains duplicate paths")

    forbidden = {Path("/"), Path.home(), (Path.home() / "Codefield").resolve()}
    for path in sorted(workspace_set):
        if path in forbidden:
            errors.append(f"broad directory grant is not allowed: {path}")
        if not path.is_dir():
            errors.append(f"workspace does not exist: {path}")

    indexed: set[Path] = set()
    for index in (root / "repos").glob("*.md"):
        for line in index.read_text().splitlines():
            if line.startswith("- 路径：`") and line.endswith("`"):
                indexed.add(canonical(line.split("`")[1]))

    for path in sorted(indexed - workspace_set):
        errors.append(f"indexed project is missing from directory grants: {path}")
    support = {canonical("~/Codefield/Consummate_Codex"), canonical("~/Codefield/worktrees")}
    for path in sorted(workspace_set - indexed - support):
        errors.append(f"granted directory has no project pointer: {path}")

    for path in sorted(indexed):
        if not path.is_dir():
            errors.append(f"indexed project does not exist: {path}")
            continue
        actual_root = git_root(path)
        if actual_root is not None:
            if actual_root != path:
                errors.append(f"pointer should use the Git root {actual_root}: {path}")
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

    lock_path = root / "skills/upstream/matt.lock.json"
    try:
        lock = json.loads(lock_path.read_text())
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
            skill = root / "skills/upstream/matt" / name
            if not (skill / "SKILL.md").is_file():
                errors.append(f"missing upstream skill: {name}")
                continue
            actual = folder_hash(skill)
            expected = lock.get("skills", {}).get(name, {}).get("sha256")
            if actual != expected:
                errors.append(f"upstream skill hash differs from lock: {name}")
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        errors.append(f"skill lock is invalid: {error}")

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

    for relative in ("README.md", "skills/README.md", "docs/retro-ownership.md"):
        if not (root / relative).is_file():
            errors.append(f"missing rebuild or ownership documentation: {relative}")

    if errors:
        for error in errors:
            print(f"FAIL: {error}", file=sys.stderr)
        return 1
    print(f"OK: {len(indexed)} project pointers and {len(workspace_set)} scoped directories")
    print(f"OK: {len(CORE)} core, {len(EXTRAS)} extra, and {len(LOCAL_RETAINED)} local skill")
    print("OK: directory grants, nested Git discovery, links, hashes, and documentation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
