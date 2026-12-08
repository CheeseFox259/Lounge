from __future__ import annotations

import os
from pathlib import Path
import re

from .files import File, checked_path, digest, inspect_file, private_directory, write_file
from .layout import Layout, guard_native, overlapping_paths, path_key
from . import projects, settings
from .result import LoungeError, Result


SKIP_SCAN_DIRS = {".git", "node_modules", "__pycache__", "build", "dist", ".venv", "venv"}


def _template_bytes(layout: Layout, name: str, fallback: str) -> bytes:
    source = inspect_file(checked_path(layout.product, f"templates/{name}"))
    return source.content if source is not None else fallback.encode("utf-8")


def home_status(layout: Layout) -> dict:
    """Inspect Home Repo readiness without creating files."""
    home = layout.home
    exists = home.is_dir()
    agents_file = exists and (home / "AGENTS.md").is_file()
    repos_dir = exists and (home / "repos").is_dir()
    knowledge_dir = exists and (home / "knowledge").is_dir()
    has_git = exists and (home / ".git").exists()
    registered = projects.projects(projects.indexes(home)) if exists else []
    return {
        "home": str(home),
        "exists": exists,
        "hasAgentsMd": agents_file,
        "hasRepos": repos_dir,
        "hasKnowledge": knowledge_dir,
        "hasGit": has_git,
        "initialized": bool(exists and agents_file and repos_dir),
        "projectCount": len(registered),
    }


def init_home_repo(layout: Layout, *, bind_home: Path | None = None) -> Result:
    """Initialize a clean Home Repo structure (creating only missing files) and optionally bind it."""
    target = bind_home.expanduser().resolve() if bind_home is not None else layout.home
    guard_native(target)
    for reserved in (layout.state, layout.data / "products", layout.cache):
        if overlapping_paths(target, reserved):
            raise LoungeError(3, f"Home 目录不能与系统状态或产物目录重叠: {reserved}")
    target.mkdir(parents=True, exist_ok=True)
    for directory in ("repos", "knowledge"):
        (target / directory).mkdir(exist_ok=True)
    defaults = (
        ("AGENTS.md", "# Agent Lounge\n\nUse `repos/` to locate registered projects and `knowledge/` for shared notes.\n"),
        ("repos/README.md", "# Project register\n\nRegister project directories and guidance entries under `repos/`.\n"),
        ("repos/projects.md", "# Projects\n\n"),
        ("knowledge/README.md", "# Shared Knowledge\n\nStore cross-project technical notes and conventions here.\n"),
    )
    created: list[str] = []
    for rel, fallback in defaults:
        path = checked_path(target, rel)
        if inspect_file(path) is None:
            write_file(path, File(_template_bytes(layout, rel, fallback) if rel != "repos/projects.md" and rel != "knowledge/README.md" else fallback.encode("utf-8"), 0o644))
            created.append(rel)
    if bind_home is not None:
        settings.save_settings(layout.state, {"homePath": str(target)})
    effective = Layout(target, layout.state, layout.data, layout.cache, layout.product, layout.source)
    return Result({"status": home_status(effective), "created": created})


def _slug_for(name: str, used_ids: set[str], target: Path) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or f"proj-{digest(str(target).encode())[:8]}"
    if base.casefold() not in used_ids:
        return base
    suffix = 2
    while f"{base}-{suffix}".casefold() in used_ids:
        suffix += 1
    return f"{base}-{suffix}"


def _candidate_git_dirs(root: Path, depth: int = 0) -> list[Path]:
    if depth > 2 or root.is_symlink() or not root.is_dir():
        return []
    if (root / ".git").exists():
        return [root]
    found: list[Path] = []
    try:
        entries = sorted(os.scandir(root), key=lambda entry: entry.name.casefold())
    except OSError:
        return []
    for entry in entries:
        if entry.name.startswith(".") or entry.name in SKIP_SCAN_DIRS or entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
            continue
        found.extend(_candidate_git_dirs(Path(entry.path), depth + 1))
    return found


def scan_projects(layout: Layout, directory: Path) -> Result:
    """Find unregistered Git project candidates under directory without mutating Home."""
    root = directory.expanduser().resolve()
    if not root.is_dir():
        raise LoungeError(3, f"扫描目录不存在: {root}")
    existing = projects.projects(projects.indexes(layout.home)) if layout.home.is_dir() else []
    used_paths = {path_key(Path(item.path)) for item in existing}
    used_ids = {item.id.casefold() for item in existing}
    used_names = {item.name.casefold() for item in existing}
    candidates: list[dict] = []
    for candidate_path in _candidate_git_dirs(root):
        resolved = candidate_path.resolve()
        if path_key(resolved) in used_paths:
            continue
        name = resolved.name
        if name.casefold() in used_names:
            name = f"{resolved.parent.name}-{resolved.name}"
        identity = _slug_for(name, used_ids, resolved)
        guidance = "AGENTS.md" if (resolved / "AGENTS.md").is_file() else None
        probe = projects.Project(identity, name, str(resolved), "projects", "active", guidance)
        try:
            projects.safe_project(layout, probe)
        except LoungeError:
            continue
        used_paths.add(path_key(resolved))
        used_ids.add(identity.casefold())
        used_names.add(name.casefold())
        candidates.append({"id": identity, "name": name, "path": str(resolved), "guidance": guidance})
    return Result({"directory": str(root), "candidates": candidates})


def direct_project_edit(
    layout: Layout,
    action: str,
    identity: str,
    *,
    path: Path | None = None,
    name: str | None = None,
    category: str | None = None,
    lifecycle: str | None = None,
    guidance: str | None = None,
) -> Result:
    """Apply project pointer registration/update/removal through the Operations Change Plan & journal."""
    if action not in {"add", "update", "remove"}:
        raise LoungeError(2, f"Unsupported project edit action: {action}")
    resolved = path.expanduser().resolve() if path is not None else None
    if action in {"add", "update"} and not home_status(layout)["initialized"]:
        init_home_repo(layout)
    operations = projects.home_operations(layout)
    private_directory(layout.state, create=True)
    operations.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    changes, conditions, target, project = projects.plan_project_edit(
        layout, action, identity, path=resolved, name=name,
        category=category, lifecycle=lifecycle, guidance=guidance,
    )
    intent = {
        "command": f"project {action}",
        "project": identity,
        "path": str(resolved) if resolved is not None else None,
        "name": name,
        "category": category,
        "lifecycle": lifecycle,
        "guidance": guidance,
    }
    preview = operations.preview(intent, changes, dry_run=False, preconditions=conditions, approve_empty=True)
    plan = preview.facts["plan"]
    applied = operations.apply(intent, plan["digest"])
    if applied.code != 0:
        message = applied.diagnostics[0] if applied.diagnostics else f"Failed to apply project {action}"
        raise LoungeError(applied.code, message, actions=applied.next_actions)
    return Result({
        "action": action,
        "plan": plan,
        "operation": applied.facts["operation"],
        "project": projects.describe(project) if action != "remove" else {"id": project.id, "removed": True},
        "managedProjectProjection": {"path": str(target), "state": "removed" if action == "remove" else "current"},
    })
