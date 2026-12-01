from __future__ import annotations

import argparse
from contextlib import contextmanager
from pathlib import Path
import subprocess

from tools.reviewer import MAX_FILES, MODEL_ID, checked_result, git, require, review_instructions, scoped_sources

from .access import (PERMISSIONS, document_at, grant_binding, grants, local_path, location_condition, permission_facts,
                     safe_grant_project, task_scope_record)
from .changes import file_record
from .contracts import environment_receipt, identifier
from .files import checked_path, digest, payload, write_document
from .layout import Layout
from .preset_sessions import read_receipt
from .presets import is_independent_reviewer, prepared, resolve
from .projects import catalog_precondition, find, home_operations, indexes, projection_condition
from .result import LoungeError, Result
from .reviewer_native import run_native_review, selected_pi_model
from .status import HARNESSES


def review_permissions(layout, project, task, preset, requested_harness, harness):
    scope_path = local_path(layout, "tasks", task)
    scope_file, recorded = document_at(layout, scope_path)
    identity = preset.value["id"]
    roles = {identity, "reviewer"} if identity == "agent-lounge/reviewer" else {identity}
    revision = preset.revision if preset.owner == "product" else None
    if (recorded is None or (scope := task_scope_record(recorded))["role"] not in roles
            or scope.get("presetRevision", revision) != preset.revision):
        raise LoungeError(3, "The Reviewer Preset and exact revision must match the approved task scope")
    permissions = permission_facts(layout, project, requested_harness, task, scope["role"])
    if permissions["deviceBinding"] != "current" or PERMISSIONS.intersection(permissions["effectiveOperations"]) != {"read"}:
        raise LoungeError(3, "Reviewer requires an approved current device grant and a matching Reviewer task scope")
    grant_path, grant_file, device = grants(layout, project)
    grant = device.get(harness)
    if grant is None or grant_binding(project, grant) != "current" or "read" not in grant["operations"]:
        raise LoungeError(3, "Reviewer fallback requires its own current device grant for project reads")
    checks = [{"kind": "file", "owner": "local-state", "path": path, "expected": file_record(file)}
              for path, file in ((scope_path, scope_file), (grant_path, grant_file))]
    return scope["role"], [*checks, location_condition(project, grant["location"])]


def project_record(project):
    return {"id": project.id, "path": project.path, "guidance": project.guidance}


def check_review_preset(preset):
    if not is_independent_reviewer(preset.value):
        raise LoungeError(3, "Reviewer requires a read-only, non-delegating Preset with no executable resources or required device bindings")


def review_restore_checks(layout, receipt):
    reference = receipt["preset"]
    preset = resolve(layout, reference["id"], reference["revision"])
    check_review_preset(preset)
    catalog = indexes(layout.home)
    project = find(catalog, receipt["project"]["id"])
    if project_record(project) != receipt["project"]:
        raise LoungeError(4, "The Reviewer project registration has changed")
    harness = receipt["harness"]
    role, checks = review_permissions(layout, project, receipt["taskId"], preset,
                                      receipt["recovery"]["requestedHarness"], harness)
    if role != receipt["permissions"]["role"]:
        raise LoungeError(4, "The approved Reviewer task role has changed")
    if preset.owner == "home":
        _, installation_checks = prepared(layout, preset, harness)
        checks.extend(installation_checks)
    return [*checks, catalog_precondition(catalog, []), preset.condition(), projection_condition(layout, project)]


