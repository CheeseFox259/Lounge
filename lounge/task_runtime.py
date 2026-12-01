from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import time
from uuid import uuid4

from . import task_dispatch
from .contracts import MACOS_DESKTOP, MACOS_NODE, manifest
from .files import checked_path, private_directory, read_document
from .layout import Layout
from .product import MANIFEST, verify_macos_runtime
from .result import LoungeError, Result


def add_commands(commands, flags):
    task = commands.add_parser("task", parents=[flags], help="open and manage Lounge task sessions")
    actions = task.add_subparsers(dest="action", required=True, metavar="ACTION")
    for action, description in (
        ("codex-sessions", "List Codex sessions for the task's registered repositories"),
        ("codex-history", "Read saved Codex history without loading an executable thread"),
        ("codex-attach", "Check whether a native Codex session can be attached to this task"),
    ):
        parser = actions.add_parser(action, parents=[flags], help=description)
        parser.add_argument("id")
        if action != "codex-sessions":
            parser.add_argument("thread")
    for action, help_text in (
        ("start", "Open a task for a registered project"), ("list", "List Lounge task sessions"),
        ("show", "Read a saved conversation"), ("events", "Read events after a cursor"),
        ("send", "Send a message to Lounge"), ("connect", "Open the task conversation TUI"),
        ("desktop", "Start this Home's macOS Cuckoo app"),
        ("stop", "Stop this Home's task daemon"),
        ("repositories", "List repositories and effective task scope"),
        ("add-repository", "Add a registered repository to an existing task"),
        ("link-scope", "Link an approved scope to one repository in a task"),
        ("scope-evidence", "Read the current evidence for an approved project scope"),
    ):
        parser = actions.add_parser(action, parents=[flags], help=help_text)
        if action in {"show", "events", "send", "connect", "repositories", "add-repository", "link-scope"}:
            parser.add_argument("id", nargs="?" if action == "connect" else None)
        if action in {"start", "add-repository", "scope-evidence"}:
            parser.add_argument("project")
        if action == "start":
            parser.add_argument("--id")
        if action in {"link-scope", "scope-evidence"}:
            parser.add_argument("--scope", required=True)
        if action == "link-scope":
            parser.add_argument("--project", required=True)
        if action == "events":
            parser.add_argument("--after", type=int, default=0)
        if action == "send":
            parser.add_argument("--message", required=True)
            parser.add_argument("--request-id")
        if action == "connect":
            parser.add_argument("--project")

    for action, description in (
        ("dispatch-propose", "Propose a managed dispatch"),
        ("dispatch-list", "List dispatch requests and runs"),
        ("dispatch-show", "Read a dispatch request and its output"),
        ("dispatch-history", "Read a page of native history"),
        ("dispatch-continue", "Continue the approved native run with new input"),
        ("dispatch-decide", "Record the human decision on an exact dispatch"),
        ("dispatch-authority", "Read existing Home authority for a managed dispatch"),
    ):
        parser = actions.add_parser(action, parents=[flags], help=description)
        if action == "dispatch-authority":
            parser.add_argument("scope")
            parser.add_argument("role")
            parser.add_argument("project")
            parser.add_argument("harness")
            continue
        parser.add_argument("id")
        if action == "dispatch-propose":
            parser.add_argument("--scope", required=True)
            parser.add_argument("--role", required=True)
            parser.add_argument("--instructions", required=True)
            parser.add_argument("--ref", default="HEAD")
            parser.add_argument("--project")
            parser.add_argument("--harness", default="pi")
            parser.add_argument("--retry-of")
            parser.add_argument("--tool-revision", metavar="TOOL_ID@REVISION", action="append",
                                help="Share an exact saved task tool revision with this Pi dispatch")
        if action in {"dispatch-show", "dispatch-decide", "dispatch-history", "dispatch-continue"}:
            parser.add_argument("dispatch")
        if action == "dispatch-history":
            parser.add_argument("--cursor")
        if action == "dispatch-continue":
            parser.add_argument("run_id")
            parser.add_argument("--message")
            parser.add_argument("--request-id", required=True)
        if action == "dispatch-decide":
            parser.add_argument("digest")
            parser.add_argument("decision", choices=("approve", "deny"))


    for action, description in (
        ("request", "Request a handoff to the other harness at a turn boundary"),
        ("show", "Read handoff progress and recovery details"),
        ("preview", "Prepare a handoff brief and an independently reviewable dispatch"),
        ("cancel", "Cancel a handoff before transfer"),
        ("stop", "Confirm stopping the active turn for handoff"),
        ("retry", "Prepare to retry a failed handoff target"),
    ):
        parser = actions.add_parser(f"dispatch-handoff-{action}", parents=[flags], help=description)
        parser.add_argument("id")
        parser.add_argument("dispatch")
        if action == "request":
            parser.add_argument("--scope", required=True)
            parser.add_argument("--role", required=True)

    summary = actions.add_parser("handoff-summary", parents=[flags], help="Validate a structured handoff summary")
    summary.add_argument("path", type=Path)

    for action, description in (
        ("run-status", "Read repositories and dispatch statuses"),
        ("event-wait", "Read or briefly wait for dispatch and result events"),
        ("result-read", "Read work evidence returned to the task"),
        ("result-publish", "Forward an existing result to the task"),
    ):
        parser = actions.add_parser(action, parents=[flags], help=description)
        parser.add_argument("id")
        if action == "event-wait":
            parser.add_argument("--after", type=int, default=0)
            parser.add_argument("--dispatch")
            parser.add_argument("--wait-ms", type=int, default=0)
        if action in {"result-read", "result-publish"}:
            parser.add_argument("--run", required=action == "result-publish")
        if action == "result-publish":
            parser.add_argument("--request-id", required=True)
            parser.add_argument("--note")

    for action, description in (
        ("integration-configure", "Set a repository integration base and check commands"),
        ("integrate", "Queue a recorded dispatch result for integration"),
        ("integration-repair", "Continue the original Agent to repair a saved merge conflict"),
        ("integration-list", "Read task repository integration receipts"),
    ):
        parser = actions.add_parser(action, parents=[flags], help=description)
        parser.add_argument("id")
        parser.add_argument("--project", required=action != "integration-list")
        if action == "integration-configure":
            parser.add_argument("--base", required=True)
            parser.add_argument("--check", action="append", required=True)
        if action == "integrate":
            parser.add_argument("--result", required=True)
        if action == "integration-repair":
            parser.add_argument("--sequence", required=True, type=int)
        if action in {"integrate", "integration-repair"}:
            parser.add_argument("--request-id", required=True)

    for action, description in (
        ("delivery-authorize", "Authorize a local delivery branch for one task repository"),
        ("delivery-revoke", "Revoke task repository delivery authorization"),
        ("deliver", "Verify and deliver a checked integration to its authorized local branch"),
        ("delivery-list", "Read per-repository delivery status and receipts"),
    ):
        parser = actions.add_parser(action, parents=[flags], help=description)
        parser.add_argument("id")
        parser.add_argument("--project", required=action != "delivery-list")
        if action == "delivery-authorize":
            parser.add_argument("--branch", required=True)
        if action == "deliver":
            parser.add_argument("--request-id", required=True)

    for action, description in (
        ("tool-interface", "Read the generated tool host interface and usage skill"),
        ("tool-list", "List the latest task tool revisions"),
        ("tool-show", "Read a task tool revision and its source"),
        ("tool-save", "Save a task tool definition from a JSON file"),
        ("tool-invoke", "Invoke an exact task tool revision"),
        ("tool-receipt", "Read task tool invocation receipts"),
        ("tool-continue", "Continue an interrupted task tool invocation"),
        ("tool-capabilities", "Inspect current capabilities of an exact task tool revision"),
        ("tool-grant", "Grant one directory, reviewed script, or service endpoint to an exact revision"),
        ("tool-revoke", "Revoke a named capability on an exact revision"),
    ):
        parser = actions.add_parser(action, parents=[flags], help=description)
        parser.add_argument("id")
        if action in {"tool-show", "tool-invoke", "tool-capabilities", "tool-grant", "tool-revoke"}:
            parser.add_argument("tool_id")
            parser.add_argument("--revision", type=int, required=action != "tool-show")
        if action == "tool-interface":
            parser.add_argument("--tool-id")
            parser.add_argument("--revision", type=int)
        if action in {"tool-grant", "tool-revoke"}:
            parser.add_argument("--name", required=True)
        if action == "tool-grant":
            parser.add_argument("--project", required=True)
            parser.add_argument("--scope", required=True)
            parser.add_argument("--kind", required=True, choices=("directory", "script", "service"))
            parser.add_argument("--target", required=True, help="project-relative directory/script path, or fixed HTTPS URL")
        if action == "tool-save":
            parser.add_argument("definition", type=Path)
            parser.add_argument("--tool-id")
            parser.add_argument("--base-revision", type=int)
        if action == "tool-invoke":
            parser.add_argument("--input", required=True, help="JSON input value")
            parser.add_argument("--request-id")
        if action == "tool-receipt":
            parser.add_argument("--invocation-id")
        if action == "tool-continue":
            parser.add_argument("invocation_id")
            parser.add_argument("--request-id", required=True)


