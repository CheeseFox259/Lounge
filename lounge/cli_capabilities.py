"""Bounded capability probing for external user-installed Agent CLIs.

Policy (RC-11 / TECH-01):
- External CLIs (`pi`, `codex`, `claude`, `kimi`, `antigravity`) NEVER have
  version admission gates (no pinned, minimum, range, or regex rejection).
- `--version` output is recorded purely for diagnostics and traceability.
- Readiness and isolation rely on probing concrete subcommands, options,
  feature flags, and protocol/RPC contracts.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
from typing import Callable, Mapping, Sequence

from .result import LoungeError

DEFAULT_PROBE_TIMEOUT_SECONDS = 5

CODEX_ISOLATION_FEATURES = (
    "multi_agent",
    "multi_agent_v2",
    "collab",
    "agent_message_board",
    "agent_message_board_mcp",
)

CODEX_TERMINAL_DISABLE_FEATURES = (
    "tui_workspace",
    "hooks",
    "apps",
    "plugins",
    "remote_plugin",
    "computer_use",
    "browser_use",
    "browser_use_external",
    "browser_use_full_cdp_access",
    "in_app_browser",
    "code_mode",
    "multi_agent",
    "multi_agent_v2",
    "collab",
    "agent_message_board",
    "agent_message_board_mcp",
    "skill_mcp_dependency_install",
    "sleep_tool",
)

ProbeRunner = Callable[[Sequence[str], int, Mapping[str, str] | None], subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class CodexFeatureEntry:
    name: str
    stage: str
    enabled: bool


@dataclass(frozen=True)
class CodexManagedTerminalCapabilities:
    executable: str
    version: str
    version_diagnostic: str | None
    disable_features: tuple[str, ...]
    supports_sandbox: bool
    supports_full_auto: bool
    supports_config_override: bool
    features: dict[str, CodexFeatureEntry]


_CACHE: dict[tuple[str, int, int, str], object] = {}


def _default_runner(args: Sequence[str], timeout: int, env: Mapping[str, str] | None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(args),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=timeout,
        env=dict(env) if env is not None else None,
    )


def resolve_executable(command_or_path: str, env: Mapping[str, str] | None = None) -> str | None:
    candidate = Path(command_or_path)
    if candidate.is_absolute() or os.sep in command_or_path:
        return str(candidate) if candidate.exists() else None
    path_value = (env or os.environ).get("PATH")
    return shutil.which(command_or_path, path=path_value)


def _stat_key(executable: str, purpose: str) -> tuple[str, int, int, str] | None:
    try:
        info = Path(executable).stat()
    except OSError:
        return None
    return (executable, info.st_mtime_ns, info.st_size, purpose)


def probe_cli_version(
    executable: str,
    *,
    env: Mapping[str, str] | None = None,
    timeout: int = DEFAULT_PROBE_TIMEOUT_SECONDS,
    retries: int = 1,
    runner: ProbeRunner | None = None,
) -> tuple[str, str | None]:
    """Read `--version` purely for diagnostics; never fail just for version format."""
    run = runner or _default_runner
    last_error: str | None = None
    for attempt in range(retries + 1):
        try:
            result = run([executable, "--version"], timeout, env)
        except subprocess.TimeoutExpired:
            last_error = f"{Path(executable).name} --version timed out after {timeout}s"
            continue
        except OSError as error:
            raise LoungeError(3, f"Unable to execute {Path(executable).name}: {error}") from error
        text = (result.stdout or result.stderr or "").strip().splitlines()
        observed = text[0].strip() if text else ""
        if result.returncode == 0 and observed:
            return observed, None
        return (observed or "unknown"), (
            f"{Path(executable).name} --version exited {result.returncode}" if result.returncode != 0
            else f"{Path(executable).name} --version returned empty output"
        )
    return "unknown", last_error


def parse_codex_features(output: str) -> dict[str, CodexFeatureEntry]:
    entries: dict[str, CodexFeatureEntry] = {}
    for raw in output.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.rsplit(None, 2)
        if len(parts) != 3:
            continue
        name, stage, enabled_raw = parts
        if enabled_raw not in {"true", "false"}:
            continue
        entries[name] = CodexFeatureEntry(name=name, stage=stage.strip(), enabled=(enabled_raw == "true"))
    return entries


def _help_tokens(
    executable: str,
    subcommand: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    timeout: int = DEFAULT_PROBE_TIMEOUT_SECONDS,
    runner: ProbeRunner | None = None,
) -> tuple[bool, str]:
    run = runner or _default_runner
    try:
        result = run([executable, *subcommand, "--help"], timeout, env)
    except (OSError, subprocess.TimeoutExpired):
        return False, ""
    combined = f"{result.stdout or ''}\n{result.stderr or ''}"
    return result.returncode == 0, combined


def probe_codex_managed_terminal(
    executable: str,
    *,
    env: Mapping[str, str] | None = None,
    timeout: int = DEFAULT_PROBE_TIMEOUT_SECONDS,
    runner: ProbeRunner | None = None,
) -> CodexManagedTerminalCapabilities:
    """Discover Codex CLI terminal flags and safety-disable capabilities without version checks."""
    key = _stat_key(executable, "codex-terminal") if runner is None and env is None else None
    if key is not None and key in _CACHE:
        cached = _CACHE[key]
        assert isinstance(cached, CodexManagedTerminalCapabilities)
        return cached

    version, version_diagnostic = probe_cli_version(executable, env=env, timeout=timeout, runner=runner)
    help_ok, help_text = _help_tokens(executable, (), env=env, timeout=timeout, runner=runner)
    if not help_ok:
        raise LoungeError(3, f"受管 Codex CLI 无法响应 --help 能力探测 ({executable})")

    supports_disable = "--disable" in help_text
    supports_config = "--config" in help_text or "-c," in help_text
    supports_sandbox = "--sandbox" in help_text
    supports_full_auto = "--full-auto" in help_text

    if not supports_sandbox:
        raise LoungeError(3, "当前 Codex CLI 不支持受管终端所需的 --sandbox 边界控制")

    features: dict[str, CodexFeatureEntry] = {}
    if "features" in help_text:
        try:
            feat_proc = (runner or _default_runner)([executable, "features", "list"], timeout, env)
            if feat_proc.returncode == 0:
                features = parse_codex_features(feat_proc.stdout or "")
        except (OSError, subprocess.TimeoutExpired):
            features = {}

    if features:
        disable_list = tuple(
            name for name in CODEX_TERMINAL_DISABLE_FEATURES
            if (entry := features.get(name)) is not None and entry.stage != "removed"
        )
        enabled_isolation = [
            name for name in CODEX_ISOLATION_FEATURES
            if (entry := features.get(name)) is not None and entry.enabled
        ]
        if enabled_isolation and not supports_disable and not supports_config:
            joined = ", ".join(enabled_isolation)
            raise LoungeError(3, f"Codex CLI 启用了受管终端必须禁用的能力 ({joined})，且缺少禁用机制")
    else:
        disable_list = CODEX_TERMINAL_DISABLE_FEATURES if supports_disable else ()

    caps = CodexManagedTerminalCapabilities(
        executable=executable,
        version=version,
        version_diagnostic=version_diagnostic,
        disable_features=disable_list,
        supports_sandbox=supports_sandbox,
        supports_full_auto=supports_full_auto,
        supports_config_override=supports_config,
        features=features,
    )
    if key is not None:
        _CACHE[key] = caps
    return caps


def clear_capability_cache() -> None:
    _CACHE.clear()
