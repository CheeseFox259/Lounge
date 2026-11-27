from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from uuid import uuid4

if __package__:
    from .skill_preview import (
        FILE_MODES, SkillFile, candidate_digest, file_description, installation_plan,
        resolve_bundle, safe_path, workbench_directory,
    )
    from .skill_resources import RESOURCE_ERRORS, SKILL, read_json, require
else:
    from skill_preview import (
        FILE_MODES, SkillFile, candidate_digest, file_description, installation_plan,
        resolve_bundle, safe_path, workbench_directory,
    )
    from skill_resources import RESOURCE_ERRORS, SKILL, read_json, require


TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
PI_PROBE = TOOLS / "workbench-pi-probe.ts"
DIGEST = re.compile(r"[0-9a-f]{64}")
PI_FLAGS = ["--offline", "--no-approve", "--no-extensions", "--no-mcp", "--no-skills",
            "--no-prompt-templates", "--no-themes", "--no-context-files", "--tools", "read"]


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def tree(directory: Path) -> dict[str, SkillFile]:
    require(not directory.is_symlink() and directory.is_dir(), f"missing or redirected tree: {directory}")
    files = {}
    for entry in sorted(directory.rglob("*")):
        relative = entry.relative_to(directory).as_posix()
        safe_path(relative)
        metadata = entry.lstat()
        if stat.S_ISDIR(metadata.st_mode):
            continue
        require(stat.S_ISREG(metadata.st_mode), f"unsupported bundle entry: {relative}")
        mode = "100755" if metadata.st_mode & 0o111 else "100644"
        with os.fdopen(os.open(entry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as document:
            require(stat.S_ISREG(os.fstat(document.fileno()).st_mode), f"unsupported bundle entry: {relative}")
            files[relative] = SkillFile(mode, document.read())
    return files


def inventory(files: dict[str, SkillFile]) -> list[dict]:
    return [{"path": path, **file_description(entry)} for path, entry in sorted(files.items())]


def populate(directory: Path, files: dict[str, SkillFile]) -> None:
    directory.mkdir()
    for path, entry in files.items():
        destination = directory / safe_path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as document:
            document.write(entry.content)
        destination.chmod(FILE_MODES[entry.mode] & 0o555)


def checked_record(path: Path) -> dict:
    require(not path.is_symlink() and path.is_file(), f"missing or redirected record: {path.name}")
    record = read_json(path)
    require(isinstance(record, dict), f"invalid record: {path.name}")
    return record


def replace_record(path: Path, record: dict) -> None:
    with tempfile.NamedTemporaryFile(mode="w", prefix=".record-", dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(record, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def candidate(directory: Path, identity: str) -> tuple[dict, dict[str, SkillFile]]:
    require(DIGEST.fullmatch(identity), "approve the full candidate digest from review")
    manifest = checked_record(directory / "manifest.json")
    require(manifest["schemaVersion"] == 1 and manifest["skill"] == SKILL,
            "unsupported candidate manifest")
    require(manifest["candidateDigest"] == identity == candidate_digest(manifest),
            "candidate digest differs from the reviewed digest")
    require(manifest["status"] == "PENDING_REVIEW", "candidate needs repair before verification")
    report = {item["path"]: item for item in manifest["artifacts"]}
    require(len(report) == len(manifest["artifacts"]), "duplicate candidate artifact")
    files = tree(directory / "artifacts") if report else {}
    files = {f"artifacts/{path}": entry for path, entry in files.items()}
    require(set(files) == set(report), "candidate artifact inventory differs from the reviewed inventory")
    for path, entry in files.items():
        require(report[path] == {"path": path, **file_description(entry)}, f"artifact differs from review: {path}")
    return manifest, files


def pi_environment(isolation: Path, *, interactive: bool = False) -> dict[str, str]:
    keys = {"PATH", "LANG", "LC_ALL", "TERM", "COLORTERM"}
    if interactive:
        keys.update(key for key in os.environ if key.endswith("_API_KEY"))
        keys.update({"ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_OAUTH_TOKEN", "GITHUB_COPILOT_TOKEN"})
    environment = {key: os.environ[key] for key in keys if key in os.environ}
    installer_data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    managed_node = installer_data / "pi-node/current/bin"
    if (managed_node / "node").is_file():
        environment["PATH"] = f"{managed_node}{os.pathsep}{environment['PATH']}"
    environment.update(HOME=str(isolation), PI_CODING_AGENT_DIR=str(isolation / "agent"),
                       XDG_CONFIG_HOME=str(isolation / "config"), XDG_DATA_HOME=str(isolation / "data"),
                       XDG_CACHE_HOME=str(isolation / "cache"), PI_OFFLINE="1", PI_TELEMETRY="0")
    return environment


def runtime(pi: str) -> dict:
    with tempfile.TemporaryDirectory(prefix="lounge-pi-version-") as temporary:
        path = Path(temporary)
        environment = pi_environment(path)
        result = subprocess.run([pi, "--version"], cwd=path, env=environment,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15, check=False)
        version = result.stdout.strip()
        require(result.returncode == 0 and re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][\w.-]+)?", version),
                "native Pi version probe failed")
        environment["LOUNGE_WORKBENCH_RUNTIME"] = "1"
        probe = subprocess.run([pi, *PI_FLAGS, "--mode", "rpc", "--no-session", "--extension", str(PI_PROBE)],
                               cwd=path, env=environment, input='{"type":"get_state"}\n',
                               capture_output=True, text=True, timeout=15, check=False)
        observations = [json.loads(line.removeprefix("LOUNGE_RUNTIME ")) for line in probe.stderr.splitlines()
                        if line.startswith("LOUNGE_RUNTIME ")]
        require(probe.returncode == 0 and len(observations) == 1, "native Pi runtime probe failed")
    native = observations[0]
    for name in ("node", "cli"):
        executable = Path(native[name]).resolve(strict=True)
        require(executable.is_file(), f"native Pi {name} is not a regular file")
        native[name] = str(executable)
        with executable.open("rb") as artifact:
            native[f"{name}Sha256"] = hashlib.file_digest(artifact, "sha256").hexdigest()
    adapter = hashlib.sha256()
    for path in (Path(__file__), PI_PROBE, TOOLS / "skill_preview.py", TOOLS / "skill_resources.py"):
        adapter.update(path.name.encode())
        adapter.update(path.read_bytes())
    return {"harness": "pi", "frontend": "cli", "version": version, "executable": pi,
            "executableSha256": digest(Path(pi).read_bytes()), "adapterSha256": adapter.hexdigest(),
            "nativeRuntime": native, "deviceBindings": [], "profile": "isolated-read-only"}


def native_skill_args(skills: list[Path]) -> list[str]:
    arguments = []
    for path in skills:
        arguments.extend(("--skill", str(path)))
    return arguments


def native_probe(pi: str, directory: Path, project: Path, sessions: Path | None = None) -> dict:
    skill = directory / f"perfect-pi/{SKILL}/SKILL.md"
    skills = sorted(directory.glob("perfect-pi/*/SKILL.md"))
    command = [pi, *PI_FLAGS, *native_skill_args(skills)]
    expected_commands = {f"skill:{path.parent.name}": str(path) for path in skills}
    with tempfile.TemporaryDirectory(prefix="lounge-pi-rpc-") as temporary:
        listing = subprocess.run([*command, "--mode", "rpc", "--no-session"], cwd=project,
                                 env=pi_environment(Path(temporary)), input='{"type":"get_commands"}\n',
                                 capture_output=True, text=True, timeout=15, check=False)
    replies = [json.loads(line) for line in listing.stdout.splitlines() if line.startswith("{")]
    require(listing.returncode == 0 and len(replies) == 1 and replies[0].get("success"),
            "Pi did not report its native skill commands")
    commands = [entry for entry in replies[0]["data"]["commands"] if entry["source"] == "skill"]
    require(len(commands) == len(expected_commands)
            and {entry["name"]: entry["sourceInfo"]["path"] for entry in commands} == expected_commands,
            "Pi selected unexpected skill commands or locations")
    command.extend(("--mode", "json", "--print", "--model", "lounge-workbench/offline", "--extension", str(PI_PROBE)))
    command.extend(["--no-session"] if sessions is None else ["--session-dir", str(sessions)])
    command.extend(("--", "Read the selected implement skill using Pi's native read tool."))
    with tempfile.TemporaryDirectory(prefix="lounge-pi-agent-") as temporary:
        environment = pi_environment(Path(temporary))
        environment["LOUNGE_WORKBENCH_SKILL"] = str(skill)
        result = subprocess.run(command, cwd=project, env=environment, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=30, check=False)
    require(result.returncode == 0, f"native Pi task failed: {result.stderr.strip() or result.stdout[-400:]}")
    evidence = [json.loads(line.removeprefix("LOUNGE_WORKBENCH ")) for line in result.stderr.splitlines()
                if line.startswith("LOUNGE_WORKBENCH ")]
    require(len(evidence) == 1 and evidence[0]["tools"] == ["read"], "Pi did not report the read-only tool set")
    require(set(evidence[0]["locations"]) == set(map(str, skills)) - {
        str(path) for path in skills if re.search(r"^disable-model-invocation:\s*true\s*$", path.read_text(), re.M)
    }, "Pi advertised unexpected skill locations")
    events = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
    reads = [event for event in events if event.get("type") == "tool_execution_end"
             and event.get("toolName") == "read" and not event["isError"]]
    require(len(reads) == 1 and reads[0]["result"]["content"] == [{"type": "text", "text": skill.read_text()}],
            "Pi did not read the approved skill bytes")
    return {"check": "native-pi-skill-read", "status": "passed", "model": "lounge-workbench/offline",
            "skillSha256": digest(skill.read_bytes()), "nativeSkillCommands": sorted(expected_commands),
            "activeTools": evidence[0]["tools"]}


def verify(manifest: dict, files: dict[str, SkillFile], pi: str) -> tuple[dict, dict[str, SkillFile]]:
    identity = manifest["candidateDigest"]
    prepared = resolve_bundle(manifest["sources"], files)
    require(manifest["installationPlan"] == installation_plan(files, prepared),
            "reviewed installation plan differs from the bundle; regenerate the preview")
    for path in prepared:
        require(Path(path).name not in {"package.json", "pyproject.toml", "requirements.txt", "Cargo.toml"},
                f"runtime dependency installation requires a supported, pinned plan: {path}")
    binding = runtime(pi)
    with tempfile.TemporaryDirectory(prefix="lounge-verify-") as temporary:
        directory = Path(temporary).resolve()
        populate(directory / "bundle", prepared)
        project = directory / "project"
        project.mkdir()
        native_check = native_probe(pi, directory / "bundle", project)
    receipt = {"schemaVersion": 1, "status": "READY_TO_INSTALL", "candidateDigest": identity,
               "runtime": binding, "resolvedFiles": inventory(prepared),
               "checks": [{"check": "candidate-artifacts-and-pinned-dependencies", "status": "passed"}, native_check]}
    return receipt, prepared


@contextmanager
def locked(directory: Path):
    path = directory / ".lock"
    with os.fdopen(os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CREAT, 0o600), "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def revision_dir(workbench: Path, identity: str) -> Path:
    revisions = workbench / "revisions"
    require(not revisions.is_symlink(), "redirected installed revisions directory")
    require(DIGEST.fullmatch(identity), "expected a full revision digest")
    return revisions / identity


def default_revision(workbench: Path) -> str | None:
    path = workbench / "default.json"
    if path.exists() or path.is_symlink():
        return checked_record(path)["revision"]
    return None


def approve_candidate(workbench: Path, args: argparse.Namespace, pi: str) -> dict:
    location = Path(os.path.abspath(args.candidate))
    require(location.parent == workbench and location.name.startswith("candidate-")
            and not location.is_symlink() and location.is_dir(), "expected a local Workbench candidate directory")
    receipt_path = location / "verification.json"
    try:
        manifest, files = candidate(location, args.approve)
        if args.command == "install":
            previous = checked_record(receipt_path)
            require(previous.get("status") == "READY_TO_INSTALL", "candidate has no READY_TO_INSTALL receipt")
        receipt, prepared = verify(manifest, files, pi)
    except RESOURCE_ERRORS as error:
        if args.command == "verify":
            failed = {"schemaVersion": 1, "status": "VERIFICATION_FAILED", "candidateDigest": args.approve,
                      "diagnostics": [str(error)], "repair": "Review the diagnostic and generate a new preview."}
            replace_record(receipt_path, failed)
            return failed
        raise
    if args.command == "verify":
        replace_record(receipt_path, receipt)
        return receipt
    require(previous == receipt, "candidate has no current READY_TO_INSTALL receipt")
    revision = revision_dir(workbench, args.approve)
    revision.parent.mkdir(exist_ok=True, mode=0o700)
    if not revision.exists():
        with tempfile.TemporaryDirectory(prefix=".install-", dir=revision.parent) as temporary:
            staging = Path(temporary)
            populate(staging / "plan", prepared)
            populate(staging / "installed", prepared)
            replace_record(staging / "verification.json", receipt)
            replace_record(staging / "manifest.json", manifest)
            staging.rename(revision)
    require(not revision.is_symlink() and checked_record(revision / "verification.json") == receipt
            and tree(revision / "installed") == prepared, "existing revision differs from its plan; run repair")
    selected = default_revision(workbench)
    status = "ALREADY_INSTALLED" if selected == args.approve else "INSTALLED_INACTIVE"
    return {"status": status, "revision": args.approve, "defaultRevision": selected,
            "revisionDirectory": str(revision / "installed")}


def installed_revision(workbench: Path, identity: str) -> Path:
    revision = revision_dir(workbench, identity)
    require(not revision.is_symlink() and revision.is_dir(), f"unknown installed revision: {identity}")
    return revision


def approved_plan(revision: Path, pi: str) -> tuple[dict, dict[str, SkillFile]]:
    receipt = checked_record(revision / "verification.json")
    manifest = checked_record(revision / "manifest.json")
    require(receipt["schemaVersion"] == 1 and receipt["status"] == "READY_TO_INSTALL"
            and receipt["candidateDigest"] == manifest["candidateDigest"] == revision.name
            and candidate_digest(manifest) == revision.name, "invalid installed verification record")
    require(receipt["runtime"] == runtime(pi), "runtime or adapter differs from the approved plan")
    prepared = tree(revision / "plan")
    require(receipt["resolvedFiles"] == inventory(prepared), "fixed repair plan differs from its verification record")
    return receipt, prepared


def native_health(pi: str, directory: Path, receipt: dict) -> dict:
    with tempfile.TemporaryDirectory(prefix="lounge-health-") as project:
        evidence = native_probe(pi, directory, Path(project).resolve())
    checks = [{"check": "candidate-artifacts-and-pinned-dependencies", "status": "passed"}, evidence]
    require(receipt["checks"] == checks, "fresh native task differs from the approved verification record")
    return evidence


def health(revision: Path, pi: str) -> dict:
    receipt, prepared = approved_plan(revision, pi)
    directory = revision / "installed"
    require(tree(directory) == prepared, "installed skill differs from its fixed plan; run repair")
    return native_health(pi, directory, receipt)


def references(workbench: Path, identity: str) -> list[dict]:
    sessions = workbench / "sessions"
    require(not sessions.is_symlink(), "redirected Workbench sessions directory")
    found = []
    if default_revision(workbench) == identity:
        found.append({"kind": "default"})
    for path in sorted(sessions.glob("*/reference.json")):
        require(not path.parent.is_symlink(), "redirected Workbench session reference")
        reference = checked_record(path)
        if reference["revision"] == identity:
            found.append({"kind": reference["kind"], "reference": path.parent.name})
    return found


def repair(workbench: Path, revision: Path, pi: str) -> dict:
    require(not any(ref["kind"] == "running" for ref in references(workbench, revision.name)),
            "revision has a running instance")
    receipt, prepared = approved_plan(revision, pi)
    with tempfile.TemporaryDirectory(prefix=".repair-", dir=revision) as temporary:
        staging = Path(temporary).resolve()
        replacement = staging / "replacement"
        populate(replacement, prepared)
        evidence = native_health(pi, replacement, receipt)
        destination = revision / "installed"
        backup = staging / "previous"
        if destination.exists() or destination.is_symlink():
            destination.rename(backup)
        try:
            replacement.rename(destination)
        except OSError:
            if backup.exists() or backup.is_symlink():
                backup.rename(destination)
            raise
    return {"status": "REPAIRED", "revision": revision.name, "nativeTask": evidence}


def use(workbench: Path, args: argparse.Namespace, pi: str) -> dict:
    project = args.project.resolve(strict=True)
    require(project.is_dir(), "expected a project directory")
    if args.model:
        require(sys.stdin.isatty() and sys.stdout.isatty(), "interactive Pi use requires a terminal")
    with locked(workbench):
        selected = default_revision(workbench)
        identity = args.revision or selected
        require(identity is not None, "select a revision explicitly; Workbench has no default")
        revision = installed_revision(workbench, identity)
        receipt, prepared = approved_plan(revision, pi)
        require(tree(revision / "installed") == prepared, "installed skill differs from its fixed plan; run repair")
        sessions = workbench / "sessions"
        require(not sessions.is_symlink(), "redirected Workbench sessions directory")
        sessions.mkdir(exist_ok=True, mode=0o700)
        session = sessions / uuid4().hex
        session.mkdir(mode=0o700)
        reference = {"kind": "running", "revision": identity, "project": str(project),
                     "selectionMode": "explicit" if args.revision else "workbench-default"}
        replace_record(session / "reference.json", reference)
    try:
        directory = revision / "installed"
        if args.model:
            skills = sorted(directory.glob("perfect-pi/*/SKILL.md"))
            command = [pi, *PI_FLAGS, *native_skill_args(skills), "--session-dir", str(session), "--model", args.model]
            with tempfile.TemporaryDirectory(prefix="lounge-pi-interactive-") as temporary:
                environment = pi_environment(Path(temporary), interactive=True)
                process = subprocess.run(command, cwd=project, env=environment, check=False)
            require(process.returncode == 0, f"interactive Pi exited with code {process.returncode}")
            result = None
        else:
            result = native_probe(pi, directory, project, session)
            require(result == receipt["checks"][-1], "fresh native task differs from the approved verification record")
        logs = list(session.glob("*.jsonl"))
        require(len(logs) == 1, "Pi did not persist a fresh native session")
        return {"status": "SESSION_COMPLETED", "revision": identity, "defaultRevision": selected,
                "sessionPath": str(logs[0]), "nativeTask": result}
    finally:
        with locked(workbench):
            if list(session.glob("*.jsonl")):
                replace_record(session / "reference.json", {**reference, "kind": "session"})
            else:
                shutil.rmtree(session)


def manage_revision(workbench: Path, args: argparse.Namespace, pi: str) -> dict:
    revision = installed_revision(workbench, args.revision)
    if args.command == "remove":
        found = references(workbench, revision.name)
        require(not found, "revision is referenced by " + ", ".join(ref["kind"] for ref in found))
        with tempfile.TemporaryDirectory(prefix=".remove-", dir=revision.parent) as temporary:
            revision.rename(Path(temporary) / "revision")
        return {"status": "REMOVED", "revision": revision.name}
    if args.command == "repair":
        return repair(workbench, revision, pi)
    evidence = health(revision, pi)
    if args.command == "rollback":
        replace_record(workbench / "default.json", {"revision": revision.name})
        return {"status": "ROLLED_BACK", "defaultRevision": revision.name, "nativeTask": evidence}
    return {"status": "HEALTHY", "revision": revision.name, "nativeTask": evidence}


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify and manage a reviewed Lounge skill candidate.")
    parser.add_argument("--pi", default=shutil.which("pi"), help="native Pi executable")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("verify", "install"):
        action = commands.add_parser(command)
        action.add_argument("candidate", type=Path)
        action.add_argument("--approve", required=True, metavar="CANDIDATE_DIGEST")
    for command in ("health", "repair", "rollback", "remove"):
        action = commands.add_parser(command)
        action.add_argument("revision", metavar="REVISION_DIGEST")
    action = commands.add_parser("use")
    action.add_argument("--revision", metavar="REVISION_DIGEST")
    action.add_argument("--project", type=Path, required=True)
    action.add_argument("--model", metavar="PROVIDER/MODEL", help="start an interactive Pi session using this model")
    args = parser.parse_args()
    try:
        require(args.pi is not None, "native Pi executable is required")
        pi = str(Path(args.pi).resolve(strict=True))
        workbench = workbench_directory(ROOT)
        if args.command == "use":
            result = use(workbench, args, pi)
        else:
            with locked(workbench):
                if args.command in {"verify", "install"}:
                    result = approve_candidate(workbench, args, pi)
                else:
                    result = manage_revision(workbench, args, pi)
    except RESOURCE_ERRORS as error:
        result = {"status": "BLOCKED", "diagnostics": [str(error)]}
    print(json.dumps(result, ensure_ascii=False))
    return 1 if result["status"] in {"BLOCKED", "VERIFICATION_FAILED"} else 0


if __name__ == "__main__":
    sys.exit(main())
