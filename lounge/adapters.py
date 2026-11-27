from __future__ import annotations

import os
from pathlib import Path
import shlex
import shutil

from .changes import Change
from .contracts import HARNESSES
from .files import File, checked_path, inspect_file
from .result import LoungeError


def dependencies(selected: list[str] | None) -> dict[str, str | None]:
    found = {}
    for harness in sorted(set(selected or [])):
        command = shutil.which(HARNESSES[harness])
        found[harness] = str(Path(command).resolve()) if command else None
    return found


def adapter_launcher(home: Path, executable: str) -> File:
    return File(
        f'#!/bin/sh\nCDPATH= cd {shlex.quote(str(home))} || exit $?\n'
        f'exec {shlex.quote(executable)} "$@"\n'.encode(),
        0o755,
    )


def launcher_path(directory: Path, harness: str) -> Path:
    return checked_path(directory, f"lounge-{harness}")


def plan_adapters(home: Path, directory: Path, selected: dict, previous: dict) -> tuple[dict, list[Change]]:
    adapters = previous.copy()
    changes = []
    for harness, executable in selected.items():
        if executable is None:
            adapters.setdefault(harness, {
                "state": "missing", "executable": None, "launcher": None, "launcherState": None,
            })
            continue
        path = launcher_path(directory, harness)
        if Path(executable) == path:
            raise LoungeError(4, f"Harness executable resolves to its own launcher: {path}")
        file = adapter_launcher(home, executable)
        adapters[harness] = {
            "state": "installed", "executable": executable, "launcher": str(path), "launcherState": file.state(),
        }
    for harness, adapter in adapters.items():
        if adapter["state"] == "missing":
            continue
        path = launcher_path(directory, harness)
        old = previous.get(harness)
        before = inspect_file(path)
        expected = verified_adapter(home, path, old) if old and old["state"] == "installed" else None
        if before is not None and before != expected:
            raise LoungeError(4, f"Harness launcher already exists with user content: {path}")
        file = verified_adapter(home, path, adapter)
        changes.append(Change("launcher", path.name, before, file))
    return adapters, changes


def verified_adapter(home: Path, path: Path, adapter: dict) -> File:
    file = adapter_launcher(home, adapter["executable"])
    if str(path) != adapter["launcher"] or adapter["launcherState"] != file.state():
        raise LoungeError(4, f"Install Receipt lacks matching launcher ownership: {path}")
    return file


def adapter_health(home: Path, directory: Path, adapters: dict, differences: list[str]) -> dict:
    observations = {}
    for harness, adapter in adapters.items():
        state = adapter["state"]
        if state == "installed":
            path = launcher_path(directory, harness)
            file = verified_adapter(home, path, adapter)
            executable = Path(adapter["executable"])
            if inspect_file(path) != file:
                differences.append(str(path))
                state = "drift"
            elif not executable.is_file() or not os.access(executable, os.X_OK):
                state = "dependency-missing"
        observations[harness] = {"state": state, "launcher": adapter["launcher"]}
    return observations
