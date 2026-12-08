from __future__ import annotations

from pathlib import Path
import shutil
import tempfile
from uuid import uuid4

from tools.skill_preview import candidate_digest, confirm_commit, git_read
from tools.skill_resources import RESOURCE_ERRORS, compose
from tools.skill_workbench import inventory, locked, populate, tree

from .contracts import sha256
from .files import checked_path, digest, payload, private_directory, read_document, write_document
from .result import LoungeError, Result
from .inventory import resource_inventory
from .skill_security import scan_skill_bundle
from .workbench_native import EDITIONS, executable, model_contrast, native_runtime, verify_projection
from .workbench_preview import SELECTOR, preview_inputs


OWNERS = {"perfect-pi": "Perfect Pi", "upstream": "Matt Pocock"}
MODEL_GROUP = "perfect-pi/model-habits"
MODEL_FILES = {"extensions/model-habits.ts": "global/extensions/model-habits.ts",
               "scripts/model-habits.mjs": "scripts/model-habits.mjs",
               "habits/minimax-m3.1-flash-preview.md": "habits/minimax-m3.1-flash-preview.md"}


def workbench(layout):
    return checked_path(layout.state, f"workbench/{digest(str(layout.home).encode())}")


def preview(layout, args):
    if args.upstream_repo is None or args.ref is None:
        raise LoungeError(2, "Preview requires --upstream-repo and a fixed --ref")
    try:
        choices = {} if args.decisions is None else read_document(args.decisions.expanduser().resolve())
        if choices is None or any(value is None for value in choices.values()):
            raise ValueError("Expected a decision document with a decision for each supplied resource")
        repo = args.upstream_repo.expanduser().resolve()
        perfect = (args.perfect_pi_repo or Path.home() / "perfect-pi").expanduser().resolve()
        manifest, files = preview_inputs(layout, [args.id, *args.also], repo, args.ref, perfect,
                                         args.perfect_pi_ref, choices)
    except (LoungeError, *RESOURCE_ERRORS) as error:
        return Result({"candidate": {"status": "INVESTIGATION_FAILED", "target": args.ref}},
                      diagnostics=(str(error),), code=3)
    state = manifest["status"]
    facts = {"candidate": manifest}
    if state != "NO_CHANGES":
        identity = candidate_digest(manifest)
        manifest["candidateDigest"] = identity
        if not args.dry_run:
            directory = workbench(layout)
            private_directory(layout.state, create=True)
            private_directory(directory, create=True)
            with locked(directory):
                parent = checked_path(directory, "candidates")
                parent.mkdir(mode=0o700, exist_ok=True)
                target = checked_path(parent, identity)
                if not target.exists():
                    with tempfile.TemporaryDirectory(prefix=".preview-", dir=parent) as temporary:
                        staging = Path(temporary).resolve()
                        populate(staging / "bundle", files)
                        write_document(staging / "manifest.json", manifest)
                        staging.rename(target)
                facts["candidateDirectory"] = str(target)
    code = 4 if state == "NEEDS_REPAIR" else 0
    return Result(facts, diagnostics=tuple(manifest["diagnostics"]), code=code)


def read_record(directory, name, *, fault=4):
    value = read_document(checked_path(directory, name))
    if value is None:
        raise LoungeError(fault, f"Missing {name} in Workbench record {directory.name}")
    return value


def load_plan(directory, identity):
    manifest = read_record(directory, "manifest.json", fault=3)
    if manifest.get("candidateDigest") != identity or candidate_digest(manifest) != identity:
        raise LoungeError(4, "Workbench manifest differs from its reviewed candidate digest")
    if manifest["status"] != "PENDING_REVIEW":
        raise LoungeError(4, f"Candidate cannot be verified in state {manifest['status']}")
    files = tree(checked_path(directory, "bundle"))
    if inventory(files) != manifest["artifacts"]:
        raise LoungeError(4, "Workbench artifact inventory drift after review")
    return manifest, files


def runtime_bindings(manifest):
    return {harness: native_runtime(harness, executable(harness)) for harness in manifest["harnesses"]}


