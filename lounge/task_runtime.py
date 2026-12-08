from __future__ import annotations

import argparse
import errno
import fcntl
import getpass
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

from . import home_setup, native_terminal, settings, task_dispatch
from .contracts import HARNESSES, MACOS_NODE, manifest
from .files import checked_path, private_directory, read_document, regular_file
from .layout import Layout
from .product import MANIFEST, verify_macos_runtime
from .result import LoungeError, Result


def add_commands(commands, flags):
    task = commands.add_parser("task", parents=[flags], help="open and manage Lounge task sessions")
    actions = task.add_subparsers(dest="action", required=True, metavar="ACTION")
    native_terminal.add_commands(actions, flags)
    environment = actions.add_parser("environment-operation", parents=[flags], help=argparse.SUPPRESS)
    environment.add_argument("project")
    environment.add_argument("action_kind", choices=("check", "prepare", "release", "restore", "handoff"))
    environment.add_argument("scope")
    environment.add_argument("--harness", choices=HARNESSES)
    environment.add_argument("--preset")
    environment.add_argument("--operations")
    environment.add_argument("--allow-fallback", action="store_true")
    environment.add_argument("--summary")
    environment.add_argument("--to", choices=HARNESSES)
    environment.add_argument("--from-frontend", choices=("cli", "desktop"), default="cli")
    environment.add_argument("--to-frontend", choices=("cli", "desktop"), default="cli")
    environment.add_argument("--approve")
    models = actions.add_parser("model-list", parents=[flags], help="List this Home's Lounge API models")
    models.add_argument("--task")
    setup = actions.add_parser("model-save", parents=[flags], help="Add or update a Lounge API model")
    setup.add_argument("provider")
    setup.add_argument("model")
    setup.add_argument("--api", choices=("openai-completions", "openai-responses", "anthropic-messages", "google-generative-ai"))
    setup.add_argument("--base-url")
    setup.add_argument("--context-window", type=int)
    setup.add_argument("--max-tokens", type=int)
    keys = setup.add_mutually_exclusive_group()
    keys.add_argument("--api-key-stdin", action="store_true", help="Read the API key from standard input")
    keys.add_argument("--reuse-key", action="store_true", help="Use this Lounge provider's saved API key")
    select = actions.add_parser("model-select", parents=[flags], help="Select the default or task-specific Lounge model")
    select.add_argument("model")
    select.add_argument("--task")
    remove = actions.add_parser("model-remove", parents=[flags], help="Remove a saved Lounge API model")
    remove.add_argument("model")
    catalog = actions.add_parser("model-catalog", parents=[flags], help="List models reported by a native CLI")
    catalog.add_argument("harness", choices=("pi", "codex", "claude", "kimi", "antigravity"))
    catalog.add_argument("--managed", action="store_true", help="Use the managed Pi dispatch model catalog")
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
        ("stop", "Stop this Home's task daemon"),
        ("repositories", "List repositories and effective task scope"),
        ("add-repository", "Add a registered repository to an existing task"),
        ("link-scope", "Link an approved scope to one repository in a task"),
        ("scope-evidence", "Read the current evidence for an approved project scope"),
        ("project-environment", "Read project authorization and environment receipts"),
    ):
        parser = actions.add_parser(action, parents=[flags], help=help_text)
        if action in {"show", "events", "send", "connect", "repositories", "add-repository", "link-scope"}:
            parser.add_argument("id", nargs="?" if action == "connect" else None)
        if action in {"start", "add-repository", "scope-evidence", "project-environment"}:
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
            parser.add_argument("--read-only", action="store_true", help="browse without sending or approving changes")
            parser.add_argument("--ignore-size", action="store_true", help="bypass minimum terminal dimension checks")

    settings_parser = actions.add_parser("settings", parents=[flags], help=argparse.SUPPRESS)
    settings_parser.add_argument("--sidebar-width", type=int)
    settings_parser.add_argument("--home-path")
    actions.add_parser("home-status", parents=[flags], help=argparse.SUPPRESS)
    home_init = actions.add_parser("home-init", parents=[flags], help=argparse.SUPPRESS)
    home_init.add_argument("--bind-home", type=Path)
    home_scan = actions.add_parser("home-scan", parents=[flags], help=argparse.SUPPRESS)
    home_scan.add_argument("--directory", type=Path, required=True)
    for edit_action in ("home-project-add", "home-project-update", "home-project-remove"):
        project_edit = actions.add_parser(edit_action, parents=[flags], help=argparse.SUPPRESS)
        project_edit.add_argument("project")
        if edit_action != "home-project-remove":
            project_edit.add_argument("--path", type=Path)
            project_edit.add_argument("--name")
            project_edit.add_argument("--category")
            project_edit.add_argument("--lifecycle")
            project_edit.add_argument("--guidance")

    home_mod = actions.add_parser("home-module", parents=[flags], help=argparse.SUPPRESS)
    home_mod.add_argument("module", type=int)
    home_mod.add_argument("--item")
    home_act = actions.add_parser("home-action", parents=[flags], help=argparse.SUPPRESS)
    home_act.add_argument("action_id")
    home_act.add_argument("--module", type=int, default=6)
    home_act.add_argument("--item")
    home_act.add_argument("--values", default="{}")
    home_act.add_argument("--apply")
    app_list = actions.add_parser("approval-list", parents=[flags], help=argparse.SUPPRESS)
    app_list.add_argument("--project")
    app_list.add_argument("--resources-only", action="store_true")
    app_show = actions.add_parser("approval-show", parents=[flags], help=argparse.SUPPRESS)
    app_show.add_argument("digest")
    app_show.add_argument("--project")
    app_apply = actions.add_parser("approval-apply", parents=[flags], help=argparse.SUPPRESS)
    app_apply.add_argument("digest")
    app_apply.add_argument("--project")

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
            parser.add_argument("--execution-mode", choices=("worktree", "in-place"))
            parser.add_argument("--in-place", action="store_true")
            parser.add_argument("--retry-of")
            parser.add_argument("--model", help="Exact model ID from task model-catalog")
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
        ("request", "Request a handoff at a turn boundary"),
        ("show", "Read handoff progress and recovery details"),
        ("preview", "Prepare a handoff brief and an independently reviewable dispatch"),
        ("confirm", "Confirm a reviewed native terminal takeover"),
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
            parser.add_argument("--terminal", action="store_true", help="Take over in a managed native terminal")
        if action == "confirm":
            parser.add_argument("digest")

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
        if action == "result-read":
            parser.add_argument("--run")
        if action == "result-publish":
            parser.add_argument("--result-id", dest="result_id")
            parser.add_argument("--run")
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
        ("delivery-cleanup", "Remove finished, delivered, or denied temporary worktrees"),
    ):
        parser = actions.add_parser(action, parents=[flags], help=description)
        parser.add_argument("id")
        parser.add_argument("--project", required=action not in {"delivery-list", "delivery-cleanup"})
        if action == "delivery-authorize":
            parser.add_argument("--branch", required=True)
        if action == "deliver":
            parser.add_argument("--request-id", required=True)
        if action == "delivery-cleanup":
            parser.add_argument("--include-abandoned", action="store_true")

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


