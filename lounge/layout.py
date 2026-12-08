from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
import os
from pathlib import Path
import sys
from unicodedata import normalize

from .files import digest, private_directory
from .result import LoungeError


PRODUCT = Path(__file__).resolve().parents[1]
DEVELOPMENT_VERSION = "1.0.0-dev"
NATIVE_LOCATIONS = {
    "CODEX_HOME": ".codex",
    "CLAUDE_CONFIG_DIR": ".claude",
    "KIMI_CODE_HOME": ".kimi-code",
    "PI_CODING_AGENT_DIR": ".pi/agent",
    "ANTIGRAVITY_HOME": "Library/Application Support/Antigravity",
}


def path_key(path: Path) -> Path:
    return Path(normalize("NFC", str(path)).casefold()) if sys.platform == "darwin" else path


def overlapping_paths(first: Path, second: Path) -> bool:
    first, second = path_key(first), path_key(second)
    return first.is_relative_to(second) or second.is_relative_to(first)


def guard_native(path: Path) -> None:
    locations = [Path.home() / name for name in (".claude.json", ".gemini/antigravity", ".gemini/config",
                                                 ".antigravity")]
    for variable, default in NATIVE_LOCATIONS.items():
        locations.append(Path.home() / default)
        if setting := os.environ.get(variable):
            locations.append(Path(setting).expanduser())
    for location in locations:
        native = location.resolve()
        if overlapping_paths(path, native):
            raise LoungeError(3, f"Management target overlaps Native State: {native}")


def xdg(variable: str, default: str) -> Path:
    path = Path(os.environ.get(variable) or Path.home() / default)
    if not path.is_absolute():
        raise LoungeError(2, f"{variable} must be an absolute path")
    return path.resolve() / "agent-lounge"


@dataclass(frozen=True)
class Layout:
    home: Path
    state: Path
    data: Path
    cache: Path
    product: Path = PRODUCT
    source: bool = False

    @classmethod
    def discover(cls, home: Path | None, source: bool = False) -> Layout:
        state = xdg("XDG_STATE_HOME", ".local/state")
        data = xdg("XDG_DATA_HOME", ".local/share")
        cache = xdg("XDG_CACHE_HOME", ".cache")
        if source:
            state = state / "development" / digest(str(PRODUCT).encode())
        for path in (state, data / "products", cache):
            guard_native(path)
        private_directory(state)
        if home is None:
            from .product import receipt
            installed = receipt(state) if not source else None
            bound_home = None
            if installed is None and (state / "lounge-settings.json").is_file():
                from .settings import load_settings
                saved = load_settings(state).get("homePath")
                if saved:
                    bound_home = Path(saved)
            home = Path(installed["home"]) if installed else bound_home if bound_home is not None else PRODUCT if source else data / "home"
        layout = cls(home.expanduser().resolve(), state, data, cache, source=source)
        roots = (layout.home, layout.state, layout.data / "products", layout.cache)
        if any(overlapping_paths(first, second) for first, second in combinations(roots, 2)):
            raise LoungeError(3, "Home, Product, Local State, and cache must use separate directories")
        guard_native(layout.home)
        return layout