def verify_bundle(manifest, files, runtimes):
    if not runtimes:
        raise LoungeError(3, "Candidate has no supported native skill projection")
    if manifest["installationPlan"]["runtimeDependencyDeclarations"]:
        raise LoungeError(3, "Runtime dependency declarations require a supported pinned installation path")
    selector = next((item for item in manifest["resources"] if item["id"] == SELECTOR), None)
    if selector and selector["decision"] == "retire" and "pi" in runtimes:
        raise LoungeError(4, "The Perfect Pi group requires its scoped implementation selector")
    scan = scan_skill_bundle(files)
    if scan["verdict"] == "block":
        summary = "; ".join(f"{item['rule']}:{item['path']}" for item in scan["findings"] if item["severity"] == "block")
        raise LoungeError(4, f"Workbench static security scan blocked candidate bundle: {summary}")
    with tempfile.TemporaryDirectory(prefix="lounge-group-verify-") as temporary:
        sandbox = Path(temporary).resolve()
        bundle = sandbox / "bundle"
        populate(bundle, files)
        checks = []
        for harness, runtime in runtimes.items():
            project = sandbox / harness
            project.mkdir()
            (bundle / EDITIONS[harness]).mkdir(exist_ok=True)
            check = verify_projection(harness, runtime["executable"], bundle, project)
            checks.append(with_customizations(manifest, check))
    return {"schemaVersion": 1, "status": "READY_TO_INSTALL", "candidateDigest": manifest["candidateDigest"],
            "resolvedFiles": manifest["artifacts"], "nativeChecks": checks, "runtimes": runtimes,
            "securityScan": scan, "verificationPolicy": "complete-fixed-combination"}


def with_customizations(manifest, check):
    context = {"harness": check["harness"], "model": check["model"], "project": None, "task": None}
    return {**check, "customizations": compose(manifest["customizations"], context, None)["customizations"]}


def operation_plan(action, identity, location, details):
    plan = {"schemaVersion": 1, "action": action, "revision": identity, "scope": str(location),
            "externalEffects": [], **details}
    return {**plan, "digest": digest(payload(plan))}


def approve(args, plan):
    if args.apply is None:
        command = f"Rerun this command with --apply {plan['digest']}"
        return Result({"plan": plan}, next_actions=() if args.dry_run else (command,))
    if sha256(args.apply, code=2) != plan["digest"]:
        raise LoungeError(4, "Approval differs from the exact Workbench operation plan")
    return None


def verify_candidate(directory, identity, args):
    manifest, files = load_plan(directory, identity)
    runtimes = runtime_bindings(manifest)
    plan = operation_plan("verify", identity, directory, {"runtimes": runtimes,
                                              "permissions": manifest["installationPlan"]["permissions"]})
    if result := approve(args, plan):
        return result
    try:
        receipt = verify_bundle(manifest, files, runtimes)
    except (LoungeError, *RESOURCE_ERRORS) as error:
        failed = {"schemaVersion": 1, "status": "VERIFICATION_FAILED", "candidateDigest": identity,
                  "diagnostics": [str(error)]}
        write_document(checked_path(directory, "verification.json"), failed)
        return Result({"verification": failed}, diagnostics=(str(error),), code=error.code if isinstance(error, LoungeError) else 1)
    write_document(checked_path(directory, "verification.json"), receipt)
    return Result({"verification": receipt})


def reviewed_receipt(directory, manifest):
    receipt = read_record(directory, "verification.json", fault=3)
    scan = receipt.get("securityScan")
    if (receipt.get("status") != "READY_TO_INSTALL" or receipt.get("candidateDigest") != manifest["candidateDigest"]
            or receipt.get("resolvedFiles") != manifest["artifacts"]
            or receipt.get("verificationPolicy") != "complete-fixed-combination"
            or not isinstance(scan, dict) or scan.get("unscoredIsUnsafe") is not True or scan.get("verdict") == "block"):
        raise LoungeError(4, "Revision has no current combined verification receipt")
    return receipt


def owner_files(files, owner):
    prefix = f"{owner}/"
    return {path.removeprefix(prefix): entry for path, entry in files.items() if path.startswith(prefix)}


def owner_target(revision, owner):
    return checked_path(revision, f"installed/{owner}")


def approval_target(revision, owner):
    return checked_path(revision, f"approved/{owner}.json")


def owner_health(revision, owner, files):
    path = owner_target(revision, owner)
    try:
        return path.is_dir() and tree(path) == owner_files(files, owner)
    except RESOURCE_ERRORS:
        return False


