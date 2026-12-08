from __future__ import annotations

from base64 import b64decode, b64encode
from collections.abc import Iterable, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import fcntl
import os
from pathlib import Path
from struct import Struct
import time
from uuid import uuid4

from .contracts import file_state, record, sha256
from .dependencies import dependency_state
from .files import (File, checked_path, digest, digest_file, directory_identity, inspect_file, payload, private_directory,
                    read_document, relative, write_document, write_file)
from .result import LoungeError, Result


PLAN_FIELDS = ("operationId scope intent inputDigest createdAt expiresAt steps dependencies permissions "
               "externalEffects preconditions")
JOURNAL_STATES = ("applying", "completed", "rolling-back", "rolled-back", "partial")
STEP_STATES = ("pending", "writing", "completed", "failed", "rolled-back", "needs-recovery")
# Version 2 requires fixed-width progress updates. Older launchers reject it,
# so recovery cannot mistake the base snapshot for the current state.
JOURNAL_UPDATE = Struct(">qB")
LARGE_JOURNAL_STEPS = 256


@dataclass(frozen=True)
class Change:
    owner: str
    name: str
    before: File | None
    after: File | None


def file_record(file: File | None) -> dict | None:
    return file.state() if file else None


def stored_file(file: File | None) -> str | None:
    return b64encode(file.content).decode("ascii") if file else None


def restore_file(state: dict | None, data: str | None) -> File | None:
    if state is None and data is None:
        return None
    file_state(state)
    if not isinstance(data, str) or state is None:
        raise LoungeError(4, "Incomplete operation payload")
    try:
        file = File(b64decode(data, validate=True), state["mode"])
    except ValueError as error:
        raise LoungeError(4, "Invalid operation payload encoding") from error
    if file.state() != state:
        raise LoungeError(4, "Operation payload digest does not match its plan")
    return file


def read_journal(path: Path, key: str) -> dict | None:
    value = read_document(path)
    if value is None:
        return None
    journal = record(value, "digest scope state steps", "operation journal", schema_versions=(1, 2))
    if journal["digest"] != key or journal["state"] not in JOURNAL_STATES or not isinstance(journal["steps"], list):
        raise LoungeError(4, f"Invalid operation journal at {path}")
    for step in journal["steps"]:
        if (not isinstance(step, dict) or set(step) != {"target", "state"}
                or step["state"] not in STEP_STATES or not isinstance(step["target"], str)):
            raise LoungeError(4, f"Invalid operation journal step at {path}")
    if journal["schemaVersion"] == 2:
        update_file = inspect_file(path.with_suffix(".updates"))
        if update_file is None:
            raise LoungeError(4, f"Missing operation journal progress at {path}")
        size = len(update_file.content) // JOURNAL_UPDATE.size * JOURNAL_UPDATE.size
        for position, state in JOURNAL_UPDATE.iter_unpack(update_file.content[:size]):
            if position == -1 and state < len(JOURNAL_STATES):
                journal["state"] = JOURNAL_STATES[state]
            elif 0 <= position < len(journal["steps"]) and state < len(STEP_STATES):
                journal["steps"][position]["state"] = STEP_STATES[state]
            else:
                raise LoungeError(4, f"Invalid operation journal update at {path}")
    return journal


