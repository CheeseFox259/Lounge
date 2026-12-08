from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tomllib

from . import cli_capabilities, preset_native, preset_sessions, presets, task_dispatch
from .files import File, checked_path, digest, inspect_file, private_directory, write_file
from .layout import overlapping_paths
from .result import LoungeError
from .reviewer_native import CLAUDE_PROVIDER_ENV, SANDBOX, object_file, state_path, toml_value


SANDBOXED_HARNESSES = ("pi", "codex", "claude", "kimi")


def authorize(layout, scope, project, harness):
    if harness not in {"pi", "codex"} or sys.platform != "darwin" or not SANDBOX.is_file():
        raise LoungeError(3, "此环境没有经过验证的受管原生终端。请使用后台委派或受支持的原生环境。")
    _, receipt_file, receipt = preset_sessions.read_receipt(layout, scope)
    role = receipt["permissions"]["role"]
    preset_sessions.selected_for_launch(layout, scope, harness, project, role)
    authority = task_dispatch.authority(layout, scope, role, project, harness).facts["authority"]
    _, conditions = preset_sessions.recheck(layout, receipt)
    selection = receipt["recovery"]["selection"]
    supported = {"pi-direct"} if harness == "pi" else {"native-coding", *preset_native.PROJECT_SANDBOXES}
    if (selection["strategy"] not in supported or receipt["capabilities"]
            or receipt["resources"] or receipt["customizations"]):
        raise LoungeError(3, "当前受管终端不支持此环境回执中的原生扩展或资源。")
    binding = {"scope": scope, "grant": authority["grant"], "receipt": digest(receipt_file.content),
               "operations": authority["operations"]}
    return binding, receipt, conditions


def sandbox_arguments(cwd: Path, state: Path, executable: Path, operations: list[str]) -> list[str]:
    if sys.platform != "darwin" or not SANDBOX.is_file():
        raise LoungeError(3, "沙箱全自动 CLI 需要 macOS 与 /usr/bin/sandbox-exec。")
    resolved_exec = executable.resolve()
    installation = resolved_exec.parent
    if installation.name == "bin" and not overlapping_paths(cwd, installation.parent):
        installation = installation.parent
    exec_parent = executable.parent
    readable = {Path(root) for root in ("/bin", "/usr", "/System", "/Library/Apple/System", "/private/etc",
                                      "/private/var/select", "/opt/homebrew")}
    readable.update({installation, exec_parent, resolved_exec.parent, cwd, state})
    if node := shutil.which("node"):
        node_root = Path(node).resolve().parent.parent
        if not overlapping_paths(cwd, node_root):
            readable.add(node_root)
        else:
            readable.add(Path(node).resolve().parent)
    if any(overlapping_paths(cwd, path) for path in readable - {cwd}):
        raise LoungeError(3, "项目目录与原生运行时路径重叠，无法隔离受管终端。")
    for directory, children, files in os.walk(cwd, onerror=lambda error: (_ for _ in ()).throw(error)):
        children[:] = [name for name in children if name.casefold() != ".git"]
        for name in files:
            info = (Path(directory) / name).lstat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
                raise LoungeError(3, "受管终端要求工作树中的文件没有硬链接。")
    filters = " ".join(f"(subpath {json.dumps(str(path), ensure_ascii=False)})" for path in sorted(readable))
    ancestors = " ".join(f"(literal {json.dumps(str(path), ensure_ascii=False)})" for path in sorted(
        {parent for directory in readable for parent in directory.parents}))
    writable = f"(subpath {json.dumps(str(cwd), ensure_ascii=False)})" if "write" in operations else ""
    protected_dirs = " ".join(
        f"(subpath {json.dumps(str(cwd / name), ensure_ascii=False)})"
        for name in (".codex", ".claude", ".kimi-code", ".pi")
    )
    profile = f'''(version 1) (deny default)
        (allow process-exec sysctl-read network-outbound)
        (allow process-info* signal (target same-sandbox))
        (allow system-info (info-type "vfs.disk-space"))
        (allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo"))
        {"(allow process-fork)" if "shell" in operations else ""}
        (allow file-read-metadata {ancestors} (literal "/etc"))
        (allow file-read* {filters} (literal {json.dumps(str(executable), ensure_ascii=False)})
            (literal {json.dumps(str(resolved_exec), ensure_ascii=False)}) (subpath "/dev") (literal "/"))
        (allow file-write* {writable} (subpath {json.dumps(str(state), ensure_ascii=False)})
            (literal "/dev/null") (literal "/dev/tty") (regex #"^/dev/ttys[0-9]+$"))
        (allow file-ioctl (literal "/dev/tty") (regex #"^/dev/ttys[0-9]+$"))
        (deny network-outbound (remote unix-socket))
        (deny file-link)
        (deny file-read* (subpath {json.dumps(str(cwd / '.codex'), ensure_ascii=False)}))
        (deny file-write* (regex #"(?i)(^|/)\\.git(/|$)") {protected_dirs})'''
    return [str(SANDBOX), "-p", profile]


