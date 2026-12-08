from __future__ import annotations

import re
import shutil

from .changes import Operations
from .cli_capabilities import probe_cli_version
from .contracts import HARNESSES, manifest
from .files import read_document
from .layout import DEVELOPMENT_VERSION, PRODUCT, Layout
from .product import MANIFEST, installation_health, receipt
from .result import LoungeError, Result


def version() -> Result:
    document = read_document(PRODUCT / MANIFEST)
    installed = manifest(document) if document is not None else None
    return Result({"product": "Agent Lounge", "version": installed["version"] if installed else DEVELOPMENT_VERSION,
                   "sourceCommit": installed["sourceCommit"] if installed else None})


_SECRET_PATTERNS = (
    (re.compile(r"\b(sk-[A-Za-z0-9_-]{8,})\b"), "[REDACTED_KEY]"),
    (re.compile(r"\b(AIza[0-9A-Za-z_-]{16,})\b"), "[REDACTED_KEY]"),
    (re.compile(r"\b(AKIA[0-9A-Z]{16})\b"), "[REDACTED_KEY]"),
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9_]{16,})\b"), "[REDACTED_KEY]"),
    (re.compile(r"Bearer\s+[A-Za-z0-9._~+/-]{8,}", re.IGNORECASE), "Bearer [REDACTED_TOKEN]"),
    (re.compile(r"(https?://)([^:@/\s]+):([^@/\s]+)@", re.IGNORECASE), r"\1[REDACTED]:[REDACTED]@"),
)


def mask_secrets(text: str) -> str:
    masked = str(text)
    for pattern, replacement in _SECRET_PATTERNS:
        masked = pattern.sub(replacement, masked)
    return masked


def bounded_diagnostic(text: str, max_chars: int = 2048) -> str:
    masked = mask_secrets(text)
    if len(masked) <= max_chars:
        return masked
    keep = max(0, max_chars - 16)
    return f"{masked[:keep]}... [truncated]"


def live_harnesses() -> dict:
    observations = {}
    for name, command in HARNESSES.items():
        executable = shutil.which(command)
        if not executable:
            observations[name] = {"frontend": "cli", "state": "missing"}
            continue
        version_text, diagnostic = probe_cli_version(executable)
        entry: dict[str, object] = {
            "frontend": "cli",
            "state": "observed" if version_text != "unknown" and not diagnostic else "unknown",
            "version": version_text,
        }
        if diagnostic:
            entry["diagnostic"] = bounded_diagnostic(diagnostic)
        observations[name] = entry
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
        from .preset_sessions import read_receipt
        _, _, recorded = read_receipt(layout, task, optional=True)
        facts["requestedTask"] = task
        if recorded is None:
            unknowns.append("taskRecord")
        else:
            facts["taskRecord"] = recorded
    if effective:
        facts["effectiveEnvironment"] = facts["taskRecord"]
        if facts["taskRecord"] is None:
            unknowns += ["model", "visibility", "activation", "permissions", "recovery"]
    facts["traceability"] = {
        "home": str(layout.home),
        "requestedTask": task,
        "liveHarnessStates": (
            {name: entry["state"] for name, entry in facts["live"].items()}
            if isinstance(facts["live"], dict)
            else None
        ),
    }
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
        "traceability": {
            "incompleteOperationIds": [op.get("digest") for op in pending if isinstance(op, dict) and op.get("digest")],
            "incompleteOperationCount": len(pending),
            "scopesChecked": ["installation", f"home:{layout.home}"],
            "installationState": health["state"] if health else None,
        },
    }
    route = ("Review incomplete operations before making another change.",) if pending else ()
    return Result(facts, ("nativeTrust", "nativePermissions"), next_actions=route,
                  code=4 if health and health["state"] == "drift" else 3 if pending else 0)
