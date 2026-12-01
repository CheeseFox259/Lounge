from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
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

    def prepare_results(self, entries, *, checks=None, tool_round=None):
        self.model_endpoint(tool_round=tool_round)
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

    def test_existing_pi_repairs_conflict_and_checks_against_moved_target(self):
        def repair_round(request):
            latest = request["messages"][-1]
            repairs = [message for message in request["messages"]
                       if message["role"] == "user" and "Repair Integration #2" in str(message["content"])]
            if repairs == [latest]:
                return [("write", {"path": "same.txt", "content": "one\ntwo\n"})]
            return []

        first, second = self.prepare_results([
            ("first item", "same.txt", "one\n"), ("second item", "same.txt", "two\n"),
        ], tool_round=repair_round)
        target = self.configure('pwd -P; cat same.txt; if test -f moved.txt; then cat moved.txt; fi')
        self.integrate(first[0], "first")
        self.assertEqual(self.settled("first")["state"], "integrated")
        self.integrate(second[0], "second")
        conflict = self.settled("second")
        self.assertEqual(conflict["state"], "conflict", conflict)
        ref = target["ref"]
        original = self.command("task", "dispatch-show", "development", conflict["source"]["dispatchId"])["dispatch"]
        repair = ("task", "integration-repair", "development", "--project", "demo", "--sequence",
                  str(conflict["sequence"]), "--request-id")
        self.command(*repair, "prepare-first", code=4)
        self.assertEqual(len(self.requests), 2)

        terminal = self.terminal("task", "connect", "development", width=92, height=33)
        self.expect(terminal, "1 repositories")
        os.write(terminal[1], b"\x1bOQ")  # F2
        self.expect(terminal, ("Integration #2", "Conflict paths", "same.txt", "Current target", first[2], second[2]))

        checkout = second[1]
        merge = subprocess.run(["git", "-C", checkout, "merge", "--no-commit", first[2]],
                               capture_output=True, text=True)
        self.assertEqual(merge.returncode, 1, merge.stderr)
        self.assertIn("CONFLICT", merge.stdout)
        launched = self.command(*repair, "repair-edit")
        self.assertTrue(launched["accepted"], launched)
        repair_id = launched["receipt"]["clientMessageId"]
        attempt = self.wait_for(lambda: next((item for item in self.command("task", "result-read", "development",
                                                                           "--run", second[0])["results"]
                                             if item["id"] == repair_id), None))
        self.assertEqual(attempt["runId"], second[0])
        self.assertEqual(attempt["source"]["sessionPath"], original["sessionPath"])
        self.assertEqual(attempt["evidence"]["worktree"], str(checkout))
        self.assertFalse(attempt["evidence"]["git"]["clean"])
        self.assertEqual((checkout / "same.txt").read_text(), "one\ntwo\n", (attempt, self.requests[2:]))
        prompt = next(part["text"] for message in self.requests[2]["messages"] if message["role"] == "user"
                      for part in message["content"] if isinstance(part, dict)
                      and "Repair Integration #2" in part.get("text", ""))
        for text in (first[2], second[2], "same.txt", "operator", "independent checks"):
            self.assertIn(text, prompt)

        # An operator advances the integration ref independently while the repair is in progress.
        movement = self.root / "moved"
        self.git(self.repo, "worktree", "add", "--detach", str(movement), first[2])
        (movement / "moved.txt").write_text("current target content\n")
        self.git(movement, "add", "--", "moved.txt")
        self.git(movement, "commit", "-qm", "move integration target")
        moved = self.git(movement, "rev-parse", "HEAD")
        self.git(self.repo, "update-ref", ref, moved, first[2])
        self.assertEqual(self.command("task", "integration-list", "development", "--project", "demo")["current"],
                         [{"projectId": "demo", "commit": moved}])
        os.write(terminal[1], b"r")
        self.expect(terminal, moved)
        self.assertEqual(self.command(*repair, "repair-edit")["receipt"], launched["receipt"])

        # An operator explicitly reviews and records the resolved merge in the approved checkout.
        self.git(checkout, "add", "--", "same.txt")
        self.git(checkout, "commit", "-qm", "resolve recorded conflict")
        repaired = self.git(checkout, "rev-parse", "HEAD")
        self.assertEqual(self.git(checkout, "show", "-s", "--format=%P", repaired), f"{second[2]} {first[2]}")
        os.write(terminal[1], b"p")
        def get_recheck():
            current = self.command("task", "dispatch-show", "development", original["id"])["dispatch"].get("continuation")
            return current if current and current["clientMessageId"] != repair_id else None

        recorded = self.wait_for(get_recheck)
        retry = self.settled(f'result:{recorded["clientMessageId"]}')
        self.assertEqual(retry["state"], "integrated", retry)
        self.assertEqual(retry["repairOf"], conflict["sequence"])
        self.assertEqual(retry["source"]["commit"], repaired)
        self.assertEqual(retry["previousCommit"], moved)
        self.assertIn("one\ntwo", retry["sourceChecks"][0]["output"])
        self.assertNotIn("current target content", retry["sourceChecks"][0]["output"])
        self.assertIn("current target content", retry["candidateChecks"][0]["output"])
        self.assertNotEqual(retry["candidateWorktree"], retry["sourceCheckWorktree"])
        self.assertEqual(self.git(self.repo, "show", "-s", "--format=%P", ref), f"{moved} {repaired}")
        self.assertEqual(self.git(self.repo, "show", f"{ref}:same.txt"), "one\ntwo")
        self.assertEqual(self.git(self.repo, "show", f"{ref}:moved.txt"), "current target content")
        self.assertEqual(next(row for row in self.receipts() if row["sequence"] == conflict["sequence"]), conflict)
        self.expect(terminal, ("Integration #3", "Repairs Integration #2"))
        replacement = self.command("task", "dispatch-propose", "development", "--scope", "ready",
                                   "--role", "minimal-coding", "--ref", conflict["source"]["commit"],
                                   "--retry-of", original["id"], "--instructions", "Review the conflicting changes")["dispatch"]
        self.assertEqual(replacement["state"], "pending")
        self.assertFalse(Path(replacement["target"]["worktree"]).exists())
        request_count = len(self.requests)
        revoke = ("project", "revoke", "demo", "--harness", "pi")
        self.command(*revoke, "--apply", self.command(*revoke)["plan"]["digest"])
        self.command(*repair, "grant-revoked", code=4)
        self.assertEqual(len(self.requests), request_count)
        self.assertEqual(self.command(*repair, "repair-edit")["receipt"], launched["receipt"])

    def test_restart_reads_real_git_ref_after_an_interrupted_advance(self):
        [source] = self.prepare_results([("source item", "one.txt", "one\n")])
        target = self.configure("pwd -P; cat one.txt")
        self.command("task", "stop")
        loader = self.root / "stop-in-reference-update.mjs"
        loader.write_text("""
import { registerHooks } from "node:module";
registerHooks({
  load(url, context, nextLoad) {
    const result = nextLoad(url, context);
    if (!url.endsWith("/runtime/integration-git.ts")) return result;
    const source = String(result.source).replace(
      "export async function advanceIntegrationRef(", "async function actualAdvanceIntegrationRef(");
    return { ...result, source: source + `
export async function advanceIntegrationRef(...args: Parameters<typeof actualAdvanceIntegrationRef>) {
  if (process.env.LOUNGE_TEST_CRASH_PHASE === "after") await actualAdvanceIntegrationRef(...args);
  process.kill(process.pid, "SIGKILL");
}
` };
  },
});
""")
        owner = next((self.root / "state").rglob("owner.lock"))

        def daemon_stopped():
            with owner.open() as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return True
                except BlockingIOError:
                    return False

        def current_ref():
            return subprocess.run(["git", "-C", self.repo, "rev-parse", "--verify", "--quiet", target["ref"]],
                                  capture_output=True, text=True, check=False).stdout.strip() or None

        for phase in ("before", "after"):
            with self.subTest(phase=phase):
                self.env.update(NODE_OPTIONS=f"--import={loader.as_uri()}", LOUNGE_TEST_CRASH_PHASE=phase)
                self.integrate(source[0], phase)
                self.wait_for(daemon_stopped)
                pid = owner.read_text()
                with sqlite3.connect(owner.parent / "tasks.sqlite") as database:
                    [intent] = database.execute("SELECT record FROM task_integration_receipt WHERE request_id = ?",
                                                (phase,)).fetchone()
                intent = json.loads(intent)
                self.assertEqual(intent["state"], "advancing", intent)
                tip = source[2] if phase == "after" else None
                self.assertEqual(current_ref(), tip)
                self.env.pop("NODE_OPTIONS")
                self.env.pop("LOUNGE_TEST_CRASH_PHASE")
                recovered = self.settled(phase)
                self.assertNotEqual(owner.read_text(), pid)
                self.assertEqual(recovered["state"], "integrated" if phase == "after" else "interrupted")
                self.assertEqual(recovered["observedCommit"], tip)
                for field in ("source", "sourceCheckWorktree", "sourceChecks", "candidateCommit",
                              "candidateWorktree", "candidateChecks", "at"):
                    self.assertEqual(recovered[field], intent[field])
                self.assertEqual(self.integrate(source[0], phase)["receipt"], recovered)
                self.assertEqual(current_ref(), tip)
                states = [event["state"] for event in self.command("task", "events", "development")["events"]
                          if event["type"] == "integration.updated" and event["sequence"] == recovered["sequence"]]
                self.assertEqual(states.count("advancing"), 1)
                self.assertEqual(states[-2:], ["advancing", recovered["state"]])
                self.command("task", "stop")
