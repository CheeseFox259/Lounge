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
import shlex
import signal
import socket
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
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            value = observe()
            if value:
                return value
            time.sleep(0.08)
        self.fail("Expected condition did not arrive")

    def model_endpoint(self, respond=None, *, tool_round=None):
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
        self.env["LOUNGE_MODEL_BASE_URL"] = f"http://127.0.0.1:{server.server_port}/v1"
        self.env["LOUNGE_MODEL_API_KEY"] = "offline-fixture"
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
        self.expect(terminal, "Send to Lounge")
        os.write(terminal[1], b"\x1b[17~")
        self.expect(terminal, "pending · demo")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "F8 Approve")
        self.assertEqual(self.command("task", "dispatch-show", "development", pending["id"])["dispatch"]["state"], "pending")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "Enter Review")
        os.write(terminal[1], b"\x1b[B")
        self.expect(terminal, "› interrupted · demo")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "h History")
        os.write(terminal[1], b"h")
        self.expect(terminal, ("Pi history · interrupted", "Original Pi input"))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(session.read_bytes(), before)

        (self.repo / "new-source.txt").write_text("new source commit")
        subprocess.run(["git", "-C", self.repo, "add", "."], check=True)
        subprocess.run([*commit, "advance the source checkout"], check=True)
        os.write(terminal[1], b"r")
        self.expect(terminal, "New message to Pi")
        os.write(terminal[1], b"Continue Pi from the original session\r")

        def settled():
            view = self.command(*show)
            return view if view["dispatch"].get("continuation") and view["dispatch"]["state"] != "running" else None

        continued = self.wait_for(settled)["dispatch"]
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
        self.expect(terminal, "Send to Lounge")
        os.write(terminal[1], b"\x1b[17~")
        self.expect(terminal, "n New Pi dispatch")
        os.write(terminal[1], b"n")
        self.expect(terminal, "Approved Pi scope")
        os.write(terminal[1], b"ready\r")
        self.expect(terminal, "Approved role")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "Git starting point")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "Instructions to Pi")
        os.write(terminal[1], b"Change a file using approved tools\r")
        self.expect(terminal, "F8 Approve")
        first = self.command("task", "dispatch-list", "development")["dispatches"][0]
        first_args = ("task", "dispatch-decide", "development", first["id"], first["digest"], "approve")
        self.assertEqual(first["state"], "pending")
        self.assertEqual(self.requests, [])
        os.write(terminal[1], b"\x1b[19~")
        self.expect(terminal, "Pi dispatch · running")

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
        self.expect(reconnected, "Send to Lounge")
        os.write(reconnected[1], b"\x1b[17~")
        self.expect(reconnected, "complete · demo")
        os.write(reconnected[1], b"\r")
        self.expect(reconnected, "Pi dispatch · complete")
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

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required for the terminal Cuckoo test")
    def test_cuckoo_animates_in_tmux_and_restores_a_task_after_wide_or_narrow_visits(self):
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

        expect_screen("Task origin")
        tmux("send-keys", "-t", "cuckoo", "-l", "saved draft")
        self.command("task", "send", "destination", "--message", "wide destination")
        tmux("send-keys", "-t", "cuckoo", "F8")
        expect_screen("demo · destination", "Cuckoo · 1 reminder")

        def sprite():
            return "\n".join(line for line in capture("-e").splitlines() if "▀" in line or "▄" in line)

        first_frame = self.wait_for(sprite)
        self.assertIn("\x1b[", first_frame)
        self.wait_for(lambda: (frame := sprite()) and frame != first_frame)
        tmux("send-keys", "-t", "cuckoo", "Enter")
        expect_screen("Task destination", "wide destination")
        tmux("send-keys", "-t", "cuckoo", "F9")
        expect_screen("Task origin", "saved draft")

        tmux("resize-window", "-t", "cuckoo", "-x", "24", "-y", "12")
        self.command("task", "send", "destination", "--message", "narrow destination")
        tmux("send-keys", "-t", "cuckoo", "F8")
        expect_screen("demo · destination", "Cuckoo · 1 reminder")
        self.assertFalse(sprite())
        tmux("send-keys", "-t", "cuckoo", "Enter")
        expect_screen("Task destination", "first-portion")
        tmux("send-keys", "-t", "cuckoo", "C-b")
        expect_screen("Task origin", "draft")
        tmux("send-keys", "-t", "cuckoo", "Enter")

        def draft_was_sent():
            messages = self.command("task", "show", "origin")["messages"]
            return messages and messages[0]["text"] == "saved draft"

        self.wait_for(draft_was_sent)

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
        self.expect(terminal, "Task conversation")
        os.write(terminal[1], b"\t\x1b[B\x1b[B\r")
        self.expect(terminal, "/second")
        os.write(terminal[1], b"\x1b[17~")
        self.expect(terminal, "n New Pi dispatch")
        os.write(terminal[1], b"n")
        self.expect(terminal, ("Repository  other", "Approved Pi scope"))
        os.write(terminal[1], b"other-pi\r")
        self.expect(terminal, "Approved role")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "Git starting point")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "Instructions to Pi")
        os.write(terminal[1], b"Read other\r")
        self.expect(terminal, ("F8 Approve", "1 pending approvals"))

        rows = self.command("task", "repositories", "shared")["repositories"]
        self.assertEqual(rows[0]["dispatches"], [])
        dispatch, = rows[1]["dispatches"]
        self.assertEqual((dispatch["harness"], dispatch["state"]), ("pi", "pending"))
        self.assertFalse(Path(dispatch["worktree"]).exists())
        os.write(terminal[1], b"\x1b[20~")
        self.expect(terminal, ("Pi dispatch · denied", "0 pending approvals"))

    def test_repository_groups_remain_visible_on_wide_and_can_switch_on_narrow(self):
        other = self.register_second_repository()
        self.addCleanup(lambda: self.command("task", "stop"))
        self.command("task", "start", "demo", "--id", "grouped")

        wide = self.terminal("task", "connect", "grouped", width=105)
        self.expect(wide, "Task conversation")
        os.write(wide[1], b"\x1bOS")
        self.expect(wide, "Add registered repository")
        os.write(wide[1], b"\r")
        self.expect(wide, ("2 repositories · 0 pending approvals", "Repository other"))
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
