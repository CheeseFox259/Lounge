from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

from .access import PERMISSIONS, ROLES, permission_facts, safe_grant_project
from .contracts import identifier
from .files import checked_path, write_document
from .layout import Layout
from . import preset_native, preset_sessions, presets
from .projects import find, home_operations, indexes
from .result import LoungeError, Result
from .status import HARNESSES


def native_arguments(harness: str, prompt: str | None, *, clean_session: bool) -> list[str]:
    if harness == "codex":
        sandbox = ["--sandbox", "workspace-write"]
        if prompt is None:
            return sandbox
        configuration = ["--ignore-user-config", "--ephemeral"] if clean_session else []
        return ["exec", *configuration, *sandbox, "--skip-git-repo-check", "--", prompt]
    if harness == "antigravity":
        mode = ["--sandbox", "--mode", "plan"]
        return mode if prompt is None else [*mode, f"--print={prompt}"]
    if prompt is None:
        return []
    if harness == "kimi":
        return [f"--prompt={prompt}", "--output-format", "stream-json"]
    return ["--print", "--", prompt]


def launch(layout: Layout, harness: str, name: str | None, task: str | None,
           role: str | None, prompt: str | None, *, as_json: bool, clean_session: bool = False,
           plan_session: bool = False) -> Result:
    if name is None or task is None or role is None:
        raise LoungeError(2, "Project launch requires --project NAME, --task ID, and --preset ROLE")
    if role in {"reviewer", "agent-lounge/reviewer"}:
        raise LoungeError(3, "Use the dedicated read-only route: lounge door review")
    if harness not in HARNESSES:
        raise LoungeError(2, f"Unknown Harness: {harness}")
    identifier(task)
    if as_json and prompt is None:
        raise LoungeError(2, "Use --prompt for a JSON result, or start the native interactive session without --json")
    if clean_session and (harness != "codex" or prompt is None):
        raise LoungeError(2, "--clean-session requires a Codex --prompt launch")
    if plan_session and harness != "antigravity":
        raise LoungeError(2, "--plan-session requires the Antigravity CLI")
    operations = home_operations(layout)
    if not operations.directory.is_dir():
        raise LoungeError(3, "Project launch requires an approved device grant and task scope")
    with operations.locked({operations.scope}):
        pending = operations.interrupted()
        if pending and pending["state"] not in {"completed", "rolled-back"}:
            raise LoungeError(3, "Project changes need recovery before launch", actions=("Run lounge doctor",))
        catalog = indexes(layout.home)
        project = find(catalog, name)
        _, receipt_file, selected = preset_sessions.read_receipt(layout, task, optional=True)
        if selected is not None:
            identity = selected["preset"]["id"]
            if role not in {identity, "default", identity.removeprefix(presets.PRODUCT_NAMESPACE)}:
                raise LoungeError(3, "Launch the exact task Preset in the Environment Receipt")
            recorded_role = selected["permissions"]["role"]
            selected = preset_sessions.selected_for_launch(layout, task, harness, project.id, recorded_role)
            _, conditions = preset_sessions.recheck(layout, selected)
            operations.check_preconditions(conditions)
            route = selected["recovery"]["selection"]
        else:
            if role == "backend" or role not in ROLES:
                raise LoungeError(3, "Select the task environment with lounge preset use before launching")
            if harness == "antigravity" and not plan_session:
                raise LoungeError(3, "Use --plan-session for Antigravity launch from the registered directory")
            recorded_role = role
        permissions = permission_facts(layout, project, harness, task, recorded_role)
        binding = permissions["deviceBinding"]
        if binding == "drift":
            raise LoungeError(4, f"The approved project directory changed: {project.path}")
        if binding == "legacy":
            raise LoungeError(3, "Review and apply the device grant again to bind it to the project directory")
        if selected is None and set(permissions["effectiveOperations"]) != PERMISSIONS:
            raise LoungeError(3, "This launch needs an approved matching task and device scope with read, write, and shell")
        location = safe_grant_project(layout, project, catalog)
        root = Path(project.path)
        guidance = str(root / project.guidance) if project.guidance else None
        if prompt is not None and guidance is not None:
            prompt = f"Read the project guidance at {guidance}.\n\n{prompt}"
        if selected is None:
            executable = shutil.which(HARNESSES[harness])
            if executable is None:
                raise LoungeError(3, f"Native CLI is missing: {HARNESSES[harness]}")
            command = [str(Path(executable).absolute()), *native_arguments(harness, prompt, clean_session=clean_session)]
        else:
            item = presets.resolve(layout, identity, selected["preset"]["revision"])
            prompt = preset_native.role_prompt(item.value, prompt)
            command = preset_native.command(route, harness, prompt, clean_session=clean_session)
        pipes = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE} if as_json else {}
        process = subprocess.Popen(command, cwd=root, text=True, **pipes)
    # The child is active once created, so later revocations can proceed while it runs.
    with process:
        stdout, stderr = process.communicate()
    configuration = "plan-session" if plan_session else "clean-session" if clean_session else "native"
    native = {"harness": harness, "project": project.id, "task": task, "role": role, "workingDirectory": project.path,
              "gitRoot": location["gitRoot"], "guidance": guidance, "exitCode": process.returncode,
              "permissionEnforcement": "unknown", "configuration": configuration}
    if as_json:
        native.update(stdout=stdout, stderr=stderr)
    facts = {"nativeLaunch": native}
    if selected is not None:
        native["configuration"] = route["strategy"]
        if clean_session:
            native["nativeConfiguration"] = configuration
        selected["verification"] = {"state": "process-completed" if process.returncode == 0 else "process-failed",
                                    "exitCode": process.returncode}
        selected["evidence"]["mechanical"].append("Native CLI exit observed")
        if route.get("runtimeVersion"):
            selected["runtime"] = route["runtimeVersion"]
        with operations.locked({operations.scope}):
            name, current_receipt, _ = preset_sessions.read_receipt(layout, task)
            if current_receipt == receipt_file:
                write_document(checked_path(layout.state, name), selected)
        facts["environment"] = selected
    return Result(facts, ("nativePermissionEnforcement", "nativeModel", "nativeResourceVisibility"),
                  diagnostics=(f"Native {harness} process exited with code {process.returncode}",)
                  if process.returncode else (), code=int(process.returncode != 0))
