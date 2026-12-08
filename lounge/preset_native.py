from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess

from tools.presets import PI_ADAPTER, PI_TOOLS, PROJECT_SANDBOXES

from . import access, presets
from .contracts import HARNESSES, identifier
from .dependencies import dependency_state
from .files import checked_path, inspect_file
from .result import LoungeError


CODEX_PROJECT_SANDBOX = (
    "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral", "--sandbox", "workspace-write",
    "--skip-git-repo-check", "--json", "--strict-config",
    "--disable", "hooks", "--disable", "apps", "--disable", "plugins",
    "--disable", "computer_use", "--disable", "in_app_browser", "--disable", "code_mode",
    "--disable", "multi_agent", "--disable", "multi_agent_v2", "--disable", "skill_mcp_dependency_install",
    "-c", 'approval_policy="never"', "-c", 'web_search="disabled"', "-c", "mcp_servers={}",
    "-c", 'shell_environment_policy.inherit="core"',
    "-c", "sandbox_workspace_write.writable_roots=[]", "-c", "sandbox_workspace_write.network_access=false",
    "-c", "sandbox_workspace_write.exclude_tmpdir_env_var=true", "-c", "sandbox_workspace_write.exclude_slash_tmp=true",
)


def executable_condition(name):
    command = f"command:{name}"
    state = dependency_state(command)
    if state is None:
        raise LoungeError(3, f"Missing native command {name}")
    return {"kind": "dependency", "name": command, "expected": state}


def wardrobe_report(argv, *, cwd=None):
    try:
        inspected = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=15)
        report = json.loads(inspected.stdout or inspected.stderr)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        raise LoungeError(3, f"Pi Wardrobe could not inspect the exact native revision: {error}") from error
    if inspected.returncode or report.get("status") != "READY":
        raise LoungeError(3, report.get("diagnostic", "Pi Wardrobe revision is unavailable"))
    return report


def pi_wardrobe(layout, native_revision, item, prepared, allowed):
    identifier(native_revision)
    node = executable_condition("node")
    installation = Path(prepared["packageDirectory"])
    config = {}
    for flag, name in (("wardrobe-dir", "LOUNGE_WARDROBE_DIR"), ("agent-dir", "WARDROBE_NATIVE_AGENT_DIR"),
                       ("pi", "WARDROBE_PI_CLI")):
        value = os.environ.get(name)
        if not value or not Path(value).is_absolute():
            raise LoungeError(3, f"Set {name} to the native Pi Wardrobe location before selecting a revision")
        config[flag] = str(Path(value).resolve())
    launcher = checked_path(layout.product, "tools/preset-recovery.mjs")
    adapter = inspect_file(installation / PI_ADAPTER)
    skills = {path.parent.name: inspect_file(path).state()["sha256"] for path in (installation / "skills").glob("*/SKILL.md")}
    base = [node["expected"]["location"], str(launcher)]
    settings = [token for key, value in config.items() for token in (f"--{key}", value)]
    selection = [native_revision, "--preset", item.value["id"], "--adapter-digest", adapter.state()["sha256"],
                 "--skill-digests", json.dumps(skills, sort_keys=True), *settings]
    report = wardrobe_report([*base, "inspect-profile-pi", *selection])
    if report.get("revision") != native_revision:
        raise LoungeError(4, "Pi Wardrobe returned a different revision")
    expected_tools = [tool for capability in item.value["capabilities"] for tool in PI_TOOLS[capability]]
    if report.get("tools") != expected_tools or access.definition_permissions(item.value) - allowed:
        raise LoungeError(3, "The verified Pi revision's tools exceed the approved task scope or differ from the Preset")
    observed = {row["id"]: row for row in report["deviceRequirements"]}
    requirements = []
    for rule in item.value["deviceRequirements"]:
        status = observed.pop(rule["id"], None)
        if rule.get("kind") == "command" and (not status or status["kind"] != "command" or status["required"] != rule["required"]):
            raise LoungeError(3, "The verified Pi revision's Device Bindings differ from the Preset")
        requirements.append({"id": rule["id"], "required": rule["required"],
                             "state": status["state"] if status else "unsupported"})
    if observed:
        raise LoungeError(3, "The verified Pi revision declares extra Device Bindings")
    conditions = [node, presets.source_condition(launcher, inspect_file(launcher))]
    conditions.extend({"kind": "absolute-file", "path": source["path"], "expected": source["state"]}
                      for source in report["preconditions"])
    runtime = report["runtime"]
    route = {"strategy": "wardrobe", "nativeRevision": native_revision, "nativePlanDigest": report["digest"],
             "runtimeVersion": runtime, "argvPrefix": [*base, "run-profile-pi", *selection],
             "recoveryArgv": [*base, *settings], "tools": expected_tools}
    return route, conditions, requirements