class _DaemonConnectionClosed(LoungeError):
    def __init__(self):
        super().__init__(3, "Lounge daemon closed its connection")


def _call(endpoint: Path, method: str, params: dict | None = None) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(15)
        connection.connect(str(endpoint))
        connection.sendall(json.dumps({"method": method, "params": params}).encode() + b"\n")
        with connection.makefile("rb") as reader:
            line = reader.readline()
    if not line:
        raise _DaemonConnectionClosed()
    response = json.loads(line)
    if "error" in response:
        error = response["error"]
        raise LoungeError(error["code"], error["message"])
    return response["result"]


def _running(endpoint: Path) -> dict | None:
    try:
        info = endpoint.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise LoungeError(3, f"Unsafe Lounge daemon socket: {endpoint}")
    try:
        return _call(endpoint, "ping")
    except _DaemonConnectionClosed:
        return None
    except OSError as error:
        if error.errno in {errno.ENOENT, errno.ECONNREFUSED, errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE}:
            return None
        raise


def _paths(layout: Layout) -> tuple[Path, Path]:
    identity = hashlib.sha256(os.fsencode(layout.home)).hexdigest()
    state = checked_path(layout.state, f"lounge-tasks/{identity}")
    for directory in (layout.state, state.parent, state):
        private_directory(directory, create=True)
    # macOS limits Unix socket filenames to 103 bytes, including the directory.
    sockets = Path(f"/tmp/agent-lounge-{os.getuid()}")
    sockets.mkdir(mode=0o700, exist_ok=True)
    info = sockets.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise LoungeError(3, f"Unsafe Lounge daemon socket directory: {sockets}")
    key = hashlib.sha256(os.fsencode(state)).hexdigest()[:48]
    return state, sockets / f"{key}.sock"


