from __future__ import annotations

import re

from .files import checked_path, inspect_file
from .layout import Layout
from .result import LoungeError, Result


def references(layout: Layout) -> set[str]:
    guidance = inspect_file(checked_path(layout.home, "AGENTS.md"))
    if guidance is None:
        return set()
    match = re.search(r"^## Shared Knowledge\s*\n(.*?)(?=^#{1,2} |\Z)", guidance.content.decode(),
                      re.MULTILINE | re.DOTALL)
    if match is None:
        return set()
    return {target for target in re.findall(r"\]\(([^()]+\.md)\)", match[1])
            if all(part and not part.startswith(".") for part in target.split("/")) and ":" not in target}


def list_notes(layout: Layout) -> Result:
    root = checked_path(layout.home, "knowledge")
    paths = references(layout)
    for note in sorted(root.rglob("*.md")):
        name = note.relative_to(root).as_posix()
        if not note.is_symlink() and note.is_file() and not any(part.startswith(".") for part in name.split("/")):
            paths.add(name)
    return Result({"notes": sorted(paths)})


def show_note(layout: Layout, name: str) -> Result:
    if not name.endswith(".md") or any(part.startswith(".") for part in name.split("/")):
        raise LoungeError(2, "Select a Markdown note from lounge bookshelf list")
    path = name if name in references(layout) else f"knowledge/{name}"
    file = inspect_file(checked_path(layout.home, path))
    if file is None:
        raise LoungeError(3, f"Shared knowledge note not found: {name}")
    return Result({"note": name, "content": file.content.decode()})
