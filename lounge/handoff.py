from __future__ import annotations

from pathlib import Path

from . import access, capabilities, preset_sessions, presets, projects
from .changes import Change
from .contracts import HARNESSES, identifier, record
from .files import File, checked_path, digest, inspect_file, payload
from .layout import Layout, guard_native
from .result import LoungeError, Result


SUMMARY_FIELDS = "goal decisions checks openQuestions nextStep"


def summary_data(path: Path) -> tuple[dict, dict]:
    guard_native(path)
    file = inspect_file(path)
    if file is None:
        raise LoungeError(3, f"Handoff summary is missing: {path}")
    if len(file.content) > 16_384:
        raise LoungeError(4, "The Handoff summary must contain only the context needed to continue the task")
    data = record(capabilities.read_json(file, path), SUMMARY_FIELDS, "Handoff summary")
    for field in ("goal", "nextStep"):
        if not isinstance(data[field], str) or not data[field].strip():
            raise LoungeError(4, f"Handoff {field} must be non-empty text")
    for field in ("decisions", "checks", "openQuestions"):
        items = data[field]
        if not isinstance(items, list) or len(items) > 20 or not all(isinstance(x, str) and x.strip() for x in items):
            raise LoungeError(4, f"Handoff {field} must contain up to 20 non-empty text entries")
    summary = {field: data[field] for field in SUMMARY_FIELDS.split()}
    return summary, {"kind": "absolute-file", "path": str(path), "expected": file.state()}


def source_environment(receipt: dict | None, frontend: str, harness: str, role: str) -> dict:
    same_frontend = receipt is not None and receipt["frontend"] == frontend
    references = {
        "preset": receipt["preset"],
        "capabilities": [{"id": row["id"], "definitionDigest": row["definitionDigest"]}
                         for row in receipt["capabilities"]],
        "resources": [{key: row[key] for key in ("kind", "id", "revision") if key in row}
                      for row in receipt["resources"]],
        "customizations": [row["id"] for row in receipt["customizations"]],
    } if receipt is not None else None
    return {
        "harness": harness, "frontend": frontend, "role": role,
        "runtime": receipt["runtime"] if same_frontend else "unknown",
        "model": receipt["model"] if same_frontend else "unknown",
        "evidence": "environment-receipt" if same_frontend else "user-supplied-summary",
        "environmentReferences": references,
        "referencesRecordedFor": receipt["frontend"] if receipt is not None else None,
    }


def plan(layout: Layout, task: str, notes: Path, source_frontend: str, target_harness: str, target_frontend: str,
         *, dry_run: bool, approved: str | None) -> Result:
    identifier(task)
    notes = notes.expanduser().absolute()
    summary, notes_condition = summary_data(notes)
    if target_frontend == "desktop" and target_harness != "antigravity":
        raise LoungeError(2, "This Product supports Antigravity as the Desktop Handoff target")
    scope_path = access.local_path(layout, "tasks", task)
    _, scope = access.document_at(layout, scope_path)
    if scope is None:
        raise LoungeError(3, "Handoff requires an approved source task scope")
    scope = access.task_scope_record(scope)
    harness = scope["harness"]
    if harness not in HARNESSES or (source_frontend == "desktop" and harness != "antigravity"):
        raise LoungeError(3, "The source frontend does not match the approved task Harness")
    project, _, conditions = capabilities.task_context(layout, task, harness)
    location = projects.describe(project)
    receipt_name, receipt_file, receipt = preset_sessions.read_receipt(layout, task, optional=True)
    if receipt is not None and (receipt["harness"], receipt["project"]["id"], receipt["project"]["path"]) != (
        harness, project.id, project.path,
    ):
        raise LoungeError(4, "The source Environment Receipt has drifted from the approved project scope")
    handoff = {
        "schemaVersion": 1, "taskId": task, "summary": summary,
        "source": source_environment(receipt, source_frontend, harness, scope["role"]),
        "project": {"id": project.id, "path": project.path, "gitRoot": location["gitRoot"],
                    "worktree": location["worktree"]["path"] if location["worktree"] else None},
        "recipient": {"harness": target_harness, "frontend": target_frontend, "state": "requires-new-task-approval",
                      "reconfirm": ["project scope", "model", "Preset revision", "resources and capabilities"]},
    }
    file = File(payload(handoff), 0o600)
    key = digest(file.content)
    operations = projects.home_operations(layout)
    path = f"handoffs/{presets.local_key(layout)}/{task}/{key}.json"
    artifact = checked_path(layout.state, path)
    intent = {"command": "door handoff", "task": task, "summaryPath": str(notes),
              "summaryState": notes_condition["expected"], "handoffDigest": key}
    if approved:
        result = operations.apply(intent, approved)
    else:
        before = inspect_file(artifact)
        if before is not None and before != file:
            raise LoungeError(4, "The existing Handoff artifact has drifted")
        conditions.extend([notes_condition, capabilities.local_condition(receipt_name, receipt_file)])
        result = operations.preview(intent, [Change("local-state", path, before, file)],
                                    dry_run=dry_run, preconditions=conditions)
    result.facts.update(handoff=handoff, localArtifact=str(artifact))
    result.unknowns += ("recipientEnvironment",)
    return result