def _verified_runtime(layout: Layout) -> dict | None:
    if layout.source:
        return None
    document = read_document(checked_path(layout.product, MANIFEST))
    if document is not None and (runtime := manifest(document).get("macosRuntime")):
        verify_macos_runtime(layout.product, runtime)
        return runtime
    return None


def _node(layout: Layout, bundled: dict | None) -> tuple[str, Path]:
    runtime = layout.product / "runtime"
    node = str(layout.product / MACOS_NODE) if bundled else shutil.which("node")
    if node is None or not all((runtime / "node_modules" / "@earendil-works" / package).is_dir()
                               for package in ("pi-ai", "pi-codemode")):
        raise LoungeError(3, "Lounge tasks require Node 22.19+ and the locked runtime dependencies. "
                             "From a source checkout, run npm ci --prefix runtime.")
    return node, runtime


def _owner_active(descriptor: int) -> bool:
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    return False


def _launch(layout: Layout, state: Path, endpoint: Path, owner: int, *, desktop: bool) -> dict:
    bundled = _verified_runtime(layout)
    node, runtime = _node(layout, bundled)
    command = [node, "--disable-warning=ExperimentalWarning", str(runtime / "daemon-main.ts")]
    env = dict(os.environ, LOUNGE_RUNTIME_NODE=node)
    if desktop:
        if sys.platform != "darwin" or not (layout.source or bundled):
            raise LoungeError(3, "Desktop Cuckoo requires a macOS Product or a macOS source checkout")
        app = layout.product / (MACOS_DESKTOP if bundled else f"desktop/.build/{MACOS_DESKTOP}")
        if not app.is_file():
            raise LoungeError(3, "Build the Cuckoo development app with desktop/build.sh /path/to/char")
        private_directory(checked_path(state, "cuckoo"), create=True)
        command = [str(app), str(runtime / "desktop-main.cjs")]
        env["LOUNGE_OWNER_FD"] = str(owner)
    endpoint.unlink(missing_ok=True)
    log_path = state / "daemon.log"
    with os.fdopen(os.open(log_path, os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600), "ab") as log:
        child = subprocess.Popen(
            [*command, str(endpoint),
             str(state), str(layout.product / "bin/lounge"), str(layout.home), "source" if layout.source else "installed"],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, cwd=state, env=env, start_new_session=True, pass_fds=(owner,),
        )
    # The inherited descriptor holds the ownership lock even if the socket disappears.
    os.ftruncate(owner, 0)
    os.write(owner, str(child.pid).encode())
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and child.poll() is None:
        if response := _running(endpoint):
            return response
        time.sleep(0.04)
    if child.poll() is None:
        child.terminate()
        child.wait(timeout=5)
    raise LoungeError(3, f"Lounge daemon could not start. See {log_path}")


