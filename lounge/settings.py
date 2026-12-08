from __future__ import annotations

import os
from pathlib import Path
import sys

from .files import checked_path, read_document, write_document
from .layout import Layout, guard_native
from .result import LoungeError


MIN_COLUMNS_FLOOR = 48
MIN_ROWS_FLOOR = 8
MIN_SIDEBAR_WIDTH = 24
MAX_SIDEBAR_WIDTH = 80
DEFAULT_SIDEBAR_WIDTH = 38
SETTINGS_FILE = "lounge-settings.json"


def default_settings() -> dict:
    return {
        "sidebarWidth": DEFAULT_SIDEBAR_WIDTH,
    }


def _bounded_int(value: object, *, label: str, minimum: int, maximum: int, fallback: int) -> int:
    if value is None:
        return fallback
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum or value > maximum:
        raise LoungeError(2, f"{label}必须是 {minimum} 到 {maximum} 之间的整数")
    return value


def settings_path(state: Path) -> Path:
    return checked_path(state, SETTINGS_FILE)


def load_settings(state: Path) -> dict:
    """Read local Lounge display and Home preferences without creating state files."""
    defaults = default_settings()
    if not state.exists():
        return defaults
    try:
        document = read_document(settings_path(state))
    except LoungeError:
        raise
    if document is None:
        return defaults
    settings = {
        "sidebarWidth": max(MIN_SIDEBAR_WIDTH, min(MAX_SIDEBAR_WIDTH, int(document.get("sidebarWidth", DEFAULT_SIDEBAR_WIDTH))))
        if isinstance(document.get("sidebarWidth"), int) and not isinstance(document.get("sidebarWidth"), bool)
        else DEFAULT_SIDEBAR_WIDTH,
    }
    home_path = document.get("homePath")
    if isinstance(home_path, str) and Path(home_path).is_absolute():
        settings["homePath"] = str(Path(home_path).resolve())
    return settings


def save_settings(state: Path, patch: dict) -> dict:
    """Validate and atomically save Lounge settings to Local State."""
    current = load_settings(state)
    updated = {
        "sidebarWidth": _bounded_int(
            patch.get("sidebarWidth"), label="侧栏宽度", minimum=MIN_SIDEBAR_WIDTH,
            maximum=MAX_SIDEBAR_WIDTH, fallback=current["sidebarWidth"],
        ),
    }
    if "homePath" in patch:
        raw_home = patch["homePath"]
        if raw_home is not None:
            if not isinstance(raw_home, str) or not raw_home.strip():
                raise LoungeError(2, "Home 路径必须为非空目录路径")
            candidate = Path(raw_home).expanduser().resolve()
            guard_native(candidate)
            updated["homePath"] = str(candidate)
    elif "homePath" in current:
        updated["homePath"] = current["homePath"]
    write_document(settings_path(state), updated)
    return updated


def check_terminal_size(layout: Layout, *, ignore_size: bool = False) -> None:
    """Enforce hardware floor terminal dimensions unless --ignore-size is set."""
    if ignore_size:
        return
    size = os.get_terminal_size(sys.stdout.fileno())
    if size.columns < MIN_COLUMNS_FLOOR or size.lines < MIN_ROWS_FLOOR:
        raise LoungeError(
            3,
            f"The TUI requires at least {MIN_COLUMNS_FLOOR} columns and {MIN_ROWS_FLOOR} rows "
            f"(current {size.columns}x{size.lines}). Widen the terminal or use --ignore-size.",
        )
