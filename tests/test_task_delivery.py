import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from test_task_session import CLI, TaskSessionFixture


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("node")
                     and (CLI.parents[1] / "runtime/node_modules/@earendil-works/pi-tui").is_dir(),
                     "Requires macOS and the locked task runtime")
class TaskDeliveryTest(TaskSessionFixture, unittest.TestCase):
    def git(self, checkout, *args):
        return subprocess.check_output(
            ["git", "-C", checkout, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", *args],
            text=True, stderr=subprocess.PIPE,
        ).strip()

    def apply_plan(self, *args):
        return self.command(*args, "--apply", self.command(*args)["plan"]["digest"])

    def dispatch_result(self, project, scope):
        dispatch = self.command("task", "dispatch-propose", "development", "--project", project, "--scope", scope,
                                "--role", "minimal-coding", "--instructions", f"Prepare {project} result")["dispatch"]
        self.command("task", "dispatch-decide", "development", dispatch["id"], dispatch["digest"], "approve")
        worktree = Path(dispatch["target"]["worktree"])
        self.wait_for(lambda: (worktree / "AGENTS.md").exists())
        (worktree / "result.txt").write_text(f"{project} result\n")
        self.git(worktree, "add", "--", "result.txt")
        self.git(worktree, "commit", "-qm", f"{project} result")
        return self.git(worktree, "rev-parse", "HEAD")

    def receipts(self):
        return self.command("task", "delivery-list", "development")["receipts"]

    def deliver(self, project, request_id, *, code=0):
        return self.command("task", "deliver", "development", "--project", project,
                            "--request-id", request_id, code=code)

    def authorize(self, project):
        return self.command("task", "delivery-authorize", "development", "--project", project,
                            "--branch", "release")["target"]

    def settled(self, request_id):
        return self.wait_for(lambda: next((row for row in self.receipts() if row["requestId"] == request_id
                                          and row["state"] not in {"checking", "advancing"}), None))

    def test_each_repository_has_its_own_authorized_target_and_retry(self):
        self.model_endpoint()
        self.prepare_dispatch()
        other = self.root / "other"
        other.mkdir()
        self.git(other, "init", "-q")
        (other / "AGENTS.md").write_text("Repository guidance\n")
        self.git(other, "add", "AGENTS.md")
        self.git(other, "commit", "-qm", "initial")
        self.apply_plan("project", "add", "other", "--path", str(other), "--guidance", "AGENTS.md")
        self.command("task", "add-repository", "development", "other")
        for approval in (("project", "grant", "other"),
                         ("door", "scope", "other-ready", "--project", "other", "--role", "minimal-coding")):
            self.apply_plan(*approval, "--harness", "pi", "--operation", "read", "--operation", "write",
                            "--operation", "shell")
        builds = ('pwd -P; cat result.txt; if test -f target.txt; then cat target.txt; fi; '
                  'case "$PWD" in */delivery/*/1) sleep 4;; esac')
        targets = {}
        for project, checkout in (("demo", self.repo), ("other", other)):
            self.git(checkout, "branch", "release")
            targets[project] = self.command("task", "integration-configure", "development", "--project", project,
                                            "--base", "HEAD", "--check", builds)["target"]
        first = self.dispatch_result("demo", "ready")
        second = self.dispatch_result("other", "other-ready")
        self.release.set()

        def integration_complete():
            receipt = self.command("task", "integration-list", "development")["receipts"]
            return len(receipt) == 2 and all(row["state"] == "integrated" for row in receipt)

        self.wait_for(integration_complete)
        self.deliver("other", "without-authorization")
        missing = self.settled("without-authorization")
        self.assertEqual(missing["state"], "unauthorized", missing)
        self.assertEqual(self.git(other, "rev-parse", "release"), targets["other"]["baseCommit"])
        self.authorize("demo")
        self.authorize("other")

        # A human advances the authorized branch after granting permission. Its new commit must be checked.
        worktree = self.root / "demo-release"
        self.git(self.repo, "worktree", "add", str(worktree), "release")
        (worktree / "target.txt").write_text("latest target commit\n")
        self.git(worktree, "add", "target.txt")
        self.git(worktree, "commit", "-qm", "advance release independently")
        moved = self.git(worktree, "rev-parse", "HEAD")
        self.git(self.repo, "worktree", "remove", str(worktree))
        occupied = self.root / "other-release"
        self.git(other, "worktree", "add", str(occupied), "release")
        self.deliver("demo", "deliver-demo")
        self.deliver("other", "try-other")
        self.wait_for(lambda: any(row["requestId"] == "deliver-demo" and row["attempts"] and
                                  row["attempts"][0].get("worktree") for row in self.receipts()))
        self.git(self.repo, "worktree", "add", "--detach", str(worktree), moved)
        (worktree / "target.txt").write_text("latest target commit\nmoves during checks\n")
        self.git(worktree, "add", "target.txt")
        self.git(worktree, "commit", "-qm", "move release while checking")
        latest = self.git(worktree, "rev-parse", "HEAD")
        self.git(self.repo, "worktree", "remove", str(worktree))
        self.git(self.repo, "update-ref", "refs/heads/release", latest, moved)
        success = self.settled("deliver-demo")
        blocked = self.settled("try-other")
        self.assertEqual(success["state"], "delivered", success)
        self.assertEqual(blocked["state"], "blocked", blocked)
        self.assertIn("checked out", blocked["diagnostic"])
        self.assertEqual(success["sourceCommit"], first)
        stale, attempt = success["attempts"]
        self.assertEqual(stale["previousCommit"], moved)
        self.assertEqual(stale["observedCommit"], latest)
        self.assertNotIn("moves during checks", stale["checks"][0]["output"])
        self.assertEqual(attempt["previousCommit"], latest)
        self.assertIn("latest target commit\nmoves during checks", attempt["checks"][0]["output"])
        self.assertIn(attempt["worktree"], attempt["checks"][0]["output"])
        self.assertEqual(self.git(self.repo, "show", "-s", "--format=%P", "release"), f"{latest} {first}")
        self.assertEqual(self.git(self.repo, "show", "release:result.txt"), "demo result")
        self.assertEqual(self.git(other, "rev-parse", targets["other"]["ref"]), second)
        self.assertEqual(self.git(other, "rev-parse", "release"), targets["other"]["baseCommit"])

        terminal = self.terminal("task", "connect", "development", width=92, height=33)
        self.expect(terminal, ("2 仓库", "0 待审批"))
        os.write(terminal[1], b"\t")
        os.write(terminal[1], b"\x1b[B" * 5 + b"\r")
        self.expect(terminal, ("项目 · other", "交付状态", "release", "checked out"))

        self.git(other, "worktree", "remove", str(occupied))
        (other / "AGENTS.md").write_text("Local uncommitted change\n")
        self.deliver("other", "other-dirty")
        dirty = self.settled("other-dirty")
        self.assertEqual(dirty["state"], "blocked", dirty)
        self.assertIn("uncommitted", dirty["diagnostic"])
        self.assertEqual((other / "AGENTS.md").read_text(), "Local uncommitted change\n")
        self.git(other, "restore", "AGENTS.md")
        self.assertEqual(self.deliver("other", "try-other")["receipt"], blocked)
        self.assertEqual(self.deliver("demo", "deliver-demo")["receipt"], success)
        self.deliver("demo", "try-other", code=4)
        self.expect(terminal, ("交付说明", "uncommitted"))
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "/ 命令")
        os.write(terminal[1], b"/deliver\r")
        retry = self.wait_for(lambda: next((row for row in self.receipts()
                                           if row["projectId"] == "other" and row["state"] == "delivered"), None),
                              terminal=terminal)
        self.assertEqual(retry["sourceCommit"], second)
        self.assertEqual(self.git(other, "rev-parse", "release"), second)
        self.assertEqual(self.git(self.repo, "rev-parse", "release"), attempt["candidateCommit"])
        self.assertEqual(next(row for row in self.receipts() if row["requestId"] == "deliver-demo"), success)
        self.git(self.repo, "update-ref", "refs/heads/release", latest, attempt["candidateCommit"])
        current = self.command("task", "delivery-list", "development", "--project", "demo")["repositories"][0]
        self.assertEqual(current["state"], "blocked")
        self.assertIn("no longer contains", current["diagnostic"])
        self.assertEqual(current["receipt"]["state"], "delivered")
        self.command("task", "delivery-revoke", "development", "--project", "other")
        self.deliver("other", "revoked")
        self.assertEqual(self.settled("revoked")["state"], "unauthorized")
        self.assertEqual(self.git(other, "rev-parse", "release"), second)