def wardrobe_session(route, selector, cwd):
    report = wardrobe_report([*route["recoveryArgv"], "inspect-pi", selector], cwd=cwd)
    if (report["revision"] != route["nativeRevision"] or report["digest"] != route["nativePlanDigest"]
            or Path(report["project"]["cwd"]).resolve() != Path(cwd).resolve()):
        raise LoungeError(4, "The Wardrobe session differs from the selected Preset or project")
    return identifier(report["sessionId"], code=4)


def selected_pi_skills(layout, names, groups):
    skills = {}
    conditions = []
    for row in groups:
        for name, path in row["skills"].items():
            if name in skills:
                raise LoungeError(4, f"Selected Workbench revisions overlap on skill {name}")
            skills[name] = path
    for name in dict.fromkeys(names):
        if not re.fullmatch(r"[a-z][a-z0-9-]*", name):
            raise LoungeError(3, f"No scope-safe native skill projection for {name!r}")
        if name in skills:
            continue
        path = checked_path(layout.product, f"skills/upstream/matt/{name}/SKILL.md")
        if file := inspect_file(path):
            skills[name] = str(path)
            conditions.append(presets.source_condition(path, file))
    return skills, conditions


def selection(layout, item, harness, prepared, allowed, *, native_revision, allow_fallback, allow_degraded, groups,
              native_edit=False):
    value = item.value
    strategy = prepared["strategy"]
    if native_revision and harness != "pi":
        raise LoungeError(2, "--native-revision applies only to Pi Wardrobe")
    if native_edit and (harness != "antigravity" or strategy != "native-plan"):
        raise LoungeError(2, "--native-edit requires an Antigravity Preset with a native plan adapter")
    if harness == "pi" and native_revision:
        route, conditions, requirements = pi_wardrobe(layout, native_revision, item, prepared, allowed)
        degradations = []
        if value.get("skillSummaries"):
            degradations.append("Model-visible skill summaries require a Pi runtime observation")
    else:
        requirements = [{"id": rule["id"], "required": rule["required"], "state": "unsupported"}
                        for rule in value["deviceRequirements"]]
        required = [row["id"] for row in requirements if row["required"]]
        if required:
            raise LoungeError(3, f"Required device bindings cannot be verified on this route: {', '.join(required)}")
        if not allow_fallback:
            raise LoungeError(3, "Select an exact native Wardrobe revision or explicitly accept the native fallback")
        executable = executable_condition(HARNESSES[harness])
        conditions = [executable]
        route = {"strategy": "pi-direct" if harness == "pi" else strategy,
                 "executable": executable["expected"]["location"], "runtimeIdentity": executable["expected"]}
        degradations = []
        if harness == "pi":
            if access.definition_permissions(value) - allowed:
                raise LoungeError(3, "This Pi Preset declares tools outside the approved task scope")
            adapter = Path(prepared["packageDirectory"]) / PI_ADAPTER
            skills, skill_conditions = selected_pi_skills(layout, value.get("skillSummaries", []), groups)
            route.update(extension=str(adapter), skills=skills,
                         tools=[tool for capability in value["capabilities"] for tool in PI_TOOLS[capability]])
            conditions.extend(skill_conditions)
            if missing := set(value.get("skillSummaries", [])) - set(skills):
                degradations.extend(f"Unavailable native skill {identity}" for identity in sorted(missing))
        elif strategy == "native-coding":
            if allowed != access.PERMISSIONS:
                raise LoungeError(3, "The native coding fallback requires this task to allow read, write, and shell")
            degradations.append("Native configuration and model-visible resources remain Harness-owned")
        elif strategy in PROJECT_SANDBOXES:
            if allowed != access.PERMISSIONS:
                raise LoungeError(3, "The native project sandbox requires approved read, write, and shell")
            route["arguments"] = list(CODEX_PROJECT_SANDBOX)
            if value.get("skillSummaries"):
                degradations.append("Declared skill summaries are not injected into the native task")
        elif strategy == "native-research":
            from .research import sandbox_condition
            if allowed != {"read", "shell"} or groups or value.get("skillSummaries"):
                raise LoungeError(3, "Researcher requires read and Toolbox execution without writes or extra native resources")
            conditions.append(sandbox_condition())
        elif strategy == "native-plan":
            if native_edit:
                if allowed != access.PERMISSIONS:
                    raise LoungeError(3, "The Antigravity edit route requires approved read, write, and shell")
                route.update(strategy="antigravity-edit", arguments=["--sandbox", "--mode", "accept-edits", "--new-project"])
                degradations.append("Antigravity owns the new native project, permissions, and model-visible resources")
            else:
                degradations.append("Antigravity plans in a sandboxed native session. Completion requiring project edits needs a separate path.")
        else:
            raise LoungeError(3, f"No task launch route for {harness}")
    if any(rule["required"] and rule["state"] != "available" for rule in requirements):
        raise LoungeError(3, "Missing required Pi Wardrobe device binding")
    optional = [row["id"] for row in requirements if row["state"] != "available"]
    incompatible = value["customizations"] or value.get("extensions") or value["modelPreference"]
    if (optional or incompatible) and not allow_degraded:
        raise LoungeError(3, "Explicitly review unavailable optional bindings, Customizations, extensions, or model preferences with --allow-degraded")
    degradations.extend(f"Optional device binding unavailable: {identity}" for identity in optional)
    if incompatible:
        degradations.append("Unresolved Customizations, extensions, or model preferences remain declared only")
    return route, conditions, requirements, degradations