def _call(endpoint: Path, method: str, params: dict | None = None, *, timeout: float | None = None) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout if timeout is not None else 25 if method == "model.catalog" else 15)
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


def _paths(layout: Layout, *, create: bool = True) -> tuple[Path, Path]:
    identity = hashlib.sha256(os.fsencode(layout.home)).hexdigest()
    state = checked_path(layout.state, f"lounge-tasks/{identity}")
    roots = (layout.state.parent.parent, layout.state.parent) if layout.source else ()
    for directory in (*roots, layout.state, state.parent, state):
        private_directory(directory, create=create)
    # macOS limits Unix socket filenames to 103 bytes, including the directory.
    sockets = Path(f"/tmp/agent-lounge-{os.getuid()}")
    if create:
        sockets.mkdir(mode=0o700, exist_ok=True)
    info = sockets.lstat() if sockets.exists() or sockets.is_symlink() else None
    if info and (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077):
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


def _launch(layout: Layout, state: Path, endpoint: Path, owner: int) -> dict:
    bundled = _verified_runtime(layout)
    node, runtime = _node(layout, bundled)
    command = [node, "--disable-warning=ExperimentalWarning", str(runtime / "daemon-main.ts")]
    env = dict(os.environ, LOUNGE_RUNTIME_NODE=node)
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


