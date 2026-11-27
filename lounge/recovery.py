from __future__ import annotations

from pathlib import Path

from . import product, projects
from .changes import Operations
from .files import inspect_file
from .layout import Layout
from .result import LoungeError, Result


def repair(layout: Layout, operation: str | None, approved: str | None, *, revert: bool,
           dry_run: bool = False) -> Result:
    if operation is None:
        raise LoungeError(2, "repair requires --operation DIGEST")
    home = projects.home_operations(layout)
    plan, log = Operations(layout.state, "installation", {}).inspect(operation)
    intent = plan["intent"]
    if plan["scope"] not in ("installation", home.scope):
        raise LoungeError(4, "Operation belongs to another Home or scope")
    is_installation = plan["scope"] == "installation"
    if is_installation and intent.get("home") != str(layout.home):
        raise LoungeError(4, "Operation belongs to another Home")
    if is_installation:
        operations = product.operation_for_intent(layout, intent)
    else:
        operations = home
    planned_rollback = is_installation and intent["command"] in {"upgrade", "uninstall"}
    if revert and planned_rollback:
        if approved:
            return operations.apply(intent, operation, revert=True, recovery_digest=approved)
        return operations.preview_rollback(operation, plan, log, dry_run=dry_run)
    if approved is None:
        observations = []
        for step, entry in zip(plan["steps"], log["steps"], strict=True):
            target = operations.target(step["owner"], step["path"], allow_drift=True)
            if step["target"] != str(target) or entry["target"] != str(target):
                raise LoungeError(4, "Operation target no longer matches its plan and journal")
            try:
                actual = inspect_file(target)
            except (LoungeError, OSError):
                observed = "drift"
            else:
                state = actual.state() if actual else None
                observed = "after" if state == step["after"] else "before" if state == step["before"] else "drift"
            allowed = ("after",) if entry["state"] == "completed" else (
                ("before", "after") if entry["state"] == "writing" else ("before",)
            )
            observations.append({"target": step["target"], "state": observed, "resumable": observed in allowed})
        resume = log["state"] == "applying" and all(item["resumable"] for item in observations)
        can_revert = log["state"] in ("applying", "rolling-back", "partial")
        actions = []
        diagnostics = []
        if resume:
            try:
                operations.check_preconditions(plan["preconditions"])
                if is_installation and intent["command"] in ("install", "upgrade"):
                    product.check_install_inputs(intent)
            except (LoungeError, OSError) as error:
                resume = False
                diagnostics.append(str(error))
        if resume:
            actions.append(f"To resume, rerun with --apply {operation}")
        if can_revert:
            if planned_rollback:
                actions.append("To preview safe rollback steps, rerun with --rollback")
            else:
                actions.append(f"To roll back matching changes, rerun with --rollback --apply {operation}")
        return Result({"operation": log, "observations": observations, "canResume": resume,
                       "canRollback": can_revert}, diagnostics=tuple(diagnostics), next_actions=tuple(actions))
    if approved != operation:
        raise LoungeError(4, "Repair approval must match the original operation digest")
    if is_installation and not revert:
        command = intent["command"]
        if command == "uninstall":
            return product.uninstall(layout, approved=approved, dry_run=False)
        if command == "upgrade":
            return product.upgrade(layout, Path(intent["bundle"]), approved=approved, dry_run=False)
        if command == "install":
            return product.install(layout, Path(intent["bundle"]), Path(intent["launcher"]).parent,
                                   list(intent.get("harnesses", {})), approved=approved, dry_run=False)
        raise LoungeError(4, "Unrecognized Product lifecycle operation")
    return operations.apply(intent, approved, revert=revert)
