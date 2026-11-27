from __future__ import annotations

import shutil
import subprocess

from .changes import Operations
from .contracts import environment_receipt, identifier, manifest
from .files import digest, read_document
from .layout import DEVELOPMENT_VERSION, PRODUCT, Layout
from .product import MANIFEST, installation_health, receipt
from .result import LoungeError, Result


HARNESSES = {"pi": "pi", "codex": "codex", "claude": "claude", "kimi": "kimi", "antigravity": "agy"}


def version() -> Result:
    document = read_document(PRODUCT / MANIFEST)
    installed = manifest(document) if document is not None else None
    return Result({"product": "Agent Lounge", "version": installed["version"] if installed else DEVELOPMENT_VERSION,
                   "sourceCommit": installed["sourceCommit"] if installed else None})


def live_harnesses() -> dict:
    observations = {}
    for name, command in HARNESSES.items():
        executable = shutil.which(command)
        if not executable:
            observations[name] = {"frontend": "cli", "state": "missing"}
            continue
        try:
            result = subprocess.run(
                [executable, "--version"], capture_output=True, text=True, timeout=4,
            )
            version_text = (result.stdout or result.stderr).strip()
            if result.returncode == 0 and version_text:
                observations[name] = {"frontend": "cli", "state": "observed", "version": version_text}
                continue
        except (OSError, subprocess.TimeoutExpired):
            pass
        observations[name] = {"frontend": "cli", "state": "unknown"}
    return observations


def status(layout: Layout, *, task: str | None = None, effective: bool = False, live: bool = False) -> Result:
    installed = receipt(layout.state)
    if installed and installed["home"] != str(layout.home):
        installed = None
    facts: dict = {
        "installation": installed,
        "taskRecord": None,
        "live": live_harnesses() if live else None,
        "mechanical": {
            "home": str(layout.home),
            "homeExists": layout.home.is_dir(),
            "localState": str(layout.state),
            "sourceMode": layout.source,
        },
    }
    unknowns = []
    if task:
        identifier(task)
        data = read_document(layout.state / "tasks" / digest(str(layout.home).encode()) / f"{task}.json")
        facts["requestedTask"] = task
        if data is None:
            unknowns.append("taskRecord")
        else:
            recorded = environment_receipt(data)
            if recorded["taskId"] != task:
                raise LoungeError(4, "Requested task does not match its recorded identity")
            facts["taskRecord"] = recorded
    if effective:
        facts["effectiveEnvironment"] = facts["taskRecord"]
        if facts["taskRecord"] is None:
            unknowns += ["model", "visibility", "activation", "permissions", "recovery"]
    return Result(facts, tuple(unknowns))


def doctor(layout: Layout) -> Result:
    discovered = {name: shutil.which(command) for name, command in HARNESSES.items()}
    installed = receipt(layout.state)
    selected = installed if installed and installed["home"] == str(layout.home) else None
    health = installation_health(layout, selected) if selected else None
    pending = []
    for scope in ("installation", f"home:{layout.home}"):
        operation = Operations(layout.state, scope, {}).interrupted()
        if operation and operation["state"] not in {"completed", "rolled-back"}:
            pending.append(operation)
    facts = {
        "home": str(layout.home),
        "homeExists": layout.home.is_dir(),
        "executables": discovered,
        "installation": health,
        "incompleteOperations": pending,
    }
    route = ("Review incomplete operations before making another change.",) if pending else ()
    return Result(facts, ("nativeTrust", "nativePermissions"), next_actions=route,
                  code=4 if health and health["state"] == "drift" else 3 if pending else 0)