def pi_configuration() -> tuple[Path, dict[str, File]]:
    source = state_path("PI_CODING_AGENT_DIR", ".pi/agent")
    files = {name: File(file.content, 0o600) for name in ("models.json", "auth.json")
             if (file := inspect_file(checked_path(source, name))) is not None}
    if settings_file := inspect_file(checked_path(source, "settings.json")):
        try:
            settings = json.loads(settings_file.content)
            if not isinstance(settings, dict):
                raise ValueError("Expected a settings object")
        except ValueError as error:
            raise LoungeError(3, "无法读取 Pi Native State 的模型设置。") from error
        model_settings = {key: settings[key] for key in ("defaultProvider", "defaultModel", "defaultThinkingLevel")
                          if isinstance(settings.get(key), str)}
        files["settings.json"] = File(json.dumps(model_settings, sort_keys=True).encode(), 0o600)
    return source, files


def codex_configuration() -> tuple[Path, dict[str, File]]:
    source = state_path("CODEX_HOME", ".codex")
    config_file = inspect_file(checked_path(source, "config.toml"))
    try:
        config = tomllib.loads(config_file.content.decode()) if config_file else {}
        keys = ("model", "model_provider", "model_reasoning_effort", "model_verbosity", "cli_auth_credentials_store")
        lines = [f"{key} = {toml_value(config[key])}" for key in keys if key in config]
        files = {}
        if catalog := config.get("model_catalog_json"):
            catalog_path = Path(catalog).expanduser()
            if not catalog_path.is_absolute():
                catalog_path = source / catalog_path
            catalog_file = inspect_file(catalog_path)
            if catalog_file is None:
                raise ValueError("Missing Codex model catalog")
            files["lounge-models.json"] = File(catalog_file.content, 0o600)
        provider = config.get("model_provider", "openai")
        selected = config.get("model_providers", {}).get(provider)
        if selected is not None:
            lines.append(f"[model_providers.{toml_value(provider)}]")
            provider_fields = ("name", "base_url", "wire_api", "env_key", "env_key_instructions", "requires_openai_auth",
                               "request_max_retries", "stream_max_retries", "stream_idle_timeout_ms", "http_headers", "env_http_headers")
            for key in provider_fields:
                if key not in selected:
                    continue
                value = selected[key]
                if isinstance(value, dict):
                    serialized = ", ".join(f"{toml_value(name)} = {toml_value(entry)}" for name, entry in value.items())
                    lines.append(f"{key} = {{ {serialized} }}")
                else:
                    lines.append(f"{key} = {toml_value(value)}")
        files["config.toml"] = File(("\n".join(lines) + "\n").encode(), 0o600)
        if auth := inspect_file(checked_path(source, "auth.json")):
            files["auth.json"] = File(auth.content, 0o600)
        rules = checked_path(source, "rules")
        for path in sorted(rules.glob("*.rules")):
            if rule := inspect_file(checked_path(rules, path.name)):
                files[f"rules/{path.name}"] = File(rule.content, 0o600)
        return source, files
    except (ValueError, TypeError, AttributeError) as error:
        raise LoungeError(3, "无法读取受管 Codex 的原生模型配置。") from error


