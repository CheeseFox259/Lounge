from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import pty
import select
import shlex
import shutil
import signal
import socket
from socketserver import StreamRequestHandler, ThreadingUnixStreamServer
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin/lounge"


class TaskSessionFixture:
    def setUp(self):
        sandbox = self.enterContext(tempfile.TemporaryDirectory(prefix="lounge-task-"))
        self.root = Path(sandbox).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.repo = self.root / "checkout"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        (self.repo / "AGENTS.md").write_text("Repository instructions\n")
        self.release = threading.Event()
        self.requests = []
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(self.root / "user"), "TERM": "xterm-256color",
            "XDG_STATE_HOME": str(self.root / "state"), "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"), "LOUNGE_MODEL_ID": "fixture",
        }
        plan = self.command("project", "add", "demo", "--path", str(self.repo), "--guidance", "AGENTS.md")["plan"]
        self.command("project", "add", "demo", "--path", str(self.repo), "--guidance", "AGENTS.md",
                     "--apply", plan["digest"])

    def command(self, *args, code=0, stdin=None):
        process = subprocess.run([CLI, "--home", self.home, *args, "--json"], cwd=self.root, env=self.env,
                                 capture_output=True, text=True, input=stdin, timeout=15)
        self.assertEqual(process.returncode, code, process.stdout + process.stderr)
        self.assertEqual(process.stderr, "")
        return json.loads(process.stdout)["facts"]

    def daemon_socket(self):
        owner = next((self.root / "state").rglob("owner.lock"))
        key = hashlib.sha256(os.fsencode(owner.parent)).hexdigest()[:48]
        return Path(f"/tmp/agent-lounge-{os.getuid()}/{key}.sock")

    def rpc(self, method, **params):
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(8)
            client.connect(str(self.daemon_socket()))
            client.sendall(json.dumps({"method": method, "params": params}).encode() + b"\n")
            with client.makefile("rb") as replies:
                return json.load(replies)

    def terminal(self, *args, height=24, width=100, command=None):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))
        try:
            process = subprocess.Popen(command or [CLI, "--home", self.home, *args], cwd=self.root, env=self.env,
                                       stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        finally:
            os.close(slave)

        def cleanup():
            os.close(master)
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)

        self.addCleanup(cleanup)
        return process, master

    def expect(self, terminal, expected, timeout=8):
        process, master = terminal
        output = bytearray()
        needles = (expected,) if isinstance(expected, str) else expected
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            readable, _, _ = select.select([master], [], [], 0.1)
            if readable:
                try:
                    output.extend(os.read(master, 65536))
                except OSError:
                    break
            if all(needle.encode() in output for needle in needles):
                return bytes(output)
            if process.poll() is not None:
                break
        self.fail(f"Terminal did not show {expected!r}; exit={process.poll()}; output={output!r}")

    def wait_terminal(self, terminal):
        process, master = terminal

        def exited():
            readable, _, _ = select.select([master], [], [], 0.05)
            if readable:
                try:
                    os.read(master, 65536)
                except OSError:
                    pass
            return process.poll() is not None

        self.wait_for(exited)
        return process.returncode

    def wait_for(self, observe, *, terminal=None, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = observe()
            if value:
                return value
            if terminal is None:
                time.sleep(0.08)
            else:
                # Keep draining screen updates, as a terminal emulator would.
                master = terminal[1]
                if select.select([master], [], [], 0.08)[0]:
                    os.read(master, 65536)
        self.fail("Expected condition did not arrive")

    def model_endpoint(self, respond=None, *, tool_round=None, authorize=None):
        requests, release = self.requests, self.release

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                if self.path != "/v1/chat/completions":
                    self.send_error(404)
                    return
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if authorize is not None and not authorize(request, self.headers.get("Authorization")):
                    self.send_error(401)
                    return
                requests.append(request)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def chunk(delta, finish=None):
                    payload = {"id": "fixture", "object": "chat.completion.chunk", "created": 1,
                               "model": "fixture", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                    self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
                    self.wfile.flush()

                try:
                    tools = tool_round(request) if tool_round else []
                    if tools:
                        chunk({"role": "assistant", "tool_calls": [
                            {"index": i, "id": f"fixture_{i}", "type": "function",
                             "function": {"name": name, "arguments": json.dumps(arguments)}}
                            for i, (name, arguments) in enumerate(tools)
                        ]})
                        chunk({}, "tool_calls")
                    elif respond is None:
                        chunk({"role": "assistant", "content": "first-portion"})
                        release.wait(timeout=10)
                        chunk({"content": " final-portion"})
                        chunk({}, "stop")
                    else:
                        for delta, finish in respond(request):
                            chunk(delta, finish)
                    self.wfile.write(b"data: [DONE]\n\n")
                except (BrokenPipeError, ConnectionResetError):
                    pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = f"http://127.0.0.1:{server.server_port}/v1"
        self.env["LOUNGE_MODEL_BASE_URL"] = endpoint
        self.env["LOUNGE_MODEL_API_KEY"] = "offline-fixture"
        native = self.root / "native-pi"
        native.mkdir(exist_ok=True)
        self.env["PI_CODING_AGENT_DIR"] = str(native)
        (native / "models.json").write_text(json.dumps({"providers": {"native-fixture": {
            "baseUrl": endpoint, "api": "openai-completions", "apiKey": "native-fixture-key",
            "models": [{"id": "fixture", "compat": {
                "supportsDeveloperRole": False, "supportsStore": False, "supportsUsageInStreaming": False,
            }}],
        }}}))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.release.set)

    def prepare_dispatch(self, scope=("read", "write", "shell"), role="minimal-coding"):
        subprocess.run(["git", "-C", self.repo, "add", "."], check=True)
        commit = ["git", "-C", self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", "commit", "-qm"]
        subprocess.run([*commit, "initial"], check=True)
        flags = ("--harness", "pi", "--operation", "read", "--operation", "write", "--operation", "shell")
        scope_flags = ("--harness", "pi", *(part for operation in scope for part in ("--operation", operation)))
        for command in (("project", "grant", "demo", *flags),
                        ("door", "scope", "ready", "--project", "demo", "--role", role, *scope_flags)):
            plan = self.command(*command)["plan"]
            self.command(*command, "--apply", plan["digest"])
        self.addCleanup(lambda: self.command("task", "stop"))
        self.command("task", "start", "demo", "--id", "development")
        return commit


@unittest.skipUnless(shutil.which("node") and (CLI.parents[1] / "runtime/node_modules/@earendil-works/pi-tui").is_dir(),
                     "Install the locked task runtime with npm ci --prefix runtime")
class TaskSessionTest(TaskSessionFixture, unittest.TestCase):
    def test_lounge_model_settings_survive_restart_and_send_without_changing_pi(self):
        self.model_endpoint(authorize=lambda request, auth: (request["model"], auth) in {
            ("secondary", "Bearer lounge-only-key"), ("fixture", "Bearer native-fixture-key"),
        })
        endpoint = self.env.pop("LOUNGE_MODEL_BASE_URL")
        self.env.pop("LOUNGE_MODEL_API_KEY")
        self.env.pop("LOUNGE_MODEL_ID")
        native = Path(self.env["PI_CODING_AGENT_DIR"]) / "models.json"
        original = native.read_bytes()
        self.addCleanup(lambda: self.command("task", "stop"))
        self.command("task", "start", "demo", "--id", "development")
        self.command("task", "start", "demo", "--id", "other")
        self.assertEqual(self.command("task", "model-list")["models"], [])
        terminal = self.terminal("task", "connect", "development")
        self.expect(terminal, "/ 命令")
        os.write(terminal[1], b"/models\r")
        self.expect(terminal, ("设置", "2 模型"))
        self.expect(terminal, ("当前对话模型", "尚未配置"))
        os.write(terminal[1], b"\x1d")
        self.expect(terminal, "Cuckoo · 0 条")
        os.write(terminal[1], b"\x1b")
        time.sleep(0.08)
        os.write(terminal[1], b"\r")
        choices = self.expect(terminal, ("选择模型供应商", "MiniMax 国际站", "MiniMax 中国站", "自定义端点"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, ("MiniMax-M3.1-Flash", "MiniMax-M3"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, ("https://api.minimax.io/anthropic", "API Key"))
        os.write(terminal[1], b"minimax-lounge-test-key")
        masked = self.expect(terminal, "•••••")
        self.assertNotIn(b"minimax-lounge-test-key", masked)
        os.write(terminal[1], b"\r")
        self.expect(terminal, "已保存并启用")
        os.write(terminal[1], b"\x1b[B\r")
        self.expect(terminal, "选择模型供应商")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "MiniMax 国际站 · 模型")
        os.write(terminal[1], b"\x1b[B")
        self.expect(terminal, "MiniMax-M3")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "复用此供应商已保存的密钥")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "已保存并启用")
        os.write(terminal[1], b"\x1b[99;5u")
        self.assertEqual(self.wait_terminal(terminal), 0)
        minimax = self.command("task", "model-list", "--task", "development")
        self.assertEqual(minimax["selected"], "minimax/MiniMax-M3")
        self.assertEqual([model["model"] for model in minimax["models"]], ["MiniMax-M3.1-Flash", "MiniMax-M3"])
        self.assertNotIn("minimax-lounge-test-key", json.dumps(minimax))
        self.command("task", "model-remove", "minimax/MiniMax-M3.1-Flash")
        self.command("task", "model-remove", "minimax/MiniMax-M3")
        rejected = self.rpc("model.save", provider="test-api", model="primary", baseUrl="not-a-url", api="openai-completions", apiKey="lounge-only-key")
        self.assertEqual(rejected["error"]["code"], 2)
        custom = self.rpc("model.save", provider="custom-ep", model="custom-m", baseUrl=endpoint, api="openai-completions", apiKey="lounge-only-key")
        self.assertNotIn("error", custom)
        self.command("task", "model-remove", "custom-ep/custom-m")
        self.command("task", "stop")
        saved_models = next((self.root / "state").rglob("lounge-models.json"))
        saved_models.write_text(json.dumps({
            "version": 1, "defaultModel": "test-api/primary",
            "providers": [{"id": "test-api", "baseUrl": endpoint, "api": "openai-completions",
                           "apiKey": "prior-key", "models": [{"id": "primary"}, {"id": "secondary"}]}],
        }))
        saved = self.command("task", "model-save", "test-api", "secondary", "--api-key-stdin", stdin="lounge-only-key\n")
        self.assertEqual(saved["selected"], "test-api/primary")
        self.assertNotIn("lounge-only-key", json.dumps(saved))
        self.assertEqual(saved["models"][0]["baseUrl"], endpoint)
        self.command("task", "model-select", "test-api/secondary", "--task", "development")
        self.command("task", "stop")
        self.assertEqual(self.command("task", "model-list", "--task", "other")["selected"], "test-api/primary")
        self.assertEqual(self.command("task", "model-list", "--task", "development")["selected"], "test-api/secondary")
        self.release.set()
        self.command("task", "send", "development", "--message", "Verify a real HTTP request")
        def settled():
            messages = self.command("task", "show", "development")["messages"]
            return messages if messages[-1]["status"] != "streaming" else None

        messages = self.wait_for(settled)
        self.assertEqual(messages[-1]["model"], "test-api/secondary")
        self.assertEqual(messages[-1]["text"], "first-portion final-portion", messages[-1])
        self.assertEqual([request["model"] for request in self.requests], ["secondary"])
        self.assertEqual([row["id"] for row in self.command("task", "model-catalog", "pi", "--managed")["models"]],
                         ["native-fixture/fixture"])
        self.assertEqual(native.read_bytes(), original)
        self.assertFalse(native.with_name("auth.json").exists())

    def test_read_only_workspace_browses_saved_tasks_without_creating_or_changing_local_state(self):
        state = self.root / "state"

        def saved_files():
            return {path.relative_to(state): path.read_bytes() for path in state.rglob("*") if path.is_file()}

        baseline = saved_files()
        fresh = self.terminal("task", "connect", "--read-only")
        self.expect(fresh, ("首页对话", "只读内存问答模式"))
        os.write(fresh[1], b"\x03")
        self.assertEqual(self.wait_terminal(fresh), 0)
        self.assertEqual(saved_files(), baseline)

        self.command("task", "start", "demo", "--id", "read-only-history")
        self.command("task", "stop")
        baseline = saved_files()
        existing = self.terminal("task", "connect", "read-only-history", "--read-only")
        self.expect(existing, ("read-only-history", "只读"))
        os.write(existing[1], b"\x03")
        self.assertEqual(self.wait_terminal(existing), 0)
        self.assertEqual(saved_files(), baseline)

        self.command("task", "start", "demo", "--id", "wal-history")
        owner = next(state.rglob("owner.lock"))
        self.addCleanup(self.daemon_socket().unlink, missing_ok=True)
        self.assertTrue((owner.parent / "tasks.sqlite-wal").is_file())
        os.kill(int(owner.read_text().strip()), signal.SIGKILL)
        baseline = saved_files()
        crashed = self.terminal("task", "connect", "wal-history", "--read-only")
        self.expect(crashed, ("wal-history", "只读"))
        os.write(crashed[1], b"\x03")
        self.assertEqual(self.wait_terminal(crashed), 0)
        self.assertEqual(saved_files(), baseline)

    def test_workspace_locators_open_project_and_approved_scope_without_creating_a_task(self):
        self.addCleanup(lambda: self.command("task", "stop"))
        self.apply_plan("project", "grant", "demo", "--harness", "pi", "--operation", "read")
        self.apply_plan("door", "scope", "existing-scope", "--project", "demo", "--harness", "pi",
                        "--role", "minimal-coding", "--operation", "read")
        home = self.terminal("tui", "--read-only")
        self.expect(home, ("欢迎使用 Agent Lounge", "只读内存问答模式"))
        project = self.terminal("tui", "--project", "demo", "--read-only")
        self.expect(project, ("环境与范围", "仓库 · demo", "existing-scope"))
        scope = self.terminal("tui", "--task", "existing-scope", "--read-only")
        self.expect(scope, ("环境与范围", "existing-scope"))
        for opened in (home, project, scope):
            os.write(opened[1], b"\x03")
            self.assertEqual(self.wait_terminal(opened), 0)
        plan = self.command("project", "revoke", "demo", "--harness", "pi")["plan"]
        approval = self.terminal("tui", "--approval", plan["digest"], "--read-only", height=40)
        self.expect(approval, ("撤销项目设备权限", plan["digest"]))
        os.write(approval[1], b"\x1b")
        self.assertEqual(self.wait_terminal(approval), 0)
        self.assertEqual(self.command("task", "list")["tasks"], [])

    @unittest.skipUnless(sys.platform == "darwin", "Managed Pi confinement uses the macOS sandbox")
    def test_selected_native_pi_model_is_pinned_through_dispatch(self):
        self.model_endpoint(authorize=lambda request, auth: request["model"] == "chosen"
                            and auth == "Bearer native-fixture-key")
        native = Path(self.env["PI_CODING_AGENT_DIR"]) / "models.json"
        configuration = json.loads(native.read_text())
        models = configuration["providers"]["native-fixture"]["models"]
        models.append({**models[0], "id": "chosen"})
        native.write_text(json.dumps(configuration))
        self.prepare_dispatch(scope=("read",))
        self.release.set()
        proposal = ("task", "dispatch-propose", "development", "--scope", "ready", "--role", "minimal-coding",
                    "--instructions", "Use the selected native model", "--model", "native-fixture/chosen")
        dispatch = self.command(*proposal)["dispatch"]
        self.assertEqual(dispatch["model"], "native-fixture/chosen")
        self.assertEqual(self.requests, [])
        self.command("task", "dispatch-decide", "development", dispatch["id"], dispatch["digest"], "approve")

        def settled():
            run = self.command("task", "dispatch-show", "development", dispatch["id"])["dispatch"]
            return run if run["state"] != "running" else None

        run = self.wait_for(settled)
        self.assertEqual(run["state"], "complete", run)
        self.assertEqual(run["pi"]["model"], "chosen")
        self.assertEqual([request["model"] for request in self.requests], ["chosen"])

    @unittest.skipUnless(sys.platform == "darwin", "Managed Pi confinement uses the macOS sandbox")
    def test_dispatch_requires_each_approval_and_rejects_git_drift(self):
        self.model_endpoint()
        commit = self.prepare_dispatch()
        proposal = ("task", "dispatch-propose", "development", "--scope", "ready", "--role", "minimal-coding",
                    "--instructions", "Update the fixture")
        first = self.command(*proposal)["dispatch"]
        self.assertEqual(first["state"], "pending")
        worktree = Path(first["target"]["worktree"])
        self.assertFalse(worktree.exists())
        decision = ("task", "dispatch-decide", "development", first["id"], first["digest"])
        self.command(*decision[:-1], "0" * 64, "approve", code=4)
        self.assertEqual(self.command("task", "dispatch-show", "development", first["id"])["dispatch"]["state"], "pending")
        self.assertEqual(self.command(*decision, "deny")["dispatch"]["state"], "denied")
        second = self.command(*proposal)["dispatch"]
        subprocess.run([*commit, "moved", "--allow-empty"], check=True)
        self.command("task", "dispatch-decide", "development", second["id"], second["digest"], "approve", code=4)
        self.assertFalse(Path(second["target"]["worktree"]).exists())

        third = self.command(*proposal)["dispatch"]
        revoke = ("project", "revoke", "demo", "--harness", "pi")
        plan = self.command(*revoke)["plan"]
        self.command(*revoke, "--apply", plan["digest"])
        self.command("task", "dispatch-decide", "development", third["id"], third["digest"], "approve", code=4)
        self.assertFalse(Path(third["target"]["worktree"]).exists())
        self.assertFalse(worktree.exists())
        self.assertEqual(self.requests, [])

    @unittest.skipUnless(sys.platform == "darwin", "Managed Pi confinement uses the macOS sandbox")
    def test_interrupted_pi_history_and_explicit_continuation_keep_original_session(self):
        self.model_endpoint()
        commit = self.prepare_dispatch(scope=("read",))
        propose = ("task", "dispatch-propose", "development", "--scope", "ready", "--role", "minimal-coding")
        first = self.command(*propose, "--instructions", "Original Pi input")["dispatch"]
        launch = self.command("task", "dispatch-decide", "development", first["id"], first["digest"], "approve")
        pending = self.command(*propose, "--instructions", "Still needs separate approval")["dispatch"]
        show = ("task", "dispatch-show", "development", first["id"])
        self.wait_for(lambda: "first-portion" in self.command(*show)["output"])
        self.command("task", "stop")
        self.release.set()
        stopped = self.command(*show)["dispatch"]
        self.assertEqual(stopped["state"], "interrupted", stopped)
        self.assertEqual(stopped["stopEvidence"], "confirmed")
        self.assertEqual(stopped["receipt"], launch["receipt"])
        session = Path(stopped["sessionPath"])
        before = session.read_bytes()
        saved = self.command("task", "dispatch-history", "development", first["id"])
        self.assertNotIn("continueBlocked", saved, saved)
        self.assertIn("Original Pi input", str(saved))
        terminal = self.terminal("task", "connect", "development", height=36)
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], b"/dispatch\r")
        self.expect(terminal, ("demo", "待审批"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "a 批准")
        self.assertEqual(self.command("task", "dispatch-show", "development", pending["id"])["dispatch"]["state"], "pending")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "Enter 审阅")
        os.write(terminal[1], b"\x1b[B")
        self.expect(terminal, ("demo", "已中断"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "h 历史")
        os.write(terminal[1], b"h")
        self.expect(terminal, ("Pi 会话历史", "已中断", "Original Pi input"))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(session.read_bytes(), before)

        (self.repo / "new-source.txt").write_text("new source commit")
        subprocess.run(["git", "-C", self.repo, "add", "."], check=True)
        subprocess.run([*commit, "advance the source checkout"], check=True)
        os.write(terminal[1], b"r")
        self.expect(terminal, "续聊就绪")
        os.write(terminal[1], b"Continue Pi from the original session\r")

        def settled():
            view = self.command(*show)
            return view if view["dispatch"].get("continuation") and view["dispatch"]["state"] != "running" else None

        continued = self.wait_for(settled, terminal=terminal)["dispatch"]
        self.assertEqual(continued["state"], "complete", continued)
        self.assertEqual(continued["pi"], stopped["pi"])
        self.assertEqual(continued["receipt"], stopped["receipt"])
        self.assertEqual(continued["target"], stopped["target"])
        run_id = stopped["receipt"]["runId"]
        results = self.command("task", "result-read", "development", "--run", run_id)["results"]
        self.assertEqual([(result["runId"], result["outcome"]) for result in results],
                         [(run_id, "complete"), (run_id, "interrupted")])
        self.assertEqual(results[0]["continuation"], continued["continuation"])
        self.assertEqual(results[0]["id"], continued["continuation"]["clientMessageId"])
        self.assertEqual(results[1]["id"], run_id)
        self.assertEqual(results[1]["source"]["kind"], "daemon-recovery")
        published = self.command("task", "result-publish", "development", "--run", results[0]["id"],
                                 "--request-id", "publish-continued-result")["delivery"]
        self.assertEqual(published["resultId"], results[0]["id"])
        self.assertEqual(len(self.requests), 2)
        users = [part["text"] for item in self.requests[-1]["messages"] if item["role"] == "user"
                 for part in item["content"] if part["type"] == "text"]
        self.assertEqual(users, ["Original Pi input", "Continue Pi from the original session"])
        retry = ("task", "dispatch-continue", "development", first["id"], stopped["receipt"]["runId"],
                 "--request-id", continued["continuation"]["requestId"])
        self.assertFalse(self.command(*retry)["accepted"])
        self.command(*retry, "--message", "different", code=4)
        self.assertEqual(len(self.requests), 2)

        saved_checkout = Path(first["target"]["worktree"])
        moved = saved_checkout.with_name("moved")
        subprocess.run(["git", "-C", self.repo, "worktree", "move", saved_checkout, moved], check=True)
        view = self.command("task", "dispatch-history", "development", first["id"])
        self.assertIn("worktree moved", view["continueBlocked"], view)
        purported_replay = (*retry[:-1], "moved-checkout-attempt", "--message", "Do not run")
        self.command(*purported_replay, code=4)
        self.assertEqual(len(self.requests), 2)

        subprocess.run(["git", "-C", self.repo, "worktree", "move", moved, saved_checkout], check=True)
        revoke = ("project", "revoke", "demo", "--harness", "pi")
        plan = self.command(*revoke)["plan"]
        self.command(*revoke, "--apply", plan["digest"])
        view = self.command("task", "dispatch-history", "development", first["id"])
        self.assertIn("Original authorization is no longer valid", view["continueBlocked"], view)
        self.assertIn("Original Pi input", str(view))
        self.command(*retry[:-1], "revoked-scope-attempt", "--message", "Do not run", code=4)
        self.assertEqual(len(self.requests), 2)

    @unittest.skipUnless(sys.platform == "darwin", "Managed Pi confinement uses the macOS sandbox")
    def test_pi_dispatch_tools_work_only_in_independent_worktrees_after_tui_confirmation(self):
        (self.repo / "external.txt").symlink_to(self.root / "outside.txt")
        outside = self.root / "outside.txt"
        outside.write_text("PRIVATE OUTSIDE CONTENT")
        original = self.repo / "AGENTS.md"
        original_path = shlex.quote(str(original))
        outside_path = shlex.quote(str(outside))

        def tool_round(request):
            if any(message["role"] == "tool" for message in request["messages"]):
                return []
            return [
                ("read", {"path": "AGENTS.md"}),
                ("read", {"path": str(outside)}),
                ("write", {"path": "pi-result.txt", "content": "Written by Pi"}),
                ("write", {"path": str(outside), "content": "outside write attempt"}),
                ("edit", {"path": "pi-result.txt", "edits": [{"oldText": "Written", "newText": "Edited"}]}),
                ("bash", {"command": "printf 'Confined shell' > shell-result.txt; "
                                     f"cat {outside_path}; cat external.txt; cat .git; "
                                     f"printf 'modified' > {original_path}; printf 'modified' > external.txt; "
                                     f"ln {outside_path} borrowed.txt; printf 'shell finished'"}),
            ]

        self.model_endpoint(tool_round=tool_round)
        self.prepare_dispatch()
        terminal = self.terminal("task", "connect", "development", height=33)
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], b"/dispatch\r")
        self.expect(terminal, "n 新建 Pi 派遣")
        os.write(terminal[1], b"n")
        self.expect(terminal, "已批准 Pi 范围")
        os.write(terminal[1], b"ready\r")
        self.expect(terminal, "已批准的角色")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "Git 起点")
        os.write(terminal[1], b"\r\x17")
        self.expect(terminal, ("独立工作树", "Pi 指令"))
        os.write(terminal[1], b"Change a file using approved tools\r")
        self.expect(terminal, "a 批准")
        first = self.command("task", "dispatch-list", "development")["dispatches"][0]
        first_args = ("task", "dispatch-decide", "development", first["id"], first["digest"], "approve")
        self.assertEqual(first["state"], "pending")
        self.assertEqual(self.requests, [])
        os.write(terminal[1], b"a")
        self.expect(terminal, ("Pi · demo", "运行中"))

        second = self.command("task", "dispatch-propose", "development", "--scope", "ready", "--role", "minimal-coding",
                              "--instructions", "Independent change")["dispatch"]
        second_args = ("task", "dispatch-decide", "development", second["id"], second["digest"], "approve")
        with ThreadPoolExecutor(max_workers=3) as executor:
            retry_first, approve_second, retry_second = [future.result() for future in
                (executor.submit(self.command, *args) for args in (first_args, second_args, second_args))]
        self.assertEqual(approve_second["receipt"], retry_second["receipt"])
        self.assertNotEqual(retry_first["receipt"]["runId"], approve_second["receipt"]["runId"])
        self.assertNotEqual(first["target"]["worktree"], second["target"]["worktree"])
        os.write(terminal[1], b"\x1b[F")
        self.expect(terminal, "first-portion", timeout=12)
        active = self.command("task", "dispatch-show", "development", first["id"])
        self.assertEqual(active["dispatch"]["state"], "running")

        terminal[0].kill()
        terminal[0].wait(timeout=5)
        self.release.set()
        for proposal in (first, second):
            identity = proposal["id"]

            def settled():
                view = self.command("task", "dispatch-show", "development", identity)
                return view if view["dispatch"]["state"] != "running" else None

            view = self.wait_for(settled)
            self.assertEqual(view["dispatch"]["state"], "complete", view)
            self.assertIn("final-portion", view["output"])
            checkout = Path(proposal["target"]["worktree"])
            self.assertTrue((checkout / "pi-result.txt").exists(), self.requests)
            self.assertEqual((checkout / "pi-result.txt").read_text(), "Edited by Pi")
            self.assertEqual((checkout / "shell-result.txt").read_text(), "Confined shell")
            self.assertFalse((checkout / "borrowed.txt").exists())
            self.assertTrue(Path(view["dispatch"]["sessionPath"]).is_file(), view)
        self.assertEqual(outside.read_text(), "PRIVATE OUTSIDE CONTENT")
        self.assertEqual(original.read_text(), "Repository instructions\n")
        self.assertEqual(len(self.requests), 4, self.requests)
        for request in self.requests:
            messages = json.dumps(request["messages"])
            self.assertIn("Repository instructions", messages)
            self.assertIn("Selected task role: Minimal Coding", messages)
            self.assertNotIn("PRIVATE OUTSIDE CONTENT", messages)
            self.assertEqual({entry["function"]["name"] for entry in request["tools"]}, {"read", "write", "edit", "bash"})
        reconnected = self.terminal("task", "connect", "development", height=33)
        self.expect(reconnected, "发送给 Lounge")
        os.write(reconnected[1], b"/dispatch\r")
        self.expect(reconnected, ("demo", "已完成"))
        os.write(reconnected[1], b"\r")
        self.expect(reconnected, ("Pi · demo", "已完成"))
        os.write(reconnected[1], b"\x1b[F")
        self.expect(reconnected, "final-portion")

    @unittest.skipUnless(sys.platform == "darwin", "Managed Pi confinement uses the macOS sandbox")
    def test_pi_shell_without_write_authority_cannot_change_the_worktree(self):
        def tool_round(request):
            if any(message["role"] == "tool" for message in request["messages"]):
                return []
            return [("bash", {"command": "printf wrong > forbidden.txt; cat AGENTS.md"})]

        self.model_endpoint(tool_round=tool_round)
        self.prepare_dispatch(scope=("read", "shell"))
        self.release.set()
        dispatch = self.command("task", "dispatch-propose", "development", "--scope", "ready", "--role", "minimal-coding",
                                "--instructions", "Read the guide with Shell")["dispatch"]
        self.assertEqual(dispatch["tools"], ["read", "bash"])
        self.command("task", "dispatch-decide", "development", dispatch["id"], dispatch["digest"], "approve")

        def settled():
            view = self.command("task", "dispatch-show", "development", dispatch["id"])
            return view if view["dispatch"]["state"] != "running" else None

        view = self.wait_for(settled)
        self.assertEqual(view["dispatch"]["state"], "complete", view)
        self.assertFalse((Path(dispatch["target"]["worktree"]) / "forbidden.txt").exists())
        reply = self.requests[-1]["messages"]
        shell_result = next(message["content"] for message in reply if message["role"] == "tool")
        self.assertIn("Operation not permitted", shell_result)
        self.assertIn("Repository instructions", shell_result)

    def test_task_stream_survives_terminal_disconnect_and_restarts_from_history(self):
        self.model_endpoint()
        self.addCleanup(lambda: self.command("task", "stop"))
        self.assertEqual(self.command("task", "list")["tasks"], [])
        terminal = self.terminal("task", "connect", "--project", "demo")
        self.expect(terminal, "发送给 Lounge")
        task = self.command("task", "list")["tasks"][0]
        identity = task["id"]
        self.assertEqual(task["project"]["gitRoot"], str(self.repo))
        self.assertEqual(task["project"]["guidance"], "AGENTS.md")
        os.write(terminal[1], "你好，看看这个任务".encode() + b"\r")
        self.expect(terminal, "first-portion")
        partial = self.command("task", "show", identity)
        self.assertEqual(partial["messages"][0]["text"], "你好，看看这个任务")
        self.assertEqual(partial["messages"][1]["text"], "first-portion")

        terminal[0].kill()
        terminal[0].wait(timeout=5)
        self.release.set()

        def completed():
            snapshot = self.command("task", "show", identity)
            return snapshot if snapshot["messages"][-1]["status"] == "complete" else None

        snapshot = self.wait_for(completed)
        events = self.command("task", "events", identity, "--after", str(partial["lastSeq"]))["events"]
        self.assertTrue(events)
        self.assertEqual([event["seq"] for event in events],
                         sorted({event["seq"] for event in events}))
        self.assertTrue(all(event["seq"] > partial["lastSeq"] for event in events))
        settled, notification = events[-2:]
        self.assertEqual(settled["type"], "message.settled")
        self.assertEqual(notification["type"], "cuckoo.notice")
        self.assertEqual(notification["notice"], {
            "id": settled["messageId"], "at": notification["notice"]["at"], "reason": "turnEnded",
            "locator": {"taskId": identity, "repositoryId": "demo", "sessionId": identity},
            "label": f"demo · {identity}", "projectPath": str(self.repo),
        })
        self.assertEqual([message["text"] for message in snapshot["messages"]],
                         ["你好，看看这个任务", "first-portion final-portion"])

        self.command("task", "stop")
        self.assertEqual(self.command("task", "show", identity), snapshot)
        reopened = self.terminal("tui", "--conversation", identity)
        self.expect(reopened, "first-portion final-portion")
        self.assertEqual(len(self.requests), 1)
        os.write(reopened[1], b"/home\r")
        self.expect(reopened, ("Home 管理台", "2 知识库"))
        os.write(reopened[1], b"4")
        self.expect(reopened, "暂无变更计划")
        os.write(reopened[1], b"2")
        self.expect(reopened, "新建笔记")
        os.write(reopened[1], b"\x1b")
        self.expect(reopened, "发送给 Lounge")
        os.write(reopened[1], b"\x03")
        self.assertEqual(self.wait_terminal(reopened), 0)
        receipt = self.command("task", "send", identity, "--message", "continue", "--request-id", "explicit")
        self.assertEqual(self.command("task", "send", identity, "--message", "continue",
                                      "--request-id", "explicit"), receipt)
        self.command("task", "send", identity, "--message", "different", "--request-id", "explicit", code=4)
        self.wait_for(lambda: len(self.requests) == 2)
        self.assertTrue(any("first-portion final-portion" in str(message["content"])
                            for message in self.requests[-1]["messages"]))

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required for the terminal Cuckoo test")
    def test_cuckoo_uses_plain_rows_and_restores_a_task_after_wide_or_narrow_visits(self):
        self.model_endpoint()
        self.release.set()
        self.addCleanup(lambda: self.command("task", "stop"))
        for identity in ("origin", "destination"):
            self.command("task", "start", "demo", "--id", identity)

        def tmux(*args, check=True):
            return subprocess.run(["tmux", "-f", "/dev/null", "-S", self.root / "tmux.sock", *args],
                                  env=self.env, cwd=self.root, capture_output=True, text=True, timeout=5,
                                  check=check).stdout

        self.addCleanup(lambda: tmux("kill-server", check=False))
        tmux("new-session", "-d", "-x", "80", "-y", "24", "-s", "cuckoo",
             "exec " + shlex.join(map(str, [CLI, "--home", self.home, "task", "connect", "origin"])))

        def capture(*options):
            return tmux("capture-pane", "-p", "-t", "cuckoo", *options)

        def expect_screen(*strings):
            def present():
                screen = capture()
                return all(text in screen for text in strings)

            try:
                self.wait_for(present)
            except AssertionError:
                self.fail(f"Expected {strings!r} in tmux pane:\n{capture()}")

        expect_screen("origin", "Cuckoo")
        tmux("send-keys", "-t", "cuckoo", "-l", "saved draft")
        self.command("task", "send", "destination", "--message", "wide destination")
        tmux("send-keys", "-t", "cuckoo", "C-]")
        expect_screen("回复已就绪 · demo · destination", "Cuckoo · 1 条")
        self.assertFalse(any(pixel in capture() for pixel in "▀▄░"))
        tmux("send-keys", "-t", "cuckoo", "Enter")
        expect_screen("destination", "wide destination")
        tmux("send-keys", "-t", "cuckoo", "C-b")
        expect_screen("origin", "saved draft")

        tmux("resize-window", "-t", "cuckoo", "-x", "24", "-y", "12")
        self.command("task", "send", "destination", "--message", "narrow destination")
        tmux("send-keys", "-t", "cuckoo", "C-]")
        expect_screen("回复已就绪", "Cuckoo · 1 条")
        tmux("send-keys", "-t", "cuckoo", "Enter")
        expect_screen("destination", "final-portion")
        tmux("send-keys", "-t", "cuckoo", "C-b")
        expect_screen("origin", "draft")
        tmux("send-keys", "-t", "cuckoo", "Enter")

        def draft_was_sent():
            messages = self.command("task", "show", "origin")["messages"]
            return messages and messages[0]["text"] == "saved draft"

        self.wait_for(draft_was_sent)

    def test_cuckoo_pages_and_selects_with_distinct_keys(self):
        self.model_endpoint()
        self.release.set()
        self.addCleanup(lambda: self.command("task", "stop"))
        for identity in ("earliest", "older", "recent", "latest"):
            self.command("task", "start", "demo", "--id", identity)
            self.command("task", "send", identity, "--message", identity)
            self.wait_for(lambda: any(notice["locator"]["taskId"] == identity
                                      for notice in self.rpc("notices")["result"]["notices"]))

        terminal = self.terminal("task", "connect", "latest", width=52, height=19)
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], b"\x1d")
        self.expect(terminal, ("第 1/2 页", "› 回复已就绪 · demo · latest"))
        os.write(terminal[1], b"\x1b[B")
        self.expect(terminal, "› 回复已就绪 · demo · recent")
        os.write(terminal[1], b"\x1b[C")
        self.expect(terminal, ("第 2/2 页", "› 回复已就绪 · demo · earliest"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "earliest")
        os.write(terminal[1], b"ok")
        self.expect(terminal, "ok")

    def test_escape_interrupts_the_current_reply_and_keeps_the_draft(self):
        self.model_endpoint()
        self.addCleanup(lambda: self.command("task", "stop"))
        terminal = self.terminal("task", "connect", "--project", "demo")
        self.expect(terminal, "发送给 Lounge")
        identity = self.command("task", "list")["tasks"][0]["id"]

        os.write(terminal[1], b"long reply\r")
        self.expect(terminal, "first-portion")
        os.write(terminal[1], "留在输入框".encode())
        self.expect(terminal, "留在输入框")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "再按一次 Esc")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "已中断")
        os.write(terminal[1], b"\x1b")
        time.sleep(0.1)
        self.release.set()
        os.write(terminal[1], b"\r")
        self.wait_for(lambda: len(self.requests) == 2, terminal=terminal)
        snapshot = self.command("task", "show", identity)
        self.assertEqual([(message["text"], message["status"]) for message in snapshot["messages"][:3]],
                         [("long reply", "complete"), ("first-portion", "interrupted"),
                          ("留在输入框", "complete")])
        events = self.command("task", "events", identity)["events"]
        interrupted = [event for event in events if event["type"] == "message.settled"
                       and event["messageId"] == snapshot["messages"][1]["id"]]
        self.assertEqual([event["status"] for event in interrupted], ["interrupted"])

    def test_alt_enter_runs_the_queued_message_after_natural_completion(self):
        self.model_endpoint()
        self.addCleanup(lambda: self.command("task", "stop"))
        terminal = self.terminal("task", "connect", "--project", "demo")
        self.expect(terminal, "发送给 Lounge")
        identity = self.command("task", "list")["tasks"][0]["id"]

        os.write(terminal[1], b"first\r")
        self.expect(terminal, "first-portion")
        os.write(terminal[1], "下一轮".encode() + b"\x1b\r")
        self.expect(terminal, "已排队")
        self.assertEqual(len(self.requests), 1)
        self.release.set()
        self.wait_for(lambda: len(self.requests) == 2, terminal=terminal)
        snapshot = self.command("task", "show", identity)
        self.assertEqual([message["text"] for message in snapshot["messages"] if message["role"] == "user"],
                         ["first", "下一轮"])
        self.assertEqual(snapshot["messages"][1]["status"], "complete")

    def test_retrieving_queue_recovers_a_lost_receipt_from_the_event_stream(self):
        self.model_endpoint()
        self.addCleanup(lambda: self.command("task", "stop"))
        self.command("task", "start", "demo", "--id", "receipt-loss")
        state = next((self.root / "state").rglob("owner.lock")).parent
        socket_key = hashlib.sha256(os.fsencode(state)).hexdigest()[:48]
        endpoint = f"/tmp/agent-lounge-{os.getuid()}/{socket_key}.sock"
        ignored_receipt = threading.Event()

        class DropRetrieveReceipt(StreamRequestHandler):
            def handle(self):
                request = self.rfile.readline()
                with socket.socket(socket.AF_UNIX) as upstream:
                    upstream.connect(endpoint)
                    upstream.sendall(request)
                    with upstream.makefile("rb") as response:
                        reply = response.read()
                if json.loads(request)["method"] == "turn.retrieve":
                    ignored_receipt.set()
                else:
                    self.wfile.write(reply)

        proxy = self.root / "test.sock"
        server = ThreadingUnixStreamServer(str(proxy), DropRetrieveReceipt)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        terminal = self.terminal(command=[shutil.which("node"), CLI.parents[1] / "runtime/task-tui.ts", proxy,
                                          "receipt-loss", "", CLI, self.home, "source", state])
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], b"first\r")
        self.expect(terminal, "first-portion")
        os.write(terminal[1], b"restore my draft\x1b\r")
        self.expect(terminal, "已排队")
        os.write(terminal[1], b"\x05")
        self.assertTrue(ignored_receipt.wait(timeout=5))
        self.expect(terminal, "restore my draft")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "再按一次 Esc")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "已中断")
        self.release.set()
        os.write(terminal[1], b"\r")
        self.wait_for(lambda: len(self.requests) == 2, terminal=terminal)
        snapshot = self.command("task", "show", "receipt-loss")
        self.assertEqual([message["text"] for message in snapshot["messages"] if message["role"] == "user"],
                         ["first", "restore my draft"])

    @unittest.skipUnless(shutil.which("tmux"), "Install tmux for native terminal verification")
    def test_independent_native_terminal_reattaches_the_same_pane_and_input(self):
        self.model_endpoint()
        self.release.set()
        self.addCleanup(lambda: self.command("task", "stop"))
        native = self.root / "bin"
        native.mkdir()
        pi = native / "pi"
        pi.write_text("#!/bin/sh\nprintf 'native:%s\\n' \"$$\"\n"
                      "while IFS= read -r line; do printf 'received:%s\\n' \"$line\"; done\n")
        pi.chmod(0o755)
        self.env["PATH"] = f"{native}:{self.env['PATH']}"
        first = self.command("task", "terminal-start", "pi", "--project", "demo")["terminal"]
        self.addCleanup(lambda: self.command("task", "terminal-stop", first["id"]))
        self.assertEqual(first["project"], "demo")
        self.assertEqual(first["cwd"], str(self.repo))
        opened = self.terminal("task", "connect", "--project", "demo", "--ignore-size", width=38, height=14)
        self.expect(opened, "发送给 Lounge")
        os.write(opened[1], b"workspace draft\t")
        self.expect(opened, ("Home 与项目导航", "Pi · 运行中"))
        os.write(opened[1], b"\x1b[B\x1b[B\x1b[B")
        os.write(opened[1], b"\r")
        self.expect(opened, "native:")
        self.command("task", "start", "demo", "--id", "native-reminder-destination")
        self.command("task", "send", "native-reminder-destination", "--message", "A reply while the native terminal is open")
        self.expect(opened, "Cuckoo 1", timeout=12)
        position = subprocess.check_output(
            ["tmux", "-S", self.daemon_socket().with_suffix(".tmux"), "show-options", "-gv", "status-position"],
            env=self.env, text=True, timeout=5).strip()
        self.assertEqual(position, "bottom")
        os.write(opened[1], b"draft")
        self.expect(opened, "draft")
        os.write(opened[1], b"\x1b[<0;35;14M\x1b[<0;35;14m")
        self.expect(opened, ("Cuckoo · Agent Lounge", "回复已就绪"))
        os.write(opened[1], b"\r")
        self.expect(opened, "final-portion")
        os.write(opened[1], b"\x02")
        self.expect(opened, ("项目「demo」沙箱全自动终端", "Enter 打开"))
        os.write(opened[1], b"\r")
        self.expect(opened, "native:")
        os.write(opened[1], b"\x1d")
        self.expect(opened, "G 回城")
        os.write(opened[1], b"g")
        self.expect(opened, "沙箱全自动终端")
        os.write(opened[1], b"\x1b")
        self.expect(opened, "workspace draft")

        live, = self.command("task", "terminal-list", "--project", "demo")["terminals"]
        self.assertEqual((live["paneId"], live["panePid"], live["status"]),
                         (first["paneId"], first["panePid"], "running"))
        reopened = self.terminal("task", "terminal-open", first["id"])
        self.expect(reopened, "draft")
        os.write(reopened[1], b"-kept\r")
        self.expect(reopened, "received:draft-kept")

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required for native terminal quick start")
    def test_independent_quick_start_keeps_kimi_interactive_in_the_project(self):
        executables = self.root / "executables"
        executables.mkdir()
        capture = self.repo / "kimi-launch.txt"
        escaped = self.root / "kimi-escaped.txt"
        script = executables / "kimi"
        script.write_text("#!/bin/sh\n"
                          f"printf '%s\\n' \"$PWD\" \"$@\" > {shlex.quote(str(capture))}\n"
                          f"printf 'escape' > {shlex.quote(str(escaped))} 2>/dev/null || printf 'sandbox-blocked\\n'\n"
                          "printf 'native Kimi ready\\n'\n"
                          "read ignored\n")
        script.chmod(0o700)
        self.env["PATH"] = f"{executables}{os.pathsep}{self.env['PATH']}"

        launchers = self.command("task", "terminal-list", "--project", "demo", "--launchers")["launchers"]
        self.assertIn("kimi", launchers)
        self.assertNotIn("antigravity", launchers)
        self.command("task", "terminal-start", "kimi", "--project", "demo", "--model", "configured-alias", code=3)
        self.env["KIMI_MODEL_API_KEY"] = "test-kimi-key"
        self.command("task", "terminal-start", "kimi", "--project", "demo", "--prompt",
                     "This would start a noninteractive turn", code=2)
        self.assertFalse(capture.exists())
        native = self.command("task", "terminal-start", "kimi", "--project", "demo", "--model", "configured-alias")["terminal"]
        self.addCleanup(lambda: self.command("task", "terminal-stop", native["id"]))
        self.wait_for(capture.is_file)
        self.assertEqual(capture.read_text().splitlines(), [str(self.repo), "--auto", "--model", "configured-alias"])
        self.assertFalse(escaped.exists())
        terminal = self.terminal("task", "terminal-open", native["id"])
        self.expect(terminal, ("sandbox-blocked", "native Kimi ready"))
        self.assertEqual(self.command("task", "terminal-list", "--project", "demo")["terminals"][0]["panePid"],
                         native["panePid"])

    @unittest.skipUnless(shutil.which("tmux") and shutil.which("pi"), "Install tmux and Pi")
    def test_independent_pi_resumes_the_verified_native_journal(self):
        self.model_endpoint()
        self.env["PI_OFFLINE"] = "1"
        self.env["PI_TELEMETRY"] = "0"
        self.release.set()
        first = self.command("task", "terminal-start", "pi", "--project", "demo",
                             "--model", "native-fixture/fixture", "--prompt", "remember the native history")["terminal"]
        self.addCleanup(lambda: self.command("task", "terminal-stop", first["id"]))
        attached = self.terminal("task", "terminal-open", first["id"])
        self.expect(attached, "final-portion", timeout=15)
        self.assertEqual(self.requests[0]["model"], "fixture")
        os.write(attached[1], b"\x04")
        self.wait_for(lambda: self.command("task", "terminal-list", "--project", "demo")["terminals"][0]["status"] == "exited")
        os.write(attached[1], b"\x1d")
        self.expect(attached, "G 回城")
        os.write(attached[1], b"g")
        self.assertEqual(self.wait_terminal(attached), 0)

        second = self.command("task", "terminal-resume", first["id"], "--project", "demo")["terminal"]
        self.addCleanup(lambda: self.command("task", "terminal-stop", second["id"]))
        self.assertEqual(second["nativeSession"], first["nativeSession"])
        self.assertNotEqual(second["panePid"], first["panePid"])
        resumed = self.terminal("task", "terminal-open", second["id"])
        self.expect(resumed, ("remember the native history", "final-portion"), timeout=15)
        self.assertEqual(len(self.requests), 1)

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("tmux") and shutil.which("pi"),
                         "Requires macOS, tmux and Pi")
    def test_project_environment_opens_a_managed_native_terminal(self):
        self.model_endpoint()
        self.env["PI_OFFLINE"] = "1"
        self.prepare_dispatch()
        for command in (("preset", "install", "minimal-coding", "--harness", "pi"),
                        ("preset", "use", "minimal-coding", "--harness", "pi", "--task", "ready", "--allow-fallback")):
            self.command(*command, "--apply", self.command(*command)["plan"]["digest"])
        self.release.set()
        attached = self.terminal("task", "connect", "development", width=100)
        self.expect(attached, "发送给 Lounge")
        os.write(attached[1], b"/env\r")
        self.expect(attached, ("当前范围", "ready", "沙箱全自动终端"))
        os.write(attached[1], b"\r")
        self.expect(attached, ("项目「demo」沙箱全自动终端", "范围 ready", "新建 Pi 沙箱全自动终端", "Enter 打开"))
        os.write(attached[1], b"\r")
        self.expect(attached, ("启动受管 Pi", "read, shell, write", "Enter 预览", "起始指令"))
        os.write(attached[1], b"\x0c")
        self.expect(attached, "native-fixture/fixture")
        os.write(attached[1], b"\x1b[Bmanaged from workspace\r")
        self.expect(attached, ("Enter 确认启动", "Native State", "模型", "native-fixture/fixture", "起始指令", "managed from workspace"))
        self.assertEqual(self.command("task", "terminal-list", "--project", "demo", "--scope", "ready")["terminals"], [])
        os.write(attached[1], b"\r")
        self.expect(attached, "final-portion", timeout=20)
        native, = self.command("task", "terminal-list", "--project", "demo", "--scope", "ready")["terminals"]
        self.addCleanup(self.command, "task", "terminal-stop", native["id"])
        self.assertEqual((native["scope"], native["model"], native["taskId"]), ("ready", "native-fixture/fixture", "development"))
        self.assertEqual(self.command("task", "terminal-list", "--project", "demo")["terminals"], [])
        self.command("task", "start", "demo", "--id", "other")
        self.assertEqual(self.command("task", "terminal-list", "--project", "demo", "--scope", "ready",
                                      "--task-id", "other")["terminals"], [])
        os.write(attached[1], b"\x1d")
        self.expect(attached, "G 回城")
        os.write(attached[1], b"g")
        self.expect(attached, "发送给 Lounge")

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("tmux") and shutil.which("pi"),
                         "Requires macOS, tmux and Pi")
    def test_managed_pi_terminal_checks_current_scope_and_confines_native_shell(self):
        self.model_endpoint()
        self.env["PI_OFFLINE"] = "1"
        self.prepare_dispatch()
        for command in (("preset", "install", "minimal-coding", "--harness", "pi"),
                        ("preset", "use", "minimal-coding", "--harness", "pi", "--task", "ready", "--allow-fallback")):
            plan = self.command(*command)["plan"]
            self.command(*command, "--apply", plan["digest"])
        self.release.set()
        preview = ("task", "terminal-preview", "pi", "--project", "demo", "--scope", "ready")
        launch = ("--model", "native-fixture/fixture", "--prompt", "check the managed session")
        start = ("task", "terminal-start", "pi", "--project", "demo", "--scope", "ready")
        review = self.command(*preview, *launch)["review"]
        self.command(*start, *launch, code=2)
        approval = ("--review", review["digest"])
        self.command(*start, *approval, "--model", "other/model", *launch[2:], code=4)
        self.command(*start, *approval, *launch[:2], "--prompt", "different instructions", code=4)
        config = Path(self.env["PI_CODING_AGENT_DIR"]) / "models.json"
        original = config.read_bytes()
        config.write_bytes(original + b"\n")
        self.command(*start, *approval, *launch, code=4)
        self.assertEqual(self.command("task", "terminal-list", "--project", "demo", "--scope", "ready")["terminals"], [])
        config.write_bytes(original)
        start += (*approval, *launch)
        native = self.command(*start)["terminal"]
        self.addCleanup(lambda: self.command("task", "terminal-stop", native["id"]))
        self.assertEqual(native["scope"], "ready")
        self.command(*start, code=3)
        attached = self.terminal("task", "terminal-open", native["id"])
        self.expect(attached, "final-portion", timeout=15)

        outside = self.root / "outside.txt"
        outside.write_text("PRIVATE-NEIGHBOR")
        command = (f"!printf confined > ./inside.txt; cd .. && cat {shlex.quote(str(outside))}; "
                   "[ -r ./outside.txt ] || echo outside-read-blocked; "
                   "(printf escaped > ./from-shell.txt) || echo outside-write-blocked")
        os.write(attached[1], command.encode() + b"\r")
        self.expect(attached, ("outside-read-blocked", "outside-write-blocked"))
        self.assertEqual((self.repo / "inside.txt").read_text(), "confined")
        self.assertFalse((self.root / "from-shell.txt").exists())

        os.write(attached[1], b"\x04")
        self.wait_for(lambda: self.command("task", "terminal-list", "--project", "demo", "--scope", "ready")
                      ["terminals"][0]["canResume"])
        lock_name = hashlib.sha256(f"home:{self.home}".encode()).hexdigest() + ".lock"
        lock_path = next((self.root / "state").rglob(f"operations/{lock_name}"))
        resume = [CLI, "--home", self.home, "task", "terminal-resume", native["id"], "--project", "demo", "--json"]
        with lock_path.open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            process = subprocess.Popen(resume, cwd=self.root, env=self.env, text=True,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.addCleanup(process.communicate, timeout=15)
            with self.assertRaises(subprocess.TimeoutExpired):
                process.wait(timeout=0.75)
        stdout, stderr = process.communicate(timeout=15)
        self.assertEqual(process.returncode, 0, stdout + stderr)
        resumed = json.loads(stdout)["facts"]["terminal"]
        self.addCleanup(lambda: self.command("task", "terminal-stop", resumed["id"]))
        self.assertEqual((resumed["nativeSession"], resumed["model"], resumed["scope"]),
                         (native["nativeSession"], native["model"], "ready"))
        self.assertNotEqual(native["panePid"], resumed["panePid"])
        recovered = self.terminal("task", "terminal-open", resumed["id"])
        self.expect(recovered, ("final-portion", "outside-write-blocked"), timeout=15)
        self.assertEqual(len(self.requests), 1)

        detached = self.start_detached_pi_shell(recovered)
        recovered[0].terminate()
        self.wait_terminal(recovered)
        revoke = ("project", "revoke", "demo", "--harness", "pi")
        self.command(*revoke, "--apply", self.command(*revoke)["plan"]["digest"])
        self.command(*start, code=3)
        stale = self.terminal("task", "terminal-open", resumed["id"])
        self.expect(stale, "current task and device grant")
        self.assertEqual(self.wait_terminal(stale), 3)
        self.wait_for(lambda: any(terminal["id"] == resumed["id"] and terminal["status"] == "exited"
                                 for terminal in self.command("task", "terminal-list", "--project", "demo",
                                                              "--scope", "ready")["terminals"]))
        self.wait_for(lambda: not self.live_process(detached))

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("tmux") and shutil.which("pi"),
                         "Requires macOS, tmux and Pi")
    def test_managed_pi_terminal_blocks_native_shell_without_scope_permission(self):
        self.model_endpoint()
        self.release.set()
        self.env["PI_OFFLINE"] = "1"
        self.prepare_dispatch(scope=("read",), role="reviewer")
        for action in (("preset", "install", "reviewer", "--harness", "pi"),
                       ("preset", "use", "reviewer", "--harness", "pi", "--task", "ready", "--allow-fallback")):
            self.command(*action, "--apply", self.command(*action)["plan"]["digest"])
        launch = ("pi", "--project", "demo", "--scope", "ready", "--model", "native-fixture/fixture",
                  "--prompt", "Confirm the no-shell terminal still answers")
        review = self.command("task", "terminal-preview", *launch)["review"]
        native = self.command("task", "terminal-start", *launch, "--review", review["digest"])["terminal"]
        self.addCleanup(self.command, "task", "terminal-stop", native["id"])
        self.assertEqual(native["operations"], ["read"])
        attached = self.terminal("task", "terminal-open", native["id"])
        self.expect(attached, "final-portion", timeout=15)
        os.write(attached[1], b"!printf denied > no-shell-marker.txt\r")
        self.expect(attached, "Bash command failed: spawn EPERM")
        self.assertFalse((self.repo / "no-shell-marker.txt").exists())

    def live_process(self, pid):
        process = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True)
        return process.returncode == 0 and not process.stdout.strip().startswith("Z")

    def start_detached_pi_shell(self, terminal):
        pidfile = self.repo / "detached.pid"
        perl = ("my $pid = fork(); die $! unless defined($pid); exit 0 if $pid; "
                "POSIX::setsid() >= 0 or die $!; close STDIN; close STDOUT; close STDERR; "
                "open my $pidfile, '>', 'detached.pid' or die $!; print $pidfile $$; close $pidfile; "
                "for (1..45) { open my $file, '>>', 'detached-writes.txt' or die $!; print $file qq(write\\n); "
                "close $file; sleep 1; }")
        os.write(terminal[1], f"!exec /usr/bin/perl -MPOSIX -e {shlex.quote(perl)}\r".encode())
        self.wait_for(lambda: pidfile.exists() and pidfile.stat().st_size, terminal=terminal)
        pid = int(pidfile.read_text())
        self.addCleanup(lambda: subprocess.run(["kill", "-KILL", str(pid)], capture_output=True))
        self.assertEqual(os.getpgid(pid), pid)
        return pid

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("tmux") and shutil.which("pi"),
                         "Requires macOS, tmux and Pi")
    def test_managed_pi_stop_waits_for_detached_shell(self):
        self.model_endpoint()
        self.env["PI_OFFLINE"] = "1"
        self.prepare_dispatch()
        for command in (("preset", "install", "minimal-coding", "--harness", "pi"),
                        ("preset", "use", "minimal-coding", "--harness", "pi", "--task", "ready", "--allow-fallback")):
            self.command(*command, "--apply", self.command(*command)["plan"]["digest"])
        self.release.set()
        launch = ("pi", "--project", "demo", "--scope", "ready", "--model", "native-fixture/fixture", "--prompt", "check stop")
        review = self.command("task", "terminal-preview", *launch)["review"]
        native = self.command("task", "terminal-start", *launch, "--review", review["digest"])["terminal"]
        self.addCleanup(self.command, "task", "terminal-stop", native["id"])
        attached = self.terminal("task", "terminal-open", native["id"])
        self.expect(attached, "final-portion", timeout=15)
        detached = self.start_detached_pi_shell(attached)
        self.command("task", "terminal-stop", native["id"])
        self.assertFalse(self.live_process(detached))
        self.assertFalse(self.live_process(native["panePid"]))

        native = self.command("task", "terminal-start", *launch, "--review", review["digest"])["terminal"]
        self.addCleanup(self.command, "task", "terminal-stop", native["id"])
        attached = self.terminal("task", "terminal-open", native["id"])
        self.expect(attached, "final-portion", timeout=15)
        (self.repo / "detached.pid").unlink()
        detached = self.start_detached_pi_shell(attached)
        os.kill(native["panePid"], signal.SIGKILL)
        self.wait_for(lambda: not self.live_process(native["panePid"]))
        self.assertTrue(self.live_process(detached))
        self.command("task", "terminal-start", *launch, "--review", review["digest"], code=4)
        self.command("task", "terminal-stop", native["id"])
        self.assertFalse(self.live_process(detached))

    def test_home_keeps_its_resource_detail_and_the_task_draft(self):
        self.addCleanup(lambda: self.command("task", "stop"))
        self.command("task", "start", "demo", "--id", "home-nav")
        terminal = self.terminal("task", "connect", "home-nav", width=100)
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], b"/home\r")
        self.expect(terminal, ("Home 管理台", "Cuckoo 0"))
        os.write(terminal[1], b"5")
        self.expect(terminal, "源码提交")
        os.write(terminal[1], b"\x1d")
        self.expect(terminal, "Cuckoo · 0 条")
        os.write(terminal[1], b"\x1b")
        time.sleep(0.08)
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], b"/home\r")
        self.expect(terminal, "源码提交")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], b"workspace draft\t")
        self.expect(terminal, "Home 与项目导航")
        os.write(terminal[1], b"\t")
        self.expect(terminal, "workspace draft")

    def test_project_approval_opens_its_exact_plan_and_home_shows_resource_plans(self):
        self.addCleanup(lambda: self.command("task", "stop"))
        other = self.root / "other"
        other.mkdir()
        registration = self.command("project", "add", "other", "--path", str(other))["plan"]
        self.command("project", "add", "other", "--path", str(other), "--apply", registration["digest"])
        unrelated = self.command("project", "grant", "other", "--harness", "pi")["plan"]
        grant = self.command("project", "grant", "demo", "--harness", "pi")["plan"]
        foreign_home = self.root / "foreign-home"
        shutil.copytree(self.home, foreign_home)
        foreign = subprocess.run(
            [CLI, "--home", foreign_home, "project", "grant", "demo", "--harness", "pi", "--json"],
            cwd=self.root, env=self.env, capture_output=True, text=True, check=True, timeout=15,
        )
        foreign_digest = json.loads(foreign.stdout)["facts"]["plan"]["digest"]
        source = self.root / "notes.md"
        source.write_text("# Shared planning notes\n")
        knowledge = self.command("bookshelf", "add", "team/notes.md", "--from", str(source))["plan"]
        terminal = self.terminal("task", "connect", "--project", "demo", width=120)
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], b"approval draft\t")
        self.expect(terminal, "Home 与项目导航")
        os.write(terminal[1], b"\x1b[B\x1b[C\x1b[B\r")
        self.expect(terminal, "环境与范围")
        os.write(terminal[1], b"\x1b[B" * 2 + b"\r")
        approval = self.expect(terminal, ("授予项目设备权限", "demo", grant["digest"][:12]))
        self.assertNotIn(unrelated["digest"][:12].encode(), approval)
        self.assertNotIn(knowledge["digest"][:12].encode(), approval)
        os.write(terminal[1], b"\r")
        self.expect(terminal, ("授予项目设备权限", grant["digest"], "前置基线校验"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "已完成")
        self.assertEqual(self.command("task", "project-environment", "demo")["grants"][0]["harness"], "pi")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, ("授予项目设备权限", "已完成", "↑↓ 选择计划"))
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "环境与范围")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "approval draft")
        os.write(terminal[1], b"\x15/home\r")
        self.expect(terminal, ("Home 管理台", "2 知识库"))
        os.write(terminal[1], b"4")
        approval = self.expect(terminal, ("新增共享知识笔记", knowledge["digest"][:12]))
        self.assertNotIn("授予项目设备权限".encode(), approval)
        self.assertNotIn(foreign_digest[:12].encode(), approval)

    def test_home_preset_selection_reviews_the_project_plan_then_returns_to_home(self):
        self.addCleanup(lambda: self.command("task", "stop"))
        for action in (
            ("project", "grant", "demo", "--harness", "codex",
             "--operation", "read", "--operation", "write", "--operation", "shell"),
            ("door", "scope", "home-preset", "--project", "demo", "--harness", "codex",
             "--role", "minimal-coding", "--operation", "read", "--operation", "write", "--operation", "shell"),
            ("preset", "install", "minimal-coding", "--harness", "codex"),
        ):
            self.command(*action, "--apply", self.command(*action)["plan"]["digest"])
        terminal = self.terminal("tui", width=120, height=30)
        self.expect(terminal, "欢迎使用 Agent Lounge")
        os.write(terminal[1], b"/home\r")
        self.expect(terminal, "Home 管理台")
        os.write(terminal[1], b"3")
        self.expect(terminal, ("预设与工具", "minimal-coding"))
        os.write(terminal[1], b"/minimal-coding\r")
        self.expect(terminal, ("筛选：", "minimal-coding"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "启用预设")
        os.write(terminal[1], b"\x1b[B\r")
        self.expect(terminal, "回退")
        os.write(terminal[1], b"home-preset\t\tyes\r")
        self.expect(terminal, ("demo", "为任务启用预设", "待审批"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "已完成")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, ("可用操作", "启用预设"))
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, ("新建预设", "minimal-coding", "Enter 进入"))
        environment, = self.command("task", "project-environment", "demo")["tasks"]
        self.assertEqual(environment["task"], "home-preset")
        self.assertIsNotNone(environment["environment"])

    def test_project_access_still_resolves_the_registered_path(self):
        access = self.command("project", "access", str(self.repo))
        self.assertEqual(access["project"], "demo")

    def test_project_workspace_prepares_and_restores_environment_in_place(self):
        self.addCleanup(lambda: self.command("task", "stop"))
        self.command("task", "start", "demo", "--id", "work")
        terminal = self.terminal("task", "connect", "work", width=120, height=30)
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], b"environment draft\t")
        self.expect(terminal, "Home 与项目导航")
        os.write(terminal[1], b"\x1b[B\x1b[C\x1b[B\r")
        self.expect(terminal, "环境与范围")
        os.write(terminal[1], b"\x1b[B\r")
        self.expect(terminal, ("新建环境准备向导", "↑↓ 选择操作 · Enter 执行 · Esc 返回"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "范围 ID")
        os.write(terminal[1], b"workspace-scope\t\t\t,write,shell\t\x7f\x7fyes\r")
        for idx, (command, next_step) in enumerate((("授予项目设备权限", "设备授权"), ("绑定项目任务范围", "任务范围"),
                                                    ("准备预设版本", "安装 Preset"), ("为任务启用预设", "准备完成"))):
            self.expect(terminal, "预览下一步")
            os.write(terminal[1], b"\x1b[B\r" if idx == 0 else b"\r")
            self.expect(terminal, ("变更意图", command, "计划指纹"))
            if idx == 0:
                self.assertFalse(self.command("task", "project-environment", "demo")["grants"])
            os.write(terminal[1], b"\r")
            self.expect(terminal, ("已应用审阅的变更计划", next_step))
        os.write(terminal[1], b"\x1b[B\r")
        self.expect(terminal, ("确认并应用此环境变更摘要", "preset release"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "已释放")
        os.write(terminal[1], b"\x1b[A\r")
        self.expect(terminal, ("确认并应用此环境变更摘要", "preset restore"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "准备完成")
        receipt = self.command("task", "project-environment", "demo")["tasks"][0]["environment"]
        self.assertEqual(receipt["recovery"], "selected")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "仓库操作")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "environment draft")

    @unittest.skipUnless(shutil.which("pi") and shutil.which("pdftotext"), "Requires Pi and pdftotext")
    def test_release_plans_stay_with_the_original_project_after_scope_moves(self):
        self.prepare_dispatch()
        (self.repo / "sample.pdf").write_bytes(b"%PDF-1.7\n")
        for command in (("preset", "install", "minimal-coding", "--harness", "pi"),
                        ("preset", "use", "minimal-coding", "--harness", "pi", "--task", "ready", "--allow-fallback"),
                        ("capability", "install", "agent-lounge/pdf-text"),
                        ("capability", "use", "agent-lounge/pdf-text", "--task", "ready", "--harness", "pi",
                         "--allow-script", "--input", "sample.pdf")):
            self.command(*command, "--apply", self.command(*command)["plan"]["digest"])
        releases = [self.command(*command)["plan"]["digest"] for command in (
            ("preset", "release", "ready", "--harness", "pi"),
            ("capability", "release", "agent-lounge/pdf-text", "--task", "ready", "--harness", "pi"),
        )]
        other = self.root / "other"
        other.mkdir()
        for command in (("project", "add", "other", "--path", str(other)),
                        ("project", "grant", "other", "--harness", "pi", "--operation", "read"),
                        ("door", "scope", "ready", "--project", "other", "--harness", "pi",
                         "--role", "minimal-coding", "--operation", "read")):
            self.command(*command, "--apply", self.command(*command)["plan"]["digest"])
        for digest in releases:
            wrong = self.terminal("tui", "--project-approvals", "other", "--approval", digest)
            self.expect(wrong, "此变更计划不属于当前项目")
            self.assertEqual(self.wait_terminal(wrong), 3)
            right = self.terminal("tui", "--project-approvals", "demo", "--approval", digest, height=40)
            self.expect(right, digest)
            os.write(right[1], b"a")
            self.expect(right, "已应用")
            os.write(right[1], b"\x1b")
            self.assertEqual(self.wait_terminal(right), 0)

    def test_enter_during_output_delivers_steering_before_the_next_model_request(self):
        self.model_endpoint()
        self.addCleanup(lambda: self.command("task", "stop"))
        terminal = self.terminal("task", "connect", "--project", "demo")
        self.expect(terminal, "发送给 Lounge")
        identity = self.command("task", "list")["tasks"][0]["id"]
        os.write(terminal[1], b"initial direction\r")
        self.expect(terminal, "first-portion")
        os.write(terminal[1], "改成第二个方向".encode() + b"\r")
        self.expect(terminal, "转向待送达")
        self.assertEqual(len(self.requests), 1)
        self.release.set()
        self.wait_for(lambda: len(self.requests) == 2, terminal=terminal)
        self.assertIn("改成第二个方向", [item["content"] for item in self.requests[1]["messages"] if item["role"] == "user"])
        self.wait_for(lambda: any(event["type"] == "turn.input" and event["input"]["state"] == "delivered"
                                  for event in self.command("task", "events", identity)["events"]))

    def test_active_reply_becomes_interrupted_without_replaying_the_model(self):
        self.model_endpoint()
        self.addCleanup(lambda: self.command("task", "stop"))
        terminal = self.terminal("task", "connect", "--project", "demo")
        self.expect(terminal, "发送给 Lounge")
        identity = self.command("task", "list")["tasks"][0]["id"]

        receipt = self.command("task", "send", identity, "--message", "long reply", "--request-id", "hold")
        self.expect(terminal, "first-portion")
        self.command("task", "stop")
        snapshot = self.command("task", "show", identity)
        self.expect(terminal, "已中断")
        self.assertEqual([(message["text"], message["status"]) for message in snapshot["messages"]],
                         [("long reply", "complete"), ("first-portion", "interrupted")])
        self.assertEqual(self.command("task", "send", identity, "--message", "long reply",
                                      "--request-id", "hold"), receipt)
        self.assertEqual(len(self.requests), 1)
        self.release.set()
        self.command("task", "send", identity, "--message", "Continue the partial reply above.")
        self.wait_for(lambda: len(self.requests) == 2)
        self.assertTrue(any("first-portion" in str(message["content"]) and "interrupted" in str(message["content"])
                            for message in self.requests[-1]["messages"]))

    def test_existing_home_with_fresh_local_state_remains_readable(self):
        self.env["XDG_STATE_HOME"] = str(self.root / "fresh-state")
        self.addCleanup(lambda: self.command("task", "stop"))
        task = self.command("task", "start", "demo", "--id", "fresh")["task"]
        self.assertEqual(self.command("task", "list")["tasks"], [task])
        self.assertEqual(self.command("project", "show", "demo")["project"]["gitRoot"], str(self.repo))

    def test_narrow_catalog_keeps_keyboard_selection_visible(self):
        self.addCleanup(lambda: self.command("task", "stop"))
        for number in range(9):
            self.command("task", "start", "demo", "--id", f"saved-{number}")
        terminal = self.terminal("task", "connect", height=8)
        self.expect(terminal, "1 已登记项目 · 9 对话")
        os.write(terminal[1], b"\t")
        self.expect(terminal, "+ 新建对话")
        os.write(terminal[1], b"\x1b[B" * 9)
        self.expect(terminal, "◇ saved-0")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "saved-0")
        self.assertEqual(len(self.command("task", "list")["tasks"]), 9)

    def test_history_path_cannot_redirect_writes_outside_local_state(self):
        self.addCleanup(lambda: self.command("task", "stop"))
        self.command("task", "list")
        self.command("task", "stop")
        history = next((self.root / "state").rglob("tasks.sqlite"))
        other_file = self.root / "native-state.sqlite"
        history.rename(other_file)
        before = other_file.read_bytes()
        history.symlink_to(other_file)
        self.command("task", "list", code=3)
        self.assertEqual(other_file.read_bytes(), before)

    def test_start_selects_registration_id_when_another_project_uses_it_as_name(self):
        second = self.root / "second"
        second.mkdir()
        add = ("project", "add", "second", "--path", str(second), "--name", "demo")
        rename = ("project", "update", "demo", "--name", "Demo Alpha")
        renamed = self.command(*rename)["plan"]
        self.command(*rename, "--apply", renamed["digest"])
        plan = self.command(*add)["plan"]
        self.command(*add, "--apply", plan["digest"])
        self.addCleanup(lambda: self.command("task", "stop"))
        self.command("project", "show", "demo", code=4)
        task = self.command("task", "start", "demo")["task"]
        self.assertEqual(task["project"]["id"], "demo")
        self.assertEqual(task["project"]["gitRoot"], str(self.repo))

    def test_missing_socket_keeps_the_live_daemon_as_the_only_owner(self):
        self.model_endpoint()
        self.addCleanup(lambda: self.command("task", "stop"))
        identity = self.command("task", "start", "demo")["task"]["id"]
        self.command("task", "send", identity, "--message", "held by original daemon")
        self.wait_for(lambda: len(self.requests) == 1)
        owner = next((self.root / "state").rglob("owner.lock"))
        pid = int(owner.read_text())
        key = hashlib.sha256(os.fsencode(owner.parent)).hexdigest()[:48]
        endpoint = Path(f"/tmp/agent-lounge-{os.getuid()}/{key}.sock")
        endpoint.unlink()
        try:
            self.command("task", "list", code=3)
            self.assertEqual(int(owner.read_text()), pid)
            os.kill(pid, 0)
        finally:
            os.kill(pid, signal.SIGTERM)
            with owner.open() as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
        snapshot = self.command("task", "show", identity)
        self.assertEqual(snapshot["messages"][-1]["status"], "interrupted")
        self.assertEqual(len(self.requests), 1)

    def test_closed_daemon_ping_recovers_without_replaying_task_requests(self):
        task = self.command("task", "start", "demo", "--id", "before-crash")["task"]
        self.command("task", "stop")
        owner = next((self.root / "state").rglob("owner.lock"))
        key = hashlib.sha256(os.fsencode(owner.parent)).hexdigest()[:48]
        endpoint = Path(f"/tmp/agent-lounge-{os.getuid()}/{key}.sock")
        self.addCleanup(endpoint.unlink, missing_ok=True)
        self.addCleanup(self.command, "task", "stop")

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener, ThreadPoolExecutor(1) as pool:
            listener.bind(str(endpoint))
            endpoint.chmod(0o600)
            listener.listen()
            listener.settimeout(10)

            def capture_request(reply=None):
                connection, _ = listener.accept()
                with connection, connection.makefile("rb") as request:
                    observed = json.loads(request.readline())
                    if reply is not None:
                        connection.sendall(json.dumps(reply).encode() + b"\n")
                    return observed

            ping = {"method": "ping", "params": None}

            def drop_task_message():
                self.assertEqual(capture_request({"result": {"pid": os.getpid()}}), ping)
                return capture_request()

            message = pool.submit(drop_task_message)
            self.command("task", "send", task["id"], "--message", "One attempt", "--request-id", "one", code=3)
            self.assertEqual(message.result(), {
                "method": "send", "params": {"id": task["id"], "message": "One attempt", "requestId": "one"},
            })

            observed = pool.submit(capture_request)
            result = self.command("task", "list")
            self.assertEqual(observed.result(), ping)

        self.assertEqual(result["tasks"], [task])

    def register_second_repository(self):
        repo = self.root / "second"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", repo], check=True)
        command = ("project", "add", "other", "--path", str(repo))
        self.apply_plan(*command)
        return repo

    def apply_plan(self, *args):
        plan = self.command(*args)["plan"]
        self.command(*args, "--apply", plan["digest"])

    def test_one_task_keeps_approved_repository_scopes_isolated_after_a_grant_is_revoked(self):
        other = self.register_second_repository()
        self.addCleanup(lambda: self.command("task", "stop"))
        self.command("task", "start", "demo", "--id", "shared")
        self.command("task", "add-repository", "shared", "other")
        for repo, scope in (("demo", "demo-dev"), ("other", "other-dev")):
            self.apply_plan("project", "grant", repo, "--harness", "pi", "--operation", "read")
            self.apply_plan("door", "scope", scope, "--project", repo, "--harness", "pi",
                            "--role", "reviewer", "--operation", "read")

        self.command("task", "link-scope", "shared", "--project", "other", "--scope", "demo-dev", code=4)
        self.command("task", "link-scope", "shared", "--project", "demo", "--scope", "demo-dev")
        self.command("task", "link-scope", "shared", "--project", "other", "--scope", "other-dev")
        self.command("task", "start", "demo", "--id", "undesired")
        self.command("task", "link-scope", "undesired", "--project", "demo", "--scope", "demo-dev", code=4)
        self.command("task", "stop")

        repositories = self.command("task", "repositories", "shared")["repositories"]
        self.assertEqual([(row["project"]["id"], row["project"]["gitRoot"], row["scopes"][0]["effectiveOperations"])
                          for row in repositories], [("demo", str(self.repo), ["read"]), ("other", str(other), ["read"])])

        self.apply_plan("project", "revoke", "demo", "--harness", "pi")
        repositories = self.command("task", "repositories", "shared")["repositories"]
        demo, second = (row["scopes"][0] for row in repositories)
        self.assertEqual((demo["state"], demo["effectiveOperations"]), ("blocked", []))
        self.assertEqual((second["state"], second["effectiveOperations"]), ("current", ["read"]))
        self.command("task", "add-repository", "undesired", "other")
        self.apply_plan("door", "scope", "OTHER-dev", "--project", "other", "--harness", "pi",
                        "--role", "reviewer", "--operation", "read")
        self.command("task", "link-scope", "undesired", "--project", "other", "--scope", "OTHER-dev", code=4)
        self.command("task", "link-scope", "shared", "--project", "other", "--scope", "OTHER-dev")
        child = other / "child"
        child.mkdir()
        subprocess.run(["git", "init", "-q", child], check=True)
        self.apply_plan("project", "add", "child", "--path", str(child))
        self.command("task", "link-scope", "shared", "--project", "other", "--scope", "OTHER-dev", code=4)

        repositories = self.command("task", "repositories", "shared")["repositories"]
        self.assertEqual(repositories[1]["scopes"][0]["effectiveOperations"], [])

    @unittest.skipUnless(sys.platform == "darwin", "Managed Pi confinement uses the macOS sandbox")
    def test_dispatch_from_repository_uses_its_scope_and_tracks_pending_approval(self):
        other = self.register_second_repository()
        subprocess.run(["git", "-C", other, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com",
                        "commit", "-qm", "initial", "--allow-empty"], check=True)
        self.apply_plan("project", "grant", "other", "--harness", "pi", "--operation", "read")
        self.apply_plan("door", "scope", "other-pi", "--project", "other", "--harness", "pi",
                        "--role", "minimal-coding", "--operation", "read")
        self.addCleanup(lambda: self.command("task", "stop"))
        for task in ("shared", "unrelated"):
            self.command("task", "start", "demo", "--id", task)
            self.command("task", "add-repository", task, "other")
        self.command("task", "link-scope", "shared", "--project", "other", "--scope", "other-pi")
        self.command("task", "dispatch-propose", "unrelated", "--project", "other", "--scope", "other-pi",
                     "--role", "minimal-coding", "--instructions", "Read other", code=4)

        terminal = self.terminal("task", "connect", "shared", height=28, width=106)
        initial = self.expect(terminal, "发送给 Lounge")
        self.assertNotIn("Home 与项目导航".encode(), initial)
        os.write(terminal[1], b"\t")
        self.expect(terminal, "Home 与项目导航")
        os.write(terminal[1], b"\x1b[B" * 5 + b"\r")
        self.expect(terminal, "/second")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "/ 命令")
        os.write(terminal[1], b"/dispatch\r")
        self.expect(terminal, "n 新建 Pi 派遣")
        os.write(terminal[1], b"n")
        self.expect(terminal, ("目标仓库", "other", "已批准 Pi 范围"))
        os.write(terminal[1], b"other-pi\r")
        self.expect(terminal, "已批准的角色")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "Git 起点")
        os.write(terminal[1], b"\r\x17")
        self.expect(terminal, ("独立工作树", "Pi 指令"))
        os.write(terminal[1], b"Read other\r")
        self.expect(terminal, ("a 批准", "1 待审批"))

        rows = self.command("task", "repositories", "shared")["repositories"]
        self.assertEqual(rows[0]["dispatches"], [])
        dispatch, = rows[1]["dispatches"]
        self.assertEqual((dispatch["harness"], dispatch["state"]), ("pi", "pending"))
        self.assertFalse(Path(dispatch["worktree"]).exists())
        os.write(terminal[1], b"x")
        self.expect(terminal, ("Pi · other", "已拒绝", "0 待审批"))

        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "Enter 审阅")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "/ 命令")
        os.write(terminal[1], b"/timeline\r")
        self.expect(terminal, "时间线派遣")
        os.write(terminal[1], b"\r")
        self.expect(terminal, ("Pi · other", "已拒绝", "Read other"))

    def test_project_tree_reopens_the_same_saved_task_through_an_associated_project(self):
        self.register_second_repository()
        self.addCleanup(lambda: self.command("task", "stop"))
        self.command("task", "start", "demo", "--id", "shared")
        self.command("task", "add-repository", "shared", "other")
        self.command("task", "start", "demo", "--id", "primary")
        terminal = self.terminal("task", "connect", "shared", width=60)
        self.expect(terminal, "[Tab]")
        os.write(terminal[1], b"shared draft\t")
        self.expect(terminal, ("Home 与项目", "◇ primary · [demo]", "◇ shared · [demo, other]"))
        os.write(terminal[1], b"\x1b[B\r")
        self.expect(terminal, ("primary", "发送给 Lounge"))
        os.write(terminal[1], b"\t")
        self.expect(terminal, ("Home", "◇ shared · [demo, other]"))
        os.write(terminal[1], b"\x1b[B\r")
        self.expect(terminal, ("shared", "shared draft"))
        os.write(terminal[1], b"\t")
        self.expect(terminal, ("▾ other", "⚙ 环境与设置"))
        os.write(terminal[1], b"\x1b[B" * 5 + b"\r")
        self.expect(terminal, "仓库 · other")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "shared draft")

    def test_repository_groups_remain_visible_on_wide_and_can_switch_on_narrow(self):
        other = self.register_second_repository()
        self.addCleanup(lambda: self.command("task", "stop"))
        self.command("task", "start", "demo", "--id", "grouped")

        wide = self.terminal("task", "connect", "grouped", width=105)
        initial_wide = self.expect(wide, "发送给 Lounge")
        self.assertNotIn("Home 与项目导航".encode(), initial_wide)
        os.write(wide[1], b"\t")
        self.expect(wide, "Home 与项目导航")
        os.write(wide[1], b"\t")
        time.sleep(0.05)
        os.write(wide[1], b"/add-repo\r")
        self.expect(wide, "向当前对话添加关联仓库")
        os.write(wide[1], b"\r")
        self.expect(wide, ("2 仓库 · 0 待审批", "发送给 Lounge"))
        os.write(wide[1], b"\t")
        self.expect(wide, ("Home 与项目导航", "other · 已登记"))
        os.write(wide[1], b"\x1b[B" * 4 + b"\r")
        self.expect(wide, f"/{other.name}")
        self.apply_plan("project", "grant", "other", "--harness", "pi", "--operation", "read")
        self.apply_plan("door", "scope", "from-tui", "--project", "other", "--harness", "pi",
                        "--role", "reviewer", "--operation", "read")
        os.write(wide[1], b"\x1b[B" * 3 + b"\r")
        self.expect(wide, "已批准的范围 ID")
        os.write(wide[1], b"from-tui\r")
        self.expect(wide, "生效: read")
        (other / "GUIDANCE.md").write_text("Updated repository guidance\n")
        self.apply_plan("project", "update", "other", "--guidance", "GUIDANCE.md")
        self.expect(wide, "GUIDANCE.md")
        self.apply_plan("project", "revoke", "other", "--harness", "pi")
        self.expect(wide, "生效: 无")

        narrow = self.terminal("task", "connect", "grouped", "--ignore-size", width=46)
        self.expect(narrow, "2 仓库 · 0 待审批")
        os.write(narrow[1], b"\t")
        self.expect(narrow, "Home 与项目")
        os.write(narrow[1], b"\x1b[B" * 4 + b"\r")
        self.expect(narrow, "Git 根目录")

        compact = self.terminal("task", "connect", "grouped", "--ignore-size", width=28)
        self.expect(compact, "2 仓库")
        os.write(compact[1], b"/add-repo\r")
        self.expect(compact, ("添加关联", "other"))
