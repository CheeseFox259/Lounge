import json
import os
import shutil
import subprocess
import sys
import unittest

from test_task_orchestration import text
from test_task_session import CLI, TaskSessionFixture


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("node")
                     and (CLI.parents[1] / "runtime/node_modules/@earendil-works/pi-tui").is_dir(),
                     "Managed Pi requires the locked macOS runtime")
class DispatchTaskToolTest(TaskSessionFixture, unittest.TestCase):
    def save(self, source, previous=None):
        definition = self.root / "tool.json"
        definition.write_text(json.dumps({"name": "Readiness", "description": "Report readiness for the review",
                                          "source": source, "inputSchema": {"type": "string"}, "outputSchema": True}))
        revision = ("--tool-id", previous["toolId"], "--base-revision", str(previous["revision"])) if previous else ()
        return self.command("task", "tool-save", "development", str(definition), *revision)["version"]

    def propose(self, instructions, *options, task="development", code=0):
        return self.command("task", "dispatch-propose", task, "--scope", "ready", "--role", "minimal-coding",
                            "--instructions", instructions, *options, code=code).get("dispatch")

    def approve(self, proposal, *, digest=None, code=0):
        return self.command("task", "dispatch-decide", proposal["taskId"], proposal["id"],
                            digest or proposal["digest"], "approve", code=code)

    def settlement(self, proposal):
        def settled():
            facts = self.command("task", "dispatch-show", proposal["taskId"], proposal["id"])
            return facts if facts["dispatch"]["state"] != "running" else None

        return self.wait_for(settled)

    def receipts(self, task="development"):
        return self.command("task", "tool-receipt", task)["invocations"]

    def test_approved_pi_calls_only_its_fixed_task_tool_revision(self):
        previous_names = []

        def shared_names(request):
            return [tool["function"]["name"] for tool in request.get("tools", [])
                    if "Report readiness for the review" in tool["function"]["description"]]

        def call_tool(request):
            message = request["messages"][-1]
            if message["role"] != "user":
                return []
            prompt = text(message)
            if prompt == "Try an unshared revision":
                return [(name, {"input": '"unauthorized"'}) for name in previous_names]
            if prompt not in {"Call the pinned tool", "Call it again"}:
                return []
            self.release.wait(timeout=12)
            return [(name, {"input": '"exact input"'}) for name in shared_names(request)]

        def answer(request):
            message = request["messages"][-1]
            output = text(message) if message["role"] == "tool" else "No approved task tool"
            yield {"role": "assistant", "content": output}, "stop"

        self.model_endpoint(answer, tool_round=call_tool)
        self.prepare_dispatch(scope=("read",))
        first = self.save('return "version one: " + load("input");')
        selection = ("--tool-revision", f"{first['toolId']}@1")
        selected = self.propose("Call the pinned tool", *selection)
        grant, = selected["toolRevisions"]
        self.assertEqual((grant["toolId"], grant["revision"], grant["sourceHash"]),
                         (first["toolId"], 1, first["sourceHash"]))
        self.assertEqual(self.requests, [])
        run_id = self.approve(selected)["receipt"]["runId"]
        try:
            self.wait_for(lambda: self.requests)
            previous_names[:] = shared_names(self.requests[0])
            updated = self.save('return "version two";', previous=first)
        finally:
            self.release.set()
        self.assertEqual(len(previous_names), 1)
        result = self.settlement(selected)
        self.assertEqual(result["dispatch"]["state"], "complete", result)
        self.assertIn("version one: exact input", result["output"])
        invocation, = self.receipts()
        self.assertEqual((invocation["status"], invocation["output"], invocation["sourceHash"], invocation["revision"]),
                         ("complete", "version one: exact input", first["sourceHash"], 1))
        self.assertEqual(invocation["caller"], {"kind": "dispatch", "projectId": "demo",
                                                "dispatchId": selected["id"], "runId": run_id})
        self.assertEqual(self.approve(selected)["receipt"]["runId"], run_id)

        changed = self.propose("Call the pinned tool", "--tool-revision", f"{updated['toolId']}@2")
        self.approve(changed, digest=selected["digest"], code=4)
        self.assertEqual(self.command("task", "dispatch-show", "development", changed["id"])["dispatch"]["state"], "pending")
        self.assertEqual(self.receipts(), [invocation])
        plain = self.propose("Try an unshared revision")
        self.approve(plain)
        reply = self.settlement(plain)
        self.assertIn("not found", reply["output"], reply)
        self.assertEqual(shared_names(self.requests[-1]), [])
        self.assertEqual(self.receipts(), [invocation])
        self.command("task", "start", "demo", "--id", "separate")
        self.propose("No cross-task revisions", *selection, task="separate", code=3)
        self.propose("Unsupported harness", *selection, "--harness", "codex", code=4)
        self.assertEqual(self.receipts("separate"), [])

        self.command("task", "stop")
        continuation = self.command("task", "dispatch-continue", "development", selected["id"], run_id,
                                    "--request-id", "pinned-again", "--message", "Call it again")
        self.assertTrue(continuation["accepted"])
        result = self.settlement(selected)
        self.assertEqual(result["dispatch"]["state"], "complete", result)
        repeat, original = self.receipts()
        self.assertEqual(original, invocation)
        self.assertEqual((repeat["caller"], repeat["revision"], repeat["output"]),
                         (original["caller"], original["revision"], original["output"]))
        self.assertNotEqual(repeat["requestId"], original["requestId"])

    def test_tui_approval_survives_reconnect_and_worker_host_stays_in_its_repository(self):
        instructions = "Call from the TUI"
        refs = {}

        def call_tool(request):
            message = request["messages"][-1]
            if message["role"] == "user" and text(message) == instructions:
                return [(tool["function"]["name"], {"input": json.dumps(refs["other_dispatch"])})
                        for tool in request.get("tools", []) if tool["function"]["name"].startswith("lounge_tool_")]
            return []

        def answer(request):
            message = request["messages"][-1]
            output = json.loads(text(message))["output"] if message["role"] == "tool" else {}
            yield {"role": "assistant", "content": json.dumps(output)}, "stop"

        self.model_endpoint(answer, tool_round=call_tool)
        self.prepare_dispatch(scope=("read",))
        version = self.save("""
            const statuses = await tools.run_status({});
            let rejected = false;
            try { await tools.event_wait({ after: 0, dispatch: load("input"), waitMs: 1 }); }
            catch { rejected = true; }
            return { repos: statuses.repositories.map(({project}) => project.id),
              runs: statuses.dispatches.length, rejected };
        """)
        other = self.root / "other"
        subprocess.run(["git", "init", "-q", other], check=True)
        (other / "AGENTS.md").write_text("Other repository guidance\n")
        subprocess.run(["git", "-C", other, "add", "."], check=True)
        subprocess.run(["git", "-C", other, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com",
                        "commit", "-qm", "initial"], check=True)
        for args in (("project", "add", "other", "--path", str(other), "--guidance", "AGENTS.md"),
                     ("project", "grant", "other", "--harness", "pi", "--operation", "read"),
                     ("door", "scope", "other-ready", "--project", "other", "--role", "minimal-coding",
                      "--harness", "pi", "--operation", "read")):
            self.command(*args, "--apply", self.command(*args)["plan"]["digest"])
        self.command("task", "add-repository", "development", "other")
        other_dispatch = self.command("task", "dispatch-propose", "development", "--project", "other",
                                      "--scope", "other-ready", "--role", "minimal-coding",
                                      "--instructions", "Wait for approval in other repo")["dispatch"]
        refs["other_dispatch"] = other_dispatch["id"]
        terminal = self.terminal("task", "connect", "development", height=37, width=92)
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], b"unfinished Lounge draft\t")
        self.expect(terminal, "Home 与项目导航")
        os.write(terminal[1], b"\t")
        self.expect(terminal, ("发送给 Lounge", "unfinished Lounge draft"))
        os.write(terminal[1], b"\x15/dispatch\r")
        self.expect(terminal, "n 新建 Pi 派遣")
        os.write(terminal[1], b"n")
        self.expect(terminal, "已批准 Pi 范围")
        os.write(terminal[1], b"ready\r")
        self.expect(terminal, "已批准的角色")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "Git 起点")
        os.write(terminal[1], b"\r")
        self.expect(terminal, "Pi 指令")
        os.write(terminal[1], instructions.encode() + b"\r")
        reference = f"{version['toolId']}@1"
        self.expect(terminal, ("任务工具版本", reference))
        os.write(terminal[1], reference.encode() + b"\r")
        self.expect(terminal, ("Lounge 派遣审批", "共享任务工具", "Readiness @1", reference, "a 批准"))
        dispatch = self.command("task", "dispatch-list", "development")["dispatches"][0]
        self.assertEqual(dispatch["target"]["project"]["id"], "demo")
        self.assertEqual(dispatch["state"], "pending")
        self.assertEqual(self.requests, [])
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "n 新建 Pi 派遣")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], b"\x03")
        self.assertEqual(self.wait_terminal(terminal), 0)
        self.command("task", "stop")
        terminal = self.terminal("task", "connect", "development", height=37, width=92)
        self.expect(terminal, "发送给 Lounge")
        self.assertEqual(self.receipts(), [])
        os.write(terminal[1], b"/dispatch\r")
        self.expect(terminal, "n 新建 Pi 派遣")
        os.write(terminal[1], b"\r")
        self.expect(terminal, ("共享任务工具", "Readiness @1", "a 批准"))
        os.write(terminal[1], b"a")
        self.expect(terminal, "回执")
        result = self.settlement(dispatch)
        self.assertEqual(result["dispatch"]["state"], "complete", result)
        invocation, = self.receipts()
        self.assertEqual(invocation["output"], {"repos": ["demo"], "runs": 1, "rejected": True})
        self.assertEqual(invocation["caller"]["dispatchId"], dispatch["id"])
        self.assertEqual(invocation["caller"]["runId"], result["dispatch"]["receipt"]["runId"])
        self.approve(other_dispatch, digest=dispatch["digest"], code=4)
        self.assertEqual(self.command("task", "dispatch-show", "development", other_dispatch["id"])["dispatch"]["state"],
                         "pending")
