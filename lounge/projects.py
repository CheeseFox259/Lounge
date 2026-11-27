from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import os
from pathlib import Path
import re
import subprocess
import tomllib

from .changes import Change, Operations, file_record
from .contracts import identifier
from .files import File, checked_path, digest, inspect_file, json_object, relative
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


def find(catalog: dict[str, Index], text: str) -> Project:
    requested = Path(text)
    location = path_key(requested.resolve()) if requested.is_absolute() else None
    matching = [project for project in projects(catalog) if text.casefold() in
                {project.id.casefold(), project.name.casefold()} or location == path_key(Path(project.path))]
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


def edit(layout: Layout, command: str, identity: str, *, path: Path | None, name: str | None,
         category: str | None, lifecycle: str | None, guidance: str | None, dry_run: bool,
         approved: str | None) -> Result:
    operations = home_operations(layout)
    if path is not None:
        path = path.expanduser().resolve()
    intent = {"command": f"project {command}", "project": identity, "path": str(path) if path else None,
              "name": name, "category": category, "lifecycle": lifecycle, "guidance": guidance}
    if approved:
        return operations.apply(intent, approved)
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
            project = replace(original, path=str(path) if path else original.path, name=name or original.name,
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
    conditions.append(catalog_precondition(catalog, changes))
    return operations.preview(intent, changes, dry_run=dry_run, preconditions=conditions)
