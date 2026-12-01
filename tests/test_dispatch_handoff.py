import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import unittest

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

    def read_dispatch(self, dispatch):
        return self.command("task", "dispatch-show", "development", dispatch["id"])["dispatch"]

    def handoff(self, action, dispatch, *args, **kwargs):
        return self.command("task", f"dispatch-handoff-{action}", "development", dispatch["id"], *args, **kwargs)

    def authorize_codex(self):
        access = ("--harness", "codex", "--operation", "read", "--operation", "write", "--operation", "shell")
        for action in (("project", "grant", "demo", *access),
                       ("door", "scope", "codex-ready", "--project", "demo", "--role", "minimal-coding", *access)):
            plan = self.command(*action)["plan"]
            self.command(*action, "--apply", plan["digest"])

    @unittest.skipUnless(test_codex_dispatch.supported_codex(), "Requires Codex CLI 0.172.0")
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
        self.expect(terminal, "Send to Lounge")
        os.write(terminal[1], b"\x1b[17~")
        self.expect(terminal, "running · demo")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "w Codex handoff")
        os.write(terminal[1], b"w")
        self.expect(terminal, "Approved writable Codex scope")
        os.write(terminal[1], b"codex-ready\r")
        self.expect(terminal, "Approved Codex role")
        os.write(terminal[1], b"\r")
        self.expect(terminal, ("Waiting for the current Pi turn to finish", "x Cancel handoff"))
        request = self.handoff("show", source)["handoff"]
        self.assertEqual(request["state"], "waiting", request)
        self.assertEqual(self.handoff("preview", source)["handoff"]["state"], "waiting")
        self.assertFalse((native / "sessions").exists())
        os.write(terminal[1], b"x")
        self.expect(terminal, ("Handoff  cancelled", "n New handoff"))
        self.assertEqual(self.handoff("show", source)["handoff"]["state"], "cancelled")
        self.handoff("request", source, *target)
        self.release.set()
        self.wait_for(lambda: self.read_dispatch(source)["state"] == "complete")
        self.expect(terminal, "p Preview handoff")
        os.write(terminal[1], b"p")
        self.expect(terminal, ("Lounge dispatch confirmation", "F8 Approve", "Handoff brief"))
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
        os.write(terminal[1], b"\x1b[19~")
        self.wait_for(lambda: self.read_dispatch(pending)["state"] == "failed")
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

    @unittest.skipUnless(test_codex_dispatch.supported_codex(), "Requires Codex CLI 0.172.0")
    def test_active_pi_stop_waits_for_human_confirmation(self):
        def tools(request):
            if not any(message["role"] == "tool" for message in request["messages"]):
                return [("write", {"path": "existing.txt", "content": "Pi stopped here\n"})]
            return []

        self.model_endpoint(tool_round=tools)
        self.prepare_dispatch(scope=("read", "write"))
        self.authorize_codex()
        source = self.pi_dispatch("Preserve and build on the existing work")
        worktree = Path(source["target"]["worktree"])
        self.wait_for(lambda: (worktree / "existing.txt").is_file())
        self.handoff("request", source, "--scope", "codex-ready", "--role", "minimal-coding")
        terminal = self.terminal("task", "connect", "development", height=48)
        self.expect(terminal, "Send to Lounge")
        os.write(terminal[1], b"\x1b[17~")
        self.expect(terminal, "running · demo")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "w Codex handoff")
        os.write(terminal[1], b"w")
        self.expect(terminal, "s Stop Pi turn")
        os.write(terminal[1], b"s")
        self.expect(terminal, "Enter Confirm stop")
        self.assertEqual(self.read_dispatch(source)["state"], "running")
        os.write(terminal[1], b"\r")
        self.wait_for(lambda: self.read_dispatch(source)["state"] == "interrupted")
        self.assertEqual(self.read_dispatch(source)["stopEvidence"], "confirmed")
        self.expect(terminal, "p Preview handoff")
        os.write(terminal[1], b"p")
        self.expect(terminal, ("Handoff brief", "F8 Approve"))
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
        self.wait_for(lambda: pidfile.exists() and pidfile.stat().st_size)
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
