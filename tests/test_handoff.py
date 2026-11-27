import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from fixture_pdf import make_pdf


CLI = Path(__file__).resolve().parents[1] / "bin/lounge"


class HandoffTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()
        subprocess.run(["git", "init", "--quiet", str(self.project)], check=True)
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.root / "user"),
                    "XDG_STATE_HOME": str(self.root / "state"), "XDG_DATA_HOME": str(self.root / "data"),
                    "XDG_CACHE_HOME": str(self.root / "cache")}
        self.apply("project", "add", "sample", "--path", str(self.project), "--category", "applications")
        self.apply("project", "grant", "sample", "--harness", "antigravity", "--operation", "read")
        self.apply("door", "scope", "source-task", "--project", "sample", "--harness", "antigravity",
                   "--role", "daily-coding", "--operation", "read")
        self.notes = self.root / "handoff.json"
        self.summary = {"schemaVersion": 1, "goal": "Implement the status page", "decisions": ["Keep the HTML local"],
                        "checks": ["Opened the status page in the native browser"],
                        "openQuestions": ["Confirm keyboard focus after refresh"], "nextStep": "Test the refresh button"}
        self.notes.write_text(json.dumps(self.summary))
        self.command = ("door", "handoff", "source-task", "--from", str(self.notes), "--from-frontend", "desktop",
                        "--to", "codex")

    def lounge(self, *args, code=0):
        proc = subprocess.run([str(CLI), "--home", str(self.home), *args, "--json"], cwd=self.root,
                              env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)["facts"]

    def apply(self, *args):
        plan = self.lounge(*args)["plan"]
        return self.lounge(*args, "--apply", plan["digest"])

    def test_desktop_handoff_keeps_source_and_requires_recipient_environment(self):
        preview = self.lounge(*self.command)
        handoff = preview["handoff"]
        self.assertEqual(handoff["source"]["frontend"], "desktop")
        self.assertEqual(handoff["source"]["model"], "unknown")
        self.assertEqual(handoff["source"]["evidence"], "user-supplied-summary")
        self.assertEqual(handoff["project"]["gitRoot"], str(self.project))
        self.assertEqual(handoff["summary"]["checks"], self.summary["checks"])
        self.assertEqual(handoff["recipient"]["harness"], "codex")
        self.assertEqual(handoff["recipient"]["state"], "requires-new-task-approval")
        self.assertEqual([step["owner"] for step in preview["plan"]["steps"]], ["local-state"])
        self.assertEqual(preview["plan"]["externalEffects"], [])
        self.assertFalse(Path(preview["localArtifact"]).exists())
        applied = self.lounge(*self.command, "--apply", preview["plan"]["digest"])
        self.assertEqual(json.loads(Path(applied["localArtifact"]).read_text()), handoff)
        self.assertEqual(json.loads(self.notes.read_text()), self.summary)
        self.assertFalse(self.lounge(*self.command)["plan"]["approvable"])

    def test_handoff_rejects_unverified_notes_and_stale_approval(self):
        preview = self.lounge(*self.command)["plan"]
        self.notes.write_text(json.dumps({**self.summary, "nextStep": "Review the mobile layout"}))
        self.lounge(*self.command, "--apply", preview["digest"], code=4)
        self.notes.write_text(json.dumps({**self.summary, "sessionHistory": ["unrelated conversation"]}))
        self.lounge(*self.command, code=4)

    def test_desktop_entry_checks_current_scope_and_keeps_native_state_unverified(self):
        before = list(sorted((self.root / "state").rglob("*.json")))
        entry = self.lounge("door", "desktop", "source-task")["desktopEntry"]
        self.assertEqual(entry["project"]["path"], str(self.project))
        self.assertEqual(entry["permissions"], {"operations": ["read"], "nativeEnforcement": "unknown"})
        self.assertEqual(entry["environment"]["strategy"], "manual-native-project")
        self.assertEqual(entry["environment"]["model"], "unknown")
        self.assertIn("Daily Coding", entry["environment"]["instructions"])
        self.assertEqual(before, list(sorted((self.root / "state").rglob("*.json"))))
        self.assertEqual(entry["environment"]["resources"]["capabilities"], [])
        self.lounge("door", "desktop", "source-task", "--capability", "pdf-text", code=3)
        pdf = self.project / "brief.pdf"
        make_pdf(pdf, "A Desktop document fixture.")
        self.apply("capability", "install", "pdf-text")
        self.apply("capability", "use", "pdf-text", "--harness", "antigravity", "--task", "source-task",
                   "--input", "brief.pdf")
        document = self.lounge("door", "desktop", "source-task", "--capability", "pdf-text")["desktopEntry"]
        route, = document["environment"]["resources"]["capabilities"]
        self.assertEqual(route["inputs"], ["brief.pdf"])
        self.assertEqual(route["activation"], "unknown")
        self.assertEqual(route["invocation"], "unknown")
        moved = self.root / "outside.pdf"
        pdf.rename(moved)
        pdf.symlink_to(moved)
        self.lounge("door", "desktop", "source-task", "--capability", "pdf-text", code=4)
        self.apply("project", "revoke", "sample", "--harness", "antigravity")
        self.lounge("door", "desktop", "source-task", code=3)