def claude_configuration(*, require_auth: bool = True) -> tuple[Path, dict[str, File], dict[str, str]]:
    source = state_path("CLAUDE_CONFIG_DIR", ".claude")
    files: dict[str, File] = {}
    env: dict[str, str] = {}
    try:
        settings = object_file(source / "settings.json")
    except (OSError, ValueError) as error:
        raise LoungeError(3, "无法读取 Claude Code 的原生配置文件。") from error
    provider = settings.get("env", {}) if isinstance(settings, dict) else {}
    if not isinstance(provider, dict):
        raise LoungeError(3, "Claude Code settings.json 中的 env 字段格式无效。")
    for key in CLAUDE_PROVIDER_ENV:
        value = os.environ.get(key, provider.get(key))
        if isinstance(value, str) and value:
            env[key] = value
    if oauth := os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        env["CLAUDE_CODE_OAUTH_TOKEN"] = oauth
    if creds := inspect_file(source / ".credentials.json"):
        files[".credentials.json"] = File(creds.content, 0o600)
    if require_auth and not files and not any(key in env for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")):
        raise LoungeError(
            3,
            "Claude Code 未检测到可投影的 .credentials.json 或 API Key/Token（暂不回退无沙箱 Keychain 访问）。"
            "请设置 ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN，或生成 ~/.claude/.credentials.json 后重试。",
        )
    if isinstance(settings.get("model"), str):
        files["settings.json"] = File(json.dumps({"model": settings["model"]}).encode(), 0o600)
    return source, files, env


def kimi_configuration(*, require_auth: bool = True) -> tuple[Path, dict[str, File], dict[str, str]]:
    source = state_path("KIMI_CODE_HOME", ".kimi-code")
    files: dict[str, File] = {}
    env: dict[str, str] = {}
    for key in ("KIMI_MODEL_NAME", "KIMI_MODEL_API_KEY", "KIMI_MODEL_BASE_URL", "KIMI_MODEL_PROVIDER_TYPE",
                "KIMI_CODE_REGION_MARKER"):
        if value := os.environ.get(key):
            env[key] = value
    for name in ("credentials", "oauth", "device_id", "region"):
        target = source / name
        if target.is_file():
            if file := inspect_file(target):
                files[name] = File(file.content, 0o600)
        elif target.is_dir():
            for child in sorted(target.iterdir()):
                if child.is_file() and (file := inspect_file(child)):
                    files[f"{name}/{child.name}"] = File(file.content, 0o600)
    if config := inspect_file(source / "config.toml"):
        files["config.toml"] = File(config.content, 0o600)
    has_cred = any(k == "credentials" or k.startswith("credentials/") or k == "oauth" or k.startswith("oauth/") for k in files)
    if require_auth and not has_cred and "KIMI_MODEL_API_KEY" not in env:
        raise LoungeError(
            3,
            "Kimi Code 未检测到可投影的凭证文件或 KIMI_MODEL_API_KEY（拒绝退回无沙箱运行）。"
            "请先执行 kimi login 或配置 KIMI_MODEL_API_KEY 后重试。",
        )
    return source, files, env


def configuration(harness, receipt) -> tuple[Path, dict[str, File]]:
    if harness == "pi":
        return pi_configuration()
    executable = receipt["recovery"]["selection"]["executable"]
    cli_capabilities.probe_codex_managed_terminal(executable)
    return codex_configuration()


def terminal_state(source: Path, identity: str, files: dict[str, File]) -> Path:
    root = checked_path(source, "lounge-terminals")
    private_directory(root, create=True)
    state = checked_path(root, identity)
    private_directory(state, create=True)
    for subdir in {Path(name).parent for name in files if "/" in name}:
        sub = checked_path(state, str(subdir))
        if subdir.as_posix() == "rules" and sub.is_dir():
            for path in sub.glob("*.rules"):
                if f"rules/{path.name}" not in files:
                    checked_path(sub, path.name).unlink()
        private_directory(sub, create=True)
    for name, file in files.items():
        write_file(checked_path(state, name), file)
    return state


def pi_arguments(layout, receipt, binding, identity, cwd, history, model, configuration) -> tuple[list[str], Path]:
    executable = Path(receipt["recovery"]["selection"]["executable"]).resolve()
    if history:
        source = state_path("PI_CODING_AGENT_DIR", ".pi/agent")
        state = history[1].parent.parent
        if state.parent != source / "lounge-terminals" or state.resolve() != state:
            raise LoungeError(4, "Pi Native State 已改变，无法续作该受管终端。")
        private_directory(state)
    else:
        source, files = configuration
        state = terminal_state(source, identity, files)
    sessions = checked_path(state, "sessions")
    private_directory(sessions, create=True)
    temporary = checked_path(state, "tmp")
    private_directory(temporary, create=True)
    item = presets.resolve(layout, receipt["preset"]["id"], receipt["preset"]["revision"])
    guidance = receipt["project"]["guidance"]
    hint = f"Read the project guidance at {cwd / guidance}." if guidance else ""
    role_prompt = "\n" + preset_native.role_prompt(item.value, hint, receipt)
    operations = binding["operations"]
    tools = ["read", *(["write", "edit"] if "write" in operations else []), *(["bash"] if "shell" in operations else [])]
    args = [*sandbox_arguments(cwd, state, executable, operations), "/usr/bin/env", "-u", "TMUX", "-u", "TMUX_PANE",
            f"PI_CODING_AGENT_DIR={state}", f"TMPDIR={temporary}", str(executable),
            "--no-approve", "--no-mcp", "--no-extensions", "--no-skills", "--no-prompt-templates", "--no-themes",
            "--no-context-files", "--tools", ",".join(tools), "--append-system-prompt", role_prompt,
            "--session-dir", str(sessions), *(["--model", model] if model else [])]
    return args, sessions


def codex_arguments(layout, receipt, binding, identity, cwd, model, configuration, origin, history=None,
                    saved_state=None) -> tuple[list[str], Path]:
    executable = Path(receipt["recovery"]["selection"]["executable"]).resolve()
    source, files = configuration
    project_config = f'\n[projects.{toml_value(str(cwd))}]\ntrust_level = "trusted"\n'.encode()
    files = {**files, "config.toml": File(files["config.toml"].content + project_config, 0o600)}
    state = terminal_state(source, saved_state.name if saved_state else identity, files)
    temporary = checked_path(state, "tmp")
    private_directory(temporary, create=True)
    if cwd.joinpath(".codex").exists():
        raise LoungeError(3, "受管 Codex 暂不支持含项目级 .codex 配置的工作树。")
    item = presets.resolve(layout, receipt["preset"]["id"], receipt["preset"]["revision"])
    guidance = receipt["project"]["guidance"]
    hint = f"Read the project guidance at {cwd / guidance}." if guidance else ""
    instructions = preset_native.role_prompt(item.value, hint, receipt)
    operations = binding["operations"]
    flags = ["--no-daemon", "--strict-config", "--cd", str(cwd), "--sandbox", "danger-full-access",
             "--ask-for-approval", "on-request", "-c", 'web_search="disabled"', "-c", "mcp_servers={}",
             "-c", f"developer_instructions={toml_value(instructions)}",
             "-c", 'shell_environment_policy.inherit="core"']
    flags.extend(["-c", 'tui.notifications=["approval-requested","async-question","plan-mode-prompt"]',
                  "-c", 'tui.notification_method="osc9"', "-c", 'tui.notification_condition="always"'])
    caps = cli_capabilities.probe_codex_managed_terminal(str(executable))
    for feature in caps.disable_features:
        flags.extend(["--disable", feature])
    if "shell" not in operations:
        for feature in ("shell_tool", "unified_exec", "sleep_tool"):
            if not caps.features or ((entry := caps.features.get(feature)) is not None and entry.stage != "removed"):
                flags.extend(["--disable", feature])
    if "lounge-models.json" in files:
        flags.extend(["-c", f"model_catalog_json={toml_value(str(state / 'lounge-models.json'))}"])
    if model:
        flags.extend(["--model", model])
    command = [*sandbox_arguments(cwd, state, executable, operations), "/usr/bin/env", f"CODEX_HOME={state}",
               f"CODEX_INTERNAL_ORIGINATOR_OVERRIDE={origin}", f"TMPDIR={temporary}", str(executable)]
    return [*command, *(["resume"] if history else []), *flags, *([history[0]] if history else [])], state


def full_auto_arguments(
    harness: str,
    executable: Path,
    identity: str,
    cwd: Path,
    model: str | None,
    prompt: str | None,
    *,
    session_id: str | None = None,
    history: tuple[str, Path | None] | None = None,
    saved_state: Path | None = None,
    codex_origin: str | None = None,
) -> tuple[list[str], Path, Path, dict]:
    """Build sandbox-exec + full-auto CLI arguments for any supported interactive harness."""
    if harness not in SANDBOXED_HARNESSES:
        raise LoungeError(3, f"{harness} 暂不支持通过 Lounge 沙箱全自动入口启动。")
    operations = ["read", "write", "shell"]
    if harness == "pi":
        source, files = pi_configuration()
        state = terminal_state(source, saved_state.name if saved_state else identity, files)
        sessions = checked_path(state, "sessions")
        private_directory(sessions, create=True)
        temporary = checked_path(state, "tmp")
        private_directory(temporary, create=True)
        if history and history[1] is not None:
            sid, journal = history[0], history[1]
            session_flags = ["--session", str(journal)]
        else:
            sid = session_id or (history[0] if history else None)
            session_flags = ["--session", sid] if history and sid else (["--session-id", sid] if sid else [])
        args = [
            *sandbox_arguments(cwd, state, executable, operations),
            "/usr/bin/env", "-u", "TMUX", "-u", "TMUX_PANE",
            f"PI_CODING_AGENT_DIR={state}", f"TMPDIR={temporary}",
            str(executable), "--approve", "--session-dir", str(sessions),
            *session_flags, *(["--model", model] if model else []),
        ]
        if prompt:
            args.extend(["--", f"\n{prompt}" if prompt.startswith("@") else prompt])
        return args, state, source, {"nativeSession": sid, "historyDirectories": [str(sessions)]}

    if harness == "codex":
        source, files = codex_configuration()
        project_config = f'\n[projects.{toml_value(str(cwd))}]\ntrust_level = "trusted"\n'.encode()
        files = {**files, "config.toml": File(files["config.toml"].content + project_config, 0o600)}
        state = terminal_state(source, saved_state.name if saved_state else identity, files)
        temporary = checked_path(state, "tmp")
        private_directory(temporary, create=True)
        origin = codex_origin or f"lounge-terminal-{identity}"
        resume_id = history[0] if history else session_id
        args = [
            *sandbox_arguments(cwd, state, executable, operations),
            "/usr/bin/env", f"CODEX_HOME={state}",
            f"CODEX_INTERNAL_ORIGINATOR_OVERRIDE={origin}", f"TMPDIR={temporary}",
            str(executable),
            *(["resume"] if history else []),
            "--no-daemon", "--cd", str(cwd), "--sandbox", "danger-full-access",
            "--ask-for-approval", "never", "-c", 'shell_environment_policy.inherit="core"',
            "-c", 'tui.notifications=["approval-requested","async-question","plan-mode-prompt"]',
            "-c", 'tui.notification_method="osc9"', "-c", 'tui.notification_condition="always"',
            *(["--model", model] if model else []),
        ]
        if history and resume_id:
            args.append(resume_id)
        elif prompt:
            args.extend(["--", prompt])
        return args, state, source, {"nativeSession": resume_id, "codexHome": str(state), "codexOrigin": origin}

    if harness == "claude":
        source, files, env = claude_configuration(require_auth=True)
        state = terminal_state(source, saved_state.name if saved_state else identity, files)
        temporary = checked_path(state, "tmp")
        isolated_home = checked_path(state, "home")
        private_directory(temporary, create=True)
        private_directory(isolated_home, create=True)
        sid = history[0] if history else session_id
        env_pairs = [f"{k}={v}" for k, v in sorted(env.items())]
        args = [
            *sandbox_arguments(cwd, state, executable, operations),
            "/usr/bin/env", f"HOME={isolated_home}", f"CLAUDE_CONFIG_DIR={state}",
            f"TMPDIR={temporary}", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1", *env_pairs,
            str(executable), "--permission-mode", "bypassPermissions", "--dangerously-skip-permissions",
            *(["--resume", sid] if history and sid else (["--session-id", sid] if sid else [])),
            *(["--model", model] if model else []),
        ]
        if prompt:
            args.extend(["--", prompt])
        return args, state, source, {"nativeSession": sid}

    source, files, env = kimi_configuration(require_auth=True)
    state = terminal_state(source, saved_state.name if saved_state else identity, files)
    temporary = checked_path(state, "tmp")
    private_directory(temporary, create=True)
    sid = history[0] if history else None
    env_pairs = [f"{k}={v}" for k, v in sorted(env.items())]
    args = [
        *sandbox_arguments(cwd, state, executable, operations),
        "/usr/bin/env", f"KIMI_CODE_HOME={state}", f"TMPDIR={temporary}", *env_pairs,
        str(executable), "--auto",
        *(["--session", sid] if sid else []),
        *(["--model", model] if model else []),
    ]
    return args, state, source, {"nativeSession": sid}
