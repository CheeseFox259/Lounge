from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import os
from pathlib import Path
import re
import subprocess
import tomllib

from .changes import Change, Operations, file_record
from .contracts import identifier
from .files import File, checked_path, digest, digest_file, directory_identity, inspect_file, json_object, payload, relative
from .layout import Layout, path_key
from .result import LoungeError, Result


PROJECT_FIELDS = {"id": "登记 ID", "path": "路径", "lifecycle": "状态", "guidance": "指导入口"}
PROJECT_STATES = {"active", "maintenance", "paused", "archived"}
HOME_NATIVE_GRANTS = {
    ".claude/settings.json": ("permissions", "additionalDirectories"),
    ".claude/settings.local.json": ("permissions", "additionalDirectories"),
    ".codex/config.toml": ("sandbox_workspace_write", "writable_roots"),
    ".kimi-code/local.toml": ("workspace", "additional_dir"),
}


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    path: str
    category: str
    lifecycle: str | None
    guidance: str | None


@dataclass
class Section:
    project: Project
    lines: list[str]

    def render(self, replacement: Project) -> str:
        other = [line for line in self.lines[1:] if not any(
            line.startswith(f"- {label}：") for label in PROJECT_FIELDS.values()
        )]
        return "\n".join([f"## {replacement.name}", "",
                          *(f"- {label}：`{getattr(replacement, field)}`"
                            for field, label in PROJECT_FIELDS.items() if getattr(replacement, field) is not None),
                          *other]).rstrip() + "\n\n"


@dataclass
class Index:
    before: File | None
    header: str
    sections: list[tuple[str, Section | None]]

    @classmethod
    def read(cls, home: Path, category: str) -> Index:
        file = inspect_file(checked_path(home, f"repos/{category}.md"))
        if file is None:
            return cls(None, f"# {category}\n\n", [])
        header, *blocks = re.split(r"(?=^## )", file.content.decode(), flags=re.MULTILINE)
        parsed: list[tuple[str, Section | None]] = []
        for block in blocks:
            title, *body = block.splitlines()
            name = title.removeprefix("## ").strip()
            values: dict[str, str] = {}
            for field, label in PROJECT_FIELDS.items():
                lines = [line for line in body if line.startswith(f"- {label}：")]
                if not lines:
                    continue
                match = re.fullmatch(r"- .+?：\s*`([^`]+)`\s*", lines[0])
                if len(lines) != 1 or not match:
                    raise LoungeError(4, f"Invalid {label} in project section {name}")
                values[field] = match[1]
            if "path" not in values:
                parsed.append((block, None))
                continue
            legacy = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
            identity = identifier(values.get("id") or legacy or digest(name.encode())[:16], code=4)
            path = Path(values["path"]).expanduser()
            if not path.is_absolute() or (values.get("lifecycle") and values["lifecycle"] not in PROJECT_STATES):
                raise LoungeError(4, f"Invalid location or lifecycle for project {identity}")
            if "guidance" in values:
                relative(values["guidance"])
            project = Project(identity, name, str(path.resolve()), category,
                              values.get("lifecycle"), values.get("guidance"))
            parsed.append((block, Section(project, [title, *body])))
        return cls(file, header, parsed)

    def change(self, category: str) -> Change:
        content = (self.header + "".join(block for block, _ in self.sections)).encode()
        return Change("home", f"repos/{category}.md", self.before,
                      File(content, self.before.mode if self.before else 0o644))


def indexes(home: Path) -> dict[str, Index]:
    root = checked_path(home, "repos")
    if root.exists() and not root.is_dir():
        raise LoungeError(4, "The Home project index must be a directory")
    result = {path.stem: Index.read(home, path.stem) for path in sorted(root.glob("*.md"))}
    sections = [section.project for index in result.values() for _, section in index.sections if section]
    for label, values in (
        ("identity", [project.id.casefold() for project in sections]),
        ("path", [path_key(Path(project.path)) for project in sections]),
        ("name", [project.name.casefold() for project in sections]),
    ):
        if len(set(values)) != len(values):
            raise LoungeError(4, f"Duplicate registered project {label}")
    return result


def projects(catalog: dict[str, Index]) -> list[Project]:
    return [section.project for index in catalog.values() for _, section in index.sections if section]


def find(catalog: dict[str, Index], text: str, *, by_id: bool = False) -> Project:
    requested = Path(text)
    location = path_key(requested.resolve()) if requested.is_absolute() else None
    key = text.casefold()
    matching = [project for project in projects(catalog) if key == project.id.casefold()
                or (not by_id and (key == project.name.casefold() or location == path_key(Path(project.path))))]
    if len(matching) != 1:
        raise LoungeError(4 if matching else 3, f"Project must resolve to a unique registration: {text!r}")
    return matching[0]


def git_checkout(path: Path) -> tuple[Path, Path | None] | None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    result = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir", "--git-common-dir"],
        capture_output=True, timeout=10, env=env,
    )
    if result.returncode != 0:
        return None
    root, directory, common = (Path(value).resolve() for value in os.fsdecode(result.stdout).rstrip("\n").split("\n"))
    return root, common if directory != common else None