def installed_preconditions(revision, owners):
    rows = []
    for owner in owners:
        try:
            target = owner_target(revision, owner)
            observed = inventory(tree(target)) if target.exists() else None
            rows.append({"owner": owner, "target": str(target), "installedFiles": observed})
        except (LoungeError, *RESOURCE_ERRORS) as error:
            rows.append({"owner": owner, "diagnostic": str(error)})
    return rows


def repair_backup(target):
    return checked_path(target.parent, f".{target.name}-repair-backup")


def promote(target, files, *, repair=False):
    target.parent.mkdir(mode=0o700, exist_ok=True)
    backup = repair_backup(target)
    if backup.exists():
        if target.exists():
            shutil.rmtree(backup)
        else:
            backup.rename(target)
    with tempfile.TemporaryDirectory(prefix=".group-", dir=target.parent) as temporary:
        replacement = Path(temporary).resolve() / "replacement"
        populate(replacement, files)
        if repair and target.exists():
            target.rename(backup)
        try:
            replacement.rename(target)
        except OSError:
            if backup.exists():
                backup.rename(target)
            raise
        if backup.exists():
            shutil.rmtree(backup)


def owner_rows(manifest, revision, files, approved, operation):
    rows = []
    failed = False
    for owner in (EDITIONS[harness] for harness in manifest["harnesses"]):
        row = {"id": owner, "owner": OWNERS[owner], "resources": [item["id"] for item in manifest["resources"]
               if item["owner"] == OWNERS[owner]]}
        try:
            if owner not in approved:
                state = "ALREADY_INSTALLED" if owner_health(revision, owner, files) else "NOT_EXECUTED"
            else:
                state = operation(owner)
        except (LoungeError, *RESOURCE_ERRORS) as error:
            failed = True
            state = "FAILED"
            row["diagnostic"] = str(error)
        rows.append({**row, "status": state})
    return rows, failed


def current_default(directory):
    pointer = read_document(checked_path(directory, "default.json"))
    return None if pointer is None else sha256(pointer.get("revision"))


def install_group(directory, candidate, revision, identity, args):
    manifest, files = load_plan(candidate, identity)
    receipt = reviewed_receipt(candidate, manifest)
    available = {EDITIONS[harness] for harness in manifest["harnesses"]}
    owners = sorted(set(args.owner or []))
    if not owners or not set(owners) <= available:
        raise LoungeError(2, f"Select --owner for this install: {', '.join(sorted(available))}")
    plan = operation_plan("install", identity, revision, {"owners": owners, "verificationDigest": digest(payload(receipt)),
                                               "permissions": manifest["installationPlan"]["permissions"]})
    if result := approve(args, plan):
        return result
    observed = verify_bundle(manifest, files, runtime_bindings(manifest))
    if observed != receipt:
        raise LoungeError(4, "Native runtime or combined verification drift after review")
    if not revision.exists():
        revision.parent.mkdir(mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".revision-", dir=revision.parent) as temporary:
            staging = Path(temporary).resolve()
            populate(staging / "bundle", files)
            write_document(staging / "manifest.json", manifest)
            write_document(staging / "verification.json", receipt)
            staging.rename(revision)
    if load_plan(revision, identity) != (manifest, files) or reviewed_receipt(revision, manifest) != receipt:
        raise LoungeError(4, "Stored revision differs from the fixed installation plan")

    def install_owner(owner):
        approval = approval_target(revision, owner)
        recorded = read_document(approval)
        if recorded is None:
            write_document(approval, {"revision": identity, "owner": owner, "planDigest": plan["digest"]})
        target = owner_target(revision, owner)
        if target.exists():
            if not owner_health(revision, owner, files):
                raise LoungeError(4, "Installed projection has drifted. Run maintain repair.")
            return "ALREADY_INSTALLED"
        promote(target, owner_files(files, owner))
        return "INSTALLED_INACTIVE"

    rows, failed = owner_rows(manifest, revision, files, owners, install_owner)
    successful = any(row["status"] in {"ALREADY_INSTALLED", "INSTALLED_INACTIVE"} for row in rows)
    complete = all(row["status"] in {"ALREADY_INSTALLED", "INSTALLED_INACTIVE"} for row in rows)
    if failed:
        state = "PARTIAL" if successful else "INSTALL_FAILED"
    else:
        state = "INSTALLED_INACTIVE" if complete else "OWNERS_INSTALLED_INACTIVE"
    return Result({"status": state, "revision": identity, "owners": rows, "revisionDirectory": str(revision),
                   "defaultRevision": current_default(directory)}, code=5 if failed and successful else int(failed),
                  next_actions=("Retry the approved install or run lounge maintain repair for interrupted owners.",) if failed else ())