def run_review(layout: Layout, args: argparse.Namespace) -> Result:
    if not args.authorized:
        raise LoungeError(3, "Explicitly authorize this independent Reviewer run with --authorized")
    if args.harness not in HARNESSES:
        raise LoungeError(2, f"Unknown Harness: {args.harness}")
    if args.fallback and args.harness != "antigravity":
        raise LoungeError(2, "--fallback is available for Antigravity")
    harness = args.fallback or args.harness
    if args.provider_config is not None and harness != "pi":
        raise LoungeError(2, "--provider-config is available for Pi")
    if not args.goal.strip() or len(args.goal.encode()) > 4096:
        raise LoungeError(2, "Supply a review objective up to 4096 bytes")
    identifier(args.task)
    operations = home_operations(layout)
    if not operations.directory.is_dir():
        raise LoungeError(3, "Reviewer requires an approved device grant and Reviewer task scope")
    with operations.locked({operations.scope}):
        pending = operations.interrupted()
        if pending and pending["state"] not in {"completed", "rolled-back"}:
            raise LoungeError(3, "Recover unfinished project changes before running Reviewer")
        catalog = indexes(layout.home)
        project = find(catalog, args.project)
        preset = resolve(layout, args.preset, args.revision)
        check_review_preset(preset)
        role, checks = review_permissions(layout, project, args.task, preset, args.harness, harness)
        if harness == "antigravity":
            raise LoungeError(3, "Antigravity cannot enforce the Reviewer tool boundary. Select an independent alternative with --fallback codex, claude, pi, or kimi.")
        if preset.owner == "home":
            _, installation_checks = prepared(layout, preset, harness)
            checks.extend(installation_checks)
        name, previous_file, previous = read_receipt(layout, args.task, optional=True)
        if previous is not None:
            prior_owner = (previous["project"], previous["preset"], previous["permissions"]["role"],
                           previous["recovery"].get("requestedHarness", previous["harness"]))
            expected_owner = (project_record(project), preset.reference(), role, args.harness)
            if (prior_owner != expected_owner or previous["recovery"].get("strategy") not in
                    {"independent-review", "task-environment"} or previous["resources"] or previous["capabilities"]):
                raise LoungeError(3, "This Environment Receipt belongs to a different task environment. Use a new task ID.")
            if previous["recovery"].get("state") == "released":
                raise LoungeError(3, "Restore the released Reviewer environment with lounge preset restore before running it")
        location = safe_grant_project(layout, project, catalog)
        repo = Path(project.path)
        if location["gitRoot"] != str(repo):
            raise LoungeError(3, "Reviewer requires a registered Git worktree root")
        checks.extend([catalog_precondition(catalog, []), preset.condition(), projection_condition(layout, project)])
        if project.guidance:
            args.guidance = list(dict.fromkeys([project.guidance, *args.guidance]))
        if len(args.file) + len(args.guidance) > MAX_FILES:
            raise LoungeError(2, f"Reviewer scope allows up to {MAX_FILES} explicit files")
        try:
            base = git(repo, "rev-parse", "--verify", "--end-of-options", f"{args.base}^{{commit}}").decode().strip()
            before, after, patch = scoped_sources(args, repo, base)
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            raise LoungeError(4, f"Could not freeze the Reviewer scope: {error}") from error

    request = {"objective": args.goal, "base": base, "codeFiles": args.file, "guidanceFiles": args.guidance,
               "scopedPatch": patch, "workingTree": after, "baseTree": before}
    scope_digest = digest(payload(request))

    @contextmanager
    def check_review_launch():
        with operations.locked({operations.scope}):
            pending = operations.interrupted()
            if pending and pending["state"] not in {"completed", "rolled-back"}:
                raise LoungeError(3, "Recover unfinished project changes before running Reviewer")
            operations.check_preconditions(checks)
            if read_receipt(layout, args.task, optional=True)[1] != previous_file:
                raise LoungeError(4, "This task's Environment Receipt changed before Reviewer launch")
            yield

    try:
        if harness == "pi":
            from tools.reviewer import native_session
            model = args.model or preset.value["modelPreference"] or selected_pi_model()
            require(model and MODEL_ID.fullmatch(model), "Supply an exact Pi --model provider/model ID")
            observed = native_session(args, after, patch, base, preset.value, model, protected=repo,
                                      launch_context=check_review_launch)
            native = {"runtime": observed["piVersion"], "model": observed["model"],
                      "tools": observed["activeTools"], "toolOutcomes": observed["toolOutcomes"],
                      "result": observed["result"], "permissionControl": "Project-scoped read tools and no extension discovery"}
        else:
            native = run_native_review(harness, args.model or preset.value["modelPreference"],
                                       review_instructions(preset.value), request, repo,
                                       launch_context=check_review_launch)
        result = checked_result(native.pop("result"), set(args.file), before, after)
    except subprocess.TimeoutExpired as error:
        raise LoungeError(3, f"Native {harness} Reviewer exceeded its time limit") from error
    except (ValueError, TypeError, KeyError, OSError) as error:
        raise LoungeError(3, f"Native {harness} Reviewer did not produce verified evidence: {error}") from error
    enforcement = {"filesystemWrites": "temporary-session-only", "projectReads": "frozen-review-scope",
                   "nativeControls": native.pop("permissionControl")}
    review = {"strategy": "independent-session", "harness": harness, "requestedHarness": args.harness, "task": args.task,
              "project": project.id, "preset": preset.reference(), "base": base, "scopeDigest": scope_digest,
              "codeFiles": args.file, "guidanceFiles": args.guidance, **native, **result,
              "runtimeEnforcement": enforcement,
              "advisory": ["Review objective, finding judgement, and completion criteria"],
              "delegation": "disabled"}
    receipt = environment_receipt({
        "schemaVersion": 1, "taskId": args.task, "harness": harness, "frontend": "cli",
        "runtime": review["runtime"], "model": review["model"], "preset": preset.reference(),
        "project": project_record(project),
        "permissions": {"role": role, "operations": ["read"], "enforcement": "enforced"},
        "resources": [], "customizations": [], "capabilities": [], "deviceRequirements": [],
        "degradations": ([{"kind": "independent-fallback", "requestedHarness": args.harness, "harness": harness}]
                         if args.fallback else []),
        "verification": {"state": "evidence-checked"},
        "recovery": {"strategy": "independent-review", "state": "completed", "nativeSession": None,
                     "roleKind": "independent-session", "requestedHarness": args.harness, "scopeDigest": scope_digest,
                     "base": base},
        "evidence": {"declared": review["advisory"], "native": [enforcement["nativeControls"]],
                     "mechanical": ["Frozen explicit Git scope and OS filesystem policy", "Finding line evidence checked"]},
    })
    with operations.locked({operations.scope}):
        operations.check_preconditions(checks)
        _, current_file, _ = read_receipt(layout, args.task, optional=True)
        if current_file != previous_file:
            raise LoungeError(4, "This task's Environment Receipt changed while Reviewer was running")
        write_document(checked_path(layout.state, name), receipt)
    return Result({"review": review, "environment": receipt}, ("model",) if review["model"] == "unknown" else ())