def describe(project: Project) -> dict:
    path = Path(project.path)
    description = asdict(project)
    if not path.is_dir():
        return {**description, "kind": "missing", "gitRoot": None, "worktree": None}
    checkout = git_checkout(path)
    if checkout is not None:
        root, common = checkout
        kind = "nested-directory" if path_key(root) != path_key(path) else "worktree" if common is not None else "git"
        return {**description, "kind": kind, "gitRoot": str(root),
                "worktree": None if common is None else {"path": str(root), "commonGitDirectory": str(common)}}
    nested = sorted(str(child.resolve()) for child in path.iterdir()
                    if child.is_dir() and not child.is_symlink() and (child / ".git").exists())
    return {**description, "kind": "container" if nested else "directory", "gitRoot": None, "worktree": None,
            "nestedGitRoots": nested}


def home_operations(layout: Layout) -> Operations:
    return Operations(layout.state, f"home:{layout.home}", {"home": layout.home, "local-state": layout.state})


def projection_path(layout: Layout, project_id: str) -> str:
    return f"projects/{digest(str(layout.home).encode())}/{project_id}.json"


def projection_file(project: Project) -> File:
    return File(payload({"schemaVersion": 1, "project": asdict(project)}), 0o600)


def projection_status(layout: Layout, project: Project) -> dict:
    target = checked_path(layout.state, projection_path(layout, project.id))
    observed = inspect_file(target)
    state = "catalog-only" if observed is None else "current" if observed == projection_file(project) else "drift"
    return {"path": str(target), "state": state}


def projection_condition(layout: Layout, project: Project) -> dict:
    path = projection_path(layout, project.id)
    target = checked_path(layout.state, path)
    observed = inspect_file(target)
    if observed is not None and observed != projection_file(project):
        raise LoungeError(4, f"Managed project projection differs from the Home registration: {target}",
                          actions=(f"Review a new plan with lounge project update {project.id}",))
    return {"kind": "file", "owner": "local-state", "path": path, "expected": file_record(observed)}


def legacy_workspace(layout: Layout) -> tuple[File | None, set[Path]]:
    file = inspect_file(checked_path(layout.home, "repos/workspaces.txt"))
    if file is None:
        return None, set()
    paths = {path_key((layout.home / Path(line).expanduser()).resolve()) for raw in file.content.decode().splitlines()
             if (line := raw.strip()) and not line.startswith("#")}
    return file, paths


def legacy_grant_references(layout: Layout, project: Project) -> tuple[list[dict], list[str]]:
    workspace, paths = legacy_workspace(layout)
    snapshots = {"repos/workspaces.txt": workspace}
    location = path_key(Path(project.path))
    references = ["repos/workspaces.txt"] if location in paths else []
    for name, (section, key) in HOME_NATIVE_GRANTS.items():
        file = inspect_file(checked_path(layout.home, name))
        snapshots[name] = file
        if file is None:
            continue
        try:
            document = json_object(file.content) if name.endswith(".json") else tomllib.loads(file.content.decode())
            values = document.get(section, {}).get(key, [])
            if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
                raise ValueError("Expected a list of directory paths")
            paths = {path_key((layout.home / Path(value).expanduser()).resolve()) for value in values}
        except (AttributeError, ValueError) as error:
            raise LoungeError(4, f"Cannot read the native directory list in {name}") from error
        if location in paths:
            references.append(name)
    conditions = [{"kind": "file", "owner": "home", "path": name, "expected": file_record(file)}
                  for name, file in snapshots.items()]
    return conditions, references


def catalog_precondition(catalog: dict[str, Index], changes: list[Change]) -> dict:
    omitted = {Path(change.name).name for change in changes if change.owner == "home"}
    expected = {f"{name}.md": file_record(index.before) for name, index in catalog.items()
                if f"{name}.md" not in omitted}
    return {"kind": "markdown-index", "owner": "home", "path": "repos",
            "omit": sorted(omitted), "expected": expected}


def safe_project(layout: Layout, project: Project) -> dict:
    path = Path(project.path)
    broad = {Path("/"), Path.home().resolve(), (Path.home() / "Codefield").resolve(), layout.home}
    if path_key(path) in {path_key(area) for area in broad} or path_key(path) in path_key(layout.home).parents:
        raise LoungeError(4, f"Path is too broad or is the Home: {path}")
    facts = describe(project)
    if facts["kind"] == "missing":
        raise LoungeError(3, f"Project directory is missing: {path}")
    if facts["kind"] == "nested-directory":
        raise LoungeError(4, f"Register the actual Git root {facts['gitRoot']}")
    if project.guidance is not None and inspect_file(checked_path(path, project.guidance)) is None:
        raise LoungeError(3, f"Project guidance does not exist: {path / project.guidance}")
    return facts


