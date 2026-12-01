import fcntl
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import struct
import subprocess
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

    def command(self, *args, code=0):
        process = subprocess.run([CLI, "--home", self.home, *args, "--json"], cwd=self.root, env=self.env,
                                 capture_output=True, text=True, timeout=15)
        self.assertEqual(process.returncode, code, process.stdout + process.stderr)
        self.assertEqual(process.stderr, "")
        return json.loads(process.stdout)["facts"]

    def terminal(self, *args, height=24, width=100):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))
        try:
            process = subprocess.Popen([CLI, "--home", self.home, *args], cwd=self.root, env=self.env,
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
                return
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

    def wait_for(self, observe):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            value = observe()
            if value:
                return value
            time.sleep(0.08)
        self.fail("Expected condition did not arrive")

    def model_endpoint(self, respond=None):
        requests, release = self.requests, self.release

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                if self.path != "/v1/chat/completions":
                    self.send_error(404)
                    return
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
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
                    if respond is None:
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
        self.env["LOUNGE_MODEL_BASE_URL"] = f"http://127.0.0.1:{server.server_port}/v1"
        self.env["LOUNGE_MODEL_API_KEY"] = "offline-fixture"
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.release.set)



@unittest.skipUnless(shutil.which("node") and (CLI.parents[1] / "runtime/node_modules/@earendil-works/pi-tui").is_dir(),
                     "Install the locked task runtime with npm ci --prefix runtime")
class TaskSessionTest(TaskSessionFixture, unittest.TestCase):
    def test_task_stream_survives_terminal_disconnect_and_restarts_from_history(self):
        self.model_endpoint()
        self.addCleanup(lambda: self.command("task", "stop"))
        self.assertEqual(self.command("task", "list")["tasks"], [])
        terminal = self.terminal("task", "connect", "--project", "demo")
        self.expect(terminal, "Send to Lounge")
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
        os.write(reopened[1], b"\x1bOR")
        self.expect(reopened, "Noticeboard")
        os.write(reopened[1], b"A")
        self.expect(reopened, "Approvals")
        os.write(reopened[1], b"q")
        self.expect(reopened, "Send to Lounge")
        os.write(reopened[1], b"\x03")
        self.assertEqual(self.wait_terminal(reopened), 0)
        receipt = self.command("task", "send", identity, "--message", "continue", "--request-id", "explicit")
        self.assertEqual(self.command("task", "send", identity, "--message", "continue",
                                      "--request-id", "explicit"), receipt)
        self.command("task", "send", identity, "--message", "different", "--request-id", "explicit", code=4)
        self.wait_for(lambda: len(self.requests) == 2)
        self.assertTrue(any("first-portion final-portion" in str(message["content"])
                            for message in self.requests[-1]["messages"]))

    def test_desktop_start_keeps_a_live_headless_daemon(self):
        self.addCleanup(lambda: self.command("task", "stop"))
        task = self.command("task", "start", "demo", "--id", "before-desktop")["task"]
        owner = next((self.root / "state").rglob("owner.lock"))
        pid = owner.read_text()
        self.command("task", "desktop", code=3)
        self.assertEqual(owner.read_text(), pid)
        self.assertEqual(self.command("task", "list")["tasks"], [task])

    def test_active_reply_becomes_interrupted_without_replaying_the_model(self):
        self.model_endpoint()
        self.addCleanup(lambda: self.command("task", "stop"))
        terminal = self.terminal("task", "connect")
        self.expect(terminal, "Start · demo")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "Send to Lounge")
        identity = self.command("task", "list")["tasks"][0]["id"]

        receipt = self.command("task", "send", identity, "--message", "long reply", "--request-id", "hold")
        self.expect(terminal, "first-portion")
        self.command("task", "stop")
        snapshot = self.command("task", "show", identity)
        self.expect(terminal, "interrupted")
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
        self.expect(terminal, "› Resume demo · saved-8")
        os.write(terminal[1], b"\x1b[B" * 9)
        self.expect(terminal, "› Start · demo")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "Send to Lounge")
        self.assertEqual(len(self.command("task", "list")["tasks"]), 10)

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

    def test_repository_groups_remain_visible_on_wide_and_can_switch_on_narrow(self):
        other = self.register_second_repository()
        self.addCleanup(lambda: self.command("task", "stop"))
        self.command("task", "start", "demo", "--id", "grouped")

        wide = self.terminal("task", "connect", "grouped", width=105)
        self.expect(wide, "Task conversation")
        os.write(wide[1], b"\x1bOS")
        self.expect(wide, "Add registered repository")
        os.write(wide[1], b"\r")
        self.expect(wide, "2 repositories · 0 pending approvals")
        os.write(wide[1], b"\t\x1b[B\x1b[B\r")
        self.expect(wide, f"/{other.name}")
        self.apply_plan("project", "grant", "other", "--harness", "pi", "--operation", "read")
        self.apply_plan("door", "scope", "from-tui", "--project", "other", "--harness", "pi",
                        "--role", "reviewer", "--operation", "read")
        os.write(wide[1], b"\x1b[18~")
        self.expect(wide, "Approved scope ID")
        os.write(wide[1], b"from-tui\r")
        self.expect(wide, "Effective read (advisory)")
        (other / "GUIDANCE.md").write_text("Updated repository guidance\n")
        self.apply_plan("project", "update", "other", "--guidance", "GUIDANCE.md")
        self.expect(wide, "GUIDANCE.md")
        self.apply_plan("project", "revoke", "other", "--harness", "pi")
        self.expect(wide, "Effective none")

        narrow = self.terminal("task", "connect", "grouped", width=46)
        self.expect(narrow, "2 repositories · 0 pending approvals")
        os.write(narrow[1], b"\t")
        self.expect(narrow, "Task conversation")
        os.write(narrow[1], b"\x1b[B\x1b[B\r")
        self.expect(narrow, "Git root")

        compact = self.terminal("task", "connect", "grouped", width=28)
        self.expect(compact, "2 repos · 0 pending")
        os.write(compact[1], b"\x1bOS")
        self.expect(compact, "Add registered repository")