class Operations:
    def __init__(self, state: Path, scope: str, roots: Mapping[str, Path]):
        self.state = state
        self.scope = scope
        self.roots = dict(roots)
        self.scope_key = digest(scope.encode())
        self.directory = state / "operations"

    def identity(self, intent: dict) -> str:
        return digest(payload({"intent": intent, "scope": self.scope,
                               "roots": {owner: str(root) for owner, root in self.roots.items()}}))

    def target(self, owner: str, name: str, *, allow_drift: bool = False) -> Path:
        if owner not in self.roots:
            raise LoungeError(4, f"Unexpected change owner {owner}")
        root = self.roots[owner]
        return root / relative(name) if allow_drift else checked_path(root, name)

    def preview(self, intent: dict, changes: Iterable[Change], *, dry_run: bool,
                dependencies: Iterable[str] = (), permissions: Iterable[str] = (),
                preconditions: Iterable[dict] = (), approve_empty: bool = False) -> Result:
        expected = list(preconditions)
        self.check_preconditions(expected)
        steps = []
        files = []
        seen = set()
        for change in changes:
            target = self.target(change.owner, change.name)
            if target in seen:
                raise LoungeError(4, f"Repeated Change Plan target {target}")
            seen.add(target)
            before = inspect_file(target)
            if before != change.before:
                raise LoungeError(4, f"Input drift at {target}")
            if before == change.after:
                continue
            steps.append({
                "owner": change.owner,
                "path": change.name,
                "target": str(target),
                "before": file_record(before),
                "after": file_record(change.after),
                "backup": before is not None,
                "rollback": "restore-backup" if before else "remove-created-file",
            })
            files.append([stored_file(before), stored_file(change.after)])
        created = int(time.time())
        plan = {
            "schemaVersion": 1, "operationId": uuid4().hex, "scope": self.scope, "intent": intent,
            "inputDigest": self.identity(intent),
            "createdAt": created, "expiresAt": created + 3600, "steps": steps,
            "dependencies": list(dependencies), "permissions": list(permissions), "externalEffects": [],
            "preconditions": expected,
        }
        key = digest(payload(plan))
        approvable = not dry_run and (bool(steps) or approve_empty)
        if approvable:
            private_directory(self.state, create=True)
            self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            write_document(self.directory / f"{key}.plan.json", {"plan": plan, "files": files})
        return Result(
            {"plan": {**plan, "digest": key, "approvable": approvable}},
            next_actions=(f"Rerun the same command with --apply {key}",) if approvable else (),
        )

    @property
    def active_path(self) -> Path:
        return self.directory / f"{self.scope_key}.active.json"

    def interrupted(self) -> dict | None:
        active = read_document(self.active_path)
        if not active:
            return None
        key = sha256(active.get("digest"))
        journal = read_journal(self.directory / f"{key}.log.json", key)
        if journal is None or journal["scope"] != self.scope:
            raise LoungeError(4, "Active operation does not match its journal")
        return journal

    def inspect(self, key: str) -> tuple[dict, dict]:
        key = sha256(key, code=2)
        log = read_journal(self.directory / f"{key}.log.json", key)
        plan, _ = self.saved_plan(key)
        if log is None:
            raise LoungeError(3, "No operation log exists for that digest")
        if log["scope"] != plan["scope"]:
            raise LoungeError(4, "Operation log and Change Plan do not match")
        return plan, log

    def write_log(self, path: Path, journal: dict) -> None:
        write_document(path, journal)

    def write_progress(self, path: Path, journal: dict, position: int = -1) -> None:
        if journal["schemaVersion"] == 1:
            self.write_log(path, journal)
            return
        state = (JOURNAL_STATES.index(journal["state"]) if position == -1
                 else STEP_STATES.index(journal["steps"][position]["state"]))
        file = checked_path(path.parent, path.with_suffix(".updates").name)
        descriptor = os.open(file, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
        try:
            size = os.fstat(descriptor).st_size
            if trailing := size % JOURNAL_UPDATE.size:
                os.ftruncate(descriptor, size - trailing)
            if os.write(descriptor, JOURNAL_UPDATE.pack(position, state)) != JOURNAL_UPDATE.size:
                raise OSError(f"Incomplete operation journal update at {file}")
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def saved_plan(self, key: str) -> tuple[dict, list]:
        saved = read_document(self.directory / f"{key}.plan.json")
        if saved is None:
            raise LoungeError(3, "No saved plan for that digest. Preview the operation first.")
        plan = record(saved.get("plan"), PLAN_FIELDS, "Change Plan")
        files = saved.get("files")
        if (digest(payload(plan)) != key or not isinstance(files, list) or not isinstance(plan["steps"], list)
                or len(plan["steps"]) != len(files) or not all(isinstance(pair, list) and len(pair) == 2 for pair in files)):
            raise LoungeError(4, "Plan digest or saved file payload is invalid")
        return plan, files

    def read_plan(self, key: str, intent: dict) -> tuple[dict, list]:
        plan, files = self.saved_plan(key)
        if plan["inputDigest"] != self.identity(intent) or plan["intent"] != intent:
            raise LoungeError(4, "Plan input does not match this operation")
        if plan["scope"] != self.scope or plan["externalEffects"]:
            raise LoungeError(4, "Plan has an unexpected scope or external side effects")
        return plan, files

    def check_preconditions(self, conditions: list[dict]) -> None:
        for condition in conditions:
            if condition["kind"] == "project-directory":
                target = Path(condition["path"])
                if directory_identity(target) != condition["expected"]:
                    raise LoungeError(4, f"Project directory changed after review: {target}")
                continue
            if condition["kind"] == "absolute-file":
                target = Path(condition["path"])
                expected = condition["expected"]
                if not target.is_absolute() or target.resolve() != target:
                    raise LoungeError(4, f"Change Plan precondition drift at {target}")
                matches = not target.exists() if expected is None else digest_file(target) == expected
                if not matches:
                    raise LoungeError(4, f"Change Plan precondition drift at {target}")
                continue
            if condition["kind"] == "dependency":
                if dependency_state(condition["name"]) != condition["expected"]:
                    raise LoungeError(4, f"Change Plan dependency drift: {condition['name']}")
                continue
            target = self.target(condition["owner"], condition["path"])
            if condition["kind"] == "file":
                observed = file_record(inspect_file(target))
            elif condition["kind"] == "markdown-index":
                omitted = set(condition["omit"])
                pattern = condition.get("pattern", "*.md")
                if pattern not in {"*.md", "*.json"}:
                    raise LoungeError(4, "Unrecognized Change Plan index pattern")
                observed = {entry.name: file_record(inspect_file(entry)) for entry in target.glob(pattern)
                            if entry.name not in omitted}
            else:
                raise LoungeError(4, "Unrecognized Change Plan precondition")
            if observed != condition["expected"]:
                raise LoungeError(4, f"Change Plan precondition drift at {target}")

    def apply(self, intent: dict, approved: str, *, revert: bool = False,
              recovery_digest: str | None = None) -> Result:
        key = sha256(approved, code=2)
        if not self.state.exists():
            raise LoungeError(3, "No saved plan for that digest. Preview the operation first.")
        private_directory(self.state, create=True)
        plan, stored = self.read_plan(key, intent)
        log = self.directory / f"{key}.log.json"
        scopes = {self.scope}
        if "home" in self.roots and any(step["owner"] == "home" for step in plan["steps"]):
            scopes.add(f"home:{self.roots['home']}")
        # Yield briefly for transient shared read locks (e.g. supervised terminal checks) without blocking on write locks.
        with self.locked(scopes, wait=0.75):
            return self.apply_locked(key, plan, stored, log, revert=revert, recovery_digest=recovery_digest)

    @contextmanager
    def locked(self, scopes: set[str], *, read_only: bool = False, wait: float = 0):
        deadline = time.monotonic() + wait
        with ExitStack() as locks:
            for scope in sorted(scopes):
                name = f"{digest(scope.encode())}.lock"
                lock = checked_path(self.directory, name)
                flags = os.O_RDONLY if read_only else os.O_CREAT | os.O_WRONLY
                try:
                    descriptor = os.open(lock, flags | os.O_NOFOLLOW, 0o600)
                except FileNotFoundError as error:
                    raise LoungeError(3, f"No approved changes for {scope}") from error
                locks.callback(os.close, descriptor)
                mode = fcntl.LOCK_SH if read_only else fcntl.LOCK_EX
                while True:
                    try:
                        fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
                        break
                    except BlockingIOError as error:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise LoungeError(3, f"Another change holds the {scope} lock") from error
                        time.sleep(min(0.05, remaining))
            yield

    def planned_steps(self, plan: dict, stored: list, *, allow_drift: bool = False
                      ) -> list[tuple[Path, File | None, File | None]]:
        steps = []
        for step, files in zip(plan["steps"], stored, strict=True):
            target = self.target(step["owner"], step["path"], allow_drift=allow_drift)
            if str(target) != step["target"]:
                raise LoungeError(4, "Change Plan target moved")
            steps.append((target, restore_file(step["before"], files[0]), restore_file(step["after"], files[1])))
        return steps

    def preview_rollback(self, key: str, original: dict, journal: dict, *, dry_run: bool) -> Result:
        if journal["state"] not in {"applying", "rolling-back", "partial"}:
            raise LoungeError(3, "Only an incomplete operation can be rolled back")
        _, payloads = self.saved_plan(key)
        changes = []
        preserved = []
        targets = self.planned_steps(original, payloads, allow_drift=True)
        for index, (target, before, after) in enumerate(targets):
            if journal["steps"][index]["state"] not in {"writing", "completed", "needs-recovery"}:
                continue
            try:
                observed = inspect_file(target)
            except (LoungeError, OSError):
                preserved.append(str(target))
                continue
            if observed == after:
                step = original["steps"][index]
                changes.append(Change(step["owner"], step["path"], after, before))
            elif observed != before:
                preserved.append(str(target))
        result = self.preview({"command": "repair-rollback", "operation": key, "preservedEntries": preserved},
                              reversed(changes), dry_run=dry_run, approve_empty=True)
        result.facts["preservedEntries"] = preserved
        return result

    def recovery_targets(self, key: str, recovery_digest: str, journal: dict, steps: list) -> set[Path]:
        approval = sha256(recovery_digest, code=2)
        saved, _ = self.saved_plan(approval)
        intent = saved["intent"]
        if intent.get("command") != "repair-rollback" or intent.get("operation") != key:
            raise LoungeError(4, "Recovery Change Plan belongs to a different operation")
        plan, stored = self.read_plan(approval, intent)
        if (plan["expiresAt"] < time.time()
                and journal["state"] not in {"rolling-back", "rolled-back"}):
            raise LoungeError(3, "Recovery Change Plan expired. Generate and review a new plan.")
        reversible = {target: (after, before) for target, before, after in steps}
        approved = set()
        for target, before, after in self.planned_steps(plan, stored, allow_drift=True):
            if reversible.get(target) != (before, after):
                raise LoungeError(4, f"Recovery Change Plan does not match the original operation at {target}")
            approved.add(target)
        return approved

    def apply_locked(self, key: str, plan: dict, stored: list, log: Path, *, revert: bool,
                     recovery_digest: str | None) -> Result:
        interrupted = self.interrupted()
        if interrupted and interrupted["digest"] != key and interrupted["state"] not in {"completed", "rolled-back"}:
            raise LoungeError(3, "A previous operation needs recovery", actions=("Run lounge doctor",))
        journal = read_journal(log, key)
        if journal and (journal["scope"] != self.scope or
                        [step["target"] for step in journal["steps"]] != [step["target"] for step in plan["steps"]]):
            raise LoungeError(4, "Operation journal targets do not match the Change Plan")
        if revert:
            if journal is None or journal["state"] == "completed":
                raise LoungeError(3, "Only an incomplete operation can be rolled back here")
            steps = self.planned_steps(plan, stored, allow_drift=True)
            approved = self.recovery_targets(key, recovery_digest, journal, steps) if recovery_digest else None
            if journal["state"] == "rolled-back":
                return Result({"operation": journal})
            return self.rollback(steps, journal, log, approved_targets=approved)
        if journal and journal["state"] == "completed":
            for step in plan["steps"]:
                if step["owner"] != "home" and file_record(
                    inspect_file(self.target(step["owner"], step["path"])),
                ) != step["after"]:
                    return Result({"operation": journal}, diagnostics=(f"Post-operation drift at {step['target']}",), code=4)
            return Result({"operation": journal})
        if journal and journal["state"] in {"rolled-back", "partial", "rolling-back"}:
            raise LoungeError(3, "Operation requires recovery or a new plan", actions=("Run lounge doctor",))
        if plan["expiresAt"] < time.time() and journal is None:
            raise LoungeError(3, "Change Plan expired. Generate and review a new plan.")
        self.check_preconditions(plan["preconditions"])
        targets = self.planned_steps(plan, stored)
        steps = []
        for index, (target, before, after) in enumerate(targets):
            observed = inspect_file(target)
            previous = journal["steps"][index]["state"] if journal else "pending"
            expected = (after,) if previous == "completed" else (before, after) if previous == "writing" else (before,)
            if observed not in expected:
                raise LoungeError(4, f"Input drift at {target}")
            steps.append((target, before, after, observed))
        if journal is None:
            journal = {
                "schemaVersion": 2 if len(steps) >= LARGE_JOURNAL_STEPS else 1,
                "digest": key, "scope": self.scope, "state": "applying",
                "steps": [{"target": str(target), "state": "pending"} for target, _, _, _ in steps],
            }
            if journal["schemaVersion"] == 2:
                write_file(log.with_suffix(".updates"), File(b"", 0o600))
            self.write_log(log, journal)
        write_document(self.active_path, {"digest": key})
        for position, (target, _, after, observed) in enumerate(steps):
            state = journal["steps"][position]
            try:
                if inspect_file(target) != observed:
                    raise LoungeError(4, f"Input drift at {target}")
                if observed != after:
                    state["state"] = "writing"
                    self.write_progress(log, journal, position)
                    write_file(target, after)
                if inspect_file(target) != after:
                    raise LoungeError(4, f"Change could not be verified at {target}")
                if state["state"] != "completed":
                    state["state"] = "completed"
                    self.write_progress(log, journal, position)
            except (LoungeError, OSError) as error:
                if state["state"] == "pending":
                    state["state"] = "failed"
                    self.write_progress(log, journal, position)
                return self.rollback(targets, journal, log, error)
        try:
            self.check_preconditions(plan["preconditions"])
        except (LoungeError, OSError) as error:
            return self.rollback(targets, journal, log, error)
        journal.update(state="completed", schemaVersion=1)
        self.write_log(log, journal)
        return Result({"operation": journal})

    def rollback(self, steps: list, journal: dict, log: Path, cause: Exception | None = None, *,
                 approved_targets: set[Path] | None = None) -> Result:
        journal["state"] = "rolling-back"
        self.write_progress(log, journal)
        diagnostics = [str(cause)] if cause else []
        partial = False
        for position in reversed(range(len(steps))):
            step = journal["steps"][position]
            if step["state"] not in ("writing", "completed", "needs-recovery"):
                continue
            target, before, after = steps[position]
            try:
                observed = inspect_file(target)
                if observed == after:
                    if approved_targets is not None and target not in approved_targets:
                        raise LoungeError(4, f"Target requires a new recovery preview: {target}")
                    write_file(target, before)
                elif observed != before:
                    raise LoungeError(4, f"Preserved concurrent change at {target}")
                step["state"] = "rolled-back"
            except (LoungeError, OSError) as error:
                step["state"] = "needs-recovery"
                partial = True
                diagnostics.append(str(error))
            self.write_progress(log, journal, position)
        journal["state"] = "partial" if partial else "rolled-back"
        if partial:
            self.write_progress(log, journal)
        else:
            journal["schemaVersion"] = 1
            self.write_log(log, journal)
        if partial:
            code = 5
        elif isinstance(cause, LoungeError):
            code = cause.code
        elif isinstance(cause, PermissionError):
            code = 3
        else:
            code = int(cause is not None)
        return Result({"operation": journal}, diagnostics=tuple(diagnostics), code=code)
