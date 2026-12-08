from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import sys
import unittest

from test_task_session import CLI, TaskSessionFixture


def text(message):
    content = message["content"]
    return content if isinstance(content, str) else "".join(part["text"] for part in content if part["type"] == "text")


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("node")
                     and (CLI.parents[1] / "runtime/node_modules/@earendil-works/pi-tui").is_dir(),
                     "Managed Pi requires macOS and the locked task runtime")
class TaskOrchestrationTest(TaskSessionFixture, unittest.TestCase):
    def test_managed_review_returns_to_the_free_parent_conversation(self):
        worker = "Review repository guidance independently"
        delegate = "请安排只读角色独立审阅仓库说明"
        unrelated = "审阅进行时，先整理发布事项"
        follow_up = "根据审阅结果，接下来怎么做？"
        returns = {}

        def tool_round(request):
            latest = request["messages"][-1]
            if latest["role"] == "tool":
                facts = json.loads(text(latest))
                if "repositories" in facts:
                    repository, = facts["repositories"]
                    scope, = repository["scopes"]
                    return [("lounge_request_dispatch", {"scope": scope["id"], "role": scope["role"],
                                                          "project": repository["project"]["id"], "instructions": worker})]
                return []
            prompt = text(latest)
            if prompt == delegate:
                return [("lounge_run_status", {})]
            if prompt == follow_up:
                return [("lounge_read_results", {})]
            return []

        def respond(request):
            latest = request["messages"][-1]
            if latest["role"] == "tool":
                original = next(text(message) for message in reversed(request["messages"]) if message["role"] == "user")
                returns[original] = json.loads(text(latest))
                answer = "Review proposal ready" if original == delegate else "Review follow-up ready"
                yield {"role": "assistant", "content": answer}, None
            elif text(latest) == worker:
                yield {"role": "assistant", "content": ""}, None
                self.release.wait(timeout=12)
                yield {"content": json.dumps({"outcome": "blocked", "summary": "The review needs a missing checklist."})}, None
            else:
                yield {"role": "assistant", "content": "Release notes organized while review runs"}, None
            yield {}, "stop"

        self.model_endpoint(respond, tool_round=tool_round)
        self.prepare_dispatch(scope=("read",), role="reviewer")
        self.command("task", "link-scope", "development", "--project", "demo", "--scope", "ready")
        terminal = self.terminal("task", "connect", "development", height=35)
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], delegate.encode() + b"\r")
        self.expect(terminal, "Review proposal ready")
        dispatch, = self.command("task", "dispatch-list", "development")["dispatches"]
        self.assertEqual(dispatch["state"], "pending")
        self.assertEqual(dispatch["role"], "reviewer")
        self.assertFalse(Path(dispatch["target"]["worktree"]).exists())
        self.assertFalse(any(message["role"] == "user" and text(message) == worker
                             for request in self.requests for message in request["messages"]))

        os.write(terminal[1], b"/dispatch\r")
        self.expect(terminal, "n 新建 Pi 派遣")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "a 批准")
        os.write(terminal[1], b"a")
        self.expect(terminal, ("Pi · demo", "运行中"))
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "n 新建 Pi 派遣")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], unrelated.encode() + b"\r")
        self.expect(terminal, "Release notes organized while review runs")
        observed = self.command("task", "dispatch-show", "development", dispatch["id"])["dispatch"]
        self.assertEqual(observed["state"], "running")
        self.release.set()
        self.expect(terminal, ("工作回报", "受阻", "The review needs a missing checklist."), timeout=15)
        run = observed["receipt"]["runId"]
        result, = self.command("task", "result-read", "development")["results"]
        self.assertEqual((result["taskId"], result["projectId"], result["dispatchId"], result["runId"]),
                         ("development", "demo", dispatch["id"], run))
        self.assertEqual((result["outcome"], result["source"]["harness"]), ("blocked", "pi"))
        self.assertEqual(result["evidence"]["git"]["headCommit"], dispatch["target"]["commit"])

        os.write(terminal[1], follow_up.encode() + b"\r")
        self.expect(terminal, "Review follow-up ready")
        self.assertEqual(returns[follow_up]["results"], [result])
        self.assertEqual(len([event for event in self.command("task", "events", "development")["events"]
                              if event["type"] == "result.recorded"]), 1)

    def test_replacement_preserves_a_late_failure_and_result_delivery_is_idempotent(self):
        first_prompt = "Hold the original attempt"
        second_prompt = "Run the replacement check"

        def tool_round(request):
            latest = request["messages"][-1]
            if latest["role"] == "user" and text(latest) == second_prompt:
                return [("bash", {"command": "printf 'replacement check passed'"})]
            return []

        def respond(request):
            latest = request["messages"][-1]
            if text(latest) == first_prompt:
                yield {"role": "assistant", "content": ""}, None
                self.release.wait(timeout=12)
                yield {}, "length"
            else:
                yield {"role": "assistant", "content": "The replacement check passed."}, None
                yield {}, "stop"

        self.model_endpoint(respond, tool_round=tool_round)
        self.prepare_dispatch()

        def propose(instructions, *options):
            return self.command("task", "dispatch-propose", "development", "--scope", "ready",
                                "--role", "minimal-coding", "--instructions", instructions, *options)["dispatch"]

        def confirm(dispatch):
            return self.command("task", "dispatch-decide", "development", dispatch["id"],
                                dispatch["digest"], "approve")["receipt"]

        first = propose(first_prompt)
        first_receipt = confirm(first)
        self.wait_for(lambda: any(text(request["messages"][-1]) == first_prompt for request in self.requests))
        second = propose(second_prompt, "--retry-of", first["id"])
        self.assertEqual(second["retryOf"], first["id"])
        self.assertEqual(second["state"], "pending")
        self.assertFalse(Path(second["target"]["worktree"]).exists())
        second_receipt = confirm(second)
        status = self.command("task", "run-status", "development")
        self.assertEqual({row["id"]: row["state"] for row in status["dispatches"]}[first["id"]], "running")
        not_ready = self.command("task", "result-read", "development", "--run", first_receipt["runId"])
        self.assertEqual(not_ready["status"], "not_ready")
        self.assertFalse(not_ready["ready"])
        self.assertEqual(not_ready["runState"], "running")
        self.assertEqual(not_ready["results"], [])

        after = self.command("task", "show", "development")["lastSeq"]
        with ThreadPoolExecutor(max_workers=1) as pool:
            waiting = pool.submit(self.command, "task", "event-wait", "development", "--after", str(after),
                                  "--dispatch", first["id"], "--wait-ms", "9000")
            self.release.set()
            settled = waiting.result()
        result_event, = [event for event in settled["events"] if event["type"] == "result.recorded"]
        late = result_event["result"]
        self.assertEqual((late["id"], late["outcome"], late["disposition"]), (first_receipt["runId"], "failed", "late"))
        self.assertIn("output limit", late["summary"])
        self.assertEqual(confirm(first), first_receipt)

        result = self.wait_for(lambda: next((item for item in self.command("task", "result-read", "development")["results"]
                                            if item["id"] == second_receipt["runId"]), None))
        self.assertEqual((result["outcome"], result["disposition"]), ("complete", "recorded"))
        self.assertEqual(result["evidence"]["checks"], [{"command": "printf 'replacement check passed'", "exitCode": 0}])
        self.assertEqual(result["evidence"]["git"], {"headCommit": second["target"]["commit"], "clean": True})

        terminal = self.terminal("task", "connect", "development", height=35)
        self.expect(terminal, "The replacement check passed.")
        transfer = ("task", "result-publish", "development", "--result-id", late["id"], "--request-id", "return-1")
        with ThreadPoolExecutor(max_workers=2) as pool:
            deliveries = list(pool.map(lambda _: self.command(*transfer, "--note", "Keep the prior result"), range(2)))
        self.assertEqual(deliveries[0], deliveries[1])
        self.assertEqual(self.command("task", "result-publish", "development", "--run", late["id"],
                                      "--request-id", "return-1", "--note", "Keep the prior result"), deliveries[0])
        self.command("task", "result-publish", "development", "--result-id", late["id"],
                     "--run", second_receipt["runId"], "--request-id", "return-conflict", code=4)
        self.expect(terminal, ("已转交回报", "Keep the prior result"))
        self.command(*transfer, "--note", "Different delivery", code=4)
        self.command("task", "start", "demo", "--id", "unrelated")
        self.command("task", "result-read", "unrelated", "--run", late["id"], code=3)
        self.command("task", "stop")
        events = self.command("task", "events", "development")["events"]
        self.assertEqual(sum(event["type"] == "result.recorded" for event in events), 2)
        self.assertEqual(sum(event["type"] == "result.forwarded" for event in events), 1)
        self.assertEqual(self.command("task", "result-read", "development", "--run", late["id"])["results"], [late])
        self.assertEqual(self.command("task", "show", "development")["resultDeliveries"], [deliveries[0]["delivery"]])
        reconnected = self.terminal("task", "connect", "development", height=35)
        self.expect(reconnected, ("已转交回报", "Keep the prior result"))