def role_prompt(value, prompt, environment=None):
    if prompt is None:
        return None
    role = value["role"]
    additions = []
    if environment is not None:
        for entry in environment["resources"]:
            if entry["kind"] == "compatibility-group":
                additions.append(f"Reviewed Workbench group skill documents: {json.dumps(entry['skills'], sort_keys=True)}")
        for entry in environment["capabilities"]:
            if entry.get("executionPolicy") == "manual-external":
                continue
            fields = ("id", "method", "resource", "argv", "inputs", "outputs", "operations")
            additions.append("Approved Toolbox handoff: " + json.dumps({field: entry[field] for field in fields}))
            if entry.get("invocationGuard") and entry["id"] == "agent-lounge/docx":
                additions.append("Run the handoff argv as given. For a DOCX write, append one or more --text arguments.")
            if entry.get("invocationGuard") and entry["id"] == "agent-lounge/xlsx":
                additions.append("Run the handoff argv as given. For an XLSX cell selection, append --sheet and --range, with optional --sum.")
            if entry["method"] in {"new-session", "independent-session"}:
                additions.append("This capability requires its separate recorded native route. Leave it inactive in this session.")
    return "\n".join([f"Selected task role: {value['name']}", *role["instructions"],
                      f"Expected output: {role['output']}", f"Completion: {role['completion']}", *additions, "", prompt])


