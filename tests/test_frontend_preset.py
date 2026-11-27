from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin/lounge"
OPERATIONS = ("--operation", "read", "--operation", "write", "--operation", "shell")


class FrontendPresetTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="lounge-frontend-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.primary = self.root / "project"
        self.worktree = self.root / "task checkout"
        self.invocations = self.root / "native calls"
        codex = self.root / "codex"
        codex.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> "{self.invocations}"\nprintf "%s\\n" "$@"\n')
        codex.chmod(0o700)
        self.env = {"PATH": f"{self.root}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.root / "user"),
                    "XDG_STATE_HOME": str(self.root / "state"), "XDG_DATA_HOME": str(self.root / "data"),
                    "XDG_CACHE_HOME": str(self.root / "cache")}
        self.git("init", "--quiet", str(self.primary))
        self.git("-C", str(self.primary), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "--quiet", "--allow-empty", "-m", "Start project")
        self.git("-C", str(self.primary), "worktree", "add", "--quiet", "--detach", str(self.worktree))

    def git(self, *args):
        subprocess.run(["git", *args], check=True, cwd=self.root, env=self.env, capture_output=True, timeout=10)

    def command(self, *args, code=0, home=None):
        result = subprocess.run([str(CLI), "--home", str(home or self.home), *args, "--json"], cwd=self.root,
                                env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def approve(self, *args, home=None):
        plan = self.command(*args, home=home)["facts"]["plan"]
        self.assertTrue(plan["approvable"])
        return self.command(*args, "--apply", plan["digest"], home=home)["facts"]

    def authorize(self, name, path, *operations, role="frontend"):
        self.approve("project", "add", name, "--path", str(path), "--category", "applications")
        self.approve("project", "grant", name, "--harness", "codex", *OPERATIONS)
        self.approve("door", "scope", name, "--project", name, "--role", role, "--harness", "codex", *operations)

    def select(self, task, *extras):
        return ("preset", "use", "frontend", "--task", task, "--harness", "codex", "--allow-fallback", *extras)

    def test_frontend_requires_the_exact_linked_worktree_and_selected_environment(self):
        self.approve("preset", "install", "frontend", "--harness", "codex")
        self.authorize("primary", self.primary, *OPERATIONS)
        self.assertIn("linked Git worktree", str(self.command(*self.select("primary"), code=3)["diagnostics"]))

        self.authorize("task", self.worktree, *OPERATIONS)
        launch = ("door", "launch", "codex", "--project", "task", "--task", "task", "--preset", "frontend",
                  "--prompt", "Update the project view")
        self.command(*launch, code=3)
        self.assertFalse(self.invocations.exists())

        selected = self.approve(*self.select("task"))["environment"]
        self.assertEqual(selected["project"]["path"], str(self.worktree))
        self.assertEqual(selected["permissions"]["operations"], ["read", "shell", "write"])
        self.assertEqual(selected["recovery"]["selection"]["strategy"], "native-worktree-sandbox")
        self.assertFalse(self.invocations.exists())

        observed = self.command(*launch)["facts"]["nativeLaunch"]
        self.assertEqual(observed["workingDirectory"], str(self.worktree))
        self.assertIn("Selected task role: Frontend", observed["stdout"])
        self.assertIn("sandbox_workspace_write.network_access=false", observed["stdout"])
        self.assertIn("--disable\nin_app_browser\n", observed["stdout"])

    def test_frontend_restores_and_shares_the_scoped_route_without_starting_it(self):
        definition = self.command("preset", "show", "frontend")["facts"]
        preview = self.command("preset", "review", "frontend")["facts"]["review"]
        self.assertEqual(preview["digest"], definition["revision"])
        self.command("preset", "install", "frontend", "--harness", "pi", code=3)
        self.approve("preset", "install", "frontend", "--harness", "codex")
        self.authorize("task", self.worktree, *OPERATIONS)
        for extra in ("--capability", "--group"):
            rejected = self.command(*self.select("task", extra, "unrelated"), code=3)
            self.assertIn("requires separate routes", str(rejected["diagnostics"]))
        environment = self.approve(*self.select("task"))["environment"]
        route = environment["recovery"]["selection"]
        self.assertEqual(route["separateAuthorization"], ["browser", "screenshots", "local-service", "additional-directories"])
        self.assertEqual(environment["capabilities"], [])
        self.approve("preset", "release", "task")
        self.command("door", "launch", "codex", "--project", "task", "--task", "task", "--preset", "frontend",
                     "--prompt", "Update the project view", code=3)
        restored = self.approve("preset", "restore", "task")["environment"]
        self.assertEqual(restored["preset"], environment["preset"])
        self.assertEqual(restored["recovery"]["selection"], route)

        self.approve("preset", "create", "team/ui", "--from", "frontend")
        saved = self.approve("preset", "save", "team/ui")["preset"]
        bundle = self.root / "team-ui.json"
        self.approve("preset", "export", "team/ui", "--output", str(bundle))
        self.assertNotIn(str(self.root), bundle.read_text())
        recipient = self.root / "recipient"
        recipient.mkdir()
        imported = self.approve("preset", "import", str(bundle), home=recipient)
        self.assertEqual(imported["nativeState"], "inactive")
        self.assertEqual(imported["preset"]["revision"], saved["revision"])
        self.assertFalse(self.invocations.exists())

    def test_frontend_rejects_linked_worktree_registration_drift(self):
        self.approve("preset", "install", "frontend", "--harness", "codex")
        self.authorize("task", self.worktree, *OPERATIONS)
        plan = self.command(*self.select("task"))["facts"]["plan"]
        link = self.worktree / ".git"
        registration = link.read_text()
        link.write_text(registration + "\n")
        self.command(*self.select("task"), "--apply", plan["digest"], code=4)
        link.write_text(registration)
        self.approve(*self.select("task"))
        link.write_text(registration + "\n")
        self.command("door", "launch", "codex", "--project", "task", "--task", "task", "--preset", "frontend",
                     "--prompt", "Update the project view", code=4)
        self.assertFalse(self.invocations.exists())
