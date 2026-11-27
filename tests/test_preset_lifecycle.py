import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin/lounge"


class PresetLifecycleTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(self.root / "user"),
            "XDG_STATE_HOME": str(self.root / "state"), "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
        }

    def command(self, *args, code=0, home=None):
        result = subprocess.run([str(CLI), "--home", str(home or self.home), *args, "--json"],
                                cwd=self.root, env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def apply(self, *args, home=None):
        plan = self.command(*args, home=home)["facts"]["plan"]
        return self.command(*args, "--apply", plan["digest"], home=home)["facts"]

    def test_draft_save_update_rollback_and_inactive_share(self):
        identity = "personal/security-reviewer"
        self.apply("preset", "create", identity, "--from", "blank", "--name", "Security Reviewer")
        draft = self.command("preset", "draft", identity)["facts"]["draft"]
        self.assertEqual(draft["scope"]["write"], "none")
        self.command("preset", "show", identity, code=3)
        edited = self.root / "edited.json"
        draft["purpose"] = "Review project authorization changes and report evidence."
        draft["capabilities"] = ["code.read", "code.search"]
        edited.write_text(json.dumps(draft))
        edit = ("preset", "edit", identity, "--from", str(edited))
        obsolete = self.command(*edit)["facts"]["plan"]["digest"]
        draft["role"]["instructions"] = ["Review project authorization changes without editing files."]
        edited.write_text(json.dumps(draft))
        self.command(*edit, "--apply", obsolete, code=4)
        self.apply(*edit)
        reviewed = self.command("preset", "review", identity)["facts"]["review"]
        self.assertEqual(reviewed["candidate"]["role"]["instructions"], draft["role"]["instructions"])
        first = self.apply("preset", "save", identity)["preset"]["revision"]
        install = self.apply("preset", "install", identity, "--harness", "pi")
        self.assertEqual(install["installation"]["nativeState"], "pending-native-install")
        self.assertIsNone(self.command("preset", "default", "--harness", "pi")["facts"]["default"])

        source = self.root / "update.json"
        draft["version"] = "1.1.0"
        draft["purpose"] = "Review permission and trust changes."
        source.write_text(json.dumps(draft))
        self.apply("preset", "update", identity, "--from", str(source))
        second = self.apply("preset", "save", identity)["preset"]["revision"]
        self.assertNotEqual(first, second)
        self.apply("preset", "rollback", identity, "--revision", first)
        self.assertEqual(self.command("preset", "show", identity)["facts"]["revision"], first)

        bundle = self.root / "share.json"
        self.apply("preset", "export", identity, "--output", str(bundle))
        recipient = self.root / "recipient"
        recipient.mkdir()
        imported = self.apply("preset", "import", str(bundle), home=recipient)
        self.assertEqual(imported["preset"]["revision"], first)
        self.assertIsNone(self.command("preset", "show", identity,
                                       home=recipient)["facts"].get("installation"))
        self.assertIsNone(self.command("preset", "default", "--harness", "pi",
                                       home=recipient)["facts"]["default"])
        self.apply("preset", "remove", identity, "--revision", second)
        self.command("preset", "show", identity, "--revision", second, code=3)
        self.assertEqual(self.command("preset", "show", identity)["facts"]["revision"], first)

    def test_task_selection_and_restore_pin_the_previous_revision(self):
        executable = self.root / "codex"
        executable.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
        executable.chmod(0o700)
        self.env["PATH"] = f"{self.root}:{self.env['PATH']}"
        repo = self.root / "demo"
        repo.mkdir()
        self.apply("project", "add", "demo", "--path", str(repo), "--category", "examples", "--lifecycle", "active")
        permissions = ("--operation", "read", "--operation", "write", "--operation", "shell")
        self.apply("project", "grant", "demo", "--harness", "codex", *permissions)
        self.apply("door", "scope", "task-1", "--project", "demo", "--harness", "codex", "--role", "daily-coding",
                   *permissions)
        self.apply("preset", "install", "daily-coding", "--harness", "codex")
        use = ("preset", "use", "daily-coding", "--harness", "codex", "--task", "task-1")
        self.command(*use, code=3)
        preview = self.command(*use, "--allow-fallback")["facts"]["plan"]
        self.assertIsNone(self.command("status", "--task", "task-1", "--effective")["facts"]["taskRecord"])
        selected = self.command(*use, "--allow-fallback", "--apply", preview["digest"])["facts"]["environment"]
        self.assertEqual(selected["evidence"]["native"], [])
        self.assertEqual(selected["capabilities"], [])
        self.assertEqual(selected["recovery"]["strategy"], "task-environment")
        launch = self.command("door", "launch", "codex", "--project", "demo", "--task", "task-1",
                              "--preset", "daily-coding", "--prompt", "Implement the scoped task.")["facts"]
        self.assertIn("Selected task role: Daily Coding", launch["nativeLaunch"]["stdout"])
        self.assertEqual(launch["nativeLaunch"]["configuration"], "native-coding")
        selected = launch["environment"]
        self.assertEqual(self.command("status", "--task", "task-1", "--effective")["facts"]["effectiveEnvironment"], selected)
        self.assertIsNone(self.command("preset", "default", "--harness", "codex")["facts"]["default"])
        self.apply("preset", "release", "task-1")
        released = self.command("status", "--task", "task-1")["facts"]["taskRecord"]
        self.assertEqual(released["recovery"]["state"], "released")
        restore = ("door", "restore", "task-1", "--harness", "codex")
        preview = self.command(*restore)["facts"]["plan"]
        self.assertEqual(self.command("status", "--task", "task-1")["facts"]["taskRecord"], released)
        self.command("preset", "restore", "task-1", "--harness", "codex", "--apply", preview["digest"], code=4)
        restored = self.command(*restore, "--apply", preview["digest"])["facts"]["environment"]
        self.assertEqual(restored["preset"], selected["preset"])
        self.assertEqual(restored["recovery"]["state"], "selected")
        candidate = self.apply("preset", "create", "personal/next-daily", "--from", "current", "--task", "task-1")
        self.assertEqual(candidate["operation"]["state"], "completed")
        draft = self.command("preset", "draft", "personal/next-daily")["facts"]["draft"]
        self.assertEqual(draft["derivedFrom"]["digest"], selected["preset"]["revision"])
        self.apply("preset", "create", "personal/copied-daily", "--from", "daily-coding")
        copied = self.command("preset", "draft", "personal/copied-daily")["facts"]["draft"]
        self.assertEqual(copied["derivedFrom"]["digest"], selected["preset"]["revision"])

    def test_completed_native_launch_waits_to_persist_its_receipt(self):
        executable = self.root / "codex"
        executable.write_text('#!/bin/sh\n' 'case "$1" in --version) echo "codex 1.0"; exit 0;; esac\n'
                              'touch started\nwhile [ ! -f release ]; do sleep 0.02; done\ntouch exiting\n')
        executable.chmod(0o700)
        self.env["PATH"] = f"{self.root}:{self.env['PATH']}"
        project = self.root / "demo"
        project.mkdir()
        permissions = ("--operation", "read", "--operation", "write", "--operation", "shell")
        self.apply("project", "add", "demo", "--path", str(project))
        self.apply("project", "grant", "demo", "--harness", "codex", *permissions)
        self.apply("door", "scope", "task", "--project", "demo", "--harness", "codex", "--role", "daily-coding",
                   *permissions)
        self.apply("preset", "install", "daily-coding", "--harness", "codex")
        self.apply("preset", "use", "daily-coding", "--task", "task", "--harness", "codex", "--allow-fallback")
        lock_name = sha256(f"home:{self.home}".encode()).hexdigest() + ".lock"
        lock_file, = (self.root / "state").rglob(lock_name)
        launch = ("door", "launch", "codex", "--project", "demo", "--task", "task", "--preset", "daily-coding",
                  "--prompt", "Work in the scoped project.", "--json")
        with subprocess.Popen([str(CLI), "--home", str(self.home), *launch], cwd=self.root, env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as active:
            deadline = time.monotonic() + 5
            while not (project / "started").exists() and active.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            try:
                self.assertTrue((project / "started").exists())
                with lock_file.open("rb") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    (project / "release").touch()
                    while not (project / "exiting").exists() and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue((project / "exiting").exists())
                    time.sleep(0.3)
            finally:
                (project / "release").touch()
            stdout, stderr = active.communicate(timeout=10)
        self.assertEqual(active.returncode, 0, stdout + stderr)
        recorded = self.command("status", "--task", "task")["facts"]["taskRecord"]
        self.assertEqual(recorded["verification"]["state"], "process-completed")

    def test_minimal_uses_only_the_approved_default_and_repairs_its_exact_revision(self):
        executable = self.root / "codex"
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o700)
        self.env["PATH"] = f"{self.root}:{self.env['PATH']}"
        project = self.root / "demo"
        project.mkdir()
        operations = ("--operation", "read", "--operation", "write", "--operation", "shell")
        self.apply("project", "add", "demo", "--path", str(project))
        self.apply("project", "grant", "demo", "--harness", "codex", *operations)
        self.apply("door", "scope", "minimal", "--project", "demo", "--harness", "codex",
                   "--role", "minimal-coding", *operations)
        prepare = ("minimal-coding", "--harness", "codex")
        reference = self.apply("preset", "install", *prepare)["installation"]["preset"]
        revision = ("--revision", reference["revision"])
        default = ("preset", "default", *prepare, *revision)
        self.command(*default)
        self.assertIsNone(self.command("preset", "default", "--harness", "codex")["facts"]["default"])
        self.assertEqual(self.apply(*default)["default"]["preset"], reference)
        [installation] = (self.root / "state").rglob("installation.json")
        installation.write_text("{}")
        selection = ("preset", "use", "default", "--task", "minimal", "--harness", "codex", "--allow-fallback")
        self.command(*selection, code=4)
        self.command("preset", "install", *prepare, code=4)
        self.command("preset", "repair", *prepare, code=2)
        self.apply("preset", "repair", *prepare, *revision)
        selected = self.apply(*selection)["environment"]
        self.assertEqual(selected["preset"], reference)
        self.assertEqual(selected["resources"], [])
        self.assertEqual(selected["capabilities"], [])
        self.apply("preset", "release", "minimal")
        restored = self.apply("preset", "restore", "minimal")["environment"]
        self.assertEqual(restored["preset"], reference)

    def test_acquired_toolbox_input_is_pinned_and_handed_to_the_native_task(self):
        executable = self.root / "agy"
        executable.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$@"\n'
            'printf \'%s\\n\' \'{"event":"result","result":{"status":"SUCCESS","response":"Ready"}}\'\n'
        )
        executable.chmod(0o700)
        self.env["PATH"] = f"{self.root}:{self.env['PATH']}"
        project = self.root / "demo"
        project.mkdir()
        document = project / "sample.pdf"
        document.write_bytes(b"fixed source revision")
        self.apply("project", "add", "demo", "--path", str(project))
        self.apply("project", "grant", "demo", "--harness", "antigravity", "--operation", "read")
        self.apply("door", "scope", "daily", "--project", "demo", "--harness", "antigravity",
                   "--role", "daily-coding", "--operation", "read")
        self.apply("preset", "install", "daily-coding", "--harness", "antigravity")
        self.apply("capability", "install", "pdf-text")
        use = ("preset", "use", "daily-coding", "--harness", "antigravity", "--task", "daily",
               "--capability", "pdf-text", "--allow-fallback")
        self.command(*use, code=3)
        self.apply("capability", "use", "pdf-text", "--harness", "antigravity", "--task", "daily",
                   "--input", "sample.pdf")
        selected = self.apply(*use)["environment"]
        [resource] = selected["capabilities"]
        self.assertEqual(resource["inputs"], ["sample.pdf"])
        launch = ("door", "launch", "antigravity", "--project", "demo", "--task", "daily",
                  "--preset", "daily-coding", "--prompt", "Read the approved document.")
        output = self.command(*launch)["facts"]["nativeLaunch"]["stdout"]
        self.assertIn('Approved Toolbox handoff: {"id": "agent-lounge/pdf-text"', output)
        self.assertIn('"inputs": ["sample.pdf"]', output)
        interactive = subprocess.run([str(CLI), "--home", str(self.home), *launch[:-2]], cwd=self.root,
                                     env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(interactive.returncode, 0, interactive.stderr)
        self.assertIn("--prompt-interactive=Selected task role: Daily Coding", interactive.stdout)
        self.assertIn('"inputs": ["sample.pdf"]', interactive.stdout)
        document.write_bytes(b"changed input")
        self.command(*launch, code=4)
        self.apply("preset", "release", "daily")
        self.command("preset", "restore", "daily", code=4)

    def test_interactive_native_coding_passes_the_role_and_registered_guidance_at_startup(self):
        project = self.root / "demo"
        project.mkdir()
        guide = project / "guidance.md"
        guide.write_text("Local project rules")
        self.apply("project", "add", "demo", "--path", str(project), "--guidance", guide.name)
        permissions = ("--operation", "read", "--operation", "write", "--operation", "shell")
        self.env["PATH"] = f"{self.root}:{self.env['PATH']}"
        for harness, option in (("codex", "--sandbox workspace-write --"), ("claude", "--append-system-prompt"),
                                ("kimi", "--agent-file")):
            with self.subTest(harness=harness):
                fixture = self.root / harness
                fixture.write_text(f"""#!{sys.executable}
from pathlib import Path
import sys
print(' '.join(sys.argv[1:]))
if '--agent-file' in sys.argv:
    print(Path(sys.argv[sys.argv.index('--agent-file') + 1]).read_text())
""")
                fixture.chmod(0o700)
                self.apply("project", "grant", "demo", "--harness", harness, *permissions)
                self.apply("door", "scope", harness, "--project", "demo", "--harness", harness,
                           "--role", "daily-coding", *permissions)
                self.apply("preset", "install", "daily-coding", "--harness", harness)
                self.apply("preset", "use", "daily-coding", "--harness", harness, "--task", harness, "--allow-fallback")
                launch = ("door", "launch", harness, "--project", "demo", "--task", harness, "--preset", "daily-coding")
                run = subprocess.run([str(CLI), "--home", str(self.home), *launch], cwd=self.root, env=self.env,
                                     capture_output=True, text=True, timeout=15)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertIn(option, run.stdout)
                self.assertIn("Selected task role: Daily Coding", run.stdout)
                self.assertIn(str(guide), run.stdout)

    def test_antigravity_native_edit_is_explicit_and_requires_a_current_write_scope(self):
        executable = self.root / "agy"
        executable.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$@"\n'
            'printf \'%s\\n\' \'{"event":"result","result":{"status":"SUCCESS","response":"Ready"}}\'\n'
        )
        executable.chmod(0o700)
        self.env["PATH"] = f"{self.root}:{self.env['PATH']}"
        project = self.root / "demo"
        project.mkdir()
        operations = ("--operation", "read", "--operation", "write", "--operation", "shell")
        self.apply("project", "add", "demo", "--path", str(project))
        self.apply("project", "grant", "demo", "--harness", "antigravity", *operations)
        scope = ("door", "scope", "daily", "--project", "demo", "--harness", "antigravity", "--role", "daily-coding")
        self.apply(*scope, "--operation", "read")
        self.apply("preset", "install", "daily-coding", "--harness", "antigravity")
        use = ("preset", "use", "daily-coding", "--harness", "antigravity", "--task", "daily", "--allow-fallback")
        self.command(*use, "--native-edit", code=3)
        self.apply(*scope, *operations)
        plan = self.command(*use, "--native-edit")["facts"]["plan"]
        self.command(*use, "--apply", plan["digest"], code=4)
        selected = self.command(*use, "--native-edit", "--apply", plan["digest"])["facts"]["environment"]
        self.assertEqual(selected["permissions"]["operations"], ["read", "shell", "write"])
        self.assertEqual(selected["permissions"]["enforcement"], "advisory")
        launch = ("door", "launch", "antigravity", "--project", "demo", "--task", "daily", "--preset", "daily-coding",
                  "--prompt", "Implement the approved change.")
        self.command(*launch, "--plan-session", code=3)
        native = self.command(*launch)["facts"]["nativeLaunch"]
        self.assertEqual(native["configuration"], "antigravity-edit")
        self.assertIn("--sandbox\n--mode\naccept-edits\n--new-project\n", native["stdout"])
        self.assertEqual(native["nativeResult"], {"status": "SUCCESS", "responseAvailable": True})
        interactive = subprocess.run([str(CLI), "--home", str(self.home), *launch[:-2]],
                                     cwd=self.root, env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(interactive.returncode, 0, interactive.stderr)
        self.assertEqual(interactive.stdout.splitlines()[:4], ["--sandbox", "--mode", "accept-edits", "--new-project"])
        self.assertNotIn("--output-format", interactive.stdout)
        self.apply("preset", "release", "daily")
        restored = self.apply("preset", "restore", "daily")["environment"]
        self.assertEqual(restored["recovery"]["selection"], selected["recovery"]["selection"])
        self.apply("project", "revoke", "demo", "--harness", "antigravity")
        self.command(*launch, code=3)

    def test_antigravity_plan_reports_empty_native_success_as_a_failed_launch(self):
        executable = self.root / "agy"
        executable.write_text('#!/bin/sh\ncat "$PLAN_STREAM"\n')
        executable.chmod(0o700)
        stream = self.root / "native-plan.jsonl"
        self.env.update(PATH=f"{self.root}:{self.env['PATH']}", PLAN_STREAM=str(stream))
        project = self.root / "demo"
        project.mkdir()
        self.apply("project", "add", "demo", "--path", str(project))
        self.apply("project", "grant", "demo", "--harness", "antigravity", "--operation", "read")
        self.apply("door", "scope", "daily", "--project", "demo", "--harness", "antigravity",
                   "--role", "daily-coding", "--operation", "read")
        self.apply("preset", "install", "daily-coding", "--harness", "antigravity")
        self.apply("preset", "use", "daily-coding", "--harness", "antigravity", "--task", "daily", "--allow-fallback")
        launch = ("door", "launch", "antigravity", "--project", "demo", "--task", "daily",
                  "--preset", "daily-coding", "--prompt", "Plan the scoped change.")

        def native_result(status, response):
            stream.write_text(json.dumps({"event": "init", "init": {}}) + "\n" + json.dumps({
                "event": "result", "result": {"status": status, "response": response},
            }) + "\n")

        stream.write_text('{"event":"init","init":{}}\n')
        failure = self.command(*launch, code=1)
        self.assertIn("Antigravity returned no terminal plan result", failure["diagnostics"])
        self.assertEqual(failure["facts"]["environment"]["verification"]["state"], "native-result-failed")

        native_result("SUCCESS", "")
        failure = self.command(*launch, code=1)
        self.assertIn("Antigravity returned an empty plan response", failure["diagnostics"])
        self.assertEqual(failure["facts"]["nativeLaunch"]["exitCode"], 0)
        self.assertEqual(failure["facts"]["environment"]["verification"]["state"], "native-result-failed")
        plain = subprocess.run([str(CLI), "--home", str(self.home), *launch], cwd=self.root, env=self.env,
                               capture_output=True, text=True, timeout=15)
        self.assertEqual(plain.returncode, 1, plain.stdout + plain.stderr)
        self.assertIn("Antigravity returned an empty plan response", plain.stdout + plain.stderr)

        native_result("ERROR", "Native provider failed")
        self.assertIn("Antigravity reported an unsuccessful plan result", self.command(*launch, code=1)["diagnostics"])

        native_result("SUCCESS", "Read the input, update the normalization, and verify with the focused tests.")
        success = self.command(*launch)["facts"]
        self.assertEqual(success["nativeLaunch"]["nativeResult"], {"status": "SUCCESS", "responseAvailable": True})
        self.assertEqual(success["environment"]["verification"]["state"], "process-completed")
