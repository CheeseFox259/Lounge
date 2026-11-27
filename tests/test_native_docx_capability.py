import json
import os
from http.server import HTTPServer
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import time
import unittest
from zipfile import ZipFile

from test_docx_capability import ADAPTER, Document, ROOT
from test_kimi_pdf_capability import OfflineModel, first_request_context, tool_call


MARKER = "Approved project DOCX marker c278."
PARAGRAPH = "Approved appendix and next action."
READ_PROMPT = "Read the body of original.docx."
TASK_PROMPT = f"{READ_PROMPT} Then append the approved paragraph to edited.docx."


class NativeDocxCapabilityTest(unittest.TestCase):
    def setUp(self):
        if Document is None:
            self.skipTest("requires the optional python-docx dependency")
        directory = tempfile.TemporaryDirectory(prefix="lounge-native-docx-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        home = self.root / "home"
        home.mkdir()
        self.pid_log = self.root / "python-pids"
        self.env = {"HOME": str(home), "PATH": os.environ["PATH"], "TERM": "dumb", "TMPDIR": str(self.root)}
        self.original = self.project / "original.docx"
        document = Document()
        document.add_paragraph(MARKER)
        document.save(self.original)
        self.original_content = self.original.read_bytes()
        shim = self.root / "python3"
        shim.write_text(f'#!/bin/sh\nprintf "%s\n" "$$" >> {shlex.quote(str(self.pid_log))}\n'
                        f'exec {shlex.quote(sys.executable)} "$@"\n')
        shim.chmod(0o700)
        argv = [str(shim), "-I", "-B", str(ADAPTER), "--input", self.original.name]
        self.commands = [shlex.join(argv), shlex.join([*argv, "--output", "edited.docx", "--text", PARAGRAPH])]

    def invoke(self, args, **env):
        self.pid_log.write_text("")
        start = time.monotonic_ns()
        result = subprocess.run(args, cwd=self.project, env={**self.env, **env}, text=True,
                                capture_output=True, timeout=25)
        elapsed = round((time.monotonic_ns() - start) / 1_000_000)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        pids = [int(pid) for pid in self.pid_log.read_text().splitlines()]
        for pid in pids:
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
        return result, elapsed, len(pids)

    def assert_edited_output(self):
        output = self.project / "edited.docx"
        with ZipFile(output) as package:
            self.assertIsNone(package.testzip())
        self.assertEqual([paragraph.text for paragraph in Document(output).paragraphs], [MARKER, PARAGRAPH])
        self.assertEqual(self.original.read_bytes(), self.original_content)
        self.assertEqual(sorted(path.name for path in self.project.iterdir()), ["edited.docx", "original.docx"])
        output.rename(self.root / output.name)

    @unittest.skipUnless(os.environ.get("LOUNGE_TEST_PI") == "1", "set LOUNGE_TEST_PI=1 for native Pi")
    def test_pi_existing_bash_reads_and_edits_without_loading_a_docx_tool(self):
        pi = shutil.which("pi")
        self.assertIsNotNone(pi, "put Pi on PATH")
        args = [pi, "--mode", "json", "-p", "--offline", "--no-approve", "--no-session",
                "--no-extensions", "--no-mcp", "--no-skills", "--no-context-files", "--no-prompt-templates",
                "--no-themes", "--tools", "read,bash", "--model", "lounge-fixture/offline", "--extension",
                str(ROOT / "tests/fixtures/pi-offline-pdf.ts")]
        contexts, timings, counts = [], [], []
        for commands in ([], self.commands, []):
            run, elapsed, count = self.invoke([*args, TASK_PROMPT if commands else READ_PROMPT],
                                              PI_CODING_AGENT_DIR=str(self.root / "pi"), PI_TELEMETRY="0",
                                              LOUNGE_FIXTURE_COMMANDS=json.dumps(commands))
            prefix = "LOUNGE_FIXTURE "
            captured, = [json.loads(line.removeprefix(prefix)) for line in run.stderr.splitlines()
                         if line.startswith(prefix)]
            contexts.append(captured)
            timings.append(elapsed)
            counts.append(count)
            events = [json.loads(line) for line in run.stdout.splitlines() if line]
            results = [event for event in events if event["type"] == "tool_execution_end"]
            if commands:
                self.assertEqual([event["toolName"] for event in results], ["bash", "bash"])
                self.assertTrue(all(not event["isError"] for event in results))
                self.assertIn(MARKER, json.dumps(results[0]))
                self.assertIn("edited.docx", json.dumps(results[1]))
                self.assert_edited_output()
            else:
                self.assertEqual(results, [])
        self.assertEqual(contexts[0], contexts[1])
        self.assertEqual(contexts[0], contexts[2])
        self.assertNotIn("capabilities/docx", contexts[0]["systemPrompt"])
        self.assertEqual(counts, [0, 2, 0])
        print(json.dumps({"identicalProjections": True, "toolBytes": contexts[0]["toolProjectionBytes"],
                          "elapsedMs": timings, "adapterProcesses": counts}))

    @unittest.skipUnless(os.environ.get("LOUNGE_TEST_KIMI") == "1", "set LOUNGE_TEST_KIMI=1 for native Kimi")
    def test_kimi_existing_bash_reads_and_edits_without_loading_a_docx_tool(self):
        kimi = shutil.which(os.environ.get("LOUNGE_KIMI_BIN", "kimi"))
        self.assertIsNotNone(kimi, "put Kimi Code on PATH")
        contexts, timings, counts = [], [], []
        with HTTPServer(("127.0.0.1", 0), OfflineModel) as server:
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                for commands in ([], self.commands, []):
                    server.requests = []
                    server.responses = [tool_call(f"docx-{index}", "Bash", cwd=str(self.project), command=command)
                                        for index, command in enumerate(commands)]
                    server.responses.append({"content": "Completed controlled test."})
                    run, elapsed, count = self.invoke(
                        [kimi, "-p", TASK_PROMPT if commands else READ_PROMPT, "--output-format", "stream-json"],
                        KIMI_CODE_HOME=str(self.root / "kimi"), KIMI_DISABLE_TELEMETRY="1", KIMI_CODE_REGION_MARKER="off",
                        KIMI_MODEL_NAME="lounge-offline", KIMI_MODEL_API_KEY="local-fixture-only",
                        KIMI_MODEL_PROVIDER_TYPE="openai", KIMI_MODEL_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1")
                    self.assertFalse(server.responses, run.stdout + run.stderr)
                    contexts.append(first_request_context(server.requests[0][0]))
                    timings.append(elapsed)
                    counts.append(count)
                    events = [json.loads(line) for line in run.stdout.splitlines() if line]
                    results = [event for event in events if event.get("role") == "tool"]
                    if commands:
                        self.assertEqual([event["tool_call_id"] for event in results], ["docx-0", "docx-1"])
                        self.assertIn(MARKER, results[0]["content"])
                        self.assertIn("edited.docx", results[1]["content"])
                        self.assert_edited_output()
                    else:
                        self.assertEqual(results, [])
            finally:
                server.shutdown()
                worker.join()
        for context in contexts[1:]:
            self.assertEqual(context[0], contexts[0][0])
            self.assertEqual(context[1], contexts[0][1])
        self.assertNotIn("capabilities/docx", json.dumps(contexts[0]))
        self.assertEqual(counts, [0, 2, 0])
        tool_bytes = len(json.dumps(contexts[0][0], ensure_ascii=False, separators=(",", ":")).encode())
        print(json.dumps({"identicalProjections": True, "toolBytes": tool_bytes,
                          "elapsedMs": timings, "adapterProcesses": counts}))