def installed_state(revision, identity):
    manifest, files = load_plan(revision, identity)
    receipt = reviewed_receipt(revision, manifest)
    return manifest, files, receipt


def installed_health(revision, manifest, files, receipt):
    for owner in (EDITIONS[harness] for harness in manifest["harnesses"]):
        if not owner_health(revision, owner, files):
            raise LoungeError(4, f"Owner {owner} is missing or has drifted. Complete install or run maintain repair.")
    runtimes = runtime_bindings(manifest)
    if runtimes != receipt["runtimes"]:
        raise LoungeError(4, "Native runtime differs from the installed plan")
    return runtimes


def full_native_health(revision, manifest, files, receipt):
    runtimes = installed_health(revision, manifest, files, receipt)
    observed = verify_bundle(manifest, files, runtimes)
    if observed != receipt:
        raise LoungeError(4, "Native runtime or combined verification differs from the installed plan")
    return observed["nativeChecks"]


def repair_group(revision, identity, args):
    manifest, files, receipt = installed_state(revision, identity)
    approved = {owner for owner in (EDITIONS[harness] for harness in manifest["harnesses"])
                if read_document(approval_target(revision, owner)) is not None}
    owners = sorted(set(args.owner or approved))
    if not owners or not set(owners) <= approved:
        raise LoungeError(3, "Repair requires an existing owner installation approval")
    plan = operation_plan("repair", identity, revision, {"owners": owners, "verificationDigest": digest(payload(receipt)),
                          "preconditions": installed_preconditions(revision, owners)})
    if result := approve(args, plan):
        return result
    if verify_bundle(manifest, files, runtime_bindings(manifest)) != receipt:
        raise LoungeError(4, "Fixed repair bundle no longer matches the combined verification")

    def restore_owner(owner):
        target = owner_target(revision, owner)
        if owner_health(revision, owner, files):
            backup = repair_backup(target)
            if backup.exists():
                shutil.rmtree(backup)
            return "ALREADY_HEALTHY"
        promote(target, owner_files(files, owner), repair=True)
        return "REPAIRED"

    rows, failed = owner_rows(manifest, revision, files, owners, restore_owner)
    return Result({"status": "PARTIAL" if failed else "REPAIRED", "revision": identity, "owners": rows},
                  code=5 if failed else 0,
                  next_actions=("Resolve the owner diagnostic and retry the exact Repair.",) if failed else ())


def references(directory, identity, *, layout=None):
    found = ["Workbench default"] if current_default(directory) == identity else []
    sessions = checked_path(directory, "sessions")
    for path in sorted(sessions.glob("*.json")):
        if read_record(sessions, path.name).get("revision") == identity:
            found.append(f"session {path.stem}")
    if layout is not None:
        tasks = checked_path(layout.state, f"tasks/{digest(str(layout.home).encode())}")
        for path in sorted(tasks.glob("*.json")):
            value = read_record(tasks, path.name)
            if any(item.get("kind") == "compatibility-group" and item.get("revision") == identity
                   for item in value["resources"]):
                found.append(f"task Environment Receipt {path.stem}")
    return found


