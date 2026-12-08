from contextlib import closing
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import unittest
from uuid import uuid4

import test_codex_dispatch
from test_task_session import CLI, TaskSessionFixture


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("node")
                     and (CLI.parents[1] / "runtime/node_modules/@earendil-works/pi-tui").is_dir(),
                     "Requires macOS and the locked Lounge runtime")
class DispatchHandoffTest(TaskSessionFixture, unittest.TestCase):
    def pi_dispatch(self, instructions):
        dispatch = self.command("task", "dispatch-propose", "development", "--scope", "ready",
                                "--role", "minimal-coding", "--instructions", instructions)["dispatch"]
        return self.command("task", "dispatch-decide", "development", dispatch["id"], dispatch["digest"],
                            "approve")["dispatch"]

    def codex_dispatch(self, instructions):
        dispatch = self.command("task", "dispatch-propose", "development", "--scope", "codex-ready",
                                "--harness", "codex", "--role", "minimal-coding", "--instructions", instructions)["dispatch"]
        return self.command("task", "dispatch-decide", "development", dispatch["id"], dispatch["digest"],
                            "approve")["dispatch"]

    def read_dispatch(self, dispatch):
        return self.command("task", "dispatch-show", "development", dispatch["id"])["dispatch"]

    def codex_native(self, method, dispatch, **params):
        return self.rpc(method, id="development", dispatch=dispatch["id"], **params)

    def handoff(self, action, dispatch, *args, **kwargs):
        return self.command("task", f"dispatch-handoff-{action}", "development", dispatch["id"], *args, **kwargs)

    def authorize_codex(self):
        access = ("--harness", "codex", "--operation", "read", "--operation", "write", "--operation", "shell")
        for action in (("project", "grant", "demo", *access),
                       ("door", "scope", "codex-ready", "--project", "demo", "--role", "minimal-coding", *access)):
            plan = self.command(*action)["plan"]
            self.command(*action, "--apply", plan["digest"])

    @unittest.skipUnless(shutil.which("tmux") and shutil.which("pi"), "Requires tmux and Pi")
    def test_terminal_takeover_reviews_and_preserves_the_original_worktree(self):
        def tools(request):
            if not any(message["role"] == "tool" for message in request["messages"]):
                return [("write", {"path": "handoff.txt", "content": "work from dispatch\n"})]
            return []

        self.model_endpoint(tool_round=tools)
        self.env["PI_OFFLINE"] = "1"
        real_tmux = shutil.which("tmux")
        tools_dir = self.root / "tools"
        tools_dir.mkdir()
        fail_once = self.root / "fail-tmux-start"
        wrapper = tools_dir / "tmux"
        wrapper.write_text(f"#!/bin/sh\nfor arg do\n"
                           f"  if [ \"$arg\" = new-session ] && [ -f {shlex.quote(str(fail_once))} ]; then\n"
                           f"    rm {shlex.quote(str(fail_once))}; echo 'fixture launch failed' >&2; exit 1\n"
                           f"  fi\ndone\nexec {shlex.quote(real_tmux)} \"$@\"\n")
        wrapper.chmod(0o755)
        self.env["PATH"] = f"{tools_dir}:{self.env['PATH']}"
        self.prepare_dispatch()
        for command in (("preset", "install", "minimal-coding", "--harness", "pi"),
                        ("preset", "use", "minimal-coding", "--harness", "pi", "--task", "ready", "--allow-fallback")):
            plan = self.command(*command)["plan"]
            self.command(*command, "--apply", plan["digest"])
        source = self.pi_dispatch("Continue with the dirty checkout")
        worktree = Path(source["target"]["worktree"])
        self.wait_for(lambda: (worktree / "handoff.txt").exists())
        self.handoff("request", source, "--terminal", "--scope", "ready", "--role", "minimal-coding")
        self.assertEqual(self.handoff("preview", source)["handoff"]["state"], "waiting")
        self.release.set()
        self.wait_for(lambda: self.read_dispatch(source)["state"] == "complete")
        preview = self.handoff("preview", source)["handoff"]
        self.assertEqual(preview["state"], "review", preview)
        self.assertEqual(preview["brief"]["source"]["runId"], source["receipt"]["runId"])
        self.assertEqual(preview["terminalReview"]["cwd"], str(worktree))
        self.handoff("confirm", source, "wrong-digest", code=4)
        self.assertEqual(self.command("task", "terminal-list", "--workspace")["terminals"], [])
        digest = preview["terminalReview"]["digest"]
        config = Path(self.env["PI_CODING_AGENT_DIR"]) / "models.json"
        original = config.read_bytes()
        config.write_bytes(original + b"\n")
        self.handoff("confirm", source, digest, code=4)
        self.assertNotIn("writeRevokedAt", self.read_dispatch(source))
        self.assertEqual(self.command("task", "terminal-list", "--workspace")["terminals"], [])
        config.write_bytes(original)
        preview = self.handoff("preview", source)["handoff"]
        digest = preview["terminalReview"]["digest"]
        fail_once.touch()
        failed = self.handoff("confirm", source, digest)
        self.assertEqual(failed["handoff"]["terminalLaunch"], "failed", failed)
        self.assertIn("fixture launch failed", failed["handoff"]["diagnostic"])
        self.assertIn("writeRevokedAt", self.read_dispatch(source))
        self.assertEqual(self.command("task", "terminal-list", "--workspace")["terminals"], [])
        rereview = self.handoff("preview", source)["handoff"]
        self.assertEqual(rereview["terminalLaunch"], "review")
        self.assertNotEqual(rereview["terminalId"], preview["terminalId"])
        self.handoff("confirm", source, digest, code=4)
        new_digest = rereview["terminalReview"]["digest"]
        result = self.handoff("confirm", source, new_digest)
        native = result["terminal"]
        self.addCleanup(self.command, "task", "terminal-stop", native["id"])
        self.assertEqual(result["handoff"]["state"], "transferred")
        self.assertEqual(native["cwd"], str(worktree))
        self.assertEqual(native["taskId"], "development")
        self.assertEqual(self.handoff("confirm", source, new_digest)["terminal"]["panePid"], native["panePid"])
        self.command("task", "dispatch-continue", "development", source["id"], source["receipt"]["runId"],
                     "--request-id", "former-writer", "--message", "Resume without approval", code=4)
        self.assertEqual((worktree / "handoff.txt").read_text(), "work from dispatch\n")
        self.assertFalse((self.repo / "handoff.txt").exists())
        attached = self.terminal("task", "terminal-open", native["id"])
        self.expect(attached, "final-portion", timeout=20)
        os.write(attached[1], b"\x04")
        self.wait_for(lambda: self.command("task", "terminal-list", "--workspace")
                      ["terminals"][0]["status"] == "exited")
        resumed = self.command("task", "terminal-resume", native["id"], "--project", "demo")["terminal"]
        self.addCleanup(self.command, "task", "terminal-stop", resumed["id"])
        self.assertEqual((resumed["cwd"], resumed["taskId"]), (str(worktree), "development"))

    @unittest.skipUnless(test_codex_dispatch.supported_codex(), "Requires Codex CLI with app-server capability on macOS")
    def test_pi_boundary_and_independent_codex_approval_transfer_the_dirty_checkout(self):
        native = test_codex_dispatch.CodexDispatchTest.configure_endpoint(self, self.root / "unreadable")
        codex_requests = self.requests
        self.requests = []

        def tools(request):
            if not any(message["role"] == "tool" for message in request["messages"]):
                return [("write", {"path": "pi-result.txt", "content": "Uncommitted Pi work\n"})]
            return []

        self.model_endpoint(tool_round=tools)
        self.prepare_dispatch(scope=("read", "write"))
        self.authorize_codex()
        source = self.pi_dispatch("Preserve the fixture and complete the pending change")
        worktree = Path(source["target"]["worktree"])
        self.wait_for(lambda: (worktree / "pi-result.txt").is_file())
        target = ("--scope", "codex-ready", "--role", "minimal-coding")
        terminal = self.terminal("task", "connect", "development", height=48)
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], b"/dispatch\r")
        self.expect(terminal, ("demo", "运行中"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "w 交接给 Codex")
        os.write(terminal[1], b"w")
        self.expect(terminal, "Codex 已获写权限的范围")
        os.write(terminal[1], b"codex-ready\r")
        self.expect(terminal, "Codex 已获批准的角色")
        os.write(terminal[1], b"\r")
        self.expect(terminal, ("等待 Pi 当前回合结束", "x 取消交接"))
        request = self.handoff("show", source)["handoff"]
        self.assertEqual(request["state"], "waiting", request)
        self.assertEqual(self.handoff("preview", source)["handoff"]["state"], "waiting")
        self.assertFalse((native / "sessions").exists())
        os.write(terminal[1], b"x")
        self.expect(terminal, ("交接  已取消", "n 新建交接"))
        self.assertEqual(self.handoff("show", source)["handoff"]["state"], "cancelled")
        self.handoff("request", source, *target)
        self.release.set()
        self.wait_for(lambda: self.read_dispatch(source)["state"] == "complete")
        self.expect(terminal, "p 预览交接")
        os.write(terminal[1], b"p")
        self.expect(terminal, ("Lounge 派遣审批", "a 批准", "交接摘要"))
        preview = self.handoff("show", source)
        self.assertEqual(preview["handoff"]["state"], "review", preview)
        brief = preview["handoff"]["brief"]
        self.assertEqual(brief["source"]["runId"], source["receipt"]["runId"])
        self.assertEqual(brief["worktree"], str(worktree))
        self.assertIn("complete the pending change", brief["summary"]["goal"])
        self.assertTrue(brief["digest"])
        pending = preview["dispatch"]
        self.assertEqual(pending["state"], "pending")
        self.assertEqual(pending["target"]["worktree"], str(worktree))
        self.assertEqual(pending["authority"]["scope"], "codex-ready")
        self.assertFalse((native / "sessions").exists())
        self.command("task", "dispatch-continue", "development", source["id"], source["receipt"]["runId"],
                     "--request-id", "old-writer", "--message", "Resume Pi", code=4)

        config = native / "config.toml"
        original_config = config.read_text()
        config.write_text(original_config + '\n[mcp_servers.unapproved]\ncommand = "/usr/bin/false"\n')
        os.write(terminal[1], b"a")
        self.wait_for(lambda: self.read_dispatch(pending)["state"] == "failed", terminal=terminal)
        failed = self.handoff("show", source)["handoff"]
        self.assertIn("Retry the Codex dispatch with a new approval", failed["recovery"])
        self.assertEqual((worktree / "pi-result.txt").read_text(), "Uncommitted Pi work\n")
        self.assertEqual(codex_requests, [])
        config.write_text(original_config)
        retried = self.handoff("retry", source)
        self.assertNotEqual(retried["dispatch"]["id"], pending["id"])
        pending = retried["dispatch"]
        self.assertEqual(pending["state"], "pending")
        self.assertEqual(codex_requests, [])
        self.command("task", "dispatch-decide", "development", pending["id"], pending["digest"], "approve")
        self.wait_for(lambda: (worktree / "codex-result.txt").is_file())
        self.wait_for(lambda: self.read_dispatch(pending)["state"] == "complete")
        self.assertEqual((worktree / "pi-result.txt").read_text(), "Uncommitted Pi work\n")
        self.assertFalse((self.repo / "pi-result.txt").exists())
        transferred = self.handoff("show", source)["handoff"]
        self.assertEqual(transferred["state"], "transferred")
        self.assertEqual(transferred["dispatchId"], pending["id"])
        self.assertEqual(self.read_dispatch(pending)["writeEpoch"], 3)
        self.assertIn("uncommitted changes", str(codex_requests[0]["input"]))
        self.assertIn("complete the pending change", str(codex_requests[0]["input"]))
        self.command("task", "dispatch-continue", "development", source["id"], source["receipt"]["runId"],
                     "--request-id", "transferred", "--message", "Resume Pi", code=4)

    @unittest.skipUnless(test_codex_dispatch.supported_codex(), "Requires Codex CLI with app-server capability on macOS")
    def test_active_pi_stop_waits_for_human_confirmation(self):
        def tools(request):
            if not any(message["role"] == "tool" for message in request["messages"]):
                return [("write", {"path": "existing.txt", "content": "Pi stopped here\n"})]
            return []

        def respond(_request):
            yield {"role": "assistant", "content": "Waiting for stop"}, None
            self.release.wait()
            yield {}, "stop"

        self.model_endpoint(respond=respond, tool_round=tools)
        self.prepare_dispatch(scope=("read", "write"))
        self.authorize_codex()
        source = self.pi_dispatch("Preserve and build on the existing work")
        worktree = Path(source["target"]["worktree"])
        self.wait_for(lambda: any(request["messages"][-1]["role"] == "tool" for request in self.requests))
        self.handoff("request", source, "--scope", "codex-ready", "--role", "minimal-coding")
        terminal = self.terminal("task", "connect", "development", height=48)
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], b"/dispatch\r")
        self.expect(terminal, ("demo", "运行中"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "w 交接给 Codex")
        os.write(terminal[1], b"w")
        self.expect(terminal, "s 停止 Pi 回合")
        os.write(terminal[1], b"s")
        self.expect(terminal, "Enter 确认停止")
        self.assertEqual(self.read_dispatch(source)["state"], "running")
        os.write(terminal[1], b"\r")
        self.wait_for(lambda: self.read_dispatch(source)["state"] == "interrupted")
        self.assertEqual(self.read_dispatch(source)["stopEvidence"], "confirmed")
        self.expect(terminal, "p 预览交接")
        os.write(terminal[1], b"p")
        self.expect(terminal, ("交接摘要", "a 批准"))
        self.assertEqual((worktree / "existing.txt").read_text(), "Pi stopped here\n")
        self.assertEqual(self.handoff("show", source)["dispatch"]["state"], "pending")

    def test_handoff_cannot_transfer_if_a_pi_shell_child_detached(self):
        # Set a new process group, close the inherited pipes, and remain live after the invoking Shell exits.
        perl = ("my $pid = fork(); die $! unless defined($pid); exit 0 if $pid; "
                "POSIX::setsid() >= 0 or die $!; close STDOUT; close STDERR; "
                "open my $pidfile, '>', 'detached.pid' or die $!; print $pidfile $$; close $pidfile; sleep 25;")
        command = f"exec /usr/bin/perl -MPOSIX -e {shlex.quote(perl)}"

        def tools(request):
            if not any(message["role"] == "tool" for message in request["messages"]):
                return [("bash", {"command": command})]
            return []

        self.model_endpoint(tool_round=tools)
        self.prepare_dispatch()
        source = self.pi_dispatch("Check that background process stop is uncertain")
        worktree = Path(source["target"]["worktree"])
        pidfile = worktree / "detached.pid"
        self.wait_for(lambda: pidfile.exists() and pidfile.stat().st_size, timeout=25)
        pid = int(pidfile.read_text())
        self.addCleanup(lambda: subprocess.run(["kill", "-KILL", str(pid)], capture_output=True))
        self.assertEqual(os.getpgid(pid), pid)
        self.handoff("request", source, "--scope", "unused-when-blocked", "--role", "minimal-coding")
        self.release.set()
        self.wait_for(lambda: self.read_dispatch(source)["state"] == "complete")
        handed = self.handoff("preview", source)
        self.assertEqual(handed["handoff"]["state"], "blocked", handed)
        self.assertIn("Shell processes could not be confirmed stopped", handed["handoff"]["diagnostic"])
        self.assertIn(str(source["id"]), handed["handoff"]["recovery"])
        self.assertNotIn("dispatch", handed)
        self.assertNotIn("writeRevokedAt", self.read_dispatch(source))
        os.kill(pid, 0)
        self.assertEqual(len(self.command("task", "dispatch-list", "development")["dispatches"]), 1)

    @unittest.skipUnless(test_codex_dispatch.supported_codex(), "Requires Codex CLI with app-server capability on macOS")
    def test_codex_waits_for_native_approval_then_hands_dirty_checkout_to_pi(self):
        patch = "*** Begin Patch\n*** Add File: codex-edit.txt\n+Keep this Codex edit\n*** End Patch"
        test_codex_dispatch.CodexDispatchTest.configure_endpoint(self, self.root / "outside", patch=patch,
                                                                followup_approval=True)
        self.requests = []

        def tools(request):
            if not any(message["role"] == "tool" for message in request["messages"]):
                return [("write", {"path": "pi-continuation.txt", "content": "Pi took over the worktree\n"})]
            return []

        self.model_endpoint(tool_round=tools)
        self.prepare_dispatch(scope=("read", "write"), role="daily-coding")
        self.authorize_codex()
        source = self.codex_dispatch("Keep the source edit and finish the pending change")
        worktree = Path(source["target"]["worktree"])
        terminal = self.terminal("task", "connect", "development", height=48)
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], b"/dispatch\r")
        self.expect(terminal, "c 新建 Codex 派遣")
        os.write(terminal[1], b"\r")
        self.expect(terminal, ("a 审阅原生请求", "w 交接给 Pi"), timeout=16)
        [approval] = self.codex_native("codex.requests", source)["result"]["requests"]
        self.assertEqual(approval["state"], "pending")
        source_file = worktree / "codex-edit.txt"
        self.assertEqual(source_file.read_text(), "Keep this Codex edit\n")
        os.write(terminal[1], b"w")
        self.expect(terminal, "Pi 已获写权限的范围")
        os.write(terminal[1], b"ready\r")
        self.expect(terminal, "Pi 已获批准的角色")
        os.write(terminal[1], b"\x01\x0bdaily-coding\r")
        self.expect(terminal, ("等待 Codex 当前回合结束", "s 停止 Codex 回合"))
        self.assertEqual(self.handoff("preview", source)["handoff"]["state"], "waiting")
        self.assertEqual(self.requests, [])
        os.write(terminal[1], b"s")
        self.expect(terminal, "Enter 确认停止")
        self.assertEqual(self.read_dispatch(source)["state"], "running")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "p 预览交接")
        source_after = self.read_dispatch(source)
        self.assertEqual(source_after["state"], "interrupted", source_after)
        self.assertEqual(source_after["stopEvidence"], "confirmed", source_after)
        [expired] = self.codex_native("codex.requests", source)["result"]["requests"]
        self.assertEqual(expired["id"], approval["id"])
        self.assertEqual(expired["state"], "expired")
        self.assertEqual(expired["result"], "declined")
        reply = self.codex_native("codex.answer", source, request=approval["id"], answer={"decision": "cancel"})
        self.assertEqual(reply["error"]["code"], 4)
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "a 审阅原生请求")
        os.write(terminal[1], b"a")
        self.expect(terminal, "Codex 原生请求")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "原生请求  已失效")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "Codex 原生请求")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "a 审阅原生请求")
        os.write(terminal[1], b"w")
        self.expect(terminal, "p 预览交接")
        os.write(terminal[1], b"p")
        self.expect(terminal, ("交接摘要", "a 批准"))
        preview = self.handoff("show", source)
        target = preview["dispatch"]
        self.assertEqual(preview["handoff"]["brief"]["source"]["boundary"], source_after["codex"]["turnId"])
        self.assertEqual(target["target"]["worktree"], str(worktree))
        self.assertEqual(target["harness"], "pi")
        self.assertEqual(target["role"], "daily-coding")
        self.assertEqual(target["authority"]["scope"], "ready")
        self.assertNotIn("shell", target["tools"])
        self.assertEqual(self.requests, [])
        self.assertNotIn("writeRevokedAt", self.read_dispatch(source))
        self.release.set()
        os.write(terminal[1], b"a")
        self.wait_for(lambda: self.read_dispatch(target)["state"] == "complete", terminal=terminal)
        self.assertEqual(source_file.read_text(), "Keep this Codex edit\n")
        self.assertEqual((worktree / "pi-continuation.txt").read_text(), "Pi took over the worktree\n")
        self.assertFalse((self.repo / "codex-edit.txt").exists())
        self.assertIn("Keep the source edit and finish the pending change", str(self.requests[0]["messages"]))
        self.assertIn("uncommitted changes", str(self.requests[0]["messages"]))
        self.assertNotIn("Ask before running the fixture command", str(self.requests[0]["messages"]))
        self.assertNotIn("shell", json.dumps(self.requests[0]["tools"]))
        self.assertEqual(self.handoff("show", source)["handoff"]["state"], "transferred")
        self.command("task", "dispatch-continue", "development", source["id"], source["receipt"]["runId"],
                     "--message", "Try to write again", "--request-id", "revoked-codex", code=4)

    @unittest.skipUnless(test_codex_dispatch.supported_codex(), "Requires Codex CLI with app-server capability on macOS")
    def test_detached_codex_shell_blocks_pi_through_daemon_restart(self):
        compiler = subprocess.run(["/usr/bin/xcrun", "--find", "clang"], capture_output=True, text=True)
        if compiler.returncode != 0:
            self.skipTest("Requires the macOS command line tools to compile the detached child fixture")
        subprocess.run(["/usr/bin/xcrun", "--sdk", "macosx", "clang", "-x", "c", "-o", self.repo / "detach-fixture", "-"],
                       input="""#include <stdio.h>
#include <unistd.h>
int main(void) {
    pid_t child = fork();
    if (child != 0) return child < 0;
    if (setsid() < 0) return 2;
    close(0);
    close(1);
    close(2);
    FILE *pidfile = fopen("detached.pid", "w");
    if (!pidfile) return 3;
    fprintf(pidfile, "%d\\n", getpid());
    fclose(pidfile);
    sleep(45);
    return 0;
}
""", text=True, check=True)
        test_codex_dispatch.CodexDispatchTest.configure_endpoint(self, shell_command="exec ./detach-fixture")
        self.prepare_dispatch(scope=("read", "write"))
        self.authorize_codex()
        source = self.codex_dispatch("Run the background fixture")
        worktree = Path(source["target"]["worktree"])
        pidfile = worktree / "detached.pid"
        self.wait_for(lambda: pidfile.exists() and pidfile.stat().st_size, timeout=25)
        pid = int(pidfile.read_text())
        self.addCleanup(lambda: subprocess.run(["kill", "-KILL", str(pid)], capture_output=True))
        self.assertEqual(os.getpgid(pid), pid)
        self.release.set()
        self.wait_for(lambda: self.read_dispatch(source)["state"] == "complete")
        stopped = self.read_dispatch(source)
        self.assertEqual(stopped["stopEvidence"], "tool-processes-unconfirmed")
        os.kill(pid, 0)
        self.handoff("request", source, "--scope", "ready", "--role", "minimal-coding")
        self.command("task", "stop")
        blocked = self.handoff("preview", source)
        self.assertEqual(blocked["handoff"]["state"], "blocked")
        self.assertIn("Shell processes could not be confirmed stopped", blocked["handoff"]["diagnostic"])
        self.assertIn("Restart this Mac", blocked["handoff"]["recovery"])
        self.assertNotIn("dispatch", blocked)
        self.assertNotIn("writeRevokedAt", self.read_dispatch(source))
        self.assertEqual(len(self.command("task", "dispatch-list", "development")["dispatches"]), 1)
        os.kill(pid, 0)

        # Only a boot change on the same Mac may substitute for process evidence.
        self.command("task", "stop")
        os.kill(pid, signal.SIGKILL)
        db = next((self.root / "state").rglob("tasks.sqlite"))
        with closing(sqlite3.connect(db)) as state, state:
            state.execute("""UPDATE task_dispatch SET record = json_set(record,
                '$.codexBoot.host', 'different-host', '$.codexBoot.session', ?) WHERE id = ?""",
                (str(uuid4()), source["id"]))
        self.assertEqual(self.handoff("preview", source)["handoff"]["state"], "blocked")
        self.command("task", "stop")
        with closing(sqlite3.connect(db)) as state, state:
            state.execute("UPDATE task_dispatch SET record = json_set(record, '$.codexBoot.host', ?) WHERE id = ?",
                          (stopped["codexBoot"]["host"], source["id"]))
        review = self.handoff("preview", source)
        self.assertEqual(review["handoff"]["state"], "review")
        self.assertEqual(review["dispatch"]["state"], "pending")
        self.assertEqual(review["dispatch"]["target"]["worktree"], str(worktree))
        self.assertNotIn("writeRevokedAt", self.read_dispatch(source))

    @unittest.skipUnless(test_codex_dispatch.supported_codex(), "Requires Codex CLI with app-server capability on macOS")
    def test_codex_stops_its_native_background_terminal_after_the_turn(self):
        test_codex_dispatch.CodexDispatchTest.configure_endpoint(
            self, shell_command="echo $$ > managed.pid; exec /bin/sleep 45")
        self.prepare_dispatch(scope=("read", "write"))
        self.authorize_codex()
        source = self.codex_dispatch("Run the managed terminal fixture")
        pidfile = Path(source["target"]["worktree"]) / "managed.pid"
        self.wait_for(lambda: pidfile.exists() and pidfile.stat().st_size)
        pid = int(pidfile.read_text())
        self.addCleanup(lambda: subprocess.run(["kill", "-KILL", str(pid)], capture_output=True))
        os.kill(pid, 0)
        self.release.set()
        self.wait_for(lambda: self.read_dispatch(source)["state"] == "complete")
        self.wait_for(lambda: not self.process_exists(pid))
        self.assertEqual(self.read_dispatch(source)["stopEvidence"], "tool-processes-unconfirmed")

    @staticmethod
    def process_exists(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
