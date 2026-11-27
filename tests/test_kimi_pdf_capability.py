import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
from threading import Thread
import time
import unittest

from fixture_pdf import make_pdf


ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "capabilities/pdf-text/README.md"
EXTRACTOR = CATALOG.with_name("extract.mjs")
MARKER = "Lounge Kimi PDF sample 79c5"
PDF = "sample.pdf"
TASK = f"Report the first sentence printed in {PDF}."


class OfflineModel(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/chat/completions" or not self.server.responses:
            self.send_error(400, "Unexpected fixture request")
            return
        body = self.rfile.read(int(self.headers["Content-Length"]))
        request = json.loads(body)
        self.server.requests.append((request, len(body)))
        delta = {"role": "assistant", **self.server.responses.pop(0)}
        choices = [{"index": 0, "delta": delta,
                    "finish_reason": "tool_calls" if "tool_calls" in delta else "stop"}]
        chunk = {"id": "fixture", "object": "chat.completion.chunk", "model": request["model"],
                 "choices": choices}
        body = ("data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def tool_call(call_id, name, **arguments):
    return {"tool_calls": [{"index": 0, "id": call_id, "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)}}]}


def first_request_context(request):
    return request["tools"], [message["content"] for message in request["messages"]
                              if message["role"] == "system"]


@unittest.skipUnless(os.environ.get("LOUNGE_TEST_KIMI") == "1",
                     "set LOUNGE_TEST_KIMI=1 for the native offline Kimi fixture")
class KimiPdfCapabilityTest(unittest.TestCase):
    def test_read_and_bash_extract_the_shared_pdf_without_adding_a_schema(self):
        kimi = shutil.which(os.environ.get("LOUNGE_KIMI_BIN", "kimi"))
        poppler = shutil.which("pdftotext")
        self.assertIsNotNone(kimi, "put Kimi Code CLI on PATH or set LOUNGE_KIMI_BIN")
        self.assertIsNotNone(poppler, "put Poppler's pdftotext on PATH")
        self.assertIsNotNone(shutil.which("node"), "put Node.js >=22.19 on PATH")

        with tempfile.TemporaryDirectory(prefix="lounge-kimi-pdf-") as directory:
            temp = Path(directory).resolve()
            project = temp / "project"
            project.mkdir()
            make_pdf(project / PDF, MARKER)
            original_pdf = (project / PDF).read_bytes()
            (temp / "home").mkdir()
            (temp / "bin").mkdir()
            pid_log = temp / "poppler-pids"
            shim = temp / "bin/pdftotext"
            shim.write_text(
                f'#!/bin/sh\nprintf "%s\\n" "$$" >> {shlex.quote(str(pid_log))}\n'
                f'exec {shlex.quote(poppler)} "$@"\n'
            )
            shim.chmod(0o755)
            command = shlex.join(["node", str(EXTRACTOR), PDF])
            with HTTPServer(("127.0.0.1", 0), OfflineModel) as server:
                worker = Thread(target=server.serve_forever)
                worker.start()
                try:
                    env = {
                        "PATH": str(shim.parent) + os.pathsep + os.environ["PATH"],
                        "HOME": str(temp / "home"),
                        "KIMI_CODE_HOME": str(temp / "kimi"),
                        "KIMI_DISABLE_TELEMETRY": "1",
                        "KIMI_CODE_REGION_MARKER": "off",
                        "KIMI_MODEL_NAME": "lounge-offline",
                        "KIMI_MODEL_API_KEY": "local-fixture-only",
                        "KIMI_MODEL_PROVIDER_TYPE": "openai",
                        "KIMI_MODEL_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                    }

                    def run_kimi(prompt, *responses):
                        server.requests = []
                        server.responses = list(responses)
                        pid_log.write_text("")
                        start = time.monotonic()
                        run = subprocess.run(
                            [kimi, "--add-dir", str(project), "-p", prompt,
                             "--output-format", "stream-json"],
                            cwd=ROOT, env=env, text=True, capture_output=True, timeout=15,
                        )
                        elapsed = round((time.monotonic() - start) * 1000)
                        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                        self.assertFalse(server.responses, run.stdout + run.stderr)
                        events = [json.loads(line) for line in run.stdout.splitlines()]
                        pids = pid_log.read_text().splitlines()
                        for pid in pids:
                            with self.assertRaises(ProcessLookupError):
                                os.kill(int(pid), 0)
                        return server.requests, events, len(pids), elapsed

                    default = run_kimi(TASK, {"content": "Baseline fixture."})
                    explicit = run_kimi(
                        f"{TASK} Read {CATALOG} and use its Kimi instructions in {project}.",
                        tool_call("read-lounge", "Read", path=str(CATALOG)),
                        tool_call("bash-lounge", "Bash", cwd=str(project), command=command),
                        {"content": "Finished the fixture."},
                    )
                    clean = run_kimi(TASK, {"content": "Baseline fixture."})
                finally:
                    server.shutdown()
                    worker.join()

            baseline = first_request_context(default[0][0][0])
            for requests, _, _, _ in (explicit, clean):
                for request, _ in requests:
                    self.assertEqual(request["model"], "lounge-offline")
                    self.assertEqual(first_request_context(request), baseline)
            tools, system = baseline
            self.assertTrue({"Read", "Bash"} <= {tool["function"]["name"] for tool in tools})
            for marker in ("lounge_pdf_text", "agent-lounge/pdf-text", "extract.mjs"):
                self.assertNotIn(marker, json.dumps(baseline))
            read, shell = [event for event in explicit[1] if event["role"] == "tool"]
            self.assertEqual(read["tool_call_id"], "read-lounge")
            self.assertIn("## 在 Kimi Code 中使用", read["content"])
            self.assertIn("capabilities/pdf-text/extract.mjs", read["content"])
            self.assertEqual(shell["tool_call_id"], "bash-lounge")
            self.assertEqual(shell["content"].strip(), MARKER)
            self.assertIn(MARKER, json.dumps(explicit[0][-1][0]["messages"]))
            self.assertEqual([run[2] for run in (default, explicit, clean)], [0, 1, 0])
            self.assertEqual(list(project.iterdir()), [project / PDF])
            self.assertEqual((project / PDF).read_bytes(), original_pdf)
            self.assertFalse((temp / "kimi/config.toml").exists())
            self.assertEqual(len({event["session_id"] for run in (default, explicit, clean)
                                  for event in run[1] if event.get("type") == "session.resume_hint"}), 3)

            _, listing, skill_summary = "\n".join(system).partition("Current available skills:")
            print(json.dumps({
                "visibleSkills": sum(line.startswith("- ") for line in skill_summary.splitlines())
                if listing else None,
                "tools": len(tools),
                "descriptionBytes": sum(len(tool["function"]["description"].encode())
                                        for tool in tools),
                "toolSchemaBytes": len(json.dumps(
                    tools, ensure_ascii=False, separators=(",", ":")).encode()),
                "systemBytes": sum(len(message.encode()) for message in system),
                "loopbackRequestBytes": [[size for _, size in run[0]]
                                         for run in (default, explicit, clean)],
                "elapsedMs": [run[3] for run in (default, explicit, clean)],
            }))
