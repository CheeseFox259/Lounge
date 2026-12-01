from contextlib import closing
import json
import os
import shutil
import signal
import sqlite3
import sys
import unittest

from test_task_orchestration import text
from test_task_session import CLI, TaskSessionFixture


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("node")
                     and (CLI.parents[1] / "runtime/node_modules/@earendil-works/pi-codemode").is_dir(),
                     "Durable generated tools use real Codemode and a macOS managed run")
class TaskToolWaitTest(TaskSessionFixture, unittest.TestCase):
    def save_tool(self, source):
        definition = self.root / "wait.json"
        definition.write_text(json.dumps({"name": "Wait and follow up", "description": "Wait for task events",
            "inputSchema": True, "outputSchema": True, "source": source}))
        return self.command("task", "tool-save", "development", str(definition))["version"]

    def invoke_tool(self, version, input_value, request_id):
        return self.command("task", "tool-invoke", "development", version["toolId"], "--revision", str(version["revision"]),
                            "--input", json.dumps(input_value), "--request-id", request_id)["invocation"]

    def receipt(self, invocation):
        return self.command("task", "tool-receipt", "development", "--invocation-id", invocation)["invocations"][0]

    def kill_daemon(self):
        owner = next((self.root / "state").rglob("owner.lock"))
        os.kill(int(owner.read_text()), signal.SIGKILL)

    def test_waiting_tool_only_resumes_after_user_action_and_delivers_once(self):
        worker = "Complete the first fixture step"

        def respond(request):
            message = text(request["messages"][-1])
            yield {"role": "assistant", "content": ""}, None
            if message == worker:
                self.release.wait(timeout=20)
                yield {"content": json.dumps({"outcome": "complete", "summary": "First fixture step done"})}, None
            else:
                yield {"content": "The conversation is available while waiting"}, None
            yield {}, "stop"

        self.model_endpoint(respond)
        self.prepare_dispatch(scope=("read",), role="reviewer")
        self.command("task", "link-scope", "development", "--project", "demo", "--scope", "ready")
        propose = ("task", "dispatch-propose", "development", "--scope", "ready", "--role", "reviewer")
        original = self.command(*propose, "--instructions", worker)["dispatch"]
        approval = self.command("task", "dispatch-decide", "development", original["id"], original["digest"], "approve")
        run_id = approval["receipt"]["runId"]
        self.wait_for(lambda: any(text(request["messages"][-1]) == worker for request in self.requests))
        at = self.command("task", "events", "development")["lastSeq"]
        version = self.save_tool('''const input = load("input");
const initial = await tools.run_status({});
const first = await tools.event_wait({ after: input.after, dispatch: input.dispatch, run: input.run,
  type: "result.recorded", outcome: "complete" });
const evidence = first.events[0].result;
const forwarded = await tools.result_publish({ run: evidence.id, requestId: "deliver-wait-result" });
const next = await tools.dispatch_request({scope: initial.repositories[0].scopes[0].id, role: "reviewer",
  instructions: "Read evidence for result " + forwarded.delivery.resultId });
return { result: evidence.id, followUp: next.dispatch.id };''')
        input_value = json.dumps({"after": at, "dispatch": original["id"], "run": run_id})
        args = ("task", "tool-invoke", "development", version["toolId"], "--revision", "1", "--input", input_value,
                "--request-id", "wait-and-forward")
        waiting = self.command(*args)["invocation"]
        self.assertEqual(waiting["status"], "waiting", waiting)
        self.assertEqual(waiting["wait"]["run"], run_id)
        self.assertEqual(waiting["wait"]["cursor"], at)
        self.assertEqual(waiting["calls"][0]["status"], "ok")
        terminal = self.terminal("task", "connect", "development", height=40, width=125)
        self.expect(terminal, "Send to Lounge")
        os.write(terminal[1], b"Can we keep working?\r")
        self.expect(terminal, "The conversation is available while waiting")
        self.release.set()
        self.wait_for(lambda: self.command("task", "result-read", "development")["results"])
        self.wait_for(lambda: self.command(*args)["invocation"]["status"] == "complete")
        receipt, = self.command("task", "tool-receipt", "development")["invocations"]
        self.assertEqual(receipt["output"]["result"], run_id)
        invocation = receipt["id"]

        # A second instance waits from the current cursor for a transition that will never happen.
        after = self.command("task", "events", "development")["lastSeq"]
        wait_again = json.dumps({"after": after, "dispatch": original["id"], "run": run_id})
        pending = self.command(*args[:-3], wait_again, "--request-id", "wait-for-a-new-event")["invocation"]
        self.assertEqual(pending["status"], "waiting", pending)
        self.kill_daemon()
        terminal[0].kill()
        terminal[0].wait(timeout=5)
        terminal = self.terminal("task", "connect", "development", height=40, width=80)
        self.expect(terminal, "F11 Tool runs")
        os.write(terminal[1], b"\x1b[23~")
        self.expect(terminal, ("Task tool runs", "interrupted", "result.recorded"))
        self.assertEqual(self.command("task", "tool-receipt", "development", "--invocation-id", pending["id"])
                         ["invocations"][0]["status"], "interrupted")
        os.write(terminal[1], b"r")
        self.expect(terminal, "waiting")
        self.assertEqual(self.command("task", "tool-receipt", "development", "--invocation-id", pending["id"])
                         ["invocations"][0]["status"], "waiting")
        self.assertEqual(self.command("task", "tool-receipt", "development", "--invocation-id", invocation)
                         ["invocations"], [receipt])
        dispatches = self.command("task", "dispatch-list", "development")["dispatches"]
        self.assertEqual([(row["id"], row["state"]) for row in dispatches],
                         [(receipt["output"]["followUp"], "pending"), (original["id"], "complete")])
        self.assertEqual(len(self.command("task", "show", "development")["resultDeliveries"]), 1)
        read = self.save_tool('''const input = load("input");
const page = await tools.event_wait({ ...input, type: "result.recorded", outcome: "complete" });
return page.events[0].result.id;''')
        historical = self.invoke_tool(read, {"after": at, "dispatch": original["id"], "run": run_id}, "historical")
        self.assertEqual((historical["status"], historical["output"]), ("complete", run_id))
        replacement = self.command(*propose, "--instructions", "Replace the original attempt", "--retry-of", original["id"])["dispatch"]
        self.command("task", "dispatch-decide", "development", replacement["id"], replacement["digest"], "approve")
        stale = self.invoke_tool(read, {"after": 0, "dispatch": original["id"], "run": run_id}, "stale")
        self.assertEqual(stale["status"], "failed")
        self.assertIn("no longer current", stale["diagnostic"]["message"])

    def test_explicit_continuation_replays_effect_and_consumes_already_recorded_event(self):
        self.model_endpoint()
        self.prepare_dispatch(scope=("read",), role="reviewer")
        self.command("task", "link-scope", "development", "--project", "demo", "--scope", "ready")
        waiting_for = self.command("task", "events", "development")["lastSeq"]
        version = self.save_tool('''const purpose = String(Date.now()) + " " + String(Math.random());
const proposal = await tools.dispatch_request({scope: "ready", role: "reviewer", instructions: purpose});
const event = await tools.event_wait({after: load("input"), type: "message.settled"});
return { dispatch: proposal.dispatch.id, purpose, event: event.events[0].seq };''')
        waiting = self.invoke_tool(version, waiting_for, "with-effect")
        self.assertEqual(waiting["status"], "waiting", waiting)
        proposal, = self.command("task", "dispatch-list", "development")["dispatches"]
        self.kill_daemon()
        terminal = self.terminal("task", "connect", "development", height=40, width=125)
        self.expect(terminal, "F11 Tool runs")
        os.write(terminal[1], b"File a task message after the restart\r")
        settled = self.wait_for(lambda: next((event for event in self.command("task", "events", "development")["events"]
                                            if event["type"] == "message.settled" and event["seq"] > waiting_for), None))
        self.assertEqual(self.receipt(waiting["id"])["status"], "interrupted")
        os.write(terminal[1], b"\x1b[23~")
        self.expect(terminal, ("Task tool runs", "interrupted", "dispatch_request", "message.settled", "R Continue"))
        os.write(terminal[1], b"r")
        self.expect(terminal, "Continuation accepted")
        def completed_receipt():
            row = self.receipt(waiting["id"])
            return row if row["status"] == "complete" else None

        complete = self.wait_for(completed_receipt)
        self.assertEqual(complete["output"], {"dispatch": proposal["id"], "purpose": proposal["instructions"],
                                              "event": settled["seq"]})
        self.assertEqual([(call["name"], call["status"]) for call in complete["calls"]],
                         [("dispatch_request", "ok"), ("event_wait", "ok")])
        self.assertEqual(self.command("task", "dispatch-list", "development")["dispatches"], [proposal])

    def test_continuation_request_deduplicates_across_restarts_and_unsafe_replay_stops(self):
        self.prepare_dispatch(scope=("read",), role="reviewer")
        self.command("task", "link-scope", "development", "--project", "demo", "--scope", "ready")
        version = self.save_tool('''await tools.dispatch_request({scope: "ready", role: "reviewer", instructions: "Recorded proposal"});
await tools.event_wait({after: load("input"), type: "message.settled"});
return true;''')
        cursor = self.command("task", "events", "development")["lastSeq"]
        first = self.invoke_tool(version, cursor, "resume")
        divergent = self.invoke_tool(version, cursor, "different-call")
        unknown = self.invoke_tool(version, cursor, "unknown-outcome")
        self.assertTrue(all(row["status"] == "waiting" for row in (first, divergent, unknown)))
        self.kill_daemon()
        database = next((self.root / "state").rglob("tasks.sqlite"))
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE task_tool_replay SET value = json_set(value, '$.calls[0].args.instructions', 'Changed') "
                       "WHERE invocation_id = ?", (divergent["id"],))
            db.execute("UPDATE task_tool_replay SET value = json_remove(value, '$.calls[0].outcome') "
                       "WHERE invocation_id = ?", (unknown["id"],))

        def continue_tool(invocation, request, code=0):
            return self.command("task", "tool-continue", "development", invocation, "--request-id", request, code=code)

        same = continue_tool(first["id"], "same-continuation")
        self.assertEqual(continue_tool(first["id"], "same-continuation"), same)
        continue_tool(divergent["id"], "same-continuation", code=4)
        self.wait_for(lambda: self.receipt(first["id"])["status"] == "waiting")
        self.kill_daemon()
        self.assertEqual(continue_tool(first["id"], "same-continuation"), same)
        self.assertEqual(self.receipt(first["id"])["status"], "interrupted")
        continue_tool(divergent["id"], "different-continuation")
        self.wait_for(lambda: self.receipt(divergent["id"])["status"] == "failed")
        self.assertEqual(self.receipt(divergent["id"])["diagnostic"]["kind"], "replay")
        unknown_receipt = self.receipt(unknown["id"])
        self.assertEqual((unknown_receipt["status"], unknown_receipt["diagnostic"]["kind"], unknown_receipt["canContinue"]),
                         ("interrupted", "effect-unknown", False))
        continue_tool(unknown["id"], "unknown-continuation", code=4)
        self.assertEqual(len(self.command("task", "dispatch-list", "development")["dispatches"]), 3)
