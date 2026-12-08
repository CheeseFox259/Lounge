"""Persistent tmux terminals launched with the user's native Harness configuration."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from uuid import uuid4

from . import managed_terminal
from .contracts import HARNESSES
from .files import File, checked_path, digest, payload, private_directory, read_document, regular_file, write_document, write_file
from .projects import find, home_operations, indexes
from .result import LoungeError, Result
from .terminal_processes import TerminalProcesses


MANAGED_TERMINALS = ("pi", "codex")
SANDBOXED_HARNESSES = managed_terminal.SANDBOXED_HARNESSES
CODEX_ROLLOUT = re.compile(r"rollout-.+-([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.jsonl")
ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
ANSI_PALETTE = ("#000000", "#800000", "#008000", "#808000", "#000080", "#800080", "#008080", "#c0c0c0",
                "#808080", "#ff0000", "#00ff00", "#ffff00", "#0000ff", "#ff00ff", "#00ffff", "#ffffff")
TMUX_CONFIG = """set-option -g remain-on-exit on
set-option -g prefix None
set-option -s extended-keys on
set-option -s extended-keys-format csi-u
set-option -g default-shell /bin/sh
bind-key -n C-] display-menu -T 'Cuckoo · Agent Lounge' -x R -y 0 '回城' g detach-client
""".encode()


def add_commands(actions, flags):
    start = actions.add_parser("terminal-start", parents=[flags], help="Start a native tmux session")
    start.add_argument("harness", choices=HARNESSES)
    start.add_argument("--project")
    start.add_argument("--scope", help="Launch under the approved task environment instead of native permissions")
    start.add_argument("--task-id", help="Bind the managed terminal to a Lounge task")
    start.add_argument("--review", help="Digest of the reviewed managed launch (required with --scope)")
    start.add_argument("--model")
    start.add_argument("--prompt")
    preview = actions.add_parser("terminal-preview", parents=[flags], help="Review a managed terminal's task environment")
    preview.add_argument("harness", choices=MANAGED_TERMINALS)
    preview.add_argument("--project", required=True)
    preview.add_argument("--scope", required=True)
    preview.add_argument("--task-id")
    preview.add_argument("--model")
    preview.add_argument("--prompt")
    for action in ("preview", "launch"):
        handoff = actions.add_parser(f"terminal-handoff-{action}", parents=[flags], help=argparse.SUPPRESS)
        handoff.add_argument("task")
        handoff.add_argument("handoff")
        handoff.add_argument("terminal")
        if action == "preview":
            handoff.add_argument("--prompt", required=True)
    listing = actions.add_parser("terminal-list", parents=[flags], help="List terminals for Home, a project or a task scope")
    location = listing.add_mutually_exclusive_group()
    location.add_argument("--project")
    location.add_argument("--workspace", action="store_true", help=argparse.SUPPRESS)
    listing.add_argument("--scope", help="List only managed terminals for this task scope")
    listing.add_argument("--task-id")
    listing.add_argument("--launchers", action="store_true", help=argparse.SUPPRESS)
    actions.add_parser("terminal-indicator", parents=[flags], help=argparse.SUPPRESS)
    for action, help_text in (
        ("terminal-open", "Attach to the existing tmux pane"),
        ("terminal-stop", "Close a sandboxed native terminal"),
        ("terminal-remove", "Remove an exited or unreachable terminal entry"),
    ):
        parser = actions.add_parser(action, parents=[flags], help=help_text)
        parser.add_argument("terminal")
        if action == "terminal-open":
            parser.add_argument("--expected-notice", help=argparse.SUPPRESS)
    resume = actions.add_parser("terminal-resume", parents=[flags], help="Resume the exact native history in a new tmux pane")
    resume.add_argument("terminal")
    resume.add_argument("--project")
    supervise = actions.add_parser("terminal-supervise", help=argparse.SUPPRESS)
    supervise.add_argument("terminal")
    supervise.add_argument("native_argv", nargs=argparse.REMAINDER)
    observe = actions.add_parser("terminal-observe", help=argparse.SUPPRESS)
    observe.add_argument("terminal")


class NativeTerminals:
    def __init__(self, layout, state: Path, endpoint: Path, *, create: bool = True):
        self.layout = layout
        self.endpoint = endpoint
        self.database = checked_path(state, "tasks.sqlite")
        self.directory = checked_path(state, "native-terminals")
        private_directory(self.directory, create=create)
        self.socket = endpoint.with_suffix(".tmux")
        self.config = checked_path(self.directory, "tmux.conf")

    def _tmux(self) -> list[str]:
        tmux = shutil.which("tmux")
        if not tmux:
            raise LoungeError(3, "原生终端需要 tmux。请安装 tmux 3.3 或以上版本。")
        try:
            info = subprocess.run([tmux, "-V"], capture_output=True, text=True, timeout=4, check=True)
        except (OSError, subprocess.SubprocessError) as error:
            raise LoungeError(3, "无法检查 tmux 版本，请检查安装。") from error
        version = re.fullmatch(r"tmux (\d+)\.(\d+)[a-z]?\s*", info.stdout)
        if not version or tuple(map(int, version.groups())) < (3, 3):
            raise LoungeError(3, "原生终端需要 tmux 3.3 或以上版本。")
        return [tmux, "-f", str(self.config), "-S", str(self.socket)]

    @staticmethod
    def _run(tmux: list[str], *args: str, timeout: int = 4):
        try:
            return subprocess.run([*tmux, *args], capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as error:
            raise LoungeError(3, "tmux 响应超时。请刷新终端状态后重试。") from error
        except OSError as error:
            raise LoungeError(3, f"无法连接 tmux：{error.strerror}") from error

    def _file(self, identity: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", identity):
            raise LoungeError(2, "无效的原生终端 ID")
        return checked_path(self.directory, f"{identity}.json")

    def _record(self, identity: str) -> dict:
        record = read_document(self._file(identity))
        if not record or record.get("id") != identity or record.get("home") != str(self.layout.home):
            raise LoungeError(3, "找不到该 Home 的原生终端")
        return record

    def _process_file(self, identity: str, name: str) -> Path:
        self._file(identity)
        return checked_path(self.directory, f"{identity}.{name}")

    def _processes(self, identity: str) -> TerminalProcesses:
        marker = self._process_file(identity, "process-marker")
        control = self._process_file(identity, "process-control")
        with regular_file(marker) as first, regular_file(control) as second:
            if first is None or second is None:
                raise LoungeError(4, "受管终端缺少进程识别记录。")
        return TerminalProcesses(marker, control)

    @contextmanager
    def _supervisor_lock(self, identity: str, *, wait: bool):
        lock = self._process_file(identity, "supervisor-lock")
        with os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "rb") as owner:
            try:
                fcntl.flock(owner, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError:
                yield False
            else:
                yield True

    def _boot_session(self) -> str:
        try:
            return subprocess.run(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], capture_output=True,
                                  text=True, timeout=2, check=True).stdout.strip()
        except (OSError, subprocess.SubprocessError) as error:
            raise LoungeError(3, "无法核对当前 macOS 启动会话。") from error

    def _write_stopped(self, record: dict) -> bool:
        return (self._process_file(record["id"], "stopped").is_file()
                or bool(record.get("bootSession") and record["bootSession"] != self._boot_session()))

    @staticmethod
    def _target(identity: str) -> str:
        return f"=lounge-{identity}"

    def _pane(self, tmux: list[str], identity: str) -> tuple[str, str, int] | None:
        result = self._run(tmux, "list-panes", "-t", self._target(identity),
                           "-F", "#{pane_id}\t#{pane_dead}\t#{pane_pid}")
        if result.returncode:
            return None
        match = re.fullmatch(r"(%\d+)\t([01])\t(\d+)\n", result.stdout)
        if not match:
            return None
        pane, dead, pid = match.groups()
        return pane, "exited" if dead == "1" else "running", int(pid)

    def _inspect(self, tmux: list[str], record: dict, codex_history=None) -> dict:
        pane = self._pane(tmux, record["id"])
        if pane and pane[1] == "exited" and not record.get("resumeCommand"):
            record = self._capture_resume_command(tmux, record)
        return self._describe(record, pane, codex_history)

    def _describe(self, record: dict, pane: tuple[str, str, int] | None, codex_history=None) -> dict:
        status = pane[1] if pane and (pane[0], pane[2]) == (record["paneId"], record["panePid"]) else "unavailable"
        confined = bool(record.get("authority") or record.get("sandboxed"))
        stopped = bool(confined and status != "running" and self._write_stopped(record))
        public = {key: value for key, value in record.items() if key not in {
            "home", "directoryIdentity", "historyDirectories", "codexHome", "codexOrigin", "authority", "bootSession",
            "managedState", "configurationIdentity", "worktreeBinding",
        }}
        if (status == "exited" or stopped) and codex_history is not None:
            match = self._codex_match(record, codex_history)
            if match:
                public["nativeSession"] = match[0]
        session = public.get("nativeSession")
        if not public.get("resumeCommand") and session and (status == "exited" or stopped):
            public["resumeCommand"] = self._synthesized_resume_command(record, session)
        can_resume = bool((session or public.get("resumeCommand")) and (stopped or (not record.get("authority") and status == "exited")))
        return {**public, "status": status, "sandboxed": confined, "canResume": can_resume}

    @staticmethod
    def _parse_resume_output(harness: str, output: str) -> tuple[str | None, str | None]:
        cleaned = ANSI_ESCAPE.sub("", output)
        patterns = {
            "codex": r"\bcodex\s+resume\s+([A-Za-z0-9_.:-]*\d[A-Za-z0-9_.:-]*)",
            "claude": r"\bclaude\s+(?:--resume|-r)\s+([A-Za-z0-9_.:-]+)",
            "kimi": r"\bkimi\s+(?:--session|-S)\s+([A-Za-z0-9_.:-]+)",
            "pi": r"\bpi\s+--session(?:-id)?\s+([^\s'\"`]+)",
        }
        pattern = patterns.get(harness)
        if not pattern:
            return None, None
        matches = re.findall(pattern, cleaned)
        if not matches:
            return None, None
        token = matches[-1]
        if harness == "codex":
            return f"codex resume {token}", token
        if harness == "claude":
            return f"claude --resume {token}", token
        if harness == "kimi":
            return f"kimi --session {token}", token
        return f"pi --session {token}", token

    @staticmethod
    def _synthesized_resume_command(record: dict, session: str | None) -> str | None:
        if not session:
            return None
        harness = record["harness"]
        if harness == "codex":
            return f"codex resume {session}"
        if harness == "claude":
            return f"claude --resume {session}"
        if harness == "kimi":
            return f"kimi --session {session}"
        if harness == "pi":
            return f"pi --session {session}"
        return None

    def _capture_resume_command(self, tmux: list[str], record: dict) -> dict:
        pane = record.get("paneId")
        if not pane:
            return record
        captured = self._run(tmux, "capture-pane", "-p", "-S", "-200", "-t", pane)
        if captured.returncode or not captured.stdout:
            return record
        command, session = self._parse_resume_output(record["harness"], captured.stdout)
        if not command and not session:
            return record
        updated = dict(record)
        changed = False
        if command and updated.get("resumeCommand") != command:
            updated["resumeCommand"] = command
            changed = True
        if session and updated.get("nativeSession") != session:
            updated["nativeSession"] = session
            changed = True
        if changed:
            write_document(self._file(record["id"]), updated)
        return updated

    def _project(self, name: str | None):
        return find(indexes(self.layout.home), name, by_id=True) if name else None

    def _directory(self, project_name: str | None) -> tuple[Path, str | None]:
        project = self._project(project_name)
        cwd = Path(project.path) if project else self.layout.home
        if not cwd.is_dir() or cwd.resolve() != cwd:
            raise LoungeError(3, f"原生终端目录不可用：{cwd}")
        return cwd, project.id if project else None

    @staticmethod
    def _directory_identity(cwd: Path) -> list[int]:
        details = cwd.stat()
        return [details.st_dev, details.st_ino]

    def _verify_directory(self, record: dict) -> None:
        cwd, _ = self._directory(record["project"])
        if binding := record.get("worktreeBinding"):
            cwd = self._dispatch_directory(cwd, binding)
        if str(cwd) != record["cwd"] or self._directory_identity(cwd) != record.get("directoryIdentity"):
            raise LoungeError(4, "项目位置已改变，请核对登记后显式新建终端。")

    def _dispatch_directory(self, project: Path, binding: dict) -> Path:
        cwd = Path(binding["cwd"])
        metadata = cwd / ".git"
        git_directory = Path(binding["gitDirectory"])
        try:
            pointer = metadata.lstat()
            if (project != Path(binding["projectPath"]) or cwd.resolve(strict=True) != cwd
                    or self._directory_identity(cwd) != binding["directoryIdentity"]
                    or not stat.S_ISREG(pointer.st_mode) or pointer.st_nlink != 1
                    or (cwd / metadata.read_text().removeprefix("gitdir: ").strip()).resolve(strict=True) != git_directory
                    or Path((git_directory / "gitdir").read_text().strip()).resolve(strict=True) != metadata):
                raise ValueError("Worktree binding mismatch")
        except (OSError, ValueError, RuntimeError) as error:
            raise LoungeError(4, "原派遣的工作树位置或 Git 登记已经变化。") from error
        return cwd

    def _handoff(self, task: str, handoff_id: str) -> tuple[dict, dict]:
        try:
            with closing(sqlite3.connect(f"{self.database.as_uri()}?mode=ro", uri=True, timeout=2)) as db:
                row = db.execute("""SELECT h.record, d.record FROM dispatch_handoff h
                    JOIN task_dispatch d ON d.task_id = h.task_id AND d.id = h.source_id
                    WHERE h.task_id = ? AND h.id = ?""", (task, handoff_id)).fetchone()
        except sqlite3.Error as error:
            raise LoungeError(3, "无法读取已保存的派遣接手记录。") from error
        if not row:
            raise LoungeError(4, "找不到当前任务的接手记录。")
        handoff, source = map(json.loads, row)
        target = handoff["target"]
        if (not target.get("terminal") or handoff["writerId"] != source["id"]
                or handoff["projectId"] != source["target"]["project"]["id"]
                or target["harness"] != source["harness"] or source["state"] == "running"
                or source.get("stopEvidence") != "confirmed" or not source.get("worktreeIdentity")):
            raise LoungeError(4, "无法核对原派遣已停笔或它的工作树身份。")
        return handoff, source

    def _check_task(self, task: str | None, project: str, scope: str, cwd: Path) -> None:
        if task is None:
            return
        try:
            with closing(sqlite3.connect(f"{self.database.as_uri()}?mode=ro", uri=True, timeout=2)) as db:
                membership = db.execute(
                    "SELECT project FROM task_repository WHERE task_id = ? AND project_id = ?", (task, project)
                ).fetchone()
                owner = db.execute(
                    "SELECT task_id, project_id FROM task_repository_scope WHERE scope_id = ?", (scope,)
                ).fetchone()
        except sqlite3.Error as error:
            raise LoungeError(3, "无法核对 Lounge 任务与项目的绑定。") from error
        if not membership or json.loads(membership[0]).get("path") != str(cwd):
            raise LoungeError(4, "这个项目位置不属于当前 Lounge 任务。")
        if owner and owner != (task, project):
            raise LoungeError(4, "该任务范围已关联到另一项 Lounge 任务或项目。")

    @staticmethod
    def _pi_agent() -> Path:
        return Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi" / "agent").expanduser()

    @classmethod
    def _pi_history_directories(cls, cwd: Path) -> list[str]:
        agent = cls._pi_agent()
        safe_cwd = re.sub(r"[/\\:]", "-", str(cwd)[1:])
        candidates = [agent / "sessions" / f"--{safe_cwd}--"]
        for path in (agent / "settings.json", cwd / ".pi" / "settings.json"):
            try:
                with path.open("rb") as settings:
                    value = json.loads(settings.read(1024 * 1024))
                if isinstance(value, dict) and isinstance(value.get("sessionDir"), str):
                    candidates.append(Path(value["sessionDir"]).expanduser())
            except (OSError, ValueError):
                continue
        if custom := os.environ.get("PI_CODING_AGENT_SESSION_DIR"):
            candidates.append(Path(custom).expanduser())
        return sorted({str((cwd / path).resolve()) for path in candidates})

    def _pi_history(self, record: dict) -> Path:
        cwd = Path(record["cwd"])
        session = record["nativeSession"]
        directories = record.get("historyDirectories") or self._pi_history_directories(cwd)
        matches = []
        for directory in directories:
            root = Path(directory)
            if root.resolve() != root:
                continue
            for path in root.glob(f"*_{session}.jsonl"):
                try:
                    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as journal:
                        if not stat.S_ISREG(os.fstat(journal.fileno()).st_mode):
                            continue
                        header = json.loads(journal.readline(64 * 1024))
                    if isinstance(header, dict) and header.get("type") == "session" and header.get("id") == session and header.get("cwd") == str(cwd):
                        matches.append(path)
                except (OSError, ValueError):
                    continue
        if len(matches) != 1:
            raise LoungeError(3, "当前目录没有唯一且可核对的 Pi 历史。请打开新终端或检查原生会话。")
        return matches[0]

    @staticmethod
    def _codex_home() -> Path:
        return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()

    @staticmethod
    def _managed_source(harness: str) -> Path:
        if harness == "codex":
            return managed_terminal.state_path("CODEX_HOME", ".codex")
        if harness == "claude":
            return managed_terminal.state_path("CLAUDE_CONFIG_DIR", ".claude")
        if harness == "kimi":
            return managed_terminal.state_path("KIMI_CODE_HOME", ".kimi-code")
        return managed_terminal.state_path("PI_CODING_AGENT_DIR", ".pi/agent")

    def _managed_history_state(self, record: dict) -> Path | None:
        binding = record.get("managedState")
        if not binding:
            return None
        source = self._managed_source(record["harness"])
        state = Path(binding["path"])
        try:
            if (state.parent == source / "lounge-terminals" and state.resolve() == state and state.is_dir()
                    and self._directory_identity(source) == binding["sourceIdentity"]
                    and self._directory_identity(state) == binding["directoryIdentity"]):
                return state
        except (OSError, RuntimeError):
            pass
        return None

    def _codex_history_home(self, record: dict) -> Path | None:
        home = self._managed_history_state(record) if ("authority" in record or record.get("sandboxed")) else self._codex_home()
        return home if str(home) == record.get("codexHome") else None

    @staticmethod
    def _codex_histories(home: Path, origins: set[str]) -> dict:
        if not origins or home.resolve() != home:
            return {}
        matches = {}
        identities = {}
        for folder in ("sessions", "archived_sessions"):
            root = home / folder
            if root.resolve() != root:
                continue
            for directory, _, files in os.walk(root):
                for name in files:
                    filename = CODEX_ROLLOUT.fullmatch(name)
                    if not filename:
                        continue
                    session = filename[1]
                    identities[session] = identities.get(session, 0) + 1
                    path = Path(directory) / name
                    if folder != "sessions" or path.resolve() != path:
                        continue
                    try:
                        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as journal:
                            if not stat.S_ISREG(os.fstat(journal.fileno()).st_mode):
                                continue
                            header = json.loads(journal.readline(64 * 1024))
                    except (OSError, ValueError):
                        continue
                    payload = header.get("payload") if isinstance(header, dict) and header.get("type") == "session_meta" else None
                    if not isinstance(payload, dict) or payload.get("id") != session:
                        continue
                    origin = payload.get("originator")
                    if isinstance(origin, str) and origin in origins and isinstance(payload.get("cwd"), str):
                        matches.setdefault((origin, payload["cwd"]), []).append((session, path))
        return {key: found[0] for key, found in matches.items() if len(found) == 1 and identities[found[0][0]] == 1}

    @staticmethod
    def _codex_match(record: dict, histories: dict) -> tuple[str, Path] | None:
        match = histories.get((record.get("codexOrigin"), record["cwd"]))
        if match and record.get("nativeSession") in (None, match[0]):
            return match
        return None

    def start(self, harness: str, project_name: str | None, model: str | None, prompt: str | None,
              *, scope: str | None = None, history: tuple[str, Path | None] | None = None,
              codex_origin: str | None = None, previous: dict | None = None, review: str | None = None,
              task_id: str | None = None, saved_state: Path | None = None) -> Result:
        self._validate_launch(model, prompt)
        if harness == "antigravity":
            raise LoungeError(3, "Antigravity 依赖外部宿主服务，无法通过子进程 sandbox-exec 安全隔离，因此不在 Lounge 沙箱全自动入口内支持。")
        if harness not in SANDBOXED_HARNESSES:
            raise LoungeError(2, f"不支持的沙箱终端 CLI: {harness}")
        if scope is None:
            if review is not None or task_id is not None:
                raise LoungeError(2, "受管启动摘要与 Lounge 任务绑定需要任务范围。")
            if previous is not None and saved_state is None:
                raise LoungeError(4, "沙箱终端的 Native State 已变化，请新建终端。")
            return self._start(
                harness, project_name, model, prompt,
                history=history, codex_origin=codex_origin, saved_state=saved_state, sandboxed=True,
            )
        if harness not in MANAGED_TERMINALS:
            raise LoungeError(2, "该 CLI 仅支持独立终端。")
        if project_name is None:
            raise LoungeError(2, "受管终端需要项目与已批准的任务范围。")
        if history is None and review is None:
            raise LoungeError(2, "请先审阅受管启动并提供 --review 摘要。")
        operations = home_operations(self.layout)
        with self._managed_start_lock():
            with operations.locked({operations.scope}, read_only=True, wait=3):
                binding, receipt, conditions = managed_terminal.authorize(self.layout, scope, project_name, harness)
                if previous is not None and binding != previous.get("authority"):
                    raise LoungeError(4, "授权或任务环境已变化。请重新审阅后启动新终端。")
                operations.check_preconditions(conditions)
                cwd, _ = self._directory(project_name)
                self._check_task(task_id, receipt["project"]["id"], binding["scope"], cwd)
                worktree = previous.get("worktreeBinding") if previous else None
                if worktree:
                    handoff, _ = self._handoff(worktree["taskId"], worktree["handoffId"])
                    if (handoff.get("terminalLaunch") == "review"
                            or worktree.get("terminalId", handoff["terminalId"]) != handoff["terminalId"]):
                        raise LoungeError(4, "该接手历史已被新审阅替代。请返回派遣详情。")
                    cwd = self._dispatch_directory(cwd, worktree)
                directory_identity = self._directory_identity(cwd)
                configuration = managed_terminal.configuration(harness, receipt)
                saved_state = self._managed_history_state(previous) if previous else None
                if previous and (saved_state is None or self._configuration_identity(configuration) != previous.get("configurationIdentity")):
                    raise LoungeError(4, "原生配置或 Native State 已变化。请重新审阅后启动新终端。")
                if history is None:
                    reviewed = self._review(binding, receipt, cwd, directory_identity, model, prompt, configuration, task_id)
                    if reviewed["digest"] != review:
                        raise LoungeError(4, "受管启动摘要已变化。请重新审阅。")
                return self._start(harness, project_name, model, prompt, history=history,
                                   codex_origin=codex_origin, authority=binding, receipt=receipt, configuration=configuration,
                                   saved_state=saved_state,
                                   worktree=worktree, task_id=task_id,
                                   reviewed_directory=(cwd, directory_identity))

    @contextmanager
    def _managed_start_lock(self):
        lock = checked_path(self.directory, "managed-start.lock")
        with os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "rb") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX)
            yield

    @staticmethod
    def _configuration_identity(configuration) -> dict:
        return {name: file.state() for name, file in configuration[1].items()}

    @staticmethod
    def _review(binding, receipt, cwd, directory_identity, model, prompt, configuration, task_id=None) -> dict:
        native_state, _ = configuration
        contents = {"authority": binding, "project": receipt["project"]["id"], "cwd": str(cwd),
                    "directoryIdentity": directory_identity, "model": model, "prompt": prompt,
                    "nativeState": str(native_state), "configuration": NativeTerminals._configuration_identity(configuration)}
        if task_id is not None:
            contents["taskId"] = task_id
        return {"digest": digest(payload(contents)), "cwd": str(cwd), "model": model, "prompt": prompt,
                "nativeState": str(native_state), "role": receipt["permissions"]["role"],
                "operations": binding["operations"], "preset": receipt["preset"]}

    def preview(self, harness: str, project: str, scope: str, model: str | None, prompt: str | None,
                task_id: str | None = None) -> Result:
        self._validate_launch(model, prompt)
        operations = home_operations(self.layout)
        with operations.locked({operations.scope}, read_only=True):
            binding, receipt, conditions = managed_terminal.authorize(self.layout, scope, project, harness)
            operations.check_preconditions(conditions)
            cwd, _ = self._directory(project)
            self._check_task(task_id, receipt["project"]["id"], binding["scope"], cwd)
            return Result({"review": self._review(binding, receipt, cwd, self._directory_identity(cwd), model, prompt,
                                                  managed_terminal.configuration(harness, receipt), task_id)})

    def _review_handoff(self, handoff: dict, source: dict, terminal_id: str, prompt: str, operations):
        self._validate_launch(None, prompt)
        harness = handoff["target"]["harness"]
        self._tmux()
        if not shutil.which(harness):
            raise LoungeError(3, f"找不到 {harness} CLI，请安装后重试。")
        project = handoff["projectId"]
        scope = handoff["target"]["scope"]
        authority, receipt, conditions = managed_terminal.authorize(self.layout, scope, project, harness)
        if "write" not in authority["operations"] or handoff["target"]["role"] != receipt["permissions"]["role"]:
            raise LoungeError(4, "终端接手需要范围内已批准的写权限和角色。")
        operations.check_preconditions(conditions)
        root, _ = self._directory(project)
        original = source["worktreeIdentity"]
        worktree = {"cwd": source["target"]["worktree"], "projectPath": source["target"]["project"]["path"],
                    "directoryIdentity": [original["device"], original["inode"]], "gitDirectory": original["gitDirectory"],
                    "taskId": handoff["taskId"], "handoffId": handoff["id"], "terminalId": terminal_id,
                    "writeEpoch": source.get("writeEpoch", 1) + 1}
        cwd = self._dispatch_directory(root, worktree)
        configuration = managed_terminal.configuration(harness, receipt)
        review = self._review(authority, receipt, cwd, worktree["directoryIdentity"], None, prompt, configuration)
        review["digest"] = digest(payload({"launch": review["digest"], "worktree": worktree,
                                          "dispatch": source["id"], "run": source["receipt"]["runId"]}))
        return review, worktree, authority, receipt, configuration

    def preview_handoff(self, task: str, handoff_id: str, terminal_id: str, prompt: str) -> Result:
        self._file(terminal_id)
        operations = home_operations(self.layout)
        with self._managed_start_lock(), operations.locked({operations.scope}, read_only=True):
            handoff, source = self._handoff(task, handoff_id)
            if handoff["state"] == "transferred" and handoff.get("terminalLaunch") == "failed":
                identity = handoff["terminalId"]
                tmux = self._tmux()
                if self._file(identity).exists():
                    record = self._record(identity)
                    if self._inspect(tmux, record)["status"] == "running" or not self._write_stopped(record):
                        raise LoungeError(4, "无法核对上次接手终端已停止。请接回或显式停止后重试。")
                elif self._pane(tmux, identity):
                    raise LoungeError(4, "无法核对上次接手的 tmux 会话。")
            elif handoff["state"] not in {"waiting", "blocked", "review"} or source.get("writeRevokedAt") is not None:
                raise LoungeError(4, "交接状态已变化。请刷新后重试。")
            review, *_ = self._review_handoff(handoff, source, terminal_id, prompt, operations)
        return Result({"review": review})

    def launch_handoff(self, task: str, handoff_id: str, terminal_id: str) -> Result:
        operations = home_operations(self.layout)
        with self._managed_start_lock(), operations.locked({operations.scope}, read_only=True):
            handoff, source = self._handoff(task, handoff_id)
            if (handoff["state"] != "transferred" or source.get("writeRevokedAt") is None
                    or handoff["terminalId"] != terminal_id or handoff.get("terminalLaunch") in {"review", "failed"}
                    or handoff.get("terminalEpoch") != source.get("writeEpoch", 1) + 1):
                raise LoungeError(4, "请先在原派遣审阅并确认终端接手。")
            identity = handoff["terminalId"]
            tmux = self._tmux()
            if self._file(identity).exists():
                record = self._record(identity)
                if (record.get("worktreeBinding", {}).get("handoffId") != handoff_id
                        or record.get("taskId") != task or record.get("project") != handoff["projectId"]):
                    raise LoungeError(4, "终端接手身份不匹配。")
                return Result({"terminal": self._inspect(tmux, record)})
            if self._pane(tmux, identity):
                raise LoungeError(4, "无法确认上次启动的终端。请先检查 tmux 会话。")
            approved = handoff["terminalReview"]
            review, worktree, authority, receipt, configuration = self._review_handoff(
                handoff, source, identity, approved["prompt"], operations)
            if review != approved:
                raise LoungeError(4, "确认后的原生配置或授权已变化。请还原已审阅的配置后重试。")
            return self._start(handoff["target"]["harness"], handoff["projectId"], None, approved["prompt"], history=None,
                               authority=authority, receipt=receipt, configuration=configuration, worktree=worktree,
                               identity=identity, task_id=task,
                               reviewed_directory=(Path(worktree["cwd"]), worktree["directoryIdentity"]))

    @staticmethod
    def _validate_launch(model: str | None, prompt: str | None) -> None:
        if model is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}", model):
            raise LoungeError(2, "无效的原生模型 ID")
        if prompt is not None and ("\0" in prompt or len(prompt.encode()) > 65536):
            raise LoungeError(2, "原生终端的起始指令无效或超过 64 KiB")

    def _start(self, harness: str, project_name: str | None, model: str | None, prompt: str | None,
               *, history: tuple[str, Path | None] | None, codex_origin: str | None = None,
               authority: dict | None = None, receipt: dict | None = None, configuration=None,
               saved_state: Path | None = None,
               worktree: dict | None = None, identity: str | None = None, task_id: str | None = None,
               reviewed_directory: tuple[Path, list[int]] | None = None, sandboxed: bool = False) -> Result:
        tmux = self._tmux()
        command = shutil.which(HARNESSES[harness])
        if not command:
            raise LoungeError(3, f"找不到 {harness} CLI，请安装后重试。")
        if harness == "kimi" and prompt:
            raise LoungeError(2, "Kimi Code 的命令行提示会进入非交互模式。请在终端打开后输入。")
        cwd, project = self._directory(project_name)
        if worktree:
            cwd = self._dispatch_directory(cwd, worktree)
        directory_identity = self._directory_identity(cwd)
        if reviewed_directory is not None and reviewed_directory != (cwd, directory_identity):
            raise LoungeError(4, "项目位置已改变。请重新审阅。")
        args = [command, *(["--model", model] if model else [])]
        identity = identity or uuid4().hex
        native_session = None
        history_directories = []
        codex_state = {}
        boot_session = None
        state = None
        state_binding = None
        confined = bool(authority or sandboxed)
        if authority:
            boot_session = self._boot_session()
            for path in self.directory.glob("*.json"):
                other = self._record(path.stem)
                if other.get("authority") and other["directoryIdentity"] == directory_identity:
                    if self._inspect(tmux, other)["status"] == "running":
                        raise LoungeError(3, "这个工作树已有运行中的受管终端。请接回现有终端。")
                    if not self._write_stopped(other):
                        raise LoungeError(4, "无法核对旧受管终端已停止。请检查原会话，必要时重启 Mac。")
        if authority:
            if harness == "pi":
                args, sessions = managed_terminal.pi_arguments(self.layout, receipt, authority, identity, cwd, history,
                                                               model, configuration)
                history_directories = [str(sessions)]
                state = sessions.parent
                if history:
                    native_session, journal = history
                    args.extend(["--session", str(journal)])
                else:
                    native_session = str(uuid4())
                    args.extend(["--session-id", native_session])
            elif harness == "codex":
                codex_origin = codex_origin or f"lounge-terminal-{identity}"
                if history:
                    native_session, _ = history
                args, codex_home = managed_terminal.codex_arguments(self.layout, receipt, authority, identity, cwd, model,
                                                                    configuration, codex_origin, history, saved_state)
                state = codex_home
                codex_state = {"codexHome": str(codex_home), "codexOrigin": codex_origin}
            if prompt:
                args.extend(["--", f"\n{prompt}" if harness == "pi" and prompt.startswith("@") else prompt])
            state_binding = {"path": str(state), "directoryIdentity": self._directory_identity(state),
                             "sourceIdentity": self._directory_identity(configuration[0])}
        elif sandboxed:
            boot_session = self._boot_session()
            initial_sid = str(uuid4()) if harness in {"pi", "claude"} and not history else None
            args, state, source_dir, meta = managed_terminal.full_auto_arguments(
                harness, Path(command), identity, cwd, model, prompt,
                session_id=initial_sid, history=history, saved_state=saved_state, codex_origin=codex_origin,
            )
            native_session = meta.get("nativeSession")
            history_directories = meta.get("historyDirectories", [])
            if "codexHome" in meta:
                codex_state = {"codexHome": meta["codexHome"], "codexOrigin": meta["codexOrigin"]}
            state_binding = {"path": str(state), "directoryIdentity": self._directory_identity(state),
                             "sourceIdentity": self._directory_identity(source_dir)}
        if confined:
            for name in ("process-marker", "process-control"):
                write_file(self._process_file(identity, name), File(b"", 0o600))
            args[2] += self._processes(identity).policy
            cli_cmd = [sys.executable, str(self.layout.product / "bin" / "lounge"), "--home", str(self.layout.home)]
            if self.layout.source:
                cli_cmd.append("--source")
            args = [*cli_cmd, "task", "terminal-supervise", identity, *args]
        write_file(self.config, File(TMUX_CONFIG, 0o600))
        shell_command = f"cd {shlex.quote(str(cwd))} && exec {shlex.join(args)}"
        result = self._run(tmux, "new-session", "-d", "-s", f"lounge-{identity}", "-c", "/", shell_command,
                           timeout=8)
        if result.returncode:
            raise LoungeError(3, f"无法启动 {harness} 沙箱终端：{result.stderr.strip()}")
        try:
            pane = self._pane(tmux, identity)
            if not pane:
                raise LoungeError(3, "无法绑定刚启动的 tmux pane")
            if authority and task_id is not None and harness == "codex":
                cli_cmd = [sys.executable, str(self.layout.product / "bin" / "lounge"), "--home", str(self.layout.home)]
                if self.layout.source:
                    cli_cmd.append("--source")
                observer = shlex.join([*cli_cmd, "task", "terminal-observe", identity])
                watcher = self._run(tmux, "pipe-pane", "-O", "-t", pane[0], observer)
                if watcher.returncode:
                    raise LoungeError(3, f"无法启用 Codex 原生提醒：{watcher.stderr.strip()}")
            record = {"id": identity, "home": str(self.layout.home), "harness": harness,
                      "project": project, "cwd": str(cwd), "directoryIdentity": directory_identity,
                      "paneId": pane[0], "panePid": pane[2], "model": model, "nativeSession": native_session,
                      "historyDirectories": history_directories, **codex_state}
            if sandboxed:
                record.update(sandboxed=True, bootSession=boot_session, managedState=state_binding)
            if authority:
                record.update(scope=authority["scope"], operations=authority["operations"], authority=authority,
                              bootSession=boot_session, managedState=state_binding,
                              configurationIdentity=self._configuration_identity(configuration))
            if worktree:
                record["worktreeBinding"] = worktree
            if task_id is not None:
                record["taskId"] = task_id
            write_document(self._file(identity), record)
        except Exception:
            try:
                self._run(tmux, "kill-session", "-t", self._target(identity))
            except LoungeError:
                pass
            raise
        return Result({"terminal": self._inspect(tmux, record)})

    def _check_authority(self, record: dict) -> None:
        self._verify_directory(record)
        if authority := record.get("authority"):
            current, _, conditions = managed_terminal.authorize(self.layout, record["scope"], record["project"], record["harness"])
            if current != authority:
                raise LoungeError(4, "授权或任务环境已变化，无法使用该受管终端。")
            cwd, _ = self._directory(record["project"])
            self._check_task(record.get("taskId"), record["project"], record["scope"], cwd)
            home_operations(self.layout).check_preconditions(conditions)

    def observe(self, identity: str, notify) -> None:
        from .terminal_cuckoo import codex_notices

        for reason in codex_notices(sys.stdin.buffer):
            record = self._record(identity)
            if record["harness"] != "codex" or not record.get("authority") or not record.get("taskId"):
                return
            notify(record, reason)

    def supervise(self, identity: str, command: list[str]) -> int:
        deadline = time.monotonic() + 4
        path = self._file(identity)
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.025)
        record = self._record(identity)
        if record["panePid"] != os.getpid() or not (record.get("authority") or record.get("sandboxed")) or not command:
            raise LoungeError(4, "受管终端启动绑定无效。")
        with self._supervisor_lock(identity, wait=True):
            return self._supervised_run(record, command)

    def _supervised_run(self, record: dict, command: list[str]) -> int:
        identity = record["id"]
        requested = self._process_file(identity, "stop-request")
        processes = self._processes(identity)

        def terminate(signum, _frame):
            raise SystemExit(128 + signum)

        signal.signal(signal.SIGHUP, terminate)
        signal.signal(signal.SIGTERM, terminate)
        signal.signal(signal.SIGINT, lambda *_: None)
        operations = home_operations(self.layout)

        def check():
            if record.get("authority"):
                with operations.locked({operations.scope}, read_only=True, wait=2):
                    self._check_authority(record)
            else:
                self._check_authority(record)

        process = None
        try:
            if record.get("authority"):
                with operations.locked({operations.scope}, read_only=True, wait=2):
                    self._check_authority(record)
            else:
                self._check_authority(record)
            if self._directory_identity(Path(".")) != record["directoryIdentity"]:
                raise LoungeError(4, "受管终端的工作目录已改变。")
            if requested.exists():
                return 0
            process = subprocess.Popen(command)
            while True:
                try:
                    returncode = process.wait(timeout=1)
                    return returncode if returncode >= 0 else 128 - returncode
                except subprocess.TimeoutExpired:
                    if requested.exists():
                        return 0
                    check()
        except (LoungeError, OSError, ValueError) as error:
            print(f"受管终端已停止：{error}", file=sys.stderr, flush=True)
            return 4
        finally:
            signal.signal(signal.SIGHUP, signal.SIG_IGN)
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()
            processes.stop()
            write_file(self._process_file(identity, "stopped"), File(b"", 0o600))

    def _codex_histories_for(self, panes: list[tuple[dict, tuple[str, str, int] | None]]) -> tuple[dict[str, Path], dict[Path, dict]]:
        homes = {}
        origins = {}
        for record, pane in panes:
            if record["harness"] == "codex" and (
                    (pane and self._describe(record, pane)["status"] == "exited")
                    or ((record.get("authority") or record.get("sandboxed")) and self._write_stopped(record))):
                if home := self._codex_history_home(record):
                    homes[record["id"]] = home
                    origins.setdefault(home, set()).add(record["codexOrigin"])
        histories = {home: self._codex_histories(home, entries) for home, entries in origins.items()}
        return homes, histories

    def list(self, project_name: str | None, scope: str | None = None, task_id: str | None = None) -> Result:
        if scope is not None and project_name is None:
            raise LoungeError(2, "任务范围需要指定项目。")
        tmux = self._tmux()
        project = self._project(project_name)
        project_id = project.id if project else None
        records = [record for file in sorted(self.directory.glob("*.json"))
                   if (record := self._record(file.stem))["project"] == project_id and record.get("scope") == scope
                   and (task_id is None or record.get("taskId") in {None, task_id})]
        panes = []
        for record in records:
            pane = self._pane(tmux, record["id"])
            if pane and pane[1] == "exited" and not record.get("resumeCommand"):
                record = self._capture_resume_command(tmux, record)
            panes.append((record, pane))
        homes, histories = self._codex_histories_for(panes)
        return Result({"terminals": [self._describe(record, pane, histories.get(homes.get(record["id"]), {})
                                                    if record["harness"] == "codex" else None) for record, pane in panes]})

    def workspace(self) -> Result:
        records = [record for file in sorted(self.directory.glob("*.json"))
                   if (record := self._record(file.stem))["project"] is not None]
        if not records:
            return Result({"terminals": []})
        tmux = self._tmux()
        panes = {}
        result = self._run(tmux, "list-panes", "-a", "-F", "#{session_name}\t#{pane_id}\t#{pane_dead}\t#{pane_pid}")
        for line in result.stdout.splitlines() if result.returncode == 0 else ():
            match = re.fullmatch(r"lounge-([0-9a-f]{32})\t(%\d+)\t([01])\t(\d+)", line)
            if match:
                identity, pane, dead, pid = match.groups()
                panes[identity] = None if identity in panes else (pane, "exited" if dead == "1" else "running", int(pid))
        resolved = []
        for record in records:
            pane = panes.get(record["id"])
            if pane and pane[1] == "exited" and not record.get("resumeCommand"):
                record = self._capture_resume_command(tmux, record)
            resolved.append((record, pane))
        homes, histories = self._codex_histories_for(resolved)
        return Result({"terminals": [self._describe(record, pane, histories.get(homes.get(record["id"]), {})
                                                    if record["harness"] == "codex" else None) for record, pane in resolved]})

    def _bind_cuckoo(self, tmux: list[str], node: str, runtime: Path) -> None:
        cli = [str(self.layout.product / "bin" / "lounge"), "--home", str(self.layout.home)]
        if self.layout.source:
            cli.append("--source")
        cli.append("task")
        popup = [*tmux, "display-popup", "-E", "-d", "/", "-x", "R", "-y", "popup_status_line_y"]
        width = "#{?#{<:#{client_width},52},#{client_width},52}"
        height = "#{?#{<:#{client_height},9},#{client_height},9}"
        runner = shlex.join([node, str(runtime / "native-cuckoo.ts"), str(self.endpoint)]).replace("#", "##")
        route = shlex.quote(str(self.directory)).replace("#", "##") + "/cuckoo-#{client_pid}.visit"
        # run-shell expands tmux formats before executing this command.
        command = (shlex.join(popup).replace("#", "##") + f" -w {width} -h {height} -c #{{q:client_name}} "
                   + f"{runner} {route} #{{q:client_name}} " + shlex.join(tmux).replace("#", "##")
                   + " >/dev/null 2>&1 || true")
        result = self._run(tmux, "bind-key", "-n", "C-]", "run-shell", "-b", command)
        if result.returncode:
            raise LoungeError(3, f"无法绑定 Cuckoo：{result.stderr.strip()}")
        indicator = shlex.join([*cli, "terminal-indicator"]).replace("#", "##")
        click = "#{==:#{mouse_status_range},cuckoo}"
        result = self._run(tmux, "bind-key", "-n", "MouseDown1Status", "if-shell", "-F", click,
                           f"run-shell -b {shlex.quote(command)}")
        if result.returncode:
            raise LoungeError(3, f"无法绑定 Cuckoo 点击：{result.stderr.strip()}")
        result = self._run(tmux, "set-option", "-g", "status", "on", ";",
                           "set-option", "-g", "status-position", "bottom", ";",
                           "set-option", "-g", "status-style", "default", ";",
                           "set-option", "-g", "mouse", "on", ";",
                           "set-option", "-g", "status-interval", "1", ";",
                           "set-option", "-g", "status-format[0]",
                           f"#[align=right range=user|cuckoo]#({indicator} 2>/dev/null)  #[norange]")
        if result.returncode:
            raise LoungeError(3, f"无法显示 Cuckoo 提醒计数：{result.stderr.strip()}")

    def visit_path(self, client_pid: int) -> Path:
        if client_pid < 1:
            raise LoungeError(2, "无效的 tmux 客户端身份")
        return checked_path(self.directory, f"cuckoo-{client_pid}.visit")

    def open(self, identity: str, node: str, runtime: Path, expected_notice: str | None = None) -> None:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise LoungeError(2, "请从交互终端接回该原生会话")
        tmux = self._tmux()
        record = self._record(identity)
        if expected_notice:
            try:
                expected = json.loads(expected_notice)
            except ValueError as error:
                raise LoungeError(2, "无效的提醒定位") from error
            if expected != {key: record.get(key) for key in ("taskId", "project", "cwd")}:
                raise LoungeError(3, "提醒对应的终端绑定已变化")
        self._check_authority(record)
        if self._inspect(tmux, record)["status"] != "running":
            raise LoungeError(3, "原生进程已退出或 tmux 会话不可达")
        if self._run(tmux, "display-message", "-p", "#{version}").stdout.strip() in {"3.7", "3.7a", "3.7b"}:
            result = self._run(tmux, "set-option", "-p", "-t", record["paneId"], "pane-colours", ",".join(ANSI_PALETTE))
            if result.returncode:
                raise LoungeError(3, f"无法设置 tmux 兼容调色板：{result.stderr.strip()}")
        self._bind_cuckoo(tmux, node, runtime)
        self.visit_path(os.getpid()).unlink(missing_ok=True)
        env = {key: value for key, value in os.environ.items() if key not in {"TMUX", "TMUX_PANE"}}
        try:
            os.execve(tmux[0], [*tmux, "attach-session", "-t", self._target(identity)], env)
        except OSError as error:
            raise LoungeError(3, f"无法接回 tmux 终端：{error.strerror}") from error

    def resume(self, identity: str, project_name: str | None) -> Result:
        tmux = self._tmux()
        lock = checked_path(self.directory, "resume.lock")
        with os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "rb") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX)
            record = self._record(identity)
            self._verify_directory(record)
            project = self._project(project_name)
            if record["project"] != (project.id if project else None):
                raise LoungeError(3, "当前入口没有可核对的原生历史。")
            status = self._inspect(tmux, record)["status"]
            record = self._record(identity)
            confined = bool(record.get("authority") or record.get("sandboxed"))
            if status == "running" or (confined and not self._write_stopped(record)) or (
                    not confined and status != "exited"):
                raise LoungeError(3, "只有已确认退出的原生进程可以从历史续作。")
            harness = record["harness"]
            if harness not in SANDBOXED_HARNESSES:
                raise LoungeError(3, "请在该 CLI 中打开自己的原生历史。")
            if record.get("authority") and harness not in MANAGED_TERMINALS:
                raise LoungeError(3, "受管终端暂不支持该 CLI。")
            origin = record.get("codexOrigin")
            saved_state = self._managed_history_state(record) if confined else None
            if harness == "codex":
                home = self._codex_history_home(record)
                match = (self._codex_match(record, self._codex_histories(home, {origin}))
                         if origin and home else None)
                if match:
                    session, journal = match
                elif not record.get("authority") and record.get("nativeSession") and saved_state is not None:
                    session, journal = record["nativeSession"], None
                else:
                    raise LoungeError(3, "当前 Native State 没有唯一且可核对的 Codex 历史。")
            elif harness == "pi":
                session = record.get("nativeSession")
                if not session and record.get("resumeCommand"):
                    _, session = self._parse_resume_output(harness, record["resumeCommand"])
                if not session:
                    raise LoungeError(3, "当前入口没有可核对的原生历史。")
                try:
                    journal = self._pi_history(record)
                except LoungeError:
                    if record.get("authority") or not record.get("resumeCommand"):
                        raise
                    journal = None
            else:
                session = record.get("nativeSession")
                if not session and record.get("resumeCommand"):
                    _, session = self._parse_resume_output(harness, record["resumeCommand"])
                if not session:
                    raise LoungeError(3, f"当前入口没有可核对的 {harness} 原生历史，请新建终端。")
                journal = None
            for path in self.directory.glob("*.json"):
                other = self._record(path.stem)
                same_session = other.get("nativeSession") == session or (origin and other.get("codexOrigin") == origin)
                if other["harness"] == harness and same_session and self._inspect(tmux, other)["status"] == "running":
                    raise LoungeError(3, "该原生历史已在另一个终端打开，请接回现有终端。")
            return self.start(harness, project_name, record["model"], None, scope=record.get("scope"),
                              history=(session, journal), codex_origin=origin, previous=record,
                              task_id=record.get("taskId"), saved_state=saved_state)

    def stop(self, identity: str) -> Result:
        tmux = self._tmux()
        record = self._record(identity)
        if (record.get("authority") or record.get("sandboxed")) and not self._write_stopped(record):
            self._stop_managed(record)
        if self._inspect(tmux, record)["status"] in {"running", "exited"}:
            stopped = self._run(tmux, "kill-session", "-t", self._target(identity))
            if stopped.returncode and self._inspect(tmux, record)["status"] in {"running", "exited"}:
                raise LoungeError(3, f"无法关闭原生终端：{stopped.stderr.strip()}")
        return Result({"terminal": self._inspect(tmux, self._record(identity))})

    def remove(self, identity: str) -> Result:
        record = self._record(identity)
        tmux = self._tmux()
        if (record.get("authority") or record.get("sandboxed")) and not self._write_stopped(record):
            try:
                self._stop_managed(record)
            except LoungeError:
                pass
        if self._inspect(tmux, record)["status"] in {"running", "exited"}:
            self._run(tmux, "kill-session", "-t", self._target(identity))
        for suffix in ("process-marker", "process-control", "supervisor-lock", "stop-request", "stopped"):
            self._process_file(identity, suffix).unlink(missing_ok=True)
        self._file(identity).unlink(missing_ok=True)
        return Result({"removed": identity})

    def _stop_managed(self, record: dict) -> None:
        identity = record["id"]
        if not record.get("bootSession"):
            raise LoungeError(4, "受管终端缺少当前启动会话的停笔记录。")
        write_file(self._process_file(identity, "stop-request"), File(b"", 0o600))
        deadline = time.monotonic() + 7
        while not self._write_stopped(record):
            with self._supervisor_lock(identity, wait=False) as acquired:
                if acquired:
                    try:
                        if not self._write_stopped(record):
                            self._processes(identity).stop()
                            write_file(self._process_file(identity, "stopped"), File(b"", 0o600))
                    except (OSError, subprocess.SubprocessError, ValueError) as error:
                        raise LoungeError(4, "无法核对受管终端的 Shell 进程已退出。") from error
                    return
            if time.monotonic() >= deadline:
                raise LoungeError(4, "无法核对受管终端的 Shell 进程已退出。")
            time.sleep(0.05)
