from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin/lounge"
PERMISSIONS = ("--operation", "read", "--operation", "write", "--operation", "shell")


class BackendPresetTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix="lounge-backend-preset-")
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.project = self.root / "backend project"
        self.project.mkdir()
        self.invocations = self.root / "calls"
        codex = self.root / "codex"
        codex.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> "{self.invocations}"\nprintf "%s\\n" "$@"\n')
        codex.chmod(0o700)
        self.env = {"PATH": f"{self.root}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.root / "user"),
                    "XDG_STATE_HOME": str(self.root / "state"), "XDG_DATA_HOME": str(self.root / "data"),
                    "XDG_CACHE_HOME": str(self.root / "cache")}

    def command(self, *args, code=0, home=None, json_output=True):
        run = subprocess.run([str(CLI), "--home", str(home or self.home), *args,
                              *(["--json"] if json_output else [])], cwd=self.root, env=self.env,
                             capture_output=True, text=True, timeout=15)
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        return json.loads(run.stdout)["facts"] if json_output else run.stdout

    def approve(self, *args, home=None):
        plan = self.command(*args, home=home)["plan"]
        self.assertTrue(plan["approvable"])
        return self.command(*args, "--apply", plan["digest"], home=home)

    def test_backend_review_select_release_restore_and_share_do_not_launch_jobs(self):
        role = self.command("preset", "show", "backend")
        revision = role["revision"]
        self.assertEqual(role["preset"]["id"], "agent-lounge/backend")
        reviewed = self.command("preset", "review", "backend")["review"]
        self.assertEqual(reviewed["digest"], revision)
        self.assertFalse(reviewed["candidate"].get("toolboxCapabilities"))
        self.approve("project", "add", "api", "--path", str(self.project), "--category", "applications")
        self.approve("project", "grant", "api", "--harness", "codex", *PERMISSIONS)
        self.approve("door", "scope", "api-task", "--project", "api", "--harness", "codex", "--role", "backend",
                     *PERMISSIONS)
        launch = ("door", "launch", "codex", "--project", "api", "--task", "api-task", "--preset", "backend")
        self.command(*launch, "--prompt", "Run the scoped task.", code=3)
        self.approve("preset", "install", "backend", "--harness", "codex")
        use = ("preset", "use", "backend", "--task", "api-task", "--harness", "codex")
        self.command(*use, code=3)
        selected = self.approve(*use, "--allow-fallback")["environment"]
        self.assertEqual(selected["preset"]["revision"], revision)
        self.assertEqual(selected["permissions"]["operations"], ["read", "shell", "write"])
        self.assertFalse(self.invocations.exists())
        self.command(*launch, code=3, json_output=False)
        self.approve("preset", "release", "api-task")
        self.command(*launch, "--prompt", "Run the scoped task.", code=3)
        restored = self.approve("preset", "restore", "api-task")["environment"]
        self.assertEqual(restored["preset"], selected["preset"])
        self.assertEqual(restored["recovery"]["selection"], selected["recovery"]["selection"])

        copy = "team/backend-api"
        self.approve("preset", "create", copy, "--from", "backend")
        saved = self.approve("preset", "save", copy)["preset"]
        export = self.root / "backend.json"
        self.approve("preset", "export", copy, "--output", str(export))
        preview = subprocess.run([sys.executable, "-B", str(CLI.parent.parent / "tools/preset_share.py"),
                                  "preview", str(export), "--harness", "codex"], check=True, capture_output=True,
                                 text=True, timeout=15)
        reviewed_share = json.loads(preview.stdout)
        self.assertEqual(reviewed_share["nativeStart"], "pending-verification")
        self.assertEqual(reviewed_share["compatibility"]["adapted"], role["preset"]["capabilities"])
        recipient = self.root / "recipient"
        recipient.mkdir()
        imported = self.approve("preset", "import", str(export), home=recipient)
        self.assertEqual(imported["nativeState"], "inactive")
        self.assertEqual(imported["preset"]["revision"], saved["revision"])
        self.assertIsNone(self.command("preset", "default", "--harness", "codex", home=recipient)["default"])
        self.assertFalse(self.invocations.exists())

        observed = self.command(*launch, "--prompt", "Run the scoped task.")["nativeLaunch"]
        self.assertEqual(observed["configuration"], "native-project-sandbox")
        self.assertEqual(observed["workingDirectory"], str(self.project))
        self.assertIn("Selected task role: Backend", observed["stdout"])

    def test_backend_needs_the_full_device_task_and_role_permission_intersection(self):
        self.approve("project", "add", "api", "--path", str(self.project), "--category", "applications")
        self.approve("project", "grant", "api", "--harness", "codex", *PERMISSIONS, "--operation", "service")
        self.approve("preset", "install", "backend", "--harness", "codex")
        self.approve("door", "scope", "read-task", "--project", "api", "--harness", "codex", "--role", "backend",
                     "--operation", "read")
        use = ("preset", "use", "backend", "--task", "read-task", "--harness", "codex", "--allow-fallback")
        self.command(*use, code=3)
        self.assertFalse(self.invocations.exists())
        self.approve("door", "scope", "wrong-role", "--project", "api", "--harness", "codex", "--role", "daily-coding",
                     *PERMISSIONS)
        self.command("preset", "use", "backend", "--task", "wrong-role", "--harness", "codex", "--allow-fallback",
                     code=3)
        self.assertFalse(self.invocations.exists())
        self.approve("door", "scope", "service-task", "--project", "api", "--harness", "codex", "--role", "backend",
                     *PERMISSIONS, "--operation", "service")
        selected = self.approve("preset", "use", "backend", "--task", "service-task", "--harness", "codex",
                                "--allow-fallback")["environment"]
        self.assertEqual(selected["permissions"]["operations"], ["read", "shell", "write"])
        self.assertFalse(self.invocations.exists())
