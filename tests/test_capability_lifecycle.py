import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin/lounge"


class CapabilityLifecycleTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(self.root / "user"),
            "XDG_STATE_HOME": str(self.root / "state"), "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
        }
        self.home = self.root / "home"
        self.home.mkdir()
        self.skill = self.root / "external/SKILL.md"
        self.skill.parent.mkdir()
        self.skill.write_text("---\nname: teamwork\n---\nCheck assumptions first.\n")
        self.definition = self.root / "teamwork.json"
        self.identity = "example/teamwork"
        self.write_definition()

    def write_definition(self, **overrides):
        definition = {
            "schemaVersion": 1, "id": self.identity, "title": "Teamwork", "description": "Review assumptions",
            "owner": "Example upstream", "source": "https://example.com/teamwork", "revision": "v1",
            "defaultExposure": "hidden", "inputs": ["a draft"], "outputs": ["review notes"], "dependencies": [],
            "resources": {"skill": {"root": "external", "path": str(self.skill),
                                    "sha256": hashlib.sha256(self.skill.read_bytes()).hexdigest()}},
            "strategies": [{"harness": "codex", "method": "on-demand-read", "resource": "skill",
                            "command": None, "args": [], "operations": ["read"]}],
        }
        self.definition.write_text(json.dumps({**definition, **overrides}))

    def lounge(self, *args, code=0):
        result = subprocess.run([str(CLI), "--home", str(self.home), *args, "--json"], cwd=self.root,
                                env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def approve(self, *args):
        plan = self.lounge(*args)["facts"]["plan"]
        return self.lounge(*args, "--apply", plan["digest"])["facts"]

    def test_register_a_fixed_external_resource_without_exposing_it(self):
        args = ("capability", "add", str(self.definition))
        self.assertEqual(self.lounge("capability", "validate", str(self.definition))["facts"]["definition"]["id"],
                         self.identity)
        preview = self.lounge(*args, "--dry-run")["facts"]["plan"]
        self.assertFalse(preview["approvable"])
        self.assertFalse((self.root / "state").exists())
        plan = self.lounge(*args)["facts"]["plan"]
        self.assertEqual(self.lounge("capability", "search", "teamwork")["facts"]["capabilities"], [])
        self.skill.write_text("A different upstream revision")
        self.lounge(*args, "--apply", plan["digest"], code=4)
        self.write_definition(revision="v2")
        self.approve(*args)
        found = self.lounge("capability", "show", "teamwork")["facts"]["capability"]
        self.assertEqual(found["owner"], "Example upstream")
        self.assertEqual(found["defaultExposure"], "hidden")
        self.assertEqual(found["revision"], "v2")
        observed = self.lounge("status", "--capability", "teamwork")["facts"]["capability"]
        self.assertEqual(observed["registration"], "home")
        self.assertEqual(observed["installation"], "absent")
        self.assertEqual(observed["visibility"], "unknown")
        self.assertEqual(observed["activation"], "unknown")
        self.assertEqual(observed["invocation"], "unknown")
        self.assertEqual(self.skill.read_text(), "A different upstream revision")

    def task(self, harness="codex", role="daily-coding", operations=("read",)):
        project = self.root / "project"
        project.mkdir()
        self.approve("project", "add", "example", "--path", str(project), "--category", "applications")
        permission_args = tuple(flag for operation in operations for flag in ("--operation", operation))
        self.approve("project", "grant", "example", "--harness", harness, *permission_args)
        self.approve("door", "scope", "example-task", "--project", "example", "--harness", harness,
                     "--role", role, *permission_args)
        return project

    def test_install_acquire_release_and_remove_registered_skill(self):
        self.approve("capability", "add", str(self.definition))
        use = ("capability", "use", self.identity, "--harness", "codex", "--task", "example-task")
        self.lounge(*use, code=3)
        self.approve("capability", "install", self.identity)
        self.lounge(*use, code=3)
        project = self.task()
        draft = self.lounge(*use)["facts"]["plan"]
        self.approve("project", "revoke", "example", "--harness", "codex")
        self.lounge(*use, "--apply", draft["digest"], code=4)
        self.approve("project", "grant", "example", "--harness", "codex")
        self.approve("door", "scope", "example-task", "--project", "example", "--harness", "codex",
                     "--role", "daily-coding", "--operation", "read")
        acquisition = self.approve(*use)["acquisition"]
        self.assertEqual(acquisition["method"], "on-demand-read")
        self.assertEqual(acquisition["resource"], str(self.skill))
        self.assertEqual(acquisition["projectPath"], str(project))
        self.assertIsNone(acquisition["argv"])
        status = ("status", "--capability", self.identity, "--harness", "codex", "--task", "example-task")
        state = self.lounge(*status)["facts"]["capability"]
        self.assertEqual(state["installation"], "prepared")
        self.assertEqual(state["acquisition"], "recorded")
        self.assertEqual(state["activation"], "unknown")
        self.lounge("capability", "remove", self.identity, code=3)
        release = ("capability", "release", self.identity, "--harness", "codex", "--task", "example-task")
        self.approve(*release)
        self.assertEqual(self.lounge(*status)["facts"]["capability"]["acquisition"], "absent")
        self.approve("capability", "remove", self.identity)
        self.assertEqual(self.lounge("capability", "search", "teamwork")["facts"]["capabilities"], [])
        self.assertTrue(self.skill.is_file())
