from concurrent.futures import ThreadPoolExecutor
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
class TaskIntegrationTest(TaskSessionFixture, unittest.TestCase):
    def git(self, checkout, *args):
        return subprocess.check_output(
            ["git", "-C", checkout, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", *args],
            text=True,
        ).strip()

    def prepare_results(self, entries, *, checks=None):
        self.model_endpoint()
        self.prepare_dispatch()
        if checks is not None:
            self.configure(*checks)
        dispatches = []
        for label, filename, content in entries:
            dispatch = self.command("task", "dispatch-propose", "development", "--scope", "ready",
                                    "--role", "minimal-coding", "--instructions", label)["dispatch"]
            receipt = self.command("task", "dispatch-decide", "development", dispatch["id"],
                                   dispatch["digest"], "approve")["receipt"]
            worktree = Path(dispatch["target"]["worktree"])
            self.wait_for(lambda: (worktree / "AGENTS.md").exists())
            (worktree / filename).write_text(content)
            self.git(worktree, "add", "--", filename)
            self.git(worktree, "commit", "-qm", label)
            dispatches.append((receipt["runId"], worktree, self.git(worktree, "rev-parse", "HEAD")))
        self.wait_for(lambda: len(self.requests) == len(entries))
        self.release.set()
        for run_id, worktree, commit in dispatches:
            results = self.wait_for(lambda: self.command("task", "result-read", "development", "--run", run_id)["results"])
            self.assertEqual(len(results), 1)
            [result] = results
            self.assertEqual(result["outcome"], "complete", result)
            self.assertEqual(result["evidence"]["git"], {"headCommit": commit, "clean": True})
            self.assertEqual(result["evidence"]["worktree"], str(worktree))
        return dispatches

    def configure(self, *checks):
        args = [part for command in checks for part in ("--check", command)]
        return self.command("task", "integration-configure", "development", "--project", "demo",
                            "--base", "HEAD", *args)["target"]

    def integrate(self, result, request, *, code=0):
        return self.command("task", "integrate", "development", "--project", "demo",
                            "--result", result, "--request-id", request, code=code)

    def receipts(self):
        return self.command("task", "integration-list", "development", "--project", "demo")["receipts"]

    def settled(self, request):
        return self.wait_for(lambda: next((item for item in self.receipts() if item["requestId"] == request
                                           and item["state"] not in {"queued", "checking", "advancing"}), None))

    def test_concurrent_requests_check_isolated_combinations_and_advance_one_at_a_time(self):
        first, second = self.prepare_results([
            ("first item", "one.txt", "one\n"), ("second item", "two.txt", "two\n"),
        ])
        original = self.git(self.repo, "rev-parse", "HEAD")
        target = self.configure('sleep 1; pwd -P; for name in one.txt two.txt; do if test -f "$name"; then echo "$name"; fi; done')
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.integrate, row[0], request)
                       for row, request in [(first, "first"), (second, "second")]]
            for future in futures:
                self.assertIn("receipt", future.result())
        receipts = sorted([self.settled("first"), self.settled("second")], key=lambda item: item["sequence"])
        [early, late] = receipts
        self.assertEqual([item["state"] for item in receipts], ["integrated", "integrated"], receipts)
        self.assertIsNone(early["previousCommit"])
        self.assertEqual(late["previousCommit"], early["candidateCommit"])
        self.assertEqual(self.git(self.repo, "rev-parse", target["ref"]), late["candidateCommit"])
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), original)
        self.assertEqual(self.git(self.repo, "show", f'{target["ref"]}:one.txt'), "one")
        self.assertEqual(self.git(self.repo, "show", f'{target["ref"]}:two.txt'), "two")
        source_paths = {str(worktree) for _, worktree, _ in (first, second)}
        for item in receipts:
            self.assertNotIn(item["candidateWorktree"], source_paths)
            self.assertNotEqual(item["candidateWorktree"], str(self.repo))
            self.assertNotIn(item["sourceCheckWorktree"], source_paths)
            self.assertIn(item["sourceCheckWorktree"], item["sourceChecks"][0]["output"])
            [check] = item["candidateChecks"]
            self.assertEqual(check["exitCode"], 0)
            self.assertIn(item["candidateWorktree"], check["output"])
        self.assertIn("one.txt", late["candidateChecks"][0]["output"])
        self.assertIn("two.txt", late["candidateChecks"][0]["output"])
        for result, checkout, commit in (first, second):
            self.assertEqual(self.git(checkout, "rev-parse", "HEAD"), commit)
            self.assertNotEqual((checkout / "one.txt").exists(), (checkout / "two.txt").exists())
            [saved] = self.command("task", "result-read", "development", "--run", result)["results"]
            self.assertEqual(saved["evidence"]["git"]["headCommit"], commit)
        self.assertEqual(self.integrate(late["source"]["resultId"], late["requestId"])["receipt"], late)
        self.integrate(early["source"]["resultId"], late["requestId"], code=4)

    def test_automatic_receipts_keep_source_and_combined_failure_evidence(self):
        [first] = self.prepare_results([("first item", "one.txt", "one\n")], checks=(
            'if test -f one.txt && test -f two.txt; then echo "incompatible together"; exit 7; fi',
        ))
        early = self.settled(f"result:{first[0]}")
        self.assertEqual(early["state"], "integrated", early)
        self.assertEqual(self.integrate(first[0], "duplicate")["receipt"], early)

        dispatch = self.command("task", "dispatch-propose", "development", "--scope", "ready",
                                "--role", "minimal-coding", "--instructions", "second item")["dispatch"]
        self.release.clear()
        receipt = self.command("task", "dispatch-decide", "development", dispatch["id"],
                               dispatch["digest"], "approve")["receipt"]
        worktree = Path(dispatch["target"]["worktree"])
        self.wait_for(lambda: (worktree / "AGENTS.md").exists())
        (worktree / "two.txt").write_text("two\n")
        self.git(worktree, "add", "two.txt")
        self.git(worktree, "commit", "-qm", "second item")
        self.release.set()
        late = self.settled(f'result:{receipt["runId"]}')
        self.assertEqual(late["state"], "check-failed", late)
        self.assertEqual(late["previousCommit"], early["candidateCommit"])
        self.assertEqual(late["sourceChecks"][0]["exitCode"], 0)
        self.assertEqual(late["candidateChecks"][0]["exitCode"], 7)
        self.assertEqual(late["candidateChecks"][0]["output"], "incompatible together\n")
        self.assertEqual(self.git(self.repo, "rev-parse", late["target"]["ref"]), early["candidateCommit"])
        self.assertEqual(self.git(worktree, "rev-parse", "HEAD"), late["source"]["commit"])
        self.assertTrue((Path(late["candidateWorktree"]) / "one.txt").is_file())
        self.assertTrue((Path(late["candidateWorktree"]) / "two.txt").is_file())
        self.integrate(late["source"]["resultId"], "duplicate", code=4)

        for width in (50, 92):
            terminal = self.terminal("task", "connect", "development", width=width, height=31)
            self.expect(terminal, "1 repositories")
            os.write(terminal[1], b"\x1bOQ")  # F2
            self.expect(terminal, ("Integration #2", "check-failed", "Source checks", "Candidate checks", "Branch"))

    def test_checked_candidate_records_ref_motion_without_overwriting_it(self):
        [result] = self.prepare_results([("first item", "one.txt", "one\n")])
        target = self.configure('case "$PWD" in */candidate) sleep 3;; esac')
        self.integrate(result[0], "moving")
        self.wait_for(lambda: any(item.get("candidateWorktree") for item in self.receipts()))
        self.git(self.repo, "update-ref", target["ref"], target["baseCommit"])
        stopped = self.settled("moving")
        self.assertEqual(stopped["state"], "target-moved", stopped)
        self.assertIsNone(stopped["previousCommit"])
        self.assertEqual(stopped["observedCommit"], target["baseCommit"])
        self.assertEqual(stopped["candidateCommit"], result[2])
        self.assertEqual(stopped["candidateChecks"][0]["exitCode"], 0)
        self.assertEqual(self.git(self.repo, "rev-parse", target["ref"]), target["baseCommit"])
        self.assertEqual(self.integrate(result[0], "moving")["receipt"], stopped)

    def test_conflict_keeps_both_inputs_and_does_not_run_custom_merge_driver(self):
        (self.repo / ".gitattributes").write_text("same.txt merge=outside\n")
        escaped = str(self.root / "merge-driver-ran")
        self.git(self.repo, "config", "merge.outside.driver", f'touch "{escaped}"')
        first, second = self.prepare_results([
            ("first item", "same.txt", "one\n"), ("second item", "same.txt", "two\n"),
        ])
        target = self.configure("test -f same.txt")
        self.integrate(first[0], "first")
        original = self.settled("first")
        self.assertEqual(original["state"], "integrated", original)
        self.integrate(second[0], "second")
        blocked = self.settled("second")
        self.assertEqual(blocked["state"], "conflict", blocked)
        self.assertEqual(blocked["conflictPaths"], ["same.txt"])
        self.assertEqual(self.git(self.repo, "cat-file", "-t", blocked["conflictTree"]), "tree")
        self.assertEqual(blocked["previousCommit"], first[2])
        self.assertEqual(blocked["source"]["commit"], second[2])
        self.assertEqual(self.git(self.repo, "rev-parse", target["ref"]), first[2])
        self.assertFalse(Path(escaped).exists())