def _daemon(layout: Layout, endpoint: Path, state: Path, *, stop: bool, desktop: bool = False) -> dict | None:
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    with os.fdopen(os.open(state / "daemon.lock", flags, 0o600), "rb") as startup:
        fcntl.flock(startup, fcntl.LOCK_EX)
        ready = _running(endpoint)
        if ready and not stop:
            if desktop and not ready.get("desktop"):
                raise LoungeError(3, "This Home already has a headless Lounge daemon. Stop it before starting Cuckoo.")
            return ready
        owner = os.open(state / "owner.lock", flags, 0o600)
        try:
            if ready:
                response = _call(endpoint, "stop")
                deadline = time.monotonic() + 5
                while _owner_active(owner):
                    if time.monotonic() >= deadline:
                        raise LoungeError(3, "Lounge daemon did not stop")
                    time.sleep(0.025)
                return response
            if _owner_active(owner):
                pid = os.pread(owner, 32, 0).decode(errors="replace").strip()
                raise LoungeError(3, f"Lounge daemon (PID {pid}) still owns Local State and its socket is unavailable")
            if stop:
                return {"stopped": False}
            return _launch(layout, state, endpoint, owner, desktop=desktop)
        finally:
            os.close(owner)


def connect(layout: Layout, identity: str | None, project: str | None, *, as_json: bool = False) -> None:
    if identity and project:
        raise LoungeError(2, "Choose a saved task ID or a registered project")
    if as_json or not sys.stdin.isatty() or not sys.stdout.isatty():
        raise LoungeError(3, "Lounge task connect requires an interactive terminal. Use lounge task show --json for history.")
    bundled = _verified_runtime(layout)
    node, runtime = _node(layout, bundled)
    state, endpoint = _paths(layout)
    _daemon(layout, endpoint, state, stop=False)
    command = [node, str(runtime / "task-tui.ts"), str(endpoint), identity or "", project or "",
               str(layout.product / "bin/lounge"), str(layout.home), "source" if layout.source else "installed"]
    os.execv(node, command)


