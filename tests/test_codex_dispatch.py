from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import threading
import unittest

from test_task_session import CLI, TaskSessionFixture


PINNED_CODEX = "codex-cli 0.172.0"


def supported_codex():
    if sys.platform != "darwin" or not shutil.which("codex") or not shutil.which("node"):
        return False
    return subprocess.run(["codex", "--version"], capture_output=True, text=True, timeout=5).stdout.strip() == PINNED_CODEX


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("node")
                     and (CLI.parents[1] / "runtime/node_modules/@earendil-works/pi-tui").is_dir(),
                     "Requires macOS and the locked Lounge runtime")
class CodexDispatchTest(TaskSessionFixture, unittest.TestCase):
    def prepare_dispatch(self):
        subprocess.run(["git", "-C", self.repo, "add", "."], check=True)
        subprocess.run(["git", "-C", self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com",
                        "commit", "-qm", "initial"], check=True)
        access = ("--harness", "codex", "--operation", "read", "--operation", "write", "--operation", "shell")
        for action in (("project", "grant", "demo", *access),
                       ("door", "scope", "codex-ready", "--project", "demo", "--role", "minimal-coding", *access)):
            plan = self.command(*action)["plan"]
            self.command(*action, "--apply", plan["digest"])
        self.addCleanup(lambda: self.command("task", "stop"))
        self.command("task", "start", "demo", "--id", "development")

    def configure_endpoint(self, outside, *, shell=True, blocking_input=""):
        write_command = ("printf 'Codex wrote this' > codex-result.txt; "
                         f"cat {shlex.quote(str(outside))}; "
                         f"printf forbidden > {shlex.quote(str(outside))}; true")
        requests, release = self.requests, self.release

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                if self.path != "/v1/responses":
                    self.send_error(404)
                    return
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(request)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def event(name, **fields):
                    self.wfile.write(f"data: {json.dumps({'type': name, **fields})}\n\n".encode())
                    self.wfile.flush()

                response_id = f"response-{len(requests)}"
                try:
                    event("response.created", response={"id": response_id})
                    if len(requests) == 1 and shell:
                        event("response.output_item.done", item={
                            "type": "function_call", "call_id": "write", "name": "exec_command",
                            "arguments": json.dumps({"cmd": write_command, "login": False}),
                        })
                    else:
                        item = {"id": "answer", "type": "message", "role": "assistant",
                                "content": [{"type": "output_text", "text": ""}]}
                        event("response.output_item.added", item=item)
                        event("response.output_text.delta", delta="Codex stream ready")
                        if not blocking_input or blocking_input in json.dumps(request.get("input", [])[-1:]):
                            release.wait(timeout=25)
                        item["content"][0]["text"] = "Codex stream ready and finished."
                        event("response.output_item.done", item=item)
                    event("response.completed", response={"id": response_id, "usage": {
                        "input_tokens": 0, "input_tokens_details": None, "output_tokens": 0,
                        "output_tokens_details": None, "total_tokens": 0,
                    }})
                except (BrokenPipeError, ConnectionResetError):
                    pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.release.set)
        native = self.root / "native-codex"
        native.mkdir()
        (native / "config.toml").write_text(
            'model = "gpt-5.4"\nmodel_provider = "lounge_fixture"\n'
            '[model_providers.lounge_fixture]\nname = "Lounge test"\nwire_api = "responses"\n'
            f'base_url = "http://127.0.0.1:{server.server_port}/v1"\n'
            'env_key = "LOUNGE_FIXTURE_CODEX_KEY"\nrequest_max_retries = 0\nstream_max_retries = 0\n'
        )
        self.env.update(CODEX_HOME=str(native), LOUNGE_FIXTURE_CODEX_KEY="offline-fixture")
        return native

    @unittest.skipUnless(supported_codex(), "Requires Codex CLI 0.172.0")
    def test_interrupted_codex_history_pages_and_resumes_the_original_thread(self):
        native = self.configure_endpoint(self.root / "unused", shell=False, blocking_input="Pause this Codex turn")
        self.prepare_dispatch()
        proposal = self.command("task", "dispatch-propose", "development", "--scope", "codex-ready",
                                "--harness", "codex", "--role", "minimal-coding", "--instructions", "Original Codex input")["dispatch"]
        approved = self.command("task", "dispatch-decide", "development", proposal["id"], proposal["digest"], "approve")
        run = approved["receipt"]["runId"]
        show = ("task", "dispatch-show", "development", proposal["id"])
        history = ("task", "dispatch-history", "development", proposal["id"])
        continuation = ("task", "dispatch-continue", "development", proposal["id"], run)

        def settled():
            view = self.command(*show)
            return view["dispatch"] if view["dispatch"]["state"] != "running" else None

        original = self.wait_for(settled)
        self.assertEqual(original["state"], "complete", original)
        for index, message in enumerate(("Next Codex question 1", "Next Codex question 2", "Next Codex question 3",
                                         "Pause this Codex turn")):
            self.command(*continuation, "--request-id", f"followup-{index}", "--message", message)
            if index < 3:
                finished = self.wait_for(settled)
                self.assertEqual(finished["state"], "complete", finished)
        self.wait_for(lambda: "Codex stream ready" in self.command(*show)["output"])
        self.command("task", "stop")
        self.release.set()
        stopped = self.command(*show)["dispatch"]
        self.assertEqual(stopped["state"], "unknown", stopped)
        self.assertEqual(stopped["stopEvidence"], "confirmed", stopped)
        paths = list(native.glob("sessions/**/*.jsonl"))
        self.assertEqual(len(paths), 1, paths)
        before = paths[0].read_bytes()
        page = self.command(*history)
        self.assertNotIn("continueBlocked", page, page)
        self.assertIn("Pause this Codex turn", str(page), page)
        earlier = self.command(*history, "--cursor", page["nextCursor"])
        self.assertIn("Original Codex input", str(earlier), earlier)
        terminal = self.terminal("task", "connect", "development", height=37)
        self.expect(terminal, "Send to Lounge")
        os.write(terminal[1], b"\x1b[17~")
        self.expect(terminal, "unknown · demo")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "h History")
        os.write(terminal[1], b"h")
        self.expect(terminal, ("Codex history · unknown", "o Older"))
        os.write(terminal[1], b"o")
        self.expect(terminal, "Original Codex input")
        self.assertEqual(len(self.requests), 5)
        self.assertEqual(paths[0].read_bytes(), before)
        os.write(terminal[1], b"r")
        self.expect(terminal, "New message to Codex")
        os.write(terminal[1], b"Continue Codex after daemon restart\r")

        def resumed():
            row = settled()
            return row if row and row["continuation"]["requestId"] != "followup-3" else None

        complete = self.wait_for(resumed)
        self.assertEqual(complete["state"], "complete", complete)
        for key in ("threadId", "sessionId", "codexHome", "model", "modelProvider"):
            self.assertEqual(complete["codex"][key], original["codex"][key])
        self.assertNotEqual(complete["codex"]["turnId"], stopped["codex"]["turnId"])
        self.assertEqual(complete["receipt"], approved["receipt"])
        self.assertEqual(len(self.requests), 6)
        last_input = self.requests[-1]["input"]
        self.assertIn("Original Codex input", str(last_input))
        self.assertIn("Continue Codex after daemon restart", str(last_input[-1]))
        self.assertEqual(list(native.glob("sessions/**/*.jsonl")), paths)

    @unittest.skipUnless(supported_codex(), "Requires Codex CLI 0.172.0")
    def test_real_codex_turn_keeps_native_identity_across_tui_disconnect(self):
        outside = self.root / "secret.txt"
        outside.write_text("OUTSIDE CONTENT")
        native = self.configure_endpoint(outside)
        (self.repo / "Development.md").write_text("Registered workspace guidance for Codex fixture.\n")
        update = ("project", "update", "demo", "--guidance", "Development.md")
        plan = self.command(*update)["plan"]
        self.command(*update, "--apply", plan["digest"])
        self.prepare_dispatch()

        terminal = self.terminal("task", "connect", "development", height=36)
        self.expect(terminal, "Send to Lounge")
        os.write(terminal[1], b"\x1b[17~")
        self.expect(terminal, "c New Codex dispatch")
        os.write(terminal[1], b"c")
        self.expect(terminal, "Approved Codex scope")
        os.write(terminal[1], b"codex-ready\r")
        self.expect(terminal, "Approved role")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "Git starting point")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "Instructions to Codex")
        os.write(terminal[1], "修改仓库里的验收文件\r".encode())
        self.expect(terminal, "F8 Approve")
        [dispatch] = self.command("task", "dispatch-list", "development")["dispatches"]
        self.assertEqual(dispatch["state"], "pending")
        self.assertEqual(self.requests, [])
        self.assertFalse((native / "sessions").exists())

        def read_run():
            return self.command("task", "dispatch-show", "development", dispatch["id"])

        os.write(terminal[1], b"\x1b[19~")
        self.expect(terminal, "Codex dispatch · running")
        os.write(terminal[1], b"\x1b[F")
        self.expect(terminal, "Codex stream ready", timeout=16)
        running = read_run()
        self.assertEqual(running["dispatch"]["state"], "running", running)
        identity = running["dispatch"]["codex"]
        self.assertEqual(identity["codexHome"], str(native))
        self.assertEqual(identity["cwd"], dispatch["target"]["worktree"])
        self.assertEqual(identity["sandbox"], "workspaceWrite")
        self.assertEqual(identity["turnStatus"], "inProgress")
        self.assertTrue(identity["threadId"])
        self.assertTrue(identity["turnId"])

        terminal[0].kill()
        terminal[0].wait(timeout=5)
        reconnected = self.terminal("task", "connect", "development", height=36)
        self.expect(reconnected, "Send to Lounge")
        os.write(reconnected[1], b"\x1b[17~")
        self.expect(reconnected, "running · demo")
        os.write(reconnected[1], b"\r")
        self.expect(reconnected, "Codex thread")
        os.write(reconnected[1], b"\x1b[F")
        self.expect(reconnected, "Codex stream ready")
        self.assertEqual(read_run()["dispatch"]["codex"], identity)
        self.release.set()
        self.expect(reconnected, "Codex stream ready and finished.")

        def settled():
            view = read_run()
            return view if view["dispatch"]["state"] != "running" else None

        complete = self.wait_for(settled)
        self.assertEqual(complete["dispatch"]["state"], "complete", complete)
        self.assertEqual(complete["dispatch"]["codex"]["turnId"], identity["turnId"])
        self.assertEqual(complete["dispatch"]["codex"]["turnStatus"], "completed")
        self.assertEqual(complete["dispatch"]["stopEvidence"], "tool-processes-unconfirmed")
        history = self.command("task", "dispatch-history", "development", dispatch["id"])
        self.assertIn("Old Shell processes could not be confirmed stopped", history["continueBlocked"], history)
        run = complete["dispatch"]["receipt"]["runId"]
        self.command("task", "dispatch-continue", "development", dispatch["id"], run,
                     "--request-id", "unconfirmed-shell", "--message", "Do not run", code=4)
        self.assertTrue(Path(identity["historyPath"]).is_file(), identity)
        self.assertEqual((Path(identity["cwd"]) / "codex-result.txt").read_text(), "Codex wrote this")
        self.assertFalse((self.repo / "codex-result.txt").exists())
        self.assertEqual(outside.read_text(), "OUTSIDE CONTENT")
        self.assertNotIn("OUTSIDE CONTENT", json.dumps(self.requests))
        self.assertEqual(len(self.requests), 2)
        first_request = json.dumps(self.requests[0], ensure_ascii=False)
        self.assertIn("Selected task role: Minimal Coding", first_request)
        self.assertIn("Registered workspace guidance for Codex fixture.", first_request)
        self.assertIn("修改仓库里的验收文件", json.dumps(self.requests[0], ensure_ascii=False))

    def test_disconnected_turn_keeps_unknown_public_state_without_resending(self):
        native = self.root / "fake-native"
        native.mkdir()
        tools = self.root / "tools"
        tools.mkdir()
        fixture = Path(__file__).with_name("fixtures") / "codex-disconnect.py"
        command = tools / "codex"
        command.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(fixture))} \"$@\"\n")
        command.chmod(0o700)
        self.env.update(CODEX_HOME=str(native), PATH=f"{tools}:{self.env['PATH']}")
        self.prepare_dispatch()
        dispatch = self.command("task", "dispatch-propose", "development", "--scope", "codex-ready",
                                "--harness", "codex", "--role", "minimal-coding", "--instructions", "Check a file")["dispatch"]
        self.assertFalse((native / "starts").exists())
        approve = ("task", "dispatch-decide", "development", dispatch["id"], dispatch["digest"], "approve")
        receipt = self.command(*approve)["receipt"]

        def settled():
            view = self.command("task", "dispatch-show", "development", dispatch["id"])
            return view if view["dispatch"]["state"] != "running" else None

        result = self.wait_for(settled)["dispatch"]
        self.assertEqual(result["state"], "unknown", result)
        self.assertEqual(result["codex"]["threadId"], "test-thread")
        self.assertEqual(result["codex"]["turnId"], "test-turn")
        self.assertEqual(self.command(*approve)["receipt"], receipt)
        self.command("task", "stop")
        self.assertEqual(settled()["dispatch"], result)
        self.assertEqual((native / "starts").read_text(), "app-server\n")
        events = self.command("task", "events", "development", "--after", "0")["events"]
        self.assertTrue(any(event["type"] == "dispatch.updated" and event["state"] == "unknown"
                            and event["runId"] == receipt["runId"] for event in events))

    @unittest.skipUnless(supported_codex() and shutil.which("tmux"), "Requires Codex CLI 0.172.0 and tmux")
    def test_one_composer_routes_chinese_to_the_open_native_session_with_independent_drafts(self):
        def reply(_):
            yield {"role": "assistant", "content": "\n".join(f"History line {i:02}" for i in range(45))}, "stop"

        self.model_endpoint(reply)
        chat_requests, self.requests = self.requests, []
        self.configure_endpoint(self.root / "unused", shell=False)
        subprocess.run(["git", "-C", self.repo, "branch", "-m", "lounge-base"], check=True)
        self.prepare_dispatch()
        other = self.root / "second"
        subprocess.run(["git", "init", "-q", "-b", "codex-base", other], check=True)
        subprocess.run(["git", "-C", other, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com",
                        "commit", "-qm", "initial", "--allow-empty"], check=True)
        for change in (
            ("project", "add", "other", "--path", str(other)),
            ("project", "grant", "other", "--harness", "codex", "--operation", "read", "--operation", "write",
             "--operation", "shell"),
            ("door", "scope", "other-codex", "--project", "other", "--role", "minimal-coding",
             "--harness", "codex", "--operation", "read", "--operation", "write", "--operation", "shell"),
            ("project", "grant", "demo", "--harness", "pi", "--operation", "read"),
            ("door", "scope", "pi-ready", "--project", "demo", "--role", "minimal-coding",
             "--harness", "pi", "--operation", "read"),
        ):
            self.command(*change, "--apply", self.command(*change)["plan"]["digest"])
        self.command("task", "add-repository", "development", "other")

        def propose(project, scope, harness, instructions):
            return self.command("task", "dispatch-propose", "development", "--project", project, "--scope", scope,
                                "--harness", harness, "--role", "minimal-coding", "--instructions", instructions)["dispatch"]

        def approve(dispatch):
            return self.command("task", "dispatch-decide", "development", dispatch["id"], dispatch["digest"], "approve")

        def settled(dispatch):
            def view():
                result = self.command("task", "dispatch-show", "development", dispatch["id"])["dispatch"]
                return result if result["state"] != "running" else None

            result = self.wait_for(view)
            self.assertEqual(result["state"], "complete", result)
            return result

        self.command("task", "send", "development", "--message", "Build up Lounge history")
        pi = propose("demo", "pi-ready", "pi", "Pi initial message")
        approve(pi)
        pi_initial = settled(pi)
        codex = propose("other", "other-codex", "codex", "Codex initial message")
        approve(codex)
        self.wait_for(lambda: self.requests)

        def tmux(*args, check=True):
            return subprocess.run(["tmux", "-f", "/dev/null", "-S", self.root / "input.sock", *args],
                                  env=self.env, cwd=self.root, capture_output=True, text=True, timeout=5,
                                  check=check).stdout

        self.addCleanup(lambda: tmux("kill-server", check=False))
        tmux("new-session", "-d", "-x", "112", "-y", "30", "-s", "input",
             "exec " + shlex.join(map(str, [CLI, "--home", self.home, "task", "connect", "development"])))

        def screen():
            return tmux("capture-pane", "-p", "-t", "input")

        def expect(*strings):
            def present():
                pane = screen()
                return all(text in pane for text in strings)

            try:
                self.wait_for(present)
            except AssertionError:
                self.fail(f"Expected {strings!r} in tmux pane:\n{screen()}")

        def keys(*keys):
            tmux("send-keys", "-t", "input", *keys)

        def type_text(text):
            keys("-l", text)

        def visible_history():
            return [line[line.index("History line"):] for line in screen().splitlines() if "History line" in line]

        expect("Send to Lounge", "demo · lounge-base", "Codex ", "Pi ", "History line 44")
        type_text("  大厅的草稿")
        keys("PageUp")
        self.wait_for(lambda: "History line 44" not in screen())
        history = visible_history()
        self.assertTrue(history)

        keys("Tab", "Down", "Down", "Down", "Down", "Enter")
        expect("Send to Codex", "other · detached", "Codex stream ready")
        type_text("  给考德克斯")
        keys("Enter")
        expect("This run is already active", "给考德克斯")
        self.assertEqual(len(self.requests), 1)
        keys("Tab", "Up", "Up", "Up", "Up", "Enter")
        expect("Send to Lounge", "大厅的草稿", *history)

        self.release.set()
        codex_initial = settled(codex)
        propose("other", "other-codex", "codex", "Approval in a different repository")
        expect("1 pending approvals", "大厅的草稿")
        self.assertEqual(visible_history(), history)

        keys("Tab", "Down", "Down")
        expect("Send to Lounge", "大厅的草稿")
        keys("Enter")
        expect("Send to Pi", "demo · detached")
        self.assertNotIn("大厅的草稿", screen())
        type_text("  给派")
        tmux("resize-window", "-t", "input", "-x", "46", "-y", "22")
        keys("Tab", "Down", "Down")
        expect("Send to Pi", "给派", "Repository other")
        keys("Enter")
        expect("Send to Codex", "other · detached", "Codex stream ready and finished.", "给考德克斯")
        self.assertNotIn("给派", screen())
        keys("Tab", "Up", "Up", "Up", "Up", "Enter")
        expect("Send to Lounge", "大厅的草稿", *history[:5])
        self.assertEqual(visible_history()[:5], history[:5], screen())
        type_text("，续写  ")
        keys("Enter")
        self.wait_for(lambda: len(chat_requests) == 3)

        keys("Tab", "Down", "Down", "Enter")
        expect("Send to Pi", "给派")
        type_text("，续写  ")
        keys("Enter")
        self.wait_for(lambda: len(chat_requests) == 4)
        pi_final = settled(pi)

        keys("Tab", "Down", "Down", "Enter")
        expect("Send to Codex", "给考德克斯")
        type_text("，续写  ")
        keys("Enter")
        self.wait_for(lambda: len(self.requests) == 2)
        codex_final = settled(codex)

        def chat_users(request):
            contents = [message["content"] for message in request["messages"] if message["role"] == "user"]
            return [content if isinstance(content, str) else "".join(part["text"] for part in content)
                    for content in contents]

        self.assertEqual(chat_users(chat_requests[2]), ["Build up Lounge history", "  大厅的草稿，续写  "])
        self.assertEqual(chat_users(chat_requests[3]), ["Pi initial message", "  给派，续写  "])
        codex_users = [content["text"] for item in self.requests[1]["input"] if item.get("role") == "user"
                       for content in item["content"] if content.get("type") == "input_text"
                       and not content["text"].startswith("<environment_context>")]
        self.assertEqual(codex_users, ["Codex initial message", "  给考德克斯，续写  "])
        self.assertEqual(pi_initial["sessionPath"], pi_final["sessionPath"])
        self.assertEqual(codex_initial["codex"]["threadId"], codex_final["codex"]["threadId"])
        self.assertNotEqual(codex_initial["codex"]["turnId"], codex_final["codex"]["turnId"])
