import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class PresetTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)

    def cli(self, *arguments, check=True):
        return subprocess.run(
            [sys.executable, "-B", ROOT / "tools/presets.py", *arguments],
            capture_output=True, text=True, check=check,
        )

    def test_explicit_project_preference_only_suggests_a_preset(self):
        project = self.work / "project"
        preference = project / ".agent-lounge/preset.json"
        preference.parent.mkdir(parents=True)
        preference.write_text('{"preset":"agent-lounge/reviewer"}\n')

        result = json.loads(self.cli("suggest", "--project", project).stdout)

        self.assertEqual(result["status"], "SUGGESTION")
        self.assertEqual(result["preset"], "agent-lounge/reviewer")
        self.assertEqual(result["source"], "project-preference")
        self.assertFalse(result["environmentChanged"])

    def test_cross_project_preference_conflict_does_not_select_a_preset(self):
        projects = []
        for name, preset in (("first", "agent-lounge/minimal-coding"), ("second", "agent-lounge/reviewer")):
            project = self.work / name
            preference = project / ".agent-lounge/preset.json"
            preference.parent.mkdir(parents=True)
            preference.write_text(json.dumps({"preset": preset}) + "\n")
            projects.append(project)

        completed = self.cli("suggest", "--project", projects[0], "--project", projects[1], check=False)
        result = json.loads(completed.stdout)

        self.assertEqual(completed.returncode, 1)
        self.assertEqual(result["status"], "CONFLICT")
        self.assertIsNone(result["preset"])
        self.assertEqual([item["preset"] for item in result["preferences"]],
                         ["agent-lounge/minimal-coding", "agent-lounge/reviewer"])
        self.assertFalse(result["environmentChanged"])

    def test_task_preset_explicitly_resolves_a_project_conflict(self):
        projects = []
        for name, preset in (("first", "agent-lounge/minimal-coding"), ("second", "agent-lounge/reviewer")):
            project = self.work / name
            preference = project / ".agent-lounge/preset.json"
            preference.parent.mkdir(parents=True)
            preference.write_text(json.dumps({"preset": preset}) + "\n")
            projects.append(project)

        result = json.loads(self.cli(
            "suggest", "--project", projects[0], "--project", projects[1],
            "--preset", "agent-lounge/minimal-coding",
        ).stdout)

        self.assertEqual(result["status"], "EXPLICIT")
        self.assertEqual(result["preset"], "agent-lounge/minimal-coding")
        self.assertEqual(result["source"], "task-preset")
        self.assertEqual(len(result["preferences"]), 2)
        self.assertFalse(result["environmentChanged"])

    def test_project_without_a_preference_does_not_block_the_task(self):
        project = self.work / "project"
        project.mkdir()

        result = json.loads(self.cli("suggest", "--project", project).stdout)

        self.assertEqual(result["status"], "NO_PREFERENCE")
        self.assertIsNone(result["preset"])
        self.assertEqual(result["preferences"], [])
        self.assertFalse(result["environmentChanged"])

    def test_reviewer_review_and_package_use_explicit_read_only_tool_selection(self):
        draft = self.work / "reviewer.json"
        package = self.work / "native"
        self.cli("draft", draft, "--from", "reviewer")
        review = json.loads(self.cli("review", draft).stdout)
        self.assertEqual(review["preset"]["id"], "agent-lounge/reviewer")
        self.assertEqual(review["scope"]["write"], "none")
        self.assertFalse(package.exists())

        self.cli("prepare-pi", draft, package, "--reviewed", review["digest"])
        manifest = json.loads((package / "package.json").read_text())
        preset = json.loads((package / "preset.json").read_text())
        self.assertEqual(manifest["wardrobe"]["agent"]["settings"]["defaultTools"], ["read", "grep", "find", "ls"])
        [adapter] = preset["resources"]
        self.assertEqual(adapter["kind"], "extensions")
        [adapter_path] = adapter["include"]
        self.assertEqual(manifest["pi"]["extensions"], [adapter_path])
        self.assertEqual(review["adapter"]["sha256"], hashlib.sha256((package / adapter_path).read_bytes()).hexdigest())
        self.assertNotIn("runtime", preset)
        self.assertIn("severity", " ".join(preset["persona"]["append"]))