def plan_project_edit(layout: Layout, command: str, identity: str, *, path: Path | None, name: str | None,
                      category: str | None, lifecycle: str | None, guidance: str | None):
    """Build Home index and Local State projection changes plus preconditions for a project edit."""
    catalog = indexes(layout.home)
    original = find(catalog, identity) if command != "add" else None
    changes = []
    if command != "remove":
        if original is None and path is None:
            raise LoungeError(2, "project add requires --path")
        if original is None:
            project = Project(identifier(identity), name or identity, str(path), category or "projects",
                              lifecycle, guidance)
        else:
            new_path = str(path) if path and path_key(path) != path_key(Path(original.path)) else original.path
            project = replace(original, path=new_path, name=name or original.name,
                              category=category or original.category, lifecycle=lifecycle or original.lifecycle,
                              guidance=guidance or original.guidance)
        identifier(project.category)
        if any(char in project.name + project.path for char in ("`", "\n", "\r")):
            raise LoungeError(2, "Project name and path must fit on one Markdown line")
        safe_project(layout, project)
        location = path_key(Path(project.path))
        for existing in projects(catalog):
            if existing != original and (
                existing.id.casefold() == project.id.casefold() or location == path_key(Path(existing.path))
                or existing.name.casefold() == project.name.casefold()
            ):
                raise LoungeError(4, f"Project identity, path, or name duplicates {existing.id}")
    else:
        project = None
    section = Section(project, []) if project else None
    before_index = catalog[original.category] if original else None
    same_category = bool(project and original and project.category == original.category)
    conditions = []
    if before_index is not None and original is not None:
        changes_location = project is None or project.path != original.path
        if changes_location:
            legacy_conditions, legacy_references = legacy_grant_references(layout, original)
            if legacy_references:
                raise LoungeError(3, "A legacy workspace grant still points to this project",
                                  actions=tuple(f"Revoke the directory grant in {name} before removing or moving the registration."
                                                for name in legacy_references))
            conditions.extend(legacy_conditions)
        for position, (_, current) in enumerate(before_index.sections):
            if current is not None and current.project == original:
                if same_category and project is not None:
                    before_index.sections[position] = (current.render(project), Section(project, current.lines))
                else:
                    before_index.sections.pop(position)
                    if project is not None:
                        section = Section(project, current.lines)
                break
        changes.append(before_index.change(original.category))
        if changes_location:
            from .access import device_removals
            changes.extend(device_removals(layout, original))
    if project and section is not None and not same_category:
        index = catalog.get(project.category) or Index.read(layout.home, project.category)
        if not index.sections:
            index.header = index.header.rstrip() + "\n\n"
        elif not index.sections[-1][0].endswith("\n\n"):
            block, previous = index.sections[-1]
            index.sections[-1] = (block.rstrip() + "\n\n", previous)
        index.sections.append((section.render(project), section))
        changes.append(index.change(project.category))
    registered = project or original
    projection = projection_path(layout, registered.id)
    target = checked_path(layout.state, projection)
    before = inspect_file(target)
    after = projection_file(project) if project is not None else None
    changes.append(Change("local-state", projection, before, after))
    if before == after:
        conditions.append({"kind": "file", "owner": "local-state", "path": projection, "expected": file_record(before)})
    if project is not None:
        root = Path(project.path)
        location = directory_identity(root)
        if location is None:
            raise LoungeError(3, f"Project directory is missing: {root}")
        conditions.append({"kind": "project-directory", "owner": "project", "path": project.path, "expected": location})
        if project.guidance is not None:
            guide = checked_path(root, project.guidance)
            guidance_state = digest_file(guide)
            if guidance_state is None:
                raise LoungeError(3, f"Project guidance does not exist: {guide}")
            conditions.append({"kind": "absolute-file", "path": str(guide), "expected": guidance_state})
    conditions.append(catalog_precondition(catalog, changes))
    return changes, conditions, target, project or original


def edit(layout: Layout, command: str, identity: str, *, path: Path | None, name: str | None,
         category: str | None, lifecycle: str | None, guidance: str | None, dry_run: bool,
         approved: str | None) -> Result:
    operations = home_operations(layout)
    if path is not None:
        path = path.expanduser().resolve()
    intent = {"command": f"project {command}", "project": identity, "path": str(path) if path else None,
              "name": name, "category": category, "lifecycle": lifecycle, "guidance": guidance}
    if approved:
        result = operations.apply(intent, approved)
        if result.code == 0:
            plan, _ = operations.saved_plan(approved)
            verified = [step["target"] for step in plan["steps"] if step["owner"] == "local-state"
                        and step["path"].startswith("projects/")]
            if verified:
                result.facts["managedProjectProjection"] = {"path": verified[0],
                                                            "state": "removed" if command == "remove" else "current"}
            result.unknowns += ("independentNativeProjectDiscovery",)
        return result
    changes, conditions, target, _ = plan_project_edit(
        layout, command, identity, path=path, name=name, category=category, lifecycle=lifecycle, guidance=guidance,
    )
    result = operations.preview(intent, changes, dry_run=dry_run, preconditions=conditions)
    result.facts["managedProjectProjection"] = {"path": str(target), "state": "planned"}
    result.unknowns += ("independentNativeProjectDiscovery",)
    return result
