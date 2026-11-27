from __future__ import annotations

from importlib.util import find_spec
from pathlib import Path
import shutil


def dependency_state(dependency: str) -> dict | None:
    kind, _, name = dependency.partition(":")
    if kind == "command":
        location = shutil.which(name)
    elif kind == "python-module":
        spec = find_spec(name)
        location = spec.origin if spec else None
        if location in ("built-in", "frozen"):
            return {"location": location}
    else:
        raise ValueError(f"Unsupported dependency {dependency!r}")
    if location is None:
        return None
    launcher = Path(location).absolute()
    try:
        path = launcher.resolve(strict=True)
        observed = path.stat()
    except (FileNotFoundError, RuntimeError):
        return None
    state = {"location": str(path), "device": observed.st_dev, "inode": observed.st_ino,
             "mode": observed.st_mode, "size": observed.st_size, "changedAtNs": observed.st_ctime_ns}
    if kind == "command" and launcher != path:
        state["location"] = str(launcher)
        state["resolvedLocation"] = str(path)
    return state