def revision_operation(directory, revision, identity, args, *, layout=None):
    manifest, files, receipt = installed_state(revision, identity)
    action = args.action
    selected = current_default(directory)
    if action == "health":
        return Result({"status": "HEALTHY", "revision": identity,
                       "nativeChecks": full_native_health(revision, manifest, files, receipt)})
    if action == "remove":
        if found := references(directory, identity, layout=layout):
            raise LoungeError(3, f"Revision is referenced by {', '.join(found)}")
        plan = operation_plan(action, identity, revision, {"defaultRevision": selected})
        if result := approve(args, plan):
            return result
        with tempfile.TemporaryDirectory(prefix=".remove-", dir=revision.parent) as temporary:
            revision.rename(Path(temporary) / "revision")
        return Result({"status": "REMOVED", "revision": identity})
    if action == "use" and args.harness not in manifest["harnesses"]:
        raise LoungeError(2, f"Select an installed --harness: {', '.join(manifest['harnesses'])}")
    plan = operation_plan(action, identity, revision, {"defaultRevision": selected, "verificationDigest": digest(payload(receipt)),
                                             **({"harness": args.harness} if action == "use" else {})})
    if result := approve(args, plan):
        return result
    if action == "rollback":
        checks = full_native_health(revision, manifest, files, receipt)
        write_document(checked_path(directory, "default.json"), {"revision": identity})
        return Result({"status": "ROLLED_BACK", "defaultRevision": identity, "nativeChecks": checks})
    session = uuid4().hex
    runtimes = installed_health(revision, manifest, files, receipt)
    sessions = checked_path(directory, f"sessions/{session}")
    private_directory(sessions, create=True)
    try:
        with tempfile.TemporaryDirectory(prefix="lounge-workbench-use-") as temporary:
            project = Path(temporary).resolve() / "project"
            project.mkdir()
            installed = checked_path(revision, "installed")
            command = runtimes[args.harness]["executable"]
            evidence = with_customizations(manifest, verify_projection(args.harness, command, installed, project, sessions))
        expected = next(check for check in receipt["nativeChecks"] if check["harness"] == args.harness)
        if evidence != expected:
            raise LoungeError(4, "Native session differs from the approved combination")
        if not any(path.is_file() for path in sessions.rglob("*")):
            raise LoungeError(4, "The native Harness did not persist its session observation")
        record = {"id": session, "revision": identity, "harness": args.harness, "kind": "controlled-native-use",
                  "nativeTask": evidence, "nativeSessionDirectory": str(sessions),
                  "selectionMode": "workbench-default" if args.id == "default" else "explicit"}
        write_document(checked_path(directory, f"sessions/{session}.json"), record)
        return Result({"status": "SESSION_COMPLETED", "revision": identity, "defaultRevision": selected, "session": record})
    except BaseException:
        if not any(path.is_file() for path in sessions.rglob("*")):
            shutil.rmtree(sessions)
        else:
            write_document(checked_path(directory, f"sessions/{session}.json"),
                           {"id": session, "revision": identity, "harness": args.harness, "kind": "interrupted-native-use",
                            "nativeSessionDirectory": str(sessions)})
        raise


def contrast(layout, args):
    if args.id != MODEL_GROUP:
        raise LoungeError(3, f"No native model contrast for {args.id}")
    resources = {item["id"]: item for item in resource_inventory(layout).facts["resources"]}
    habit = resources["perfect-pi/minimax-m3.1-flash-preview"]
    revision = habit["sourceRevision"]
    repo = (args.perfect_pi_repo or Path.home() / "perfect-pi").expanduser().resolve()
    confirm_commit(repo, revision)
    files = {destination: git_read(repo, "cat-file", "blob", f"{revision}:{origin}")
             for destination, origin in MODEL_FILES.items()}
    command = executable("pi")
    runtime = native_runtime("pi", command)
    plan = operation_plan("contrast", revision, layout.home, {"runtime": runtime, "modelScope": habit["scope"],
                          "sources": [{"path": MODEL_FILES[name], "sha256": digest(content)}
                                      for name, content in files.items()],
                          "permissions": ["Run the pinned Perfect Pi extension in isolated temporary state"]})
    if result := approve(args, plan):
        return result
    return Result({"modelContrast": model_contrast(command, files, habit["scope"]["model"]), "plan": plan})


def run(layout, args):
    if args.action == "preview":
        return preview(layout, args)
    if args.action == "contrast":
        try:
            return contrast(layout, args)
        except RESOURCE_ERRORS as error:
            raise LoungeError(4, str(error)) from error
    directory = workbench(layout)
    private_directory(directory)
    if not directory.is_dir():
        raise LoungeError(3, "No Workbench candidate storage. Preview a resource first.")
    try:
        with locked(directory):
            identity = current_default(directory) if args.id == "default" and args.action == "use" else args.id
            if identity is None:
                raise LoungeError(3, "Workbench has no default revision. Select a revision explicitly.")
            sha256(identity, code=2)
            candidate = checked_path(directory, f"candidates/{identity}")
            revision = checked_path(directory, f"revisions/{identity}")
            if args.action == "verify":
                return verify_candidate(candidate, identity, args)
            if args.action == "install":
                return install_group(directory, candidate, revision, identity, args)
            if args.action == "repair":
                return repair_group(revision, identity, args)
            return revision_operation(directory, revision, identity, args, layout=layout)
    except RESOURCE_ERRORS as error:
        raise LoungeError(4, str(error)) from error
