from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import unittest

from test_task_orchestration import text
from test_task_session import CLI, TaskSessionFixture


EMPTY = {"type": "object", "additionalProperties": False}


@unittest.skipUnless(shutil.which("node")
                     and (CLI.parents[1] / "runtime/node_modules/@earendil-works/pi-codemode").is_dir(),
                     "Generated tools require the locked Node task runtime")
class TaskToolTest(TaskSessionFixture, unittest.TestCase):
    def start_task(self):
        self.addCleanup(lambda: self.command("task", "stop"))
        self.command("task", "start", "demo", "--id", "development")

    def write_definition(self, source, *, input_schema=EMPTY, output_schema=True):
        file = self.root / "tool.json"
        file.write_text(json.dumps({"name": "Task summary", "description": "Summarize the current task",
                                    "source": source, "inputSchema": input_schema, "outputSchema": output_schema}))
        return file

    def save(self, source, *, input_schema=EMPTY, output_schema=True, code=0):
        definition = self.write_definition(source, input_schema=input_schema, output_schema=output_schema)
        return self.command("task", "tool-save", "development", str(definition), code=code)

    def invoke(self, version, *, input_value="{}", request_id=None, code=0):
        args = ("--request-id", request_id) if request_id else ()
        return self.command("task", "tool-invoke", "development", version["toolId"], "--revision", str(version["revision"]),
                            "--input", input_value, *args, code=code)

    def test_natural_language_saves_and_runs_tool_then_can_revise_it(self):
        prompt = "请生成工具，用当前任务里登记的仓库整理一条进度摘要，然后立即运行。"
        source = ('const status = await tools.run_status({});\n'
                  'return { projects: status.repositories.map(({ project }) => project.id) };')
        shape = {"type": "object", "properties": {"projects": {"type": "array", "items": {"type": "string"}}},
                 "required": ["projects"], "additionalProperties": False}

        def tool_round(request):
            message = request["messages"][-1]
            if message["role"] == "user" and text(message) == prompt:
                return [("lounge_tool_interface", {})]
            if message["role"] == "tool":
                value = json.loads(text(message))
                if "declarations" in value:
                    if "run_status" not in value["declarations"] or 'load("input")' not in value["skill"]:
                        return []
                    return [("lounge_tool_save", {"name": "Task summary", "description": "List registered repository IDs",
                                                   "source": source, "inputSchema": json.dumps(EMPTY),
                                                   "outputSchema": json.dumps(shape)})]
                if "version" in value:
                    version = value["version"]
                    return [("lounge_tool_invoke", {"toolId": version["toolId"], "revision": version["revision"],
                                                     "input": "{}"})]
            return []

        def respond(request):
            message = request["messages"][-1]
            output = json.loads(text(message))["invocation"]["output"]
            yield {"role": "assistant", "content": "当前登记仓库为 " + ", ".join(output["projects"])}, "stop"

        self.model_endpoint(respond, tool_round=tool_round)
        self.start_task()
        terminal = self.terminal("task", "connect", "development", height=35)
        self.expect(terminal, "Send to Lounge")
        os.write(terminal[1], prompt.encode() + b"\r")
        self.expect(terminal, "当前登记仓库为 demo", timeout=10)
        self.wait_for(lambda: any(message["role"] == "assistant" and message["status"] == "complete"
                                 for message in self.command("task", "show", "development")["messages"]))
        self.assertTrue(any("lounge_tool_interface" in text(message) for message in self.requests[0]["messages"]
                            if message["role"] == "system"))
        version, = self.command("task", "tool-list", "development")["tools"]
        self.assertEqual((version["taskId"], version["revision"], version["source"], version["outputSchema"]),
                         ("development", 1, source, shape))
        self.assertEqual(version["sourceHash"], hashlib.sha256(source.encode()).hexdigest())
        self.assertEqual(version["hostApiVersion"], 1)
        receipt, = self.command("task", "tool-receipt", "development")["invocations"]
        self.assertEqual((receipt["output"], receipt["caller"], receipt["revision"], receipt["sourceHash"]),
                         ({"projects": ["demo"]}, {"kind": "task-model"}, 1, version["sourceHash"]))
        self.assertEqual([(call["name"], call["status"]) for call in receipt["calls"]], [("run_status", "ok")])

        file = self.write_definition('const { prefix } = load("input"); return prefix + " lounge";',
                                     input_schema={"type": "object", "properties": {"prefix": {"type": "string"}},
                                                   "required": ["prefix"], "additionalProperties": False},
                                     output_schema={"type": "string"})
        save = ("task", "tool-save", "development", str(file), "--tool-id", version["toolId"], "--base-revision", "1")
        updated = self.command(*save)["version"]
        self.assertEqual(updated["revision"], 2)
        self.command(*save, code=4)
        same = self.command("task", "tool-show", "development", version["toolId"], "--revision", "1")["version"]
        self.assertEqual(same, version)
        current = self.command("task", "tool-show", "development", version["toolId"])["version"]
        self.assertEqual(current, updated)
        first = self.invoke(updated, input_value='{"prefix":"hello"}', request_id="same")["invocation"]
        self.assertEqual(first["output"], "hello lounge")
        self.assertEqual(self.invoke(updated, input_value='{"prefix":"hello"}', request_id="same")["invocation"], first)
        self.invoke(updated, input_value='{"prefix":"different"}', request_id="same", code=4)
        self.invoke(version, request_id="same", code=4)
        self.assertEqual(self.invoke(updated)["invocation"]["diagnostic"]["kind"], "input")
        older, = self.command("task", "tool-receipt", "development", "--invocation-id", receipt["id"])["invocations"]
        self.assertEqual(older, receipt)

        self.command("task", "start", "demo", "--id", "separate")
        self.assertEqual(self.command("task", "tool-list", "separate")["tools"], [])
        self.command("task", "tool-show", "separate", version["toolId"], code=3)
        self.command("task", "tool-invoke", "separate", version["toolId"], "--revision", "1", "--input", "{}", code=3)
        self.command("task", "tool-receipt", "separate", "--invocation-id", receipt["id"], code=3)

    @unittest.skipUnless(sys.platform == "darwin", "Managed Pi scope fixture requires macOS")
    def test_host_boundaries_and_pending_dispatch(self):
        self.prepare_dispatch(scope=("read",), role="reviewer")
        self.command("task", "link-scope", "development", "--project", "demo", "--scope", "ready")
        definition = self.save('return await tools.dispatch_request({ scope: "ready", role: "reviewer", '
                               'project: "demo", instructions: "Read the repository guidance" });')["version"]
        result = self.invoke(definition, request_id="proposal")["invocation"]
        dispatch = result["output"]["dispatch"]
        self.assertEqual((result["status"], dispatch["state"]), ("complete", "pending"))
        self.assertEqual(self.invoke(definition, request_id="proposal")["invocation"], result)
        self.assertEqual(self.command("task", "dispatch-list", "development")["dispatches"], [dispatch])

        self.save("return (", code=2)
        self.save("return 1;", output_schema={"type": "string", "pattern": ".*"}, code=2)
        criteria = (
            ('return "wrong type";', {"type": "number"}, "output", "Invalid tool output"),
            ('return await tools.run_status({id: "other-task"});', True, "script", "Invalid run_status arguments"),
            ('return await tools.dispatch_decide({});', True, "script", "dispatch_decide"),
            ('return typeof process + " " + typeof fetch;', True, None, "undefined undefined"),
            ('throw new Error("tool trial failed");', True, "script", "tool trial failed"),
            ('for (let i = 0; i < 17; i++) await tools.event_wait({after: 0}); return 1;',
             True, "call-limit", "16-call"),
            ('// @options: {"timeout_ms": 500}\nwhile (true) {}', True, "timeout", "500"),
        )
        for source, output_schema, kind, expected in criteria:
            with self.subTest(source=source):
                version = self.save(source, output_schema=output_schema)["version"]
                receipt = self.invoke(version)["invocation"]
                if kind:
                    self.assertEqual((receipt["status"], receipt["diagnostic"]["kind"]), ("failed", kind))
                    self.assertIn(expected, receipt["diagnostic"]["message"])
                else:
                    self.assertEqual((receipt["status"], receipt["output"]), ("complete", expected))


    def test_restart_preserves_interrupted_receipt_without_replay(self):
        self.start_task()
        version = self.save('await tools.event_wait({after: 0, waitMs: 10000}); return "finished";')["version"]
        with ThreadPoolExecutor() as pool:
            active = pool.submit(subprocess.run, [CLI, "--home", self.home, "task", "tool-invoke", "development",
                                 version["toolId"], "--revision", "1", "--input", "{}", "--request-id", "same",
                                 "--json"], cwd=self.root, env=self.env, capture_output=True, timeout=15)

            def running_receipt():
                receipts = self.command("task", "tool-receipt", "development")["invocations"]
                return next((receipt for receipt in receipts if receipt["status"] == "running"), None)

            original = self.wait_for(running_receipt)
            self.assertEqual(self.invoke(version, request_id="same")["invocation"], original)
            self.command("task", "start", "demo", "--id", "another")
            self.assertEqual(self.command("task", "tool-list", "another")["tools"], [])
            owner = next((self.root / "state").rglob("owner.lock"))
            os.kill(int(owner.read_text()), signal.SIGKILL)
            self.assertNotEqual(active.result().returncode, 0)

        interrupted, = self.command("task", "tool-receipt", "development")["invocations"]
        self.assertEqual((interrupted["id"], interrupted["status"], interrupted["revision"]),
                         (original["id"], "interrupted", 1))
        self.assertEqual(self.invoke(version, request_id="same")["invocation"], interrupted)
        self.assertEqual(self.command("task", "tool-receipt", "development")["invocations"], [interrupted])