def _daemon(layout: Layout, endpoint: Path, state: Path, *, stop: bool) -> dict | None:
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    with os.fdopen(os.open(state / "daemon.lock", flags, 0o600), "rb") as startup:
        fcntl.flock(startup, fcntl.LOCK_EX)
        ready = _running(endpoint)
        if ready and not stop:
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
            return _launch(layout, state, endpoint, owner)
        finally:
            os.close(owner)


def _browse_snapshot(state: Path, snapshot: Path) -> None:
    # SQLite can recover committed WAL frames in the copy without creating a
    # shared-memory file or checkpointing the original database.
    sources = [checked_path(state, name) for name in ("tasks.sqlite", "tasks.sqlite-wal")]

    def signature():
        values = []
        for source in sources:
            with regular_file(source) as opened:
                info = os.fstat(opened[0].fileno()) if opened else None
                values.append((info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) if info else None)
        return values

    for _ in range(3):
        before = signature()
        for source in sources:
            destination = snapshot / source.name
            destination.unlink(missing_ok=True)
            with regular_file(source) as opened:
                if opened:
                    with os.fdopen(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as local:
                        shutil.copyfileobj(opened[0], local)
        if signature() == before:
            return
    raise LoungeError(3, "任务历史正在变化。请稍后重新打开只读工作区。")


def connect(layout: Layout, identity: str | None, project: str | None, *, as_json: bool = False, read_only: bool = False,
            workspace: dict | None = None, ignore_size: bool = False) -> None:
    if identity and project:
        raise LoungeError(2, "Choose a saved task ID or a registered project")
    if as_json or not sys.stdin.isatty() or not sys.stdout.isatty():
        raise LoungeError(3, "Lounge task connect requires an interactive terminal. Use lounge task show --json for history.")
    settings.check_terminal_size(layout, ignore_size=ignore_size)
    if read_only and project and workspace is None:
        from .tui_data import workspace_target
        workspace = workspace_target(layout, project, None, None)
        project = None
    bundled = _verified_runtime(layout)
    node, runtime = _node(layout, bundled)
    state, endpoint = _paths(layout, create=not read_only)
    if not read_only:
        _daemon(layout, endpoint, state, stop=False)
    arguments = [identity or "", project or "", str(layout.product / "bin/lounge"), str(layout.home),
                 "source" if layout.source else "installed", str(state), "read-only" if read_only else ""]
    destination = json.dumps(workspace) if workspace else ""
    command = [node, str(runtime / "task-tui.ts"), str(endpoint), *arguments, "", destination]
    if read_only and not _running(endpoint):
        with TemporaryDirectory(prefix="al-browse-", dir="/tmp") as temporary:
            snapshot = Path(temporary).resolve()
            _browse_snapshot(state, snapshot)
            result = subprocess.run([node, str(runtime / "task-tui.ts"), str(snapshot / "browse.sock"),
                                     *arguments, str(snapshot), destination])
            raise SystemExit(result.returncode)
    os.execv(node, command)


def model_catalog(layout: Layout, harness: str, *, read_only: bool = False) -> dict:
    if read_only:
        node, runtime = _node(layout, _verified_runtime(layout))
        program = ("const [module, harness] = process.argv.slice(1); "
                   "const { readNativeModelCatalog } = await import(module); "
                   "console.log(JSON.stringify(await readNativeModelCatalog(harness)));")
        try:
            result = subprocess.run([node, "--input-type=module", "--eval", program,
                                     (runtime / "native-models.ts").as_uri(), harness],
                                    text=True, capture_output=True, timeout=25, check=True)
            return json.loads(result.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise LoungeError(3, "无法读取原生 CLI 模型目录。") from error
    state, endpoint = _paths(layout)
    _daemon(layout, endpoint, state, stop=False)
    return _call(endpoint, "model.catalog", {"harness": harness})


def run(layout: Layout, args) -> Result | None:
    if args.action == "handoff-summary":
        from .handoff import summary_data
        summary, _ = summary_data(args.path)
        return Result({"summary": summary})
    if args.action == "project-environment":
        from .tui_data import project_environment
        return project_environment(layout, args.project)
    if args.action == "environment-operation":
        from .tui_client import environment_operation
        return environment_operation(layout, args)
    if args.action == "scope-evidence":
        from .task_repository import scope_evidence
        return scope_evidence(layout, args.project, args.scope)
    if args.action == "dispatch-authority":
        return task_dispatch.authority(layout, args.scope, args.role, args.project, args.harness)
    if args.action == "settings":
        patch = {
            key: getattr(args, attr)
            for key, attr in (
                ("sidebarWidth", "sidebar_width"),
                ("homePath", "home_path"),
            )
            if getattr(args, attr, None) is not None
        }
        return Result({"settings": settings.save_settings(layout.state, patch) if patch else settings.load_settings(layout.state)})
    if args.action == "home-status":
        return Result({"status": home_setup.home_status(layout)})
    if args.action == "home-init":
        return home_setup.init_home_repo(layout, bind_home=getattr(args, "bind_home", None))
    if args.action == "home-scan":
        return home_setup.scan_projects(layout, args.directory)
    if args.action in {"home-project-add", "home-project-update", "home-project-remove"}:
        edit_action = args.action.removeprefix("home-project-")
        return home_setup.direct_project_edit(
            layout, edit_action, args.project,
            path=getattr(args, "path", None), name=getattr(args, "name", None),
            category=getattr(args, "category", None), lifecycle=getattr(args, "lifecycle", None),
            guidance=getattr(args, "guidance", None),
        )
    if args.action == "home-module":
        from .tui_data import module_snapshot
        return module_snapshot(layout, args.module, args.item)
    if args.action == "home-action":
        from .tui_data import module_action
        try:
            values = json.loads(args.values or "{}")
            if not isinstance(values, dict):
                raise ValueError("values must be a JSON object")
        except ValueError as error:
            raise LoungeError(2, f"无效的操作参数 JSON：{error}") from error
        return module_action(layout, args.module, args.action_id, values, item_id=args.item, apply_digest=args.apply)
    if args.action == "approval-list":
        from .tui_data import operation_list
        return operation_list(layout, resources_only=args.resources_only, project=args.project)
    if args.action == "approval-show":
        from .tui_data import approval_detail
        return approval_detail(layout, args.digest, project=args.project)
    if args.action == "approval-apply":
        from .tui_data import approval_apply
        return approval_apply(layout, args.digest, project=args.project)
    if args.action == "connect":
        connect(layout, args.id, args.project, as_json=getattr(args, "json", False),
                read_only=args.read_only, ignore_size=args.ignore_size)
        return None
    terminal_query = args.action in {"terminal-list", "terminal-indicator"}
    state, endpoint = _paths(layout, create=not terminal_query)
    if args.action.startswith("terminal-"):
        if args.action == "terminal-indicator":
            try:
                summary = _call(endpoint, "cuckoo.indicator", timeout=1)
            except (LoungeError, OSError):
                print("Cuckoo · Ctrl+]")
            else:
                if summary["visible"]:
                    from .terminal_cuckoo import tmux_badge
                    print(tmux_badge(layout.product / "runtime", summary["count"], summary["reducedMotion"]))
            return None
        terminals = native_terminal.NativeTerminals(layout, state, endpoint, create=not terminal_query)
        if args.action == "terminal-supervise":
            raise SystemExit(terminals.supervise(args.terminal, args.native_argv))
        if args.action == "terminal-observe":
            def notify(record, reason):
                try:
                    _call(endpoint, "cuckoo.terminal", {"terminal": record["id"], "reason": reason,
                          "id": record["taskId"], "project": record["project"], "cwd": record["cwd"]}, timeout=1)
                except (LoungeError, OSError):
                    pass

            terminals.observe(args.terminal, notify)
            return None
        if args.action == "terminal-start":
            return terminals.start(args.harness, args.project, args.model, args.prompt,
                                   scope=args.scope, review=args.review, task_id=args.task_id)
        if args.action == "terminal-preview":
            return terminals.preview(args.harness, args.project, args.scope, args.model, args.prompt, args.task_id)
        if args.action == "terminal-handoff-preview":
            return terminals.preview_handoff(args.task, args.handoff, args.terminal, args.prompt)
        if args.action == "terminal-handoff-launch":
            return terminals.launch_handoff(args.task, args.handoff, args.terminal)
        if args.action == "terminal-list":
            if args.workspace and (args.scope is not None or args.task_id is not None):
                raise LoungeError(2, "任务范围需要指定项目。")
            result = terminals.workspace() if args.workspace else terminals.list(args.project, args.scope, args.task_id)
            if args.launchers:
                import shutil
                result.facts["launchers"] = [
                    name for name in ("pi", "codex", "claude", "kimi")
                    if name in native_terminal.SANDBOXED_HARNESSES and shutil.which(native_terminal.HARNESSES[name])
                ]
            return result
        if args.action == "terminal-stop":
            return terminals.stop(args.terminal)
        if args.action == "terminal-resume":
            return terminals.resume(args.terminal, args.project)
        if args.action == "terminal-remove":
            return terminals.remove(args.terminal)
        node, runtime = _node(layout, _verified_runtime(layout))
        _daemon(layout, endpoint, state, stop=False)
        terminals.open(args.terminal, node, runtime, args.expected_notice)
        return None
    if args.action == "stop":
        return Result(_daemon(layout, endpoint, state, stop=True) or {})
    _daemon(layout, endpoint, state, stop=False)
    params = {}
    if args.action.startswith("model-"):
        names = {"task": "id", "provider": "provider", "model": "model", "api": "api", "base_url": "baseUrl",
                 "context_window": "contextWindow", "max_tokens": "maxTokens", "harness": "harness"}
        params = {key: getattr(args, name) for name, key in names.items() if getattr(args, name, None) is not None}
        if args.action == "model-catalog" and args.managed:
            params["managed"] = True
        if args.action == "model-save" and not args.reuse_key:
            if args.api_key_stdin:
                params["apiKey"] = sys.stdin.readline(8194).rstrip("\r\n")
            elif sys.stdin.isatty():
                params["apiKey"] = getpass.getpass("Lounge API Key: ")
            else:
                raise LoungeError(2, "Use --api-key-stdin or --reuse-key when input is not a terminal")
        return Result(_call(endpoint, args.action.replace("-", ".", 1), params))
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
        if args.action == "result-publish" and args.result_id is None and args.run is None:
            raise LoungeError(2, "result-publish requires --result-id (or legacy --run)")
        keys = {"id": "id", "after": "after", "dispatch": "dispatch", "wait_ms": "waitMs",
                "result_id": "result_id", "run": "run", "request_id": "requestId", "note": "note"}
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
        if getattr(args, "include_abandoned", False):
            params["includeAbandoned"] = True
        return Result(_call(endpoint, method, params))
    if args.action.startswith("tool-"):
        return Result(_call(endpoint, args.action.replace("-", ".", 1), _tool_params(args)))
    if args.action == "dispatch-continue":
        params = dict(taskId=args.id, dispatchId=args.dispatch, runId=args.run_id, requestId=args.request_id)
        if args.message is not None:
            params["message"] = args.message
        return Result(_call(endpoint, "dispatch.continue", params))
    if args.action.startswith("dispatch-"):
        keys = ("id", "scope", "role", "instructions", "ref", "project", "harness", "dispatch", "digest", "decision", "cursor", "model", "terminal")
        params = {key: getattr(args, key) for key in keys if getattr(args, key, None) is not None}
        if getattr(args, "in_place", False):
            params["executionMode"] = "in-place"
        elif getattr(args, "execution_mode", None):
            params["executionMode"] = args.execution_mode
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
