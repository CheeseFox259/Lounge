import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest

from fixture_pdf import make_pdf


ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests/fixtures/pi-offline-pdf.ts"
EXTENSION = ROOT / "harnesses/pi/pdf-text.ts"
EXTRACT = ROOT / "capabilities/pdf-text/extract.mjs"
TOOL = "lounge_pdf_text"
MARKER = "Lounge PDF fixture result 75b4"
TASK = "Read sample.pdf and report the sentence printed on its first page."


@unittest.skipUnless(
    os.environ.get("LOUNGE_TEST_PI") == "1", "set LOUNGE_TEST_PI=1 for the native offline Pi fixture"
)
class PiPdfCapabilityTest(unittest.TestCase):
    def setUp(self):
        self.pi = shutil.which("pi")
        self.assertIsNotNone(self.pi, "install Pi and put it on PATH")
        pdftotext = shutil.which("pdftotext")
        self.assertIsNotNone(pdftotext, "put Poppler's pdftotext on PATH")
        temp = tempfile.TemporaryDirectory(prefix="lounge-pi-pdf-")
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.cwd = self.temp / "project"
        self.cwd.mkdir()
        make_pdf(self.cwd / "sample.pdf", MARKER)
        self.settings = self.temp / "agent" / "settings.json"
        self.settings.parent.mkdir()
        self.settings.write_text('{"defaultTools":["read","bash"]}')
        self.process_log = self.temp / "poppler-pids.txt"
        fixture_bin = self.temp / "bin"
        fixture_bin.mkdir()
        poppler = fixture_bin / "pdftotext"
        poppler.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$$" >> "$LOUNGE_FIXTURE_PROCESS_LOG"\n'
            f'exec {shlex.quote(pdftotext)} "$@"\n'
        )
        poppler.chmod(0o755)
        self.env = {
            "HOME": str(self.temp / "home"),
            "LOUNGE_FIXTURE_PROCESS_LOG": str(self.process_log),
            "PATH": str(fixture_bin) + os.pathsep + os.environ["PATH"],
            "PI_CODING_AGENT_DIR": str(self.settings.parent),
            "PI_OFFLINE": "1",
            "PI_TELEMETRY": "0",
            "TERM": "dumb",
            "TMPDIR": str(self.temp),
            "XDG_CACHE_HOME": str(self.temp / "cache"),
            "XDG_CONFIG_HOME": str(self.temp / "config"),
            "XDG_DATA_HOME": str(self.temp / "data"),
        }
        Path(self.env["HOME"]).mkdir()

    def run_pi(self, *, active, pdf="sample.pdf"):
        sessions = self.temp / "sessions"
        before = set(sessions.glob("*.jsonl"))
        self.process_log.write_text("")
        args = [
            self.pi, "--mode", "json", "-p", "--no-approve", "--offline",
            "--no-extensions", "--no-mcp", "--no-skills", "--no-context-files",
            "--no-prompt-templates", "--no-themes", "--session-dir", str(sessions),
            "--model", "lounge-fixture/offline", "--extension", str(FIXTURE),
        ]
        if active:
            args.extend(["--extension", str(EXTENSION)])
        start = time.monotonic()
        run = subprocess.run(
            [*args, TASK], cwd=self.cwd, env={**self.env, "LOUNGE_FIXTURE_PDF": pdf},
            text=True, capture_output=True, timeout=30,
        )
        elapsed = round((time.monotonic() - start) * 1000)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        captures = re.findall(r"^LOUNGE_FIXTURE (.+)$", run.stderr, re.MULTILINE)
        self.assertEqual(len(captures), 1, run.stderr)
        events = [json.loads(line) for line in run.stdout.splitlines() if line.strip()]
        created = set(sessions.glob("*.jsonl")) - before
        self.assertEqual(len(created), 1, events)
        capture = json.loads(captures[0])
        child_pids = [int(pid) for pid in self.process_log.read_text().splitlines()]
        for child_pid in child_pids:
            with self.assertRaises(ProcessLookupError):
                os.kill(child_pid, 0)
        capture["popplerProcesses"] = len(child_pids)
        return capture, events, created.pop(), elapsed

    def test_explicit_session_extracts_real_pdf_then_clean_session_matches_default(self):
        initial_settings = self.settings.read_bytes()
        initial_pdf = (self.cwd / "sample.pdf").read_bytes()
        default, default_events, _, default_ms = self.run_pi(active=False)
        active, active_events, active_history, active_ms = self.run_pi(active=True)
        history_before_restore = active_history.read_bytes()
        restored, restored_events, _, restored_ms = self.run_pi(active=False)

        for context in (default, active, restored):
            self.assertEqual(context["roles"], ["system", "user"])
            self.assertEqual((context["provider"], context["model"]), ("lounge-fixture", "offline"))
        self.assertEqual(default, restored)
        self.assertEqual((default["popplerProcesses"], active["popplerProcesses"]), (0, 1))
        self.assertEqual(self.settings.read_bytes(), initial_settings)
        self.assertEqual(list(self.cwd.iterdir()), [self.cwd / "sample.pdf"])
        self.assertEqual((self.cwd / "sample.pdf").read_bytes(), initial_pdf)
        self.assertEqual(default["active"], ["read", "bash"])
        self.assertNotIn(TOOL, default["registered"])
        self.assertNotIn(TOOL, json.dumps(default))
        self.assertIn(TOOL, active["registered"])
        self.assertEqual(set(active["active"]) - set(default["active"]), {TOOL})
        pdf_tool, = [tool for tool in active["tools"] if tool["name"] == TOOL]
        self.assertNotIn(pdf_tool["description"], default["systemPrompt"])
        self.assertEqual(
            [tool for tool in active["tools"] if tool["name"] != TOOL], default["tools"],
        )
        self.assertGreater(active["toolProjectionBytes"], default["toolProjectionBytes"])
        for events in (default_events, restored_events):
            self.assertFalse(any(event["type"] == "tool_execution_start" for event in events))
        start, = [event for event in active_events if event["type"] == "tool_execution_start"]
        end, = [event for event in active_events if event["type"] == "tool_execution_end"]
        self.assertEqual((start["toolName"], end["toolName"]), (TOOL, TOOL))
        self.assertEqual(start["toolCallId"], end["toolCallId"])
        self.assertFalse(end["isError"])
        self.assertEqual(end["result"]["content"][0]["text"].strip(), MARKER)
        self.assertIn(MARKER.encode("ascii"), history_before_restore)
        self.assertEqual(active_history.read_bytes(), history_before_restore)

        def metrics(context, elapsed):
            return {
                "skills": 0,
                "tools": len(context["tools"]),
                "toolDescriptionsBytes": sum(len(tool["description"].encode()) for tool in context["tools"]),
                "toolProjectionBytes": context["toolProjectionBytes"],
                "systemPromptBytes": len(context["systemPrompt"].encode()),
                "popplerProcesses": context["popplerProcesses"],
                "processElapsedMs": elapsed,
            }

        print(json.dumps({
            "default": metrics(default, default_ms),
            "enabled": metrics(active, active_ms),
            "restored": metrics(restored, restored_ms),
        }, sort_keys=True))

    def test_pdf_symlink_cannot_extend_the_project_scope(self):
        make_pdf(self.temp / "outside.pdf", MARKER)
        (self.cwd / "link.pdf").symlink_to(self.temp / "outside.pdf")
        context, events, history, _ = self.run_pi(active=True, pdf="link.pdf")
        end, = [event for event in events if event["type"] == "tool_execution_end"]
        self.assertTrue(end["isError"])
        self.assertIn("PDF path must stay inside the current project.", json.dumps(end))
        self.assertNotIn(MARKER.encode("ascii"), history.read_bytes())
        self.assertEqual(context["popplerProcesses"], 0)

    def test_shared_command_extracts_project_pdf(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "put Node.js >=22.19 on PATH for the shared command")
        run = subprocess.run(
            [node, str(EXTRACT), "sample.pdf"], cwd=self.cwd, env=self.env,
            text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), MARKER)
