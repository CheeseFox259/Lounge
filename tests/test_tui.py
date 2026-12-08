import json
import os
from pathlib import Path
import fcntl
import pty
import select
import shutil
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

    def test_too_small_terminal_fails_before_full_screen(self):
        process, master = self.terminal("tui", width=40, height=8)
        self.read_terminal(process, master, ["at least 48 columns and 8 rows"])
        self.assertEqual(self.wait_terminal(process, master), 3)
        os.close(master)

    @unittest.skipUnless(
        shutil.which("node") and (CLI.parents[1] / "runtime/node_modules/@earendil-works/pi-tui").is_dir(),
        "Install the locked task runtime with npm ci --prefix runtime",
    )
    def test_packaged_installation_contains_and_launches_tui(self):
        bundle = self.root / "bundle"
        builder = CLI.parents[1] / "tools" / "build-product.py"
        built = subprocess.run([sys.executable, str(builder), "--working-tree", "--output", str(bundle)],
                               env=self.env, cwd=self.root, capture_output=True, text=True, timeout=20)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        manifest = json.loads((bundle / "product-manifest.json").read_text())
        paths = {item["path"] for item in manifest["files"]}
        self.assertTrue({
            "runtime/task-tui.ts", "runtime/slash-commands.ts", "runtime/workspace-info-panel.ts",
            "lounge/tui_data.py", "lounge/tui_client.py", "docs/tui.md",
        } <= paths)
        self.assertFalse({"lounge/tui_app.py", "runtime/desktop-main.cjs"} & paths)

        executable_dir = self.root / "installed-bin"
        plan = json.loads(subprocess.run(
            [str(bundle / "bin/lounge"), "--home", str(self.home), "install",
             "--from", str(bundle), "--bin-dir", str(executable_dir), "--json"],
            env=self.env, cwd=self.root, capture_output=True, text=True, check=True, timeout=20,
        ).stdout)["facts"]["plan"]
        subprocess.run(
            [str(bundle / "bin/lounge"), "--home", str(self.home), "install",
             "--from", str(bundle), "--bin-dir", str(executable_dir), "--apply", plan["digest"], "--json"],
            env=self.env, cwd=self.root, capture_output=True, text=True, check=True, timeout=20,
        )
        health = json.loads(subprocess.run(
            [str(executable_dir / "lounge"), "doctor", "--json"],
            env=self.env, cwd=self.root, capture_output=True, text=True, check=True, timeout=20,
        ).stdout)["facts"]["installation"]
        self.assertEqual(health["state"], "healthy")

        process, master = self.terminal("--read-only")
        self.read_terminal(process, master, ["Agent Lounge", "只读内存问答模式"])
        os.write(master, b"/quit\r")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)

    @unittest.skipUnless(
        shutil.which("node") and (CLI.parents[1] / "runtime/node_modules/@earendil-works/pi-tui").is_dir(),
        "Install the locked task runtime with npm ci --prefix runtime",
    )
    def test_ctrl_c_restores_terminal_and_exits_cleanly(self):
        process, master = self.terminal("--read-only")
        self.read_terminal(process, master, ["Agent Lounge", "只读内存问答模式"])
        os.write(master, b"\x03")
        self.assertEqual(self.wait_terminal(process, master), 0)
        os.close(master)


if __name__ == "__main__":
    unittest.main()