def antigravity_result(stdout, purpose):
    for line in reversed(stdout.splitlines()):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("event") != "result":
            continue
        result = event.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("status"), str):
            continue
        status = result["status"]
        response = result.get("response")
        available = isinstance(response, str) and bool(response.strip())
        diagnostic = None
        if status != "SUCCESS":
            diagnostic = f"Antigravity reported an unsuccessful {purpose} result"
        elif not available:
            diagnostic = f"Antigravity returned an empty {purpose} response"
        return {"status": status, "responseAvailable": available}, diagnostic
    return None, None


def command(route, harness, prompt, *, clean_session=False, native_session=None, observer=None, interactive_role=None,
            interactive_profile=None, model=None):
    argv = _command(route, harness, prompt, clean_session=clean_session, native_session=native_session,
                    observer=observer, interactive_role=interactive_role, interactive_profile=interactive_profile)
    if model is None:
        return argv
    # Wardrobe passes the arguments after its separator through to Pi.
    start = argv.index("--") + 1 if route["strategy"] == "wardrobe" else 1
    if harness == "codex" and argv[start:start + 1] == ["exec"]:
        start += 1
    return [*argv[:start], "--model", model, *argv[start:]]


def _command(route, harness, prompt, *, clean_session=False, native_session=None, observer=None, interactive_role=None,
            interactive_profile=None):
    from .project_launch import native_arguments
    strategy = route["strategy"]
    if interactive_role is not None:
        initial_message = (interactive_role + "\n\nAcknowledge the selected environment and wait for the user to give a task. "
                           "Use tools only after the user gives a task.")
    if strategy == "wardrobe":
        if native_session:
            prefix = [*route["recoveryArgv"], "resume-pi", native_session]
        else:
            prefix = [*route["argvPrefix"], "--session-observer-fd", str(observer)]
        return [*prefix, "--plan-digest", route["nativePlanDigest"], "--",
                *(["--print", prompt] if prompt is not None else [initial_message] if interactive_role is not None else [])]
    executable = route["executable"]
    if strategy in PROJECT_SANDBOXES:
        if prompt is None:
            raise LoungeError(3, "The native project sandbox requires a task prompt")
        return [executable, *route["arguments"], "--", prompt]
    if strategy == "antigravity-edit":
        if prompt is None:
            return [executable, *route["arguments"], f"--prompt-interactive={initial_message}"]
        return [executable, *route["arguments"], "--disable-slash-commands", "--output-format", "stream-json",
                f"--print={prompt}"]
    if strategy == "pi-direct":
        arguments = ["--no-extensions", "--no-skills", "--no-mcp", "--tools", ",".join(route["tools"]),
                     "--extension", route["extension"]]
        for path in route["skills"].values():
            arguments.extend(["--skill", path])
        if interactive_role is not None:
            arguments.extend(["--append-system-prompt", interactive_role])
        return [executable, *arguments, *native_arguments(harness, prompt, clean_session=False)]
    if strategy == "native-plan" and prompt is not None:
        return [executable, "--sandbox", "--mode", "plan", "--output-format", "stream-json", "--print", prompt]
    if strategy == "native-coding" and harness == "claude" and prompt is not None:
        return [executable, "--print", "--safe-mode", "--permission-mode", "acceptEdits", "--permission-prompts", "none",
                "--output-format", "stream-json", "--verbose", "--", prompt]
    if interactive_role is not None:
        if harness == "claude":
            return [executable, "--append-system-prompt", interactive_role]
        if harness == "kimi":
            return [executable, "--agent-file", str(interactive_profile)]
        if harness == "antigravity":
            return [executable, "--sandbox", "--mode", "plan", f"--prompt-interactive={initial_message}"]
        if harness == "codex":
            return [executable, *native_arguments(harness, None, clean_session=False), "--", initial_message]
    return [executable, *native_arguments(harness, prompt, clean_session=clean_session)]
