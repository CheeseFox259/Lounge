from __future__ import annotations

from contextlib import nullcontext
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import tomllib

from .result import LoungeError
from .status import HARNESSES


SANDBOX = Path("/usr/bin/sandbox-exec")
TIMEOUT = 120
CLAUDE_PROVIDER_ENV = {
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_FABLE_MODEL",
}


def run_confined(command: list[str], scratch: Path, cwd: Path, environment: dict[str, str], project: Path,
                 *, timeout: int, request: str | None = None, launch_context=nullcontext) -> subprocess.CompletedProcess:
    if not SANDBOX.is_file():
        raise LoungeError(3, "Reviewer requires the macOS filesystem sandbox")
    profile = (f"(version 1) (allow default) (deny file-write*) "
               f"(allow file-write* (subpath {json.dumps(str(scratch), ensure_ascii=False)}) (literal \"/dev/null\")) "
               f"(deny file-read* (subpath {json.dumps(str(project), ensure_ascii=False)})) "
               f"(deny file-write* (subpath {json.dumps(str(cwd), ensure_ascii=False)}))")
    with launch_context():
        process = subprocess.Popen([str(SANDBOX), "-p", profile, *command], cwd=cwd, env=environment,
                                   text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   stdin=subprocess.PIPE if request is not None else subprocess.DEVNULL,
                                   start_new_session=True)
    with process:
        try:
            output, errors = process.communicate(request, timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            # Do not include submitted code or credentials from the native command in diagnostics.
            raise subprocess.TimeoutExpired(command[0], timeout) from None
    return subprocess.CompletedProcess(command[:1], process.returncode, output, errors)


def state_path(variable: str, default: str) -> Path:
    return Path(os.environ.get(variable, Path.home() / default)).expanduser().resolve()


def object_file(path: Path) -> dict:
    if not path.is_file():
        return {}
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError(f"Invalid native {path.name} document")
    return value


def auth_link(source_directory: Path, target_directory: Path, *names: str) -> None:
    target_directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        source = source_directory / name
        if source.exists():
            (target_directory / name).symlink_to(source.resolve())


def selected_pi_model() -> str | None:
    config = object_file(state_path("PI_CODING_AGENT_DIR", ".pi/agent") / "settings.json")
    provider, model = config.get("defaultProvider"), config.get("defaultModel")
    return f"{provider}/{model}" if isinstance(provider, str) and isinstance(model, str) else None


def pi_provider(provider: str) -> tuple[dict | None, dict | None]:
    source = state_path("PI_CODING_AGENT_DIR", ".pi/agent")
    configs = object_file(source / "models.json").get("providers", {})
    credentials = object_file(source / "auth.json")
    return ({"providers": {provider: configs[provider]}} if provider in configs else None,
            credentials.get(provider))


def base_environment(scratch: Path) -> dict[str, str]:
    keys = {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "SSL_CERT_FILE", "SSL_CERT_DIR",
            "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "TERM"}
    environment = {key: os.environ[key] for key in keys if key in os.environ}
    for key, child in (("HOME", "home"), ("TMPDIR", "tmp"), ("XDG_CONFIG_HOME", "config"),
                       ("XDG_STATE_HOME", "state"), ("XDG_DATA_HOME", "data"), ("XDG_CACHE_HOME", "cache")):
        directory = scratch / child
        directory.mkdir()
        environment[key] = str(directory)
    return environment


def codex_command(scratch: Path, environment: dict[str, str], model: str | None) -> list[str]:
    home = scratch / "codex"
    auth_link(state_path("CODEX_HOME", ".codex"), home, "auth.json")
    environment["CODEX_HOME"] = str(home)
    if "OPENAI_API_KEY" in os.environ:
        environment["OPENAI_API_KEY"] = os.environ["OPENAI_API_KEY"]
    return ["--ask-for-approval", "never", "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral",
            "--disable", "shell_tool", "--disable", "unified_exec", "--disable", "sleep_tool", "--disable", "plugins",
            "--disable", "hooks", "--disable", "multi_agent_v2", "--disable", "multi_agent", "--disable", "apps",
            "-c", 'web_search="disabled"',
            "--sandbox", "read-only", "--skip-git-repo-check", "--json", *(["--model", model] if model else []), "-"]


def claude_command(scratch: Path, environment: dict[str, str], model: str | None, system: str) -> list[str]:
    home = scratch / "claude"
    source = state_path("CLAUDE_CONFIG_DIR", ".claude")
    settings = object_file(source / "settings.json")
    provider = settings.get("env", {})
    if not isinstance(provider, dict):
        raise ValueError("Invalid Claude provider settings")
    auth_link(source, home, ".credentials.json")
    environment.update(CLAUDE_CONFIG_DIR=str(home), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
    for key in CLAUDE_PROVIDER_ENV:
        value = os.environ.get(key, provider.get(key))
        if isinstance(value, str):
            environment[key] = value
    model = model or settings.get("model")
    return ["--safe-mode", "--restricted", "--setting-sources", "", "--permission-mode", "dontAsk", "--tools", "",
            "--strict-mcp-config", "--no-session-persistence", "--no-chrome", "--disable-slash-commands",
            "--print", "--verbose", "--output-format", "stream-json", "--system-prompt", system,
            *(["--model", model] if model else [])]


def toml_value(value: object) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if type(value) in {bool, int, float}:
        return json.dumps(value).lower()
    if isinstance(value, list):
        return "[" + ", ".join(map(toml_value, value)) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{toml_value(key)} = {toml_value(item)}" for key, item in value.items()) + " }"
    raise ValueError("Unsupported native Kimi provider configuration value")


def kimi_command(scratch: Path, environment: dict[str, str], model: str | None, system: str, request: str) -> list[str]:
    home = scratch / "kimi"
    source = state_path("KIMI_CODE_HOME", ".kimi-code")
    auth_link(source, home, "credentials", "oauth", "device_id", "region")
    environment.update(KIMI_CODE_HOME=str(home), KIMI_DISABLE_TELEMETRY="1")
    for key in ("KIMI_MODEL_NAME", "KIMI_MODEL_API_KEY", "KIMI_MODEL_BASE_URL", "KIMI_MODEL_PROVIDER_TYPE",
                "KIMI_CODE_REGION_MARKER"):
        if key in os.environ:
            environment[key] = os.environ[key]
    config = source / "config.toml"
    if config.is_file() and "KIMI_MODEL_NAME" not in environment:
        source_config = tomllib.loads(config.read_text())
        model = model or source_config.get("default_model")
        record = source_config.get("models", {}).get(model)
        if not isinstance(record, dict) or record.get("provider") not in source_config.get("providers", {}):
            raise ValueError("Select a model alias with a configured Kimi provider")
        provider = record["provider"]
        selected = {"default_model": model, "models": {model: record},
                    "providers": {provider: source_config["providers"][provider]},
                    "thinking": {"enabled": False}}
        (home / "config.toml").write_text("\n".join(f"{key} = {toml_value(value)}" for key, value in selected.items()))
    agent = scratch / "reviewer.md"
    agent.write_text("---\nname: reviewer\ndescription: Evidence-only review\ntools: []\n---\n" + system + "\n")
    return ["--agent-file", str(agent), "--skills-dir", str(scratch / "scope"), "--output-format", "stream-json",
            *(["--model", model] if model else []), "--prompt", request]


def result_json(text: str) -> dict:
    matched = re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", text, re.DOTALL)
    value = json.loads(matched[1] if matched else text)
    if not isinstance(value, dict):
        raise ValueError("Expected one structured Reviewer result")
    return value


def codex_result(events: list[dict]) -> tuple[str, str]:
    items = [event["item"] for event in events if event.get("type") in {"item.started", "item.updated", "item.completed"}]
    if any(item.get("type") not in {"agent_message", "reasoning"} for item in items):
        raise ValueError("Codex emitted a tool action outside the Reviewer boundary")
    completed = [event["item"] for event in events if event.get("type") == "item.completed"]
    responses = [item["text"] for item in completed if item["type"] == "agent_message"]
    if not responses or not any(event.get("type") == "turn.completed" for event in events):
        raise ValueError("Codex did not complete the review turn")
    return responses[-1], "unknown"


def claude_result(events: list[dict]) -> tuple[str, str]:
    initialization = [event for event in events if event.get("type") == "system" and event.get("subtype") == "init"]
    if len(initialization) != 1 or any(initialization[0].get(key) != [] for key in ("tools", "mcp_servers")):
        raise ValueError("Claude did not attest to an empty built-in and MCP tool list")
    results = [event["result"] for event in events if event.get("type") == "result" and event.get("subtype") == "success"]
    if len(results) != 1 or any(part.get("type") == "tool_use" for event in events if event.get("type") == "assistant"
                                for part in event["message"].get("content", [])):
        raise ValueError("Claude did not return a complete tool-free result")
    return results[0], initialization[0].get("model") or "unknown"


def kimi_result(events: list[dict]) -> tuple[str, str]:
    if any(event.get("role") == "tool" or "tool_calls" in event or "tool_call_id" in event for event in events):
        raise ValueError("Kimi emitted a tool action outside the Reviewer boundary")
    responses = [event["content"] for event in events if event.get("role") == "assistant" and event.get("content")]
    if not responses:
        raise ValueError("Kimi did not return a complete tool-free result")
    return "".join(responses), "unknown"


def run_native_review(harness: str, model: str | None, system: str, request: dict, project: Path, *,
                      launch_context=nullcontext) -> dict:
    return run_native_analysis(harness, model, system, request, project, label="Reviewer", launch_context=launch_context)


def run_native_analysis(harness: str, model: str | None, system: str, request: dict, project: Path, *,
                        label: str, executable: str | None = None, launch_context=nullcontext) -> dict:
    if harness == "antigravity":
        raise LoungeError(3, "The Antigravity Reviewer requires a mechanically restricted independent route")
    executable = executable or shutil.which(HARNESSES[harness])
    if executable is None:
        raise LoungeError(3, f"Native CLI is missing: {HARNESSES[harness]}")
    text = json.dumps(request, ensure_ascii=False, indent=0)
    with tempfile.TemporaryDirectory(prefix=f"lounge-{label.lower()}-") as directory:
        scratch = Path(directory).resolve()
        cwd = scratch / "scope"
        cwd.mkdir()
        environment = base_environment(scratch)
        if harness == "claude":
            flags = claude_command(scratch, environment, model, system)
            parser, stdin, control = claude_result, text, "Restricted mode, no tools, strict empty MCP configuration"
        elif harness == "codex":
            flags = codex_command(scratch, environment, model)
            parser, stdin, control = codex_result, f"{system}\n\n{text}", "Native read-only mode and tools disabled"
        else:
            flags = kimi_command(scratch, environment, model, system, text)
            parser, stdin, control = kimi_result, None, "Private Native State and evidence-only agent with an empty tool list"
        version = run_confined([executable, "--version"], scratch, cwd, environment, project, timeout=15)
        observed_version = (version.stdout or "").strip() if version.returncode == 0 else ""
        observed_version = observed_version or "unknown"
        run = run_confined([executable, *flags], scratch, cwd, environment, project, timeout=TIMEOUT, request=stdin,
                           launch_context=launch_context)
        if run.returncode:
            raise ValueError(f"Native CLI ended with exit status {run.returncode}; check isolated provider authentication")
    events = [json.loads(line) for line in run.stdout.splitlines() if line.strip()]
    answer, observed_model = parser(events)
    return {"runtime": observed_version, "model": observed_model, "requestedModel": model,
            "tools": [], "permissionControl": control, "result": result_json(answer)}
