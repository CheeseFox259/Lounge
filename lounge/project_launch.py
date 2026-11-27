from __future__ import annotations

from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from .access import PERMISSIONS, ROLES, permission_facts, safe_grant_project
from .contracts import identifier
from .files import checked_path, write_document
from .layout import Layout
from . import preset_native, preset_sessions, presets
from .projects import find, home_operations, indexes, projection_condition
from .result import LoungeError, Result
from .status import HARNESSES


RECEIPT_LOCK_WAIT = 3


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
    with ExitStack() as lifetime:
        lifetime.enter_context(operations.locked({preset_sessions.launch_scope(operations, task)}))
        return launch_task(layout, operations, lifetime, harness, name, task, role, prompt,
                           as_json=as_json, clean_session=clean_session, plan_session=plan_session)


def launch_task(layout, operations, lifetime, harness, name, task, role, prompt, *, as_json, clean_session, plan_session):
    observer = None
    research_documents = None
    with operations.locked({operations.scope}):
        pending = operations.interrupted()
        if pending and pending["state"] not in {"completed", "rolled-back"}:
            raise LoungeError(3, "Project changes need recovery before launch", actions=("Run lounge doctor",))
        catalog = indexes(layout.home)
        project = find(catalog, name)
        projection = projection_condition(layout, project)
        _, receipt_file, selected = preset_sessions.read_receipt(layout, task, optional=True)
        if selected is not None:
            identity = selected["preset"]["id"]
            if role not in {identity, "default", identity.removeprefix(presets.PRODUCT_NAMESPACE)}:
                raise LoungeError(3, "Launch the exact task Preset in the Environment Receipt")
            recorded_role = selected["permissions"]["role"]
            selected = preset_sessions.selected_for_launch(layout, task, harness, project.id, recorded_role)
            _, conditions = preset_sessions.recheck(layout, selected)
            conditions.append(projection)
            operations.check_preconditions(conditions)
            route = selected["recovery"]["selection"]
            if plan_session and route["strategy"] == "antigravity-edit":
                raise LoungeError(3, "The selected Antigravity environment is a native edit task. Select a separate plan task.")
            item = presets.resolve(layout, identity, selected["preset"]["revision"])
        else:
            if role in {"backend", "frontend", "researcher"} or role not in ROLES:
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
        independent = selected is not None and route["strategy"] == "native-research"
        if independent:
            from . import research
            if not prompt or not prompt.strip():
                raise LoungeError(3, "Researcher requires a research question in --prompt")
            research_documents = research.evidence(layout, root, selected["capabilities"], conditions)
        elif prompt is not None and guidance is not None:
            prompt = f"Read the project guidance at {guidance}.\n\n{prompt}"
        pipes = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE} if as_json else {}
        antigravity_strategy = route["strategy"] if selected is not None and harness == "antigravity" else None
        capture_result = antigravity_strategy in {"native-plan", "antigravity-edit"} and prompt is not None
        if capture_result:
            pipes["stdout"] = subprocess.PIPE
        if selected is None:
            executable = shutil.which(HARNESSES[harness])
            if executable is None:
                raise LoungeError(3, f"Native CLI is missing: {HARNESSES[harness]}")
            command = [str(Path(executable).absolute()), *native_arguments(harness, prompt, clean_session=clean_session)]
        elif not independent:
            interactive_role = None
            interactive_profile = None
            if prompt is None:
                guidance_hint = f"Read the project guidance at {guidance} when starting the task." if guidance else ""
                interactive_role = preset_native.role_prompt(item.value, guidance_hint, selected)
                if harness == "kimi":
                    directory = lifetime.enter_context(tempfile.TemporaryDirectory(prefix="lounge-kimi-profile-"))
                    interactive_profile = Path(directory) / "lounge-task.md"
                    interactive_profile.write_text("---\nname: lounge-task\ndescription: Selected Lounge task environment\n---\n"
                                                   "${base_prompt}\n\n" + interactive_role, encoding="utf-8")
            prompt = preset_native.role_prompt(item.value, prompt, selected)
            native_session = selected["recovery"].get("nativeSession")
            if route["strategy"] == "wardrobe" and not native_session:
                observer = lifetime.enter_context(tempfile.TemporaryFile(mode="w+b"))
                pipes["pass_fds"] = (observer.fileno(),)
            command = preset_native.command(route, harness, prompt, clean_session=clean_session,
                                            native_session=native_session, observer=observer.fileno() if observer else None,
                                            interactive_role=interactive_role, interactive_profile=interactive_profile)
        if not independent:
            process = subprocess.Popen(command, cwd=root, text=True, **pipes)
    if independent:
        @contextmanager
        def check_research_launch():
            with operations.locked({operations.scope}):
                operations.check_preconditions(conditions)
                yield

        result = research.run(route["executable"], root, prompt, item.value["role"], research_documents,
                              launch_context=check_research_launch)
        native = result.facts["nativeLaunch"]
        native.update(harness=harness, project=project.id, task=task, role=role, configuration=route["strategy"], exitCode=0)
        selected.update(runtime=native["runtime"], model=native["model"],
                        verification={"state": "process-completed", "exitCode": 0,
                                      "citations": "quotes-and-locators-checked"})
        observed = "Claude returned a complete response with no built-in or MCP tools"
        if observed not in selected["evidence"]["native"]:
            selected["evidence"]["native"].append(observed)
        with operations.locked({operations.scope}, wait=RECEIPT_LOCK_WAIT):
            if preset_sessions.read_receipt(layout, task)[1] == receipt_file:
                write_document(checked_path(layout.state, preset_sessions.receipt_path(layout, task)), selected)
        result.facts["environment"] = selected
        return result
    # The child is active once created, so later revocations can proceed while it runs.
    with process:
        stdout, stderr = process.communicate()
    purpose = "edit" if antigravity_strategy == "antigravity-edit" else "plan"
    native_result, native_failure = preset_native.antigravity_result(stdout, purpose) if capture_result else (None, None)
    if capture_result and native_result is None:
        native_failure = f"Antigravity returned no terminal {purpose} result"
    if capture_result and not as_json:
        sys.stdout.write(stdout)
        sys.stdout.flush()
    configuration = "plan-session" if plan_session else "clean-session" if clean_session else "native"
    native = {"harness": harness, "project": project.id, "task": task, "role": role, "workingDirectory": project.path,
              "gitRoot": location["gitRoot"], "guidance": guidance, "exitCode": process.returncode,
              "permissionEnforcement": "unknown", "configuration": configuration}
    if as_json:
        native.update(stdout=stdout, stderr=stderr)
    if native_result is not None:
        native["nativeResult"] = native_result
    facts = {"nativeLaunch": native}
    if selected is not None:
        native["configuration"] = route["strategy"]
        if clean_session:
            native["nativeConfiguration"] = configuration
        selected["verification"] = {"state": "process-completed" if process.returncode == 0 else "process-failed",
                                    "exitCode": process.returncode}
        if native_result is not None:
            selected["verification"]["nativeResult"] = native_result
        if native_failure and process.returncode == 0:
            selected["verification"].update(state="native-result-failed", diagnostic=native_failure)
        if "Native CLI exit observed" not in selected["evidence"]["mechanical"]:
            selected["evidence"]["mechanical"].append("Native CLI exit observed")
        if route.get("runtimeVersion"):
            selected["runtime"] = route["runtimeVersion"]
        if observer is not None:
            observer.seek(0)
            try:
                session_file = json.loads(observer.read(65536))["file"]
                selected["recovery"]["nativeSession"] = preset_native.wardrobe_session(route, session_file, root)
                selected["evidence"]["native"].append("Wardrobe confirmed an indexed session bound to this exact revision and project")
            except (ValueError, KeyError, LoungeError) as error:
                selected["verification"]["nativeSession"] = "unverified"
                selected["verification"]["nativeSessionDiagnostic"] = str(error)
        with operations.locked({operations.scope}, wait=RECEIPT_LOCK_WAIT):
            name, current_receipt, _ = preset_sessions.read_receipt(layout, task)
            if current_receipt == receipt_file:
                write_document(checked_path(layout.state, name), selected)
        facts["environment"] = selected
    diagnostic = f"Native {harness} process exited with code {process.returncode}" if process.returncode else native_failure
    return Result(facts, ("nativePermissionEnforcement", "nativeModel", "nativeResourceVisibility"),
                  diagnostics=(diagnostic,) if diagnostic else (), code=int(diagnostic is not None))
