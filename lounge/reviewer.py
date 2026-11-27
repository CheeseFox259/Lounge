from __future__ import annotations

import argparse
from pathlib import Path
import subprocess

from tools.reviewer import MAX_FILES, MODEL_ID, checked_result, git, require, review_instructions, scoped_sources

from .access import permission_facts, safe_grant_project
from .contracts import identifier
from .files import digest, payload
from .layout import Layout
from .presets import resolve
from .projects import find, home_operations, indexes
from .result import LoungeError, Result
from .reviewer_native import run_native_review, selected_pi_model
from .status import HARNESSES


def run_review(layout: Layout, args: argparse.Namespace) -> Result:
    if not args.authorized:
        raise LoungeError(3, "Explicitly authorize this independent Reviewer run with --authorized")
    if args.harness not in HARNESSES:
        raise LoungeError(2, f"Unknown Harness: {args.harness}")
    if args.provider_config is not None and args.harness != "pi":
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
        permissions = permission_facts(layout, project, args.harness, args.task, "reviewer")
        if permissions["deviceBinding"] != "current" or permissions["effectiveOperations"] != ["read"]:
            raise LoungeError(3, "Reviewer requires an approved current device grant and a matching Reviewer task scope")
        location = safe_grant_project(layout, project, catalog)
        repo = Path(project.path)
        if location["gitRoot"] != str(repo):
            raise LoungeError(3, "Reviewer requires a registered Git worktree root")
        if project.guidance:
            args.guidance = list(dict.fromkeys([project.guidance, *args.guidance]))
        if len(args.file) + len(args.guidance) > MAX_FILES:
            raise LoungeError(2, f"Reviewer scope allows up to {MAX_FILES} explicit files")
        preset = resolve(layout, "reviewer")
        require(preset.value["scope"] == {"write": "none", "delegation": "none"}
                and set(preset.value["capabilities"]) <= {"code.read", "code.search"}
                and "code.read" in preset.value["capabilities"] and not preset.value["customizations"]
                and not any(item["required"] for item in preset.value["deviceRequirements"]),
                "Reviewer requires the Product read-only Preset with no required device bindings")
        try:
            base = git(repo, "rev-parse", "--verify", "--end-of-options", f"{args.base}^{{commit}}").decode().strip()
            before, after, patch = scoped_sources(args, repo, base)
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            raise LoungeError(4, f"Could not freeze the Reviewer scope: {error}") from error

    request = {"objective": args.goal, "base": base, "codeFiles": args.file, "guidanceFiles": args.guidance,
               "scopedPatch": patch, "workingTree": after, "baseTree": before}
    scope_digest = digest(payload(request))
    try:
        if args.harness == "pi":
            from tools.reviewer import native_session
            model = args.model or preset.value["modelPreference"] or selected_pi_model()
            require(model and MODEL_ID.fullmatch(model), "Supply an exact Pi --model provider/model ID")
            observed = native_session(args, after, patch, base, preset.value, model, protected=repo)
            native = {"runtime": observed["piVersion"], "model": observed["model"],
                      "tools": observed["activeTools"], "toolOutcomes": observed["toolOutcomes"],
                      "result": observed["result"], "permissionControl": "Project-scoped read tools and no extension discovery"}
        else:
            native = run_native_review(args.harness, args.model, review_instructions(preset.value), request, repo)
        result = checked_result(native.pop("result"), set(args.file), before, after)
    except subprocess.TimeoutExpired as error:
        raise LoungeError(3, f"Native {args.harness} Reviewer exceeded its time limit") from error
    except (ValueError, TypeError, KeyError, OSError) as error:
        raise LoungeError(3, f"Native {args.harness} Reviewer did not produce verified evidence: {error}") from error
    enforcement = {"filesystemWrites": "temporary-session-only", "projectReads": "frozen-review-scope",
                   "nativeControls": native.pop("permissionControl")}
    review = {"strategy": "independent-session", "harness": args.harness, "task": args.task,
              "project": project.id, "preset": preset.reference(), "base": base, "scopeDigest": scope_digest,
              "codeFiles": args.file, "guidanceFiles": args.guidance, **native, **result,
              "runtimeEnforcement": enforcement,
              "advisory": ["Review objective, finding judgement, and completion criteria"],
              "delegation": "disabled"}
    return Result({"review": review}, ("model",) if review["model"] == "unknown" else ())
