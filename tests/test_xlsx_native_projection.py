import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from time import monotonic
import unittest

from fixture_xlsx import write_workbook


ROOT = Path(__file__).resolve().parents[1]
SHELL_FIXTURE = ROOT / "tests/fixtures/pi-offline-pdf.ts"
ADAPTER = ROOT / "capabilities/xlsx/read.py"


@unittest.skipUnless(os.environ.get("LOUNGE_TEST_XLSX") == "1", "set LOUNGE_TEST_XLSX=1 for the native Pi fixture")
class XlsxNativeProjectionTest(unittest.TestCase):
    def test_uses_existing_bash_without_changing_native_tool_or_skill_projection(self):
        pi = shutil.which("pi")
        self.assertIsNotNone(pi, "put Pi on PATH")
        with tempfile.TemporaryDirectory(prefix="lounge-pi-xlsx-") as directory:
            root = Path(directory).resolve()
            project = root / "project"
            project.mkdir()
            workbook = project / "harbor.xlsx"
            write_workbook(workbook)
            original = workbook.read_bytes()
            (root / "home").mkdir()
            env = {"HOME": str(root / "home"), "PATH": os.environ["PATH"], "TMPDIR": str(root),
                   "PI_CODING_AGENT_DIR": str(root / "native"), "PI_OFFLINE": "1", "PI_TELEMETRY": "0",
                   "XDG_CACHE_HOME": str(root / "cache"), "XDG_CONFIG_HOME": str(root / "config"),
                   "XDG_DATA_HOME": str(root / "data")}
            base = [pi, "--mode", "json", "--print", "--offline", "--no-session", "--no-approve", "--no-extensions",
                    "--no-mcp", "--no-context-files", "--no-prompt-templates", "--no-themes", "--tools", "read,bash",
                    "--model", "lounge-fixture/offline", "--extension", str(SHELL_FIXTURE)]
            command = shlex.join([sys.executable, "-I", "-B", str(ADAPTER), workbook.name,
                                  "--sheet", "North", "--range", "B2:C6", "--sum"])

            def native(enabled):
                variables = {**env, "LOUNGE_FIXTURE_COMMANDS": json.dumps([command] if enabled else [])}
                start = monotonic()
                with subprocess.Popen([*base, f"Run the explicitly approved command: {command}" if enabled else "Ready"],
                                      cwd=project, env=variables, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True, start_new_session=True) as process:
                    try:
                        stdout, stderr = process.communicate(timeout=15)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.communicate()
                        raise
                    self.assertEqual(process.returncode, 0, stdout + stderr)
                    with self.assertRaises(ProcessLookupError):
                        os.killpg(process.pid, 0)
                elapsed = round(1000 * (monotonic() - start))
                capture, = [line.removeprefix("LOUNGE_FIXTURE ") for line in stderr.splitlines()
                            if line.startswith("LOUNGE_FIXTURE ")]
                events = [json.loads(line) for line in stdout.splitlines()]
                tools = [event for event in events if event["type"] == "tool_execution_end"]
                return json.loads(capture), tools, elapsed

            default, enabled, restored = [native(selection) for selection in (False, True, False)]
            self.assertEqual(default[0], enabled[0])
            self.assertEqual(default[0], restored[0])
            for marker in ("agent-lounge/xlsx", "capabilities/xlsx", "xlsx workbook analysis"):
                self.assertNotIn(marker, json.dumps(default[0]).casefold())
            self.assertEqual(default[0]["active"], ["read", "bash"])
            self.assertEqual(default[1] + restored[1], [])
            result, = enabled[1]
            self.assertEqual(result["toolName"], "bash")
            self.assertFalse(result["isError"])
            parsed = json.loads(result["result"]["content"][0]["text"])
            self.assertEqual(parsed["analysis"]["sum"], "20.0")
            self.assertEqual(workbook.read_bytes(), original)
            self.assertEqual(list(project.iterdir()), [workbook])

            def measure(sample):
                context, calls, elapsed = sample
                return {"toolProjectionBytes": context["toolProjectionBytes"],
                        "systemPromptBytes": len(context["systemPrompt"].encode()),
                        "invocations": len(calls), "startupAndTurnMs": elapsed}

            print(json.dumps({"default": measure(default), "enabled": measure(enabled), "restored": measure(restored),
                              "residualProcesses": 0, "adapterVersion": parsed["engine"]["version"]}))
