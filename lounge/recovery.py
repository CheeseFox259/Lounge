from __future__ import annotations

from pathlib import Path

from . import product, projects
from .changes import Operations
from .files import inspect_file
from .layout import Layout, guard_native
from .result import LoungeError, Result


def repair(layout: Layout, operation: str | None, approved: str | None, *, revert: bool) -> Result:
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
        root = Path(intent["productRoot"])
        launcher = Path(intent["launcher"])
        if (root.parent != layout.data / "products" or not root.name.endswith(f"-{intent['manifestDigest']}")
                or launcher.name != "lounge"):
            raise LoungeError(4, "Operation Product or launcher is outside the managed roots")
        guard_native(launcher.parent)
        operations = Operations(layout.state, "installation", {
            "product": root, "home": layout.home, "local-state": layout.state, "launcher": launcher.parent,
        })
    else:
        operations = home
    if approved is None:
        observations = []
        for step, entry in zip(plan["steps"], log["steps"], strict=True):
            target = operations.target(step["owner"], step["path"])
            if step["target"] != str(target) or entry["target"] != str(target):
                raise LoungeError(4, "Operation target no longer matches its plan and journal")
            actual = inspect_file(target)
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
                if is_installation and intent["command"] == "install":
                    product.check_install_inputs(intent)
            except (LoungeError, OSError) as error:
                resume = False
                diagnostics.append(str(error))
        if resume:
            actions.append(f"To resume, rerun with --apply {operation}")
        if can_revert:
            actions.append(f"To roll back matching changes, rerun with --rollback --apply {operation}")
        return Result({"operation": log, "observations": observations, "canResume": resume,
                       "canRollback": can_revert}, diagnostics=tuple(diagnostics), next_actions=tuple(actions))
    if approved != operation:
        raise LoungeError(4, "Repair approval must match the original operation digest")
    if is_installation and not revert:
        if intent["command"] != "install":
            raise LoungeError(3, "Recovery for this Product lifecycle operation is pending")
        return product.install(layout, Path(intent["bundle"]), Path(intent["launcher"]).parent,
                               list(intent.get("harnesses", {})), approved=approved, dry_run=False)
    return operations.apply(intent, approved, revert=revert)