def run(layout: Layout, args) -> Result | None:
    if args.action == "handoff-summary":
        from .handoff import summary_data
        summary, _ = summary_data(args.path)
        return Result({"summary": summary})
    if args.action == "scope-evidence":
        from .task_repository import scope_evidence
        return scope_evidence(layout, args.project, args.scope)
    if args.action == "dispatch-authority":
        return task_dispatch.authority(layout, args.scope, args.role, args.project, args.harness)
    if args.action == "connect":
        connect(layout, args.id, args.project, as_json=getattr(args, "json", False))
        return None
    state, endpoint = _paths(layout)
    if args.action == "stop":
        return Result(_daemon(layout, endpoint, state, stop=True) or {})
    if args.action == "desktop":
        return Result(_daemon(layout, endpoint, state, stop=False, desktop=True) or {})
    _daemon(layout, endpoint, state, stop=False)
    params = {}
    if args.action.startswith("codex-"):
        params = {"id": args.id}
        if args.action != "codex-sessions":
            params["thread"] = args.thread
        return Result(_call(endpoint, args.action.replace("-", ".", 1), params))
    if args.action == "start":
        params = {"project": args.project, **({"id": args.id} if args.id is not None else {})}
    elif args.action in {"show", "events", "send", "repositories", "add-repository", "link-scope"}:
        params = {"id": args.id}
    if args.action in {"add-repository", "link-scope"}:
        params["project"] = args.project
    if args.action == "link-scope":
        params["scope"] = args.scope
    if args.action == "events":
        params["after"] = args.after
    if args.action == "send":
        params.update(message=args.message, requestId=args.request_id or str(uuid4()))
    if args.action in {"run-status", "event-wait", "result-read", "result-publish"}:
        keys = {"id": "id", "after": "after", "dispatch": "dispatch", "wait_ms": "waitMs", "run": "run",
                "request_id": "requestId", "note": "note"}
        params = {name: getattr(args, key) for key, name in keys.items() if getattr(args, key, None) is not None}
        return Result(_call(endpoint, args.action.replace("-", ".", 1), params))
    if args.action in {"integration-configure", "integrate", "integration-repair", "integration-list"}:
        methods = {"integration-configure": "integration.configure", "integrate": "integration.submit",
                   "integration-repair": "integration.repair", "integration-list": "integration.list"}
        keys = {"id": "id", "project": "project", "base": "base", "check": "checks",
                "result": "result", "sequence": "sequence", "request_id": "requestId"}
        params = {name: getattr(args, key) for key, name in keys.items() if getattr(args, key, None) is not None}
        return Result(_call(endpoint, methods[args.action], params))
    if args.action == "deliver" or args.action.startswith("delivery-"):
        method = "delivery.submit" if args.action == "deliver" else args.action.replace("-", ".", 1)
        keys = {"id": "id", "project": "project", "branch": "branch", "request_id": "requestId"}
        params = {name: getattr(args, key) for key, name in keys.items() if getattr(args, key, None) is not None}
        return Result(_call(endpoint, method, params))
    if args.action.startswith("tool-"):
        return Result(_call(endpoint, args.action.replace("-", ".", 1), _tool_params(args)))
    if args.action == "dispatch-continue":
        params = dict(taskId=args.id, dispatchId=args.dispatch, runId=args.run_id, requestId=args.request_id)
        if args.message is not None:
            params["message"] = args.message
        return Result(_call(endpoint, "dispatch.continue", params))
    if args.action.startswith("dispatch-"):
        keys = ("id", "scope", "role", "instructions", "ref", "project", "harness", "dispatch", "digest", "decision", "cursor")
        params = {key: getattr(args, key) for key in keys if getattr(args, key, None) is not None}
        if (retry_of := getattr(args, "retry_of", None)) is not None:
            params["retryOf"] = retry_of
        if selections := getattr(args, "tool_revision", None):
            references = []
            for selection in selections:
                tool_id, separator, revision = selection.partition("@")
                if not separator or not tool_id or not revision.isascii() or not revision.isdecimal() or len(revision) > 16:
                    raise LoungeError(2, "Choose each task tool as TOOL_ID@REVISION")
                references.append({"toolId": tool_id, "revision": int(revision)})
            params["toolRevisions"] = references
        return Result(_call(endpoint, args.action.replace("-", ".", 1), params))
    return Result(_call(endpoint, args.action, params))



def _tool_params(args) -> dict:
    keys = {"tool_id": "toolId", "revision": "revision", "base_revision": "baseRevision",
            "invocation_id": "invocationId", **{key: key for key in ("project", "scope", "kind", "name", "target")}}
    params = {"id": args.id, **{name: getattr(args, key) for key, name in keys.items()
                                  if getattr(args, key, None) is not None}}
    try:
        if args.action == "tool-save":
            with args.definition.open(encoding="utf-8") as definition_file:
                content = definition_file.read(65_537)
            if len(content) > 65_536:
                raise LoungeError(2, "Tool definition file exceeds 65536 characters")
            definition = json.loads(content)
            if not isinstance(definition, dict):
                raise LoungeError(2, "Tool definition must be a JSON object")
            params.update({key: definition[key] for key in ("name", "description", "source", "inputSchema", "outputSchema")
                           if key in definition})
        if args.action == "tool-invoke":
            params.update(input=json.loads(args.input), requestId=args.request_id or str(uuid4()))
        if args.action == "tool-continue":
            params["requestId"] = args.request_id
    except (OSError, ValueError) as error:
        raise LoungeError(2, f"Could not read task tool JSON: {error}") from error
    return params
