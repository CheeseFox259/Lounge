import json
from http.server import HTTPServer
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unicodedata
import tempfile
from threading import Thread
import time
import unittest

from test_kimi_pdf_capability import OfflineModel, tool_call


CLI = Path(__file__).resolve().parents[1] / "bin/lounge"


class ProjectNativeLaunchTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix="lounge-project-launch-")
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.project = self.root / "sample checkout"
        self.project.mkdir()
        self.guide = self.project / "AGENTS.md"
        self.guide.write_text("# The sample project's own guidance\n")
        native = self.root / "bin"
        native.mkdir()
        self.env = {
            "PATH": str(native) + os.pathsep + os.environ["PATH"],
            "HOME": str(self.root / "user"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
        }
        Path(self.env["HOME"]).mkdir()
        self.probe = native / "kimi"
        self.probe.write_text('#!/bin/sh\nprintf "%s\\n" "$PWD"\ncat AGENTS.md\n')
        self.probe.chmod(0o755)
        self.add = ("project", "add", "demo", "--name", "Sample Project", "--path", str(self.project),
                    "--category", "applications", "--guidance", "AGENTS.md")
        self.grant = ("project", "grant", "demo", "--harness", "kimi",
                      "--operation", "read", "--operation", "write", "--operation", "shell")
        self.scope = ("door", "scope", "sample-task", "--project", "demo", "--harness", "kimi",
                      "--role", "daily-coding", "--operation", "read", "--operation", "write",
                      "--operation", "shell")
        self.launch = ("door", "launch", "kimi", "--project", "Sample Project", "--task", "sample-task",
                       "--preset", "daily-coding", "--prompt", "Read the project's own guidance.")

    def command(self, *args, code=0):
        result = subprocess.run([str(CLI), "--home", str(self.home), *args, "--json"], env=self.env,
                                cwd=self.root, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def apply(self, command):
        plan = self.command(*command)["facts"]["plan"]
        self.assertTrue(plan["approvable"])
        return self.command(*command, "--apply", plan["digest"])

    def select_daily(self, harness, task="sample-task"):
        self.apply(("preset", "install", "daily-coding", "--harness", harness))
        self.apply(("preset", "use", "daily-coding", "--harness", harness, "--task", task, "--allow-fallback"))

    def test_approved_scope_does_not_launch_an_unselected_preset(self):
        self.probe.write_text('#!/bin/sh\ntouch launched\n')
        self.apply(self.add)
        self.apply(self.grant)
        self.apply(self.scope)

        result = self.command(*self.launch, code=3)

        self.assertIn("lounge preset use", " ".join(result["diagnostics"]))
        self.assertFalse((self.project / "launched").exists())

    def test_non_interactive_launch_requires_a_prompt_and_closes_native_stdin(self):
        self.probe.write_text('#!/bin/sh\nif read -r line; then exit 9; fi\nprintf "%s\\n" "$@"\n')
        self.apply(self.add)
        self.apply(self.grant)
        self.apply(self.scope)
        self.select_daily("kimi")
        for arguments in (("--non-interactive", *self.launch[:-2]),
                          (*self.launch[:-1], " ", "--non-interactive")):
            with self.subTest(arguments=arguments):
                process = subprocess.run([str(CLI), "--home", str(self.home), *arguments],
                                         env=self.env, cwd=self.root, input="user input\n",
                                         capture_output=True, text=True, timeout=15)
                self.assertEqual(process.returncode, 2, process.stdout + process.stderr)
                self.assertIn("--non-interactive requires a non-empty --prompt", process.stderr)

        process = subprocess.run([str(CLI), "--home", str(self.home), *self.launch, "--non-interactive"],
                                 env=self.env, cwd=self.root, input="user input\n",
                                 capture_output=True, text=True, timeout=15)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertIn("--prompt=Selected task role: Daily Coding", process.stdout)
        self.assertIn("Completion:", process.stdout)

    def test_managed_native_launch_uses_only_the_approved_project_and_revocation_blocks_new_launch(self):
        settings = self.home / ".kimi-code/local.toml"
        settings.parent.mkdir()
        configuration = "# An unrelated Home preference\n[workspace]\nadditional_dir = []\n"
        settings.write_text(configuration)
        self.apply(self.add)
        self.command(*self.launch, code=3)
        grant = self.apply(self.grant)["facts"]["sessionEffects"]
        self.assertEqual(grant["managedFutureLaunch"], "grant")
        self.assertEqual(grant["nativeActive"], "unknown")
        self.command(*self.launch, code=3)
        self.apply(self.scope)
        self.select_daily("kimi")

        launch = self.command(*self.launch)["facts"]["nativeLaunch"]
        self.assertEqual(launch["workingDirectory"], str(self.project))
        self.assertEqual(launch["guidance"], str(self.guide))
        self.assertEqual(launch["stdout"], f"{self.project}\n{self.guide.read_text()}")
        self.assertEqual(settings.read_text(), configuration)
        self.assertFalse(self.command(*self.grant)["facts"]["plan"]["approvable"])

        revoke = self.apply(("project", "revoke", "demo", "--harness", "kimi"))["facts"]["sessionEffects"]
        self.assertEqual(revoke["managedFutureLaunch"], "revoke")
        self.assertEqual(revoke["nativeActive"], "unknown")
        self.command(*self.launch, code=3)
        self.apply(self.grant)
        self.command(*self.launch, code=3)
        self.apply(("project", "remove", "demo"))
        self.assertTrue(self.guide.is_file())
        self.assertEqual(settings.read_text(), configuration)

    def test_one_project_plan_synchronizes_managed_harness_discovery_and_removal(self):
        claude = self.probe.with_name("claude")
        claude.write_text('#!/bin/sh\n' 'printf "%s\\n" "$PWD" "$@"\n')
        claude.chmod(0o755)
        self.probe.write_bytes(claude.read_bytes())
        old = self.project / "AGENTS.md"
        new = self.project / "docs/guide.md"
        new.parent.mkdir()
        new.write_text("# Updated project guidance\n")
        preview = self.command(*self.add)["facts"]
        self.assertEqual({step["owner"] for step in preview["plan"]["steps"]}, {"home", "local-state"})
        projection = Path(preview["managedProjectProjection"]["path"])
        self.assertFalse(projection.exists())
        self.command(*self.add, "--apply", preview["plan"]["digest"])
        self.assertEqual(self.command("project", "show", "demo")["facts"]["managedProjectProjection"]["state"], "current")
        for harness in ("kimi", "claude"):
            self.apply(tuple(harness if arg == "kimi" else arg for arg in self.grant))
            scope = tuple(harness if arg == "kimi" else f"{harness}-task" if arg == "sample-task" else arg for arg in self.scope)
            self.apply(scope)
        update = ("project", "update", "demo", "--category", "maintenance", "--lifecycle", "maintenance",
                  "--name", "Renamed Sample", "--guidance", "docs/guide.md")
        self.apply(update)
        original_projection = projection.read_bytes()
        for harness in ("kimi", "claude"):
            self.select_daily(harness, f"{harness}-task")
            launch = ("door", "launch", harness, "--project", "Renamed Sample", "--task", f"{harness}-task",
                      "--preset", "daily-coding", "--prompt", "Read the guide.")
            facts = self.command(*launch)["facts"]["nativeLaunch"]
            self.assertEqual(facts["guidance"], str(new))
            self.assertIn(str(new), facts["stdout"])
            self.assertNotIn(str(old), facts["stdout"])
        projection.write_text("{}")
        self.assertEqual(self.command("project", "show", "demo")["facts"]["managedProjectProjection"]["state"], "drift")
        self.command(*launch, code=4)
        self.apply(update)
        self.assertEqual(projection.read_bytes(), original_projection)

        replacement = self.root / "replacement checkout"
        replacement.mkdir()
        replacement_guide = replacement / "AGENTS.md"
        replacement_guide.write_text("# Replacement project guidance\n")
        move = ("project", "update", "demo", "--path", str(replacement), "--guidance", "AGENTS.md")
        self.apply(move)
        self.assertEqual(json.loads(projection.read_text())["project"]["path"], str(replacement))
        self.command(*launch, code=3)
        moved = self.command("project", "show", "Renamed Sample")["facts"]["project"]
        self.assertEqual(moved["path"], str(replacement))
        self.apply(("project", "remove", "demo"))
        self.assertFalse(projection.exists())
        self.assertTrue(new.is_file())
        self.assertTrue(old.is_file())
        self.assertTrue(replacement_guide.is_file())

    def test_approved_grant_and_launch_do_not_follow_a_replaced_project_directory(self):
        self.apply(self.add)
        approval = self.command(*self.grant)["facts"]["plan"]["digest"]
        self.project.rename(self.root / "old-location")
        self.project.mkdir()
        self.guide.write_text("Replacement directory")
        self.command(*self.grant, "--apply", approval, code=4)

        self.apply(self.grant)
        self.apply(self.scope)
        self.select_daily("kimi")
        self.project.rename(self.root / "second-location")
        self.project.mkdir()
        self.guide.write_text("Another replacement directory")
        self.command(*self.launch, code=4)

    def test_one_shot_codex_launch_can_isolate_user_configuration_after_approval(self):
        codex = self.probe.with_name("codex")
        codex.write_text('#!/bin/sh\nprintf "%s\\n" "$PWD" "$@"\ncat AGENTS.md\n')
        codex.chmod(0o755)
        launch = ("door", "launch", "codex", "--project", "demo", "--task", "sample-task", "--preset",
                  "daily-coding", "--prompt", "Read the guide.")
        self.apply(self.add)
        self.command(*launch, "--clean-session", code=3)
        self.apply(tuple("codex" if arg == "kimi" else arg for arg in self.grant))
        self.apply(tuple("codex" if arg == "kimi" else arg for arg in self.scope))

        self.select_daily("codex")
        ordinary = self.command(*launch)["facts"]["nativeLaunch"]
        clean = self.command(*launch, "--clean-session")["facts"]["nativeLaunch"]
        self.assertNotIn("--ignore-user-config", ordinary["stdout"])
        self.assertNotIn("--ephemeral", ordinary["stdout"])
        self.assertEqual(clean["stdout"].splitlines()[:7], [
            str(self.project), "exec", "--ignore-user-config", "--ephemeral",
            "--sandbox", "workspace-write", "--skip-git-repo-check",
        ])
        self.assertTrue(clean["stdout"].endswith(self.guide.read_text()))
        self.assertEqual(clean["configuration"], "native-coding")
        self.assertEqual(clean["nativeConfiguration"], "clean-session")

    def test_antigravity_plan_session_uses_the_registered_root_after_approval(self):
        agy = self.probe.with_name("agy")
        agy.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$PWD" "$@"\ncat AGENTS.md\n'
            'printf \'%s\\n\' \'{"event":"result","result":{"status":"SUCCESS","response":"Ready"}}\'\n'
        )
        agy.chmod(0o755)
        launch = tuple("antigravity" if arg == "kimi" else arg for arg in self.launch)
        self.apply(self.add)
        self.command(*launch, "--plan-session", code=3)
        self.apply(tuple("antigravity" if arg == "kimi" else arg for arg in self.grant))
        self.command(*launch, "--plan-session", code=3)
        self.apply(tuple("antigravity" if arg == "kimi" else arg for arg in self.scope))
        self.command(*launch, code=3)
        self.select_daily("antigravity")
        result = self.command(*launch, "--plan-session")
        native = result["facts"]["nativeLaunch"]
        self.assertEqual(native["configuration"], "native-plan")
        self.assertEqual(native["permissionEnforcement"], "unknown")
        lines = native["stdout"].splitlines()
        self.assertEqual(lines[:4], [str(self.project), "--sandbox", "--mode", "plan"])
        self.assertEqual(lines[4:8], ["--output-format", "stream-json", "--print",
                                     "Selected task role: Daily Coding"])
        self.assertIn(str(self.guide), native["stdout"])
        self.assertNotIn("--project", native["stdout"])
        self.apply(("project", "revoke", "demo", "--harness", "antigravity"))
        self.command(*launch, "--plan-session", code=3)
        self.command(*self.launch, "--plan-session", code=2)

    def test_revocation_is_serialized_against_new_launches_and_leaves_an_active_process_running(self):
        self.probe.write_text('#!/bin/sh\ntouch started\nwhile [ ! -f release ]; do sleep 0.05; done\nprintf "finished"\n')
        self.apply(self.add)
        self.apply(self.grant)
        self.apply(self.scope)
        self.select_daily("kimi")
        with subprocess.Popen([str(CLI), "--home", str(self.home), *self.launch, "--json"],
                              env=self.env, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True) as active:
            try:
                deadline = time.monotonic() + 5
                while not (self.project / "started").exists() and active.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue((self.project / "started").is_file())
                revoke = self.apply(("project", "revoke", "demo", "--harness", "kimi"))["facts"]["sessionEffects"]
                self.assertEqual(revoke["managedNew"], "blocked")
                self.assertEqual(revoke["nativeActive"], "unknown")
                self.assertIsNone(active.poll())
                self.command(*self.launch, code=3)
            finally:
                (self.project / "release").touch()
            stdout, stderr = active.communicate(timeout=15)
        self.assertEqual(active.returncode, 0, stdout + stderr)
        self.assertEqual(json.loads(stdout)["facts"]["nativeLaunch"]["stdout"], "finished")

    def test_remove_stops_when_a_native_home_grant_is_added_after_review(self):
        self.apply(self.add)
        remove = ("project", "remove", "demo")
        approval = self.command(*remove)["facts"]["plan"]["digest"]
        native = self.home / ".claude/settings.local.json"
        native.parent.mkdir()
        user_settings = {"permissions": {"additionalDirectories": [str(self.project)]}, "model": "a-setting"}
        native.write_text(json.dumps(user_settings))
        self.command(*remove, "--apply", approval, code=4)
        blocked = self.command(*remove, code=3)
        self.assertIn(".claude/settings.local.json", " ".join(blocked["nextActions"]))
        self.assertEqual(json.loads(native.read_text()), user_settings)

        self.apply(self.grant)
        revoke = ("project", "revoke", "demo", "--harness", "kimi")
        preview = self.command(*revoke)["facts"]
        self.assertEqual(preview["retainedHomeGrants"], [".claude/settings.local.json"])
        user_settings["model"] = "updated-unrelated-setting"
        native.write_text(json.dumps(user_settings))
        self.command(*revoke, "--apply", preview["plan"]["digest"])
        self.assertEqual(json.loads(native.read_text()), user_settings)

    @unittest.skipUnless(sys.platform == "darwin", "macOS path equivalence")
    def test_equivalent_paths_cannot_register_twice_or_grant_managed_state(self):
        accented = self.root / "Café"
        accented.mkdir()
        equivalent = accented.with_name(unicodedata.normalize("NFD", accented.name.upper()))
        self.apply(("project", "add", "accented", "--path", str(accented)))
        duplicate = self.command("project", "add", "duplicate", "--path", str(equivalent), code=4)
        self.assertIn("duplicates accented", " ".join(duplicate["diagnostics"]))

        managed = self.root / "STATE/agent-lounge/example"
        managed.mkdir(parents=True)
        self.apply(("project", "add", "overlap", "--path", str(managed)))
        grant = self.command("project", "grant", "overlap", "--harness", "kimi", code=4)
        self.assertIn("overlaps Product or Local State", " ".join(grant["diagnostics"]))

    def test_parent_directory_and_a_narrower_task_cannot_enable_a_full_native_launch(self):
        self.apply(self.add)
        nested = self.project / "nested project"
        nested.mkdir()
        self.apply(("project", "add", "child", "--path", str(nested)))
        self.command(*self.grant, code=4)
        self.apply(("project", "remove", "child"))

        self.apply(self.grant)
        self.apply(("door", "scope", "sample-task", "--project", "demo", "--harness", "kimi",
                    "--role", "daily-coding", "--operation", "read"))
        self.command(*self.launch, code=3)

    @unittest.skipUnless(os.environ.get("LOUNGE_TEST_KIMI") == "1", "requires the offline native Kimi fixture")
    def test_real_kimi_reads_the_registered_git_projects_own_guide(self):
        self.probe.unlink()
        self.assertIsNotNone(shutil.which("kimi", path=self.env["PATH"]))
        subprocess.run(["git", "init", "--quiet"], cwd=self.project, env=self.env, check=True)
        updated = ("project", "update", "demo", "--category", "maintenance", "--lifecycle", "maintenance",
                   "--guidance", "guide.md")
        new_guide = self.project / "guide.md"
        new_guide.write_text("# Read the new project guide from its own Git root\n")
        self.apply(self.add)
        self.apply(self.grant)
        self.apply(self.scope)
        self.apply(updated)
        self.select_daily("kimi")
        root = self.command("project", "show", "Sample Project")["facts"]["project"]
        self.assertEqual(root["gitRoot"], str(self.project))
        self.assertEqual(root["category"], "maintenance")
        self.assertEqual(root["lifecycle"], "maintenance")

        with HTTPServer(("127.0.0.1", 0), OfflineModel) as server:
            self.env.update(KIMI_CODE_HOME=str(self.root / "native-kimi"), KIMI_DISABLE_TELEMETRY="1",
                            KIMI_CODE_REGION_MARKER="off", KIMI_MODEL_NAME="lounge-offline",
                            KIMI_MODEL_API_KEY="local-fixture-only", KIMI_MODEL_PROVIDER_TYPE="openai",
                            KIMI_MODEL_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1")
            server.requests = []
            server.responses = [tool_call("read-project-guide", "Read", path="guide.md"),
                                {"content": "Read the project guide."}]
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                native = self.command(*self.launch)["facts"]["nativeLaunch"]
                self.apply(("project", "revoke", "demo", "--harness", "kimi"))
                self.command(*self.launch, code=3)
            finally:
                server.shutdown()
                worker.join()

        self.assertEqual(native["gitRoot"], str(self.project))
        self.assertEqual(native["guidance"], str(new_guide))
        read = [event for line in native["stdout"].splitlines() if (event := json.loads(line)).get("role") == "tool"]
        self.assertEqual([event["tool_call_id"] for event in read], ["read-project-guide"])
        self.assertIn(new_guide.read_text().strip(), read[0]["content"])
        messages = json.dumps(server.requests[0][0]["messages"])
        self.assertIn(str(new_guide), messages)
        self.assertIn("Selected task role: Daily Coding", messages)
        self.assertEqual(len(server.requests), 2)
