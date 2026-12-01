import os
from pathlib import Path
import fcntl
import json
import pty
import select
import struct
import subprocess
import sys
import tempfile
import termios
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin/lounge"


class LoungeTuiTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix="lounge-tui-")
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.root / "user"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
        }

    def lounge(self, *args):
        return subprocess.run(
            [str(CLI), "--home", str(self.home), *args], env=self.env, cwd=self.root,
            capture_output=True, text=True, timeout=15,
        )

    def terminal(self, *args, width=100, height=30, executable=CLI):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))
        env = {**self.env, "TERM": "xterm-256color"}
        process = subprocess.Popen(
            [str(executable), "--home", str(self.home), *args], env=env, cwd=self.root,
            stdin=slave, stdout=slave, stderr=slave, close_fds=True,
        )
        os.close(slave)
        self.addCleanup(lambda: process.poll() is None and process.terminate())
        return process, master

    def read_terminal(self, process, master, expected, timeout=8):
        import time
        output = bytearray()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 0.1)
            if ready:
                try:
                    output.extend(os.read(master, 65536))
                except OSError:
                    break
                if all(text.encode() in output for text in expected):
                    return bytes(output)
            if process.poll() is not None and not ready:
                break
        self.fail(f"Terminal did not show {expected!r}; exit={process.poll()}; output={output!r}")

    def wait_terminal(self, process, master, timeout=5):
        import time
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 0.1)
            if ready:
                try:
                    os.read(master, 65536)
                except OSError:
                    break
            if process.poll() is not None:
                return process.returncode
        self.fail(f"Terminal did not exit; exit={process.poll()}")

    def json_command(self, *args, code=0):
        result = self.lounge(*args, "--json")
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def apply(self, *args):
        plan = self.json_command(*args)["facts"]["plan"]
        self.assertTrue(plan["approvable"])
        return self.json_command(*args, "--apply", plan["digest"])

    def test_tui_requires_an_interactive_terminal(self):
        result = self.lounge("tui")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("interactive terminal", result.stderr)
        self.assertIn("lounge help", result.stderr)
        self.assertFalse((self.root / "state").exists())

    def test_door_lists_approved_task_scopes_without_native_history(self):
        project = self.root / "project"
        project.mkdir()
        self.apply("project", "add", "demo", "--path", str(project))
        self.apply("project", "grant", "demo", "--harness", "codex", "--operation", "read")
        self.apply("door", "scope", "review-1", "--project", "demo", "--harness", "codex",
                   "--role", "reviewer", "--operation", "read")

        document = self.json_command("door", "list")
        self.assertEqual(document["facts"], {"tasks": [{
            "task": "review-1", "project": "demo", "harness": "codex", "role": "reviewer",
            "operations": ["read"], "environment": None,
        }]})
    def test_operations_are_aggregated_only_when_explicitly_requested(self):
        project = self.root / "project"
        project.mkdir()
        command = ("project", "add", "demo", "--path", str(project))
        plan = self.json_command(*command)["facts"]["plan"]

        ordinary = self.json_command("status")
        self.assertNotIn("operations", ordinary["facts"])
        document = self.json_command("status", "--operations")
        self.assertEqual(len(document["facts"]["operations"]), 1)
        operation = document["facts"]["operations"][0]
        self.assertEqual(operation["digest"], plan["digest"])
        self.assertEqual(operation["command"], "project add")
        self.assertEqual(operation["state"], "awaiting")

        self.json_command(*command, "--apply", plan["digest"])
        states = {item["digest"]: item["state"]
                  for item in self.json_command("status", "--operations")["facts"]["operations"]}
        self.assertEqual(states[plan["digest"]], "completed")

    def test_project_access_matrix_combines_device_grants_and_task_scopes(self):
        project = self.root / "project"
        project.mkdir()
        self.apply("project", "add", "demo", "--path", str(project))
        self.apply("project", "grant", "demo", "--harness", "codex",
                   "--operation", "read", "--operation", "write")
        self.apply("door", "scope", "task-1", "--project", "demo", "--harness", "codex",
                   "--role", "daily-coding", "--operation", "read")

        facts = self.json_command("project", "access", "demo")["facts"]
        self.assertEqual(facts["project"], "demo")
        self.assertEqual(facts["grants"], [{
            "harness": "codex", "operations": ["read", "write"], "binding": "current",
        }])
        self.assertEqual(facts["tasks"], [{
            "task": "task-1", "harness": "codex", "role": "daily-coding", "operations": ["read"],
        }])

    def test_terminal_opens_door_and_exits_without_writes(self):
        process, master = self.terminal("tui")
        modules = ("Noticeboard", "Wardrobe", "Toolbox", "Workbench", "Bookshelf", "System")
        self.read_terminal(process, master, ["Agent Lounge", "Door", "Quick start", "UNCHECKED", *modules])
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)
        self.assertFalse((self.root / "state").exists())

    def test_door_displays_real_task_scope_and_environment_state(self):
        project = self.root / "project"
        project.mkdir()
        self.apply("project", "add", "demo", "--path", str(project))
        self.apply("project", "grant", "demo", "--harness", "codex", "--operation", "read")
        self.apply("door", "scope", "review-1", "--project", "demo", "--harness", "codex",
                   "--role", "reviewer", "--operation", "read")

        process, master = self.terminal("tui")
        self.read_terminal(process, master, ["review-1", "codex", "reviewer", "NO ENVIRONMENT"])
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)

    def test_module_navigation_loads_real_catalogs_on_demand(self):
        project = self.root / "project"
        project.mkdir()
        self.apply("project", "add", "demo", "--path", str(project))
        draft = self.root / "draft.md"
        draft.write_text("# Team guide\n")
        self.apply("bookshelf", "add", "team/guide.md", "--from", str(draft))

        process, master = self.terminal("tui", width=120)
        self.read_terminal(process, master, ["Door"])
        for key, expected in (
            (b"2", "demo"), (b"3", "daily-coding"), (b"4", "pdf-text"),
            (b"5", "matt/implement"), (b"6", "team/guide.md"), (b"7", "1.0.0-dev"),
        ):
            os.write(master, key)
            self.read_terminal(process, master, [expected])
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)

    def test_quick_start_hands_off_to_native_harness_without_creating_a_task(self):
        native = self.root / "bin"
        native.mkdir()
        marker = self.root / "quick-started"
        probe = native / "pi"
        probe.write_text('#!/bin/sh\nprintf "NATIVE QUICK START\\n"\ntouch "$PROBE_MARKER"\n')
        probe.chmod(0o755)
        self.env["PATH"] = str(native) + os.pathsep + self.env["PATH"]
        self.env["PROBE_MARKER"] = str(marker)

        process, master = self.terminal("tui")
        self.read_terminal(process, master, ["Quick start", "Pi"])
        os.write(master, b"\n")
        self.read_terminal(process, master, ["NATIVE QUICK START", "Pi exited 0"])
        self.assertTrue(marker.is_file())
        self.assertEqual(self.json_command("door", "list")["facts"]["tasks"], [])
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)

    def test_read_only_mode_blocks_native_launch(self):
        native = self.root / "bin"
        native.mkdir()
        marker = self.root / "should-not-start"
        probe = native / "pi"
        probe.write_text('#!/bin/sh\ntouch "$PROBE_MARKER"\n')
        probe.chmod(0o755)
        self.env["PATH"] = str(native) + os.pathsep + self.env["PATH"]
        self.env["PROBE_MARKER"] = str(marker)

        process, master = self.terminal("tui", "--read-only")
        self.read_terminal(process, master, ["READ-ONLY"])
        os.write(master, b"\n")
        self.read_terminal(process, master, ["BLOCKED: read-only mode"])
        self.assertFalse(marker.exists())
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)

    def test_approval_center_applies_the_reviewed_project_plan(self):
        project = self.root / "project"
        project.mkdir()
        plan = self.json_command("project", "add", "demo", "--path", str(project))["facts"]["plan"]

        process, master = self.terminal("tui", width=120)
        self.read_terminal(process, master, ["Door"])
        os.write(master, b"A")
        self.read_terminal(process, master, ["Approvals", "project add", "awaiting"])
        os.write(master, b"\n")
        self.read_terminal(process, master, [plan["digest"], "Project identity", "CREATE"])
        os.write(master, b"a")
        self.read_terminal(process, master, ["completed"])
        self.assertEqual(self.json_command("project", "list")["facts"]["projects"][0]["id"], "demo")
        os.write(master, b"\x1b")
        os.write(master, b"\x1b")
        os.write(master, b"2")
        self.read_terminal(process, master, ["demo"])
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)

    def test_noticeboard_form_previews_and_applies_project_registration(self):
        project = self.root / "project"
        project.mkdir()
        process, master = self.terminal("tui", "noticeboard", width=120)
        self.read_terminal(process, master, ["Noticeboard"])
        os.write(master, b"n")
        self.read_terminal(process, master, ["Register project", "Project ID"])
        os.write(master, b"demo\t" + str(project).encode() + b"\n")
        self.read_terminal(process, master, ["Approval / project add", "AWAITING"])
        os.write(master, b"a")
        self.read_terminal(process, master, ["completed"])
        self.assertEqual(self.json_command("project", "list")["facts"]["projects"][0]["id"], "demo")
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)
    def test_managed_task_prepares_each_change_then_launches_native_cli(self):
        project = self.root / "project"
        project.mkdir()
        (project / "AGENTS.md").write_text("Project guidance\n")
        self.apply("project", "add", "demo", "--path", str(project), "--guidance", "AGENTS.md")
        native = self.root / "bin"
        native.mkdir()
        marker = self.root / "managed-started"
        probe = native / "codex"
        probe.write_text('#!/bin/sh\nprintf "MANAGED NATIVE OUTPUT\\n"\nprintf "%s\\n" "$@"\ntouch "$PROBE_MARKER"\n')
        probe.chmod(0o755)
        self.env["PATH"] = str(native) + os.pathsep + self.env["PATH"]
        self.env["PROBE_MARKER"] = str(marker)

        process, master = self.terminal("tui", width=120)
        self.read_terminal(process, master, ["Door"])
        os.write(master, b"n")
        self.read_terminal(process, master, ["New managed task", "Project"])
        os.write(master, "demo\ttask-1\t修复 bug\tcodex\tdaily-coding\tread,write,shell\tyes\tsingle\n".encode())
        next_states = ("[NEEDED] Task scope", "[NEEDED] Preset installation", "[NEEDED] Environment Receipt")
        for index, command in enumerate(("project grant", "door scope", "preset install", "preset use")):
            self.read_terminal(process, master, [f"Approval / {command}"])
            os.write(master, b"a")
            if index < 3:
                self.read_terminal(process, master, [next_states[index]])
                os.write(master, b"p")
        self.read_terminal(process, master, ["READY TO LAUNCH"])
        os.write(master, b"L")
        self.read_terminal(process, master, ["MANAGED NATIVE OUTPUT", "task-1 exited 0"])
        os.write(master, b"j" * 30)
        self.read_terminal(process, master, ["修复 bug"])
        self.assertTrue(marker.is_file())
        environment = self.json_command("status", "--task", "task-1", "--effective")["facts"]["taskRecord"]
        self.assertEqual(environment["project"]["id"], "demo")
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)
    def test_task_detail_releases_restores_and_relaunches_exact_environment(self):
        project = self.root / "project"
        project.mkdir()
        (project / "AGENTS.md").write_text("Project guidance\n")
        native = self.root / "bin"
        native.mkdir()
        probe = native / "codex"
        probe.write_text('#!/bin/sh\nprintf "RESTORED NATIVE OUTPUT\\n"\n')
        probe.chmod(0o755)
        self.env["PATH"] = str(native) + os.pathsep + self.env["PATH"]
        self.apply("project", "add", "demo", "--path", str(project), "--guidance", "AGENTS.md")
        self.apply("project", "grant", "demo", "--harness", "codex",
                   "--operation", "read", "--operation", "write", "--operation", "shell")
        self.apply("door", "scope", "task-1", "--project", "demo", "--harness", "codex",
                   "--role", "daily-coding", "--operation", "read", "--operation", "write", "--operation", "shell")
        self.apply("preset", "install", "daily-coding", "--harness", "codex")
        self.apply("preset", "use", "daily-coding", "--harness", "codex", "--task", "task-1", "--allow-fallback")

        process, master = self.terminal("tui", "--task", "task-1", width=120)
        self.read_terminal(process, master, ["task-1"])
        os.write(master, b"\n")
        self.read_terminal(process, master, ["Environment / task-1", "advisory", "daily-coding"])
        os.write(master, b"X")
        self.read_terminal(process, master, ["Approval / preset release"])
        os.write(master, b"a")
        self.read_terminal(process, master, ["RELEASED"])
        os.write(master, b"R")
        self.read_terminal(process, master, ["Approval / preset restore"])
        os.write(master, b"a")
        self.read_terminal(process, master, ["SELECTED"])
        os.write(master, b"L")
        self.read_terminal(process, master, ["RESTORED NATIVE OUTPUT", "task-1 exited 0"])
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)
    def test_toolbox_acquires_and_releases_pdf_for_approved_task(self):
        project = self.root / "project"
        project.mkdir()
        (project / "sample.pdf").write_bytes(b"PDF fixture")
        self.apply("project", "add", "demo", "--path", str(project))
        self.apply("project", "grant", "demo", "--harness", "codex",
                   "--operation", "read", "--operation", "shell")
        self.apply("door", "scope", "task-1", "--project", "demo", "--harness", "codex",
                   "--role", "researcher", "--operation", "read", "--operation", "shell")

        process, master = self.terminal("tui", "toolbox", width=120)
        self.read_terminal(process, master, ["docx"])
        os.write(master, b"j")
        self.read_terminal(process, master, ["> pdf-text"])
        os.write(master, b"i")
        self.read_terminal(process, master, ["Approval / capability install"])
        os.write(master, b"a")
        self.read_terminal(process, master, ["capability install completed"])
        os.write(master, b"g")
        self.read_terminal(process, master, ["Acquire for task"])
        os.write(master, b"task-1\tcodex\tsample.pdf\t\tyes\n")
        self.read_terminal(process, master, ["Approval / capability use"])
        os.write(master, b"a")
        self.read_terminal(process, master, ["Toolbox"])
        acquired = self.json_command("status", "--capability", "pdf-text", "--task", "task-1",
                                     "--harness", "codex")["facts"]["capability"]
        self.assertIn("task-1", json.dumps(acquired))
        os.write(master, b"X")
        self.read_terminal(process, master, ["Release task acquisition"])
        os.write(master, b"task-1\tcodex\n")
        self.read_terminal(process, master, ["Approval / capability release"])
        os.write(master, b"a")
        self.read_terminal(process, master, ["Toolbox"])
        released = self.json_command("status", "--capability", "pdf-text", "--task", "task-1",
                                     "--harness", "codex")["facts"]["capability"]
        self.assertNotIn("task-1", json.dumps(released))
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)
    def test_bookshelf_external_editor_changes_candidate_before_approval(self):
        draft = self.root / "draft.md"
        draft.write_text("Original shared knowledge\n")
        self.apply("bookshelf", "add", "team/guide.md", "--from", str(draft))
        authority = self.home / "knowledge" / "team" / "guide.md"
        editor = self.root / "editor"
        editor.write_text('#!/bin/sh\nprintf "Edited candidate\\n" > "$1"\n')
        editor.chmod(0o755)
        self.env["EDITOR"] = str(editor)

        process, master = self.terminal("tui", "bookshelf", width=120)
        self.read_terminal(process, master, ["team/guide.md"])
        os.write(master, b"E")
        self.read_terminal(process, master, ["Approval / bookshelf update"])
        self.assertEqual(authority.read_text(), "Original shared knowledge\n")
        os.write(master, b"a")
        self.read_terminal(process, master, ["Bookshelf"])
        self.assertEqual(authority.read_text(), "Edited candidate\n")
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)
    def test_system_doctor_is_explicit_and_updates_checked_state(self):
        process, master = self.terminal("tui", "system", width=80, height=24)
        self.read_terminal(process, master, ["UNCHECKED", "Product"])
        os.write(master, b"d")
        self.read_terminal(process, master, ["homeExists", "executables"])
        os.write(master, b"\x1b")
        self.read_terminal(process, master, ["CHECKED"])
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)
    def test_too_small_terminal_fails_before_full_screen(self):
        process, master = self.terminal("tui", width=40, height=8)
        self.read_terminal(process, master, ["at least 48 columns"])
        self.assertEqual(self.wait_terminal(process, master), 3)
        os.close(master)
    def test_task_handoff_uses_reviewed_summary_and_change_plan(self):
        project = self.root / "project"
        project.mkdir()
        self.apply("project", "add", "demo", "--path", str(project))
        self.apply("project", "grant", "demo", "--harness", "codex", "--operation", "read")
        self.apply("door", "scope", "task-1", "--project", "demo", "--harness", "codex",
                   "--role", "daily-coding", "--operation", "read")
        summary = self.root / "summary.json"
        summary.write_text(json.dumps({"schemaVersion": 1, "goal": "Inspect status", "decisions": [],
                                      "checks": [], "openQuestions": [], "nextStep": "Run checks"}))

        process, master = self.terminal("tui", "--task", "task-1", width=120)
        self.read_terminal(process, master, ["task-1"])
        os.write(master, b"\n")
        self.read_terminal(process, master, ["Environment / task-1"])
        os.write(master, b"H")
        self.read_terminal(process, master, ["Reviewed summary JSO"])
        os.write(master, str(summary).encode() + b"\tcodex\tcli\tcli\n")
        self.read_terminal(process, master, ["Approval / door handoff"])
        os.write(master, b"a")
        self.read_terminal(process, master, ["Environment / task-1"])
        artifacts = list((self.root / "state" / "agent-lounge" / "handoffs").rglob("*.json"))
        self.assertEqual(len(artifacts), 1)
        self.assertEqual(json.loads(artifacts[0].read_text())["summary"]["goal"], "Inspect status")
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)
    def test_filter_opens_the_matching_preset(self):
        process, master = self.terminal("tui", "wardrobe", width=100)
        self.read_terminal(process, master, ["daily-coding", "minimal-coding"])
        os.write(master, b"/daily\n")
        self.read_terminal(process, master, ["Filter: daily"])
        os.write(master, b"\n")
        self.read_terminal(process, master, ["Deliver a scoped development change"])
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)
    def test_custom_preset_draft_can_be_saved_from_wardrobe(self):
        process, master = self.terminal("tui", "wardrobe", width=120)
        self.read_terminal(process, master, ["daily-coding"])
        os.write(master, b"n")
        self.read_terminal(process, master, ["Create Preset draft"])
        os.write(master, b"team/audit\tAuditor\tblank\n")
        self.read_terminal(process, master, ["Approval / preset create"])
        os.write(master, b"a")
        self.read_terminal(process, master, ["Wardrobe"])
        os.write(master, b"/team/audit\n")
        self.read_terminal(process, master, ["DRAFT"])
        os.write(master, b"\n")
        self.read_terminal(process, master, ["team/audit"])
        os.write(master, b"m")
        self.read_terminal(process, master, ["Save reviewed draft"])
        os.write(master, b"\n")
        self.read_terminal(process, master, ["Approval / preset save"])
        os.write(master, b"a")
        self.read_terminal(process, master, ["preset save completed"])
        saved = self.json_command("preset", "show", "team/audit")["facts"]
        self.assertEqual(saved["owner"], "home")
        self.assertEqual(saved["preset"]["name"], "Auditor")
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)
    def test_packaged_installation_contains_and_launches_tui(self):
        bundle = self.root / "bundle"
        builder = CLI.parents[1] / "tools" / "build-product.py"
        built = subprocess.run([sys.executable, str(builder), "--working-tree", "--output", str(bundle)],
                               env=self.env, cwd=self.root, capture_output=True, text=True, timeout=20)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        manifest = json.loads((bundle / "product-manifest.json").read_text())
        paths = {item["path"] for item in manifest["files"]}
        self.assertTrue({"lounge/tui_app.py", "lounge/tui_client.py", "lounge/tui_actions.py", "docs/tui.md"} <= paths)
        executable_dir = self.root / "installed-bin"
        self.apply("install", "--from", str(bundle), "--bin-dir", str(executable_dir))

        process, master = self.terminal("tui", executable=executable_dir / "lounge")
        self.read_terminal(process, master, ["Agent Lounge", "Door", "Quick start"])
        os.write(master, b"q")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)
    def test_ctrl_c_restores_terminal_and_exits_cleanly(self):
        process, master = self.terminal("tui")
        self.read_terminal(process, master, ["Door"])
        import signal
        process.send_signal(signal.SIGINT)
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)


if __name__ == "__main__":
    unittest.main()
