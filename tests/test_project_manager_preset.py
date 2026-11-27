from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin/lounge"
PERMISSIONS = ("--operation", "read", "--operation", "write")
PLANNING_SKILLS = {"grill-with-docs", "grilling", "domain-modeling", "to-spec", "to-tickets"}


class ProjectManagerPresetTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix="lounge-project-manager-")
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.home = self.root / "lounge-home"
        self.project = self.root / "planning project"
        self.home.mkdir()
        self.project.mkdir()
        self.invocations = self.root / "calls"
        pi = self.root / "pi"
        pi.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> "{self.invocations}"\nprintf "%s\\n" "$@"\n')
        pi.chmod(0o700)
        self.env = {"PATH": f"{self.root}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.root / "user"),
                    "XDG_STATE_HOME": str(self.root / "state"), "XDG_DATA_HOME": str(self.root / "data"),
                    "XDG_CACHE_HOME": str(self.root / "cache")}

    def command(self, *args, code=0, home=None):
        run = subprocess.run([str(CLI), "--home", str(home or self.home), *args, "--json"],
                             cwd=self.root, env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        return json.loads(run.stdout)["facts"]

    def approve(self, *args, home=None):
        plan = self.command(*args, home=home)["plan"]
        self.assertTrue(plan["approvable"])
        return self.command(*args, "--apply", plan["digest"], home=home)

    def test_planning_preview_restore_and_share_keep_exact_skills_and_do_not_launch(self):
        reviewed = self.command("preset", "review", "project-manager")["review"]
        definition = reviewed["candidate"]
        self.assertEqual(set(definition["skillSummaries"]), PLANNING_SKILLS)
        self.assertEqual(definition["scope"]["delegation"], "none")
        self.assertNotIn("shell", definition["capabilities"])
        self.approve("project", "add", "planning", "--path", str(self.project))
        self.approve("project", "grant", "planning", "--harness", "pi", *PERMISSIONS, "--operation", "shell")
        scope = ("door", "scope", "plan", "--project", "planning", "--harness", "pi", "--role", "project-manager")
        launch = ("door", "launch", "pi", "--project", "planning", "--task", "plan", "--preset", "project-manager",
                  "--prompt", "Plan the next project milestone.")
        self.approve(*scope, "--operation", "read")
        self.command(*launch, code=3)
        prepared = self.approve("preset", "install", "project-manager", "--harness", "pi")["installation"]
        packaged = Path(prepared["packageDirectory"]) / "skills"
        self.assertEqual({path.parent.name for path in packaged.glob("*/SKILL.md")}, PLANNING_SKILLS)
        use = ("preset", "use", "project-manager", "--task", "plan", "--harness", "pi")
        self.command(*use, "--allow-fallback", code=3)
        self.approve(*scope, *PERMISSIONS, "--operation", "shell")
        self.command(*use, code=3)
        selected = self.approve(*use, "--allow-fallback")["environment"]
        route = selected["recovery"]["selection"]
        self.assertEqual(selected["preset"]["revision"], reviewed["digest"])
        self.assertEqual(selected["permissions"]["operations"], ["read", "write"])
        self.assertEqual(route["tools"], ["read", "grep", "find", "ls", "edit", "write"])
        self.assertEqual(set(route["skills"]), PLANNING_SKILLS)
        self.assertEqual(selected["capabilities"], [])
        self.approve("preset", "release", "plan")
        self.command(*launch, code=3)
        restored = self.approve("preset", "restore", "plan")["environment"]
        self.assertEqual(restored["preset"], selected["preset"])
        self.assertEqual(restored["recovery"]["selection"], route)

        copy = "team/quarterly-planning"
        self.approve("preset", "create", copy, "--from", "project-manager")
        saved = self.approve("preset", "save", copy)["preset"]
        bundle = self.root / "planning.json"
        self.approve("preset", "export", copy, "--output", str(bundle))
        recipient = self.root / "recipient"
        recipient.mkdir()
        imported = self.approve("preset", "import", str(bundle), home=recipient)
        self.assertEqual(imported["nativeState"], "inactive")
        self.assertEqual(imported["preset"]["revision"], saved["revision"])
        self.assertIsNone(self.command("preset", "default", "--harness", "pi", home=recipient)["default"])
        self.assertFalse(self.invocations.exists())

        launched = self.command(*launch)["nativeLaunch"]
        self.assertEqual(launched["workingDirectory"], str(self.project))
        self.assertEqual(launched["configuration"], "pi-direct")
        self.assertIn("Selected task role: Project Manager", launched["stdout"])
        self.assertIn("approved", launched["stdout"])
        self.assertIn("--no-mcp", launched["stdout"])

        interactive = subprocess.run([str(CLI), "--home", str(self.home), *launch[:-2]], cwd=self.root,
                                     env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(interactive.returncode, 0, interactive.stdout + interactive.stderr)
        self.assertIn("--append-system-prompt\nSelected task role: Project Manager", interactive.stdout)
