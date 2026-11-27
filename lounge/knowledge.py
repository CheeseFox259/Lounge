from __future__ import annotations

from pathlib import Path
from posixpath import normpath
import re
from urllib.parse import unquote

from .changes import Change, file_record
from .files import File, checked_path, inspect_file, relative
from .layout import Layout, guard_native, overlapping_paths
from .projects import home_operations
from .result import LoungeError, Result


MARKDOWN_DESTINATION = re.compile(
    r"(?:\]\([ \t]*|^[ \t]{0,3}\[[^\]\n]+\]:[ \t]*)"
    r"(?:<(?P<angled>[^<>\n]+)>|(?P<plain>(?:\\[^\n]|\([^()\s]*\)|[^()\s<>])+))",
    re.MULTILINE,
)


def local_note_links(markdown: str) -> set[str]:
    paths = set()
    for link in MARKDOWN_DESTINATION.finditer(markdown):
        destination = link["angled"] or link["plain"]
        destination = re.sub(r"\\([^\w\s])", r"\1", destination)
        path = normpath(unquote(re.split(r"[?#]", destination, maxsplit=1)[0]))
        if (path.endswith(".md") and ":" not in path and "\0" not in path
                and all(part and not part.startswith(".") for part in path.split("/"))):
            paths.add(path)
    return paths


def guidance_references(guidance: File | None) -> set[str]:
    if guidance is None:
        return set()
    match = re.search(r"^## Shared Knowledge\s*\n(.*?)(?=^#{1,2} |\Z)", guidance.content.decode(),
                      re.MULTILINE | re.DOTALL)
    return local_note_links(match[1]) if match else set()


def list_notes(layout: Layout) -> Result:
    root = checked_path(layout.home, "knowledge")
    paths = guidance_references(inspect_file(checked_path(layout.home, "AGENTS.md")))
    for note in sorted(root.rglob("*.md")):
        name = note.relative_to(root).as_posix()
        if not note.is_symlink() and note.is_file() and not any(part.startswith(".") for part in name.split("/")):
            paths.add(name)
    return Result({"notes": sorted(paths)})


def show_note(layout: Layout, name: str) -> Result:
    if not name.endswith(".md") or any(part.startswith(".") for part in name.split("/")):
        raise LoungeError(2, "Select a Markdown note from lounge bookshelf list")
    references = guidance_references(inspect_file(checked_path(layout.home, "AGENTS.md")))
    path = name if name in references else f"knowledge/{name}"
    file = inspect_file(checked_path(layout.home, path))
    if file is None:
        raise LoungeError(3, f"Shared knowledge note not found: {name}")
    return Result({"note": name, "content": file.content.decode()})


def edit_note(layout: Layout, action: str, name: str, source: Path | None, *, approved: str | None,
              dry_run: bool) -> Result:
    if not name.endswith(".md") or any(part.startswith(".") for part in name.split("/")):
        raise LoungeError(2, "Use a Markdown path relative to Home's knowledge directory")
    target_name = f"knowledge/{relative(name)}"
    source = source.expanduser().resolve() if source is not None else None
    if source is not None:
        guard_native(source)
    intent = {"command": f"bookshelf {action}", "note": name, "source": str(source) if source else None}
    operations = home_operations(layout)
    if approved:
        return operations.apply(intent, approved)

    target = checked_path(layout.home, target_name)
    guidance = inspect_file(checked_path(layout.home, "AGENTS.md"))
    references = guidance_references(guidance)
    if name in references:
        raise LoungeError(3, f"This Bookshelf name is linked from AGENTS.md: {name}")
    if action == "remove" and guidance is not None:
        links = local_note_links(guidance.content.decode())
        if any(overlapping_paths(target, layout.home / link) for link in links):
            raise LoungeError(3, f"Remove the shared knowledge link in AGENTS.md before removing {name}")
    before = inspect_file(target)
    if action == "add" and before is not None:
        raise LoungeError(4, f"Shared knowledge note already exists: {name}")
    if action != "add" and before is None:
        raise LoungeError(3, f"Shared knowledge note not found: {name}")

    conditions = [{"kind": "file", "owner": "home", "path": "AGENTS.md", "expected": file_record(guidance)}]
    after = None
    if source is not None:
        draft = inspect_file(source)
        if draft is None:
            raise LoungeError(3, f"Shared knowledge draft does not exist: {source}")
        draft.content.decode("utf-8")
        after = File(draft.content, before.mode if before else 0o644)
        conditions.append({"kind": "absolute-file", "path": str(source), "expected": file_record(draft)})
    return operations.preview(intent, [Change("home", target_name, before, after)], dry_run=dry_run,
                              preconditions=conditions)
