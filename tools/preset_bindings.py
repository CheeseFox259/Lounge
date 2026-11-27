from __future__ import annotations

import json
import os
from pathlib import Path
import stat

if __package__:
    from .skill_resources import require
else:
    from skill_resources import require


MAX_BINDING_STORE = 1024 * 1024


def unique_binding_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    require(len(fields) == len(pairs), "duplicate field in the local Wardrobe binding store")
    return fields


def wardrobe_values(path: Path | None, identity: str) -> dict:
    if path is None:
        return {}
    try:
        absolute = path.absolute()
        require(absolute.resolve(strict=True) == absolute, "Wardrobe binding store must use a direct path")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(absolute, flags), "rb") as stream:
            metadata = os.fstat(stream.fileno())
            require(stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1
                    and metadata.st_uid == os.getuid() and not metadata.st_mode & 0o077,
                    "Wardrobe binding store must be an owner-only regular file")
            raw = stream.read(MAX_BINDING_STORE + 1)
        require(len(raw) <= MAX_BINDING_STORE, "Wardrobe binding store exceeds the size limit")
        store = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_binding_fields)
        values = store.get(identity, {}) if isinstance(store, dict) else None
        require(isinstance(values, dict), "invalid local Wardrobe binding store")
        return values
    except (ValueError, OSError, RuntimeError):
        raise ValueError("cannot safely read the local Wardrobe binding store") from None


def command_available(value) -> bool:
    if not isinstance(value, str) or not value or not Path(value).is_absolute():
        return False
    path = Path(value)
    try:
        if path.resolve(strict=True) != path:
            return False
        metadata = path.stat(follow_symlinks=False)
        return (stat.S_ISREG(metadata.st_mode) and metadata.st_uid in (0, os.getuid())
                and not metadata.st_mode & 0o022 and os.access(path, os.X_OK))
    except (OSError, RuntimeError, ValueError):
        return False


def binding_report(value: dict, harness: str, store: Path | None) -> list[dict]:
    require(harness == "pi" or store is None, "local Wardrobe bindings apply only to Pi")
    values = wardrobe_values(store, value["id"])
    report = []
    for requirement in value["deviceRequirements"]:
        identity = requirement["id"]
        state = "unsupported"
        if harness == "pi" and requirement.get("kind") == "command":
            state = "available" if command_available(values.get(identity)) else "missing"
        report.append({"id": identity, "required": requirement["required"], "state": state})
    return report
