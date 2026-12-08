import hashlib
from http.server import HTTPServer
import json
import os
import platform
import select
from pathlib import Path
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from test_kimi_pdf_capability import OfflineModel, tool_call
from lounge.contracts import MACOS_DESKTOP, MACOS_NODE
from lounge.files import File, payload
from lounge.product import verify_macos_runtime
from lounge.result import LoungeError
from tools.skill_resources import folder_hash


ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "tools/build-product.py"


class ProductInstallationTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix="lounge-install-")
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.home = self.root / "lounge home"
        self.bin_dir = self.root / "lounge bin"
        self.user = self.root / "local user"
        self.user.mkdir()
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.user),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
        }

    def run_command(self, *args, code=0, env=None):
        result = subprocess.run(args, cwd=self.root, env=env or self.env,
                                text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout

    def archive(self, name):
        bundle = self.root / f"{name}.bundle"
        archive = self.root / f"{name}.tar.gz"
        ref = os.environ.get("LOUNGE_INSTALL_FIXED_REF")
        source = ("--ref", ref, "--version", "1.0.0-rc.1") if ref else ("--working-tree",)
        manifest_digest = self.run_command(
            sys.executable, str(BUILDER), *source, "--output", str(bundle), "--archive", str(archive),
        ).strip()
        return archive, manifest_digest

    def extract(self, archive):
        directory = self.root / archive.name.removesuffix(".tar.gz") / "extracted"
        directory.mkdir(parents=True)
        with tarfile.open(archive) as distribution:
            distribution.extractall(directory, filter="data")
        return directory

    def test_macos_runtime_checks_binary_architecture_without_a_developer_toolchain(self):
        architecture = platform.machine()
        headers = {
            "arm64": struct.pack("<8I", 0xfeedfacf, 0x0100000c, 0, 2, 0, 0, 0, 0),
            "x86_64": struct.pack("<8I", 0xfeedfacf, 0x01000007, 3, 2, 0, 0, 0, 0),
        }
        library = "Lounge.app/Contents/Frameworks/libnode.127.dylib"
        for name in (MACOS_NODE, MACOS_DESKTOP, library):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(headers[architecture])
        runtime = {"architecture": architecture, "nodeLibrary": library, "signing": "adhoc"}
        run = subprocess.run

        def run_with_signed_fixtures(command, **kwargs):
            if command[0] == "/usr/bin/codesign":
                return subprocess.CompletedProcess(command, 0, "", "Signature=adhoc\n")
            return run(command, **kwargs)

        with patch.dict(os.environ, DEVELOPER_DIR=str(self.root / "missing toolchain")), \
                patch("subprocess.run", side_effect=run_with_signed_fixtures):
            verify_macos_runtime(self.root, runtime)
            other = next(header for arch, header in headers.items() if arch != architecture)
            (self.root / library).write_bytes(other)
            with self.assertRaisesRegex(LoungeError, "architecture does not match Product Manifest"):
                verify_macos_runtime(self.root, runtime)

    def test_archive_is_verifiable_reproducible_and_allowlisted(self):
        archive, manifest_digest = self.archive("first")
        repeated, _ = self.archive("second")
        self.assertEqual(archive.read_bytes(), repeated.read_bytes())
        checksum, filename = archive.with_suffix(".gz.sha256").read_text().split()
        self.assertEqual(filename, archive.name)
        self.assertEqual(checksum, hashlib.sha256(archive.read_bytes()).hexdigest())
        extracted = self.extract(archive)
        manifest = (extracted / "product-manifest.json").read_bytes()
        self.assertEqual(hashlib.sha256(manifest).hexdigest(), manifest_digest)
        entries = {entry["path"]: entry for entry in json.loads(manifest)["files"]}
        listed = entries.keys()
        self.assertEqual(
            {item.relative_to(extracted).as_posix() for item in extracted.rglob("*") if item.is_file()},
            listed | {"product-manifest.json"},
        )
        self.assertTrue({"bin/lounge", "docs/install.md", "docs/third-party.md", "docs/quickstart.md",
                         "docs/support-matrix.md", "docs/changelog.md"} <= listed)
        self.assertTrue({"capabilities/docx/README.md", "capabilities/docx/capability.json",
                         "capabilities/docx/document.py"} <= listed)
        self.assertTrue({"runtime/terminal-cuckoo.ts", "runtime/assets/cuckoo/char-revision.txt"} <= listed)
        artwork = listed & {"runtime/assets/cuckoo/cuckoo-idle.rgba.gz", "runtime/assets/cuckoo/char-icon-idle.rgba.gz",
                            "runtime/assets/cuckoo/cream-square-idle.rgba.gz"}
        self.assertEqual(len(artwork), 1)
        if not os.environ.get("LOUNGE_INSTALL_FIXED_REF"):
            self.assertIn("runtime/assets/cuckoo/cuckoo-idle.rgba.gz", artwork)
        artwork_path, = artwork
        self.assertEqual(entries[artwork_path]["license"], "MIT")
        self.assertEqual(entries["runtime/assets/cuckoo/Char-LICENSE.txt"]["license"], "MIT")
        skill_root = extracted / "skills/upstream/matt"
        pin = json.loads((skill_root.parent / "matt.lock.json").read_bytes())
        self.assertEqual(folder_hash(skill_root / "implement"), pin["skills"]["implement"]["sha256"])
        self.assertEqual(entries["skills/upstream/matt/implement/agents/openai.yaml"]["license"], "MIT")
        performance = self.run_command(
            str(extracted / "bin/lounge"), "--home", str(self.home),
            "maintain", "performance", "--harness", "pi", "--json",
        )
        facts = json.loads(performance)["facts"]
        evidence = {metric["evidence"] for record in facts["records"]
                    for metric in record["metrics"].values() if metric["evidence"] is not None}
        self.assertIn("docs/v1.0-g1-evidence.md", evidence)
        self.assertLessEqual(evidence, listed)
        self.assertFalse({"AGENTS.md", "repos/workspaces.txt", "harnesses/codex/lounge.sh"} & listed)
        self.assertFalse(any(name.startswith(("repos/", "drafts/", ".scratch/")) for name in listed))

    def install_command(self, bundle):
        return (str(bundle / "bin/lounge"), "--home", str(self.home), "install",
                "--from", str(bundle), "--bin-dir", str(self.bin_dir))

    def install(self, bundle, *options, code=0):
        return json.loads(self.run_command(*self.install_command(bundle), *options, "--json", code=code))

    def installed(self, *args, code=0):
        return json.loads(self.run_command(str(self.bin_dir / "lounge"), *args, "--json", code=code))

    def test_existing_home_and_native_state_survive_opt_in_install(self):
        self.home.mkdir()
        originals = {
            self.home / "AGENTS.md": "People own this guidance\n",
            self.home / "knowledge/README.md": "Existing shared note\n",
            self.home / "repos/index.md": "Personal project list\n",
            self.home / "presets/default.json": "Personal default\n",
            self.user / ".kimi-code/config.toml": "Native defaults\n",
            self.user / ".kimi-code/auth.json": "Native authentication fixture\n",
            self.user / ".kimi-code/sessions/prior.json": "Native session fixture\n",
        }
        for path, value in originals.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)
        bundle = self.extract(self.archive("product")[0])
        commands = self.root / "native executables"
        commands.mkdir()
        (commands / "python3").symlink_to(sys.executable)
        native = commands / "kimi"
        log = self.root / "native-invocation"
        native.write_text('#!/bin/sh\nprintf "%s\\n" "$PWD" "$@" > "$LOUNGE_NATIVE_LOG"\n')
        native.chmod(0o755)
        self.env.update(PATH=f"{commands}:/usr/bin:/bin", LOUNGE_NATIVE_LOG=str(log))

        options = ("--harness", "kimi", "--harness", "pi", "--harness", "kimi")
        preview = self.install(bundle, *options, "--dry-run")["facts"]["plan"]
        self.assertFalse(preview["approvable"])
        self.assertEqual(preview["externalEffects"], [])
        self.assertTrue(all("Native State" not in step["owner"] for step in preview["steps"]))
        self.assertFalse((self.root / "state").exists())
        plan = self.install(bundle, *options)["facts"]["plan"]
        self.assertTrue(plan["approvable"])
        self.assertFalse(self.bin_dir.exists())
        self.install(bundle, *options, "--apply", plan["digest"])
        receipt = self.installed("status")["facts"]["installation"]
        self.assertEqual(receipt["adapters"]["pi"]["state"], "missing")
        self.assertEqual(receipt["adapters"]["kimi"]["state"], "installed")
        self.assertEqual(sorted(entry.name for entry in self.bin_dir.iterdir()), ["lounge", "lounge-kimi"])
        self.assertFalse(log.exists())
        self.run_command(str(self.bin_dir / "lounge-kimi"), "--help", "an argument")
        self.assertEqual(log.read_text().splitlines(), [str(self.home), "--help", "an argument"])
        self.assertEqual({path: path.read_text() for path in originals}, originals)

        repeated = self.install(bundle, *options)["facts"]["plan"]
        self.assertEqual(repeated["steps"], [])
        self.install(bundle, *options, "--apply", plan["digest"])
        (self.home / "AGENTS.md").write_text("Edited later by the user")
        health = self.installed("doctor")["facts"]["installation"]
        self.assertEqual(health["state"], "healthy")
        self.assertEqual(health["adapters"]["kimi"]["state"], "installed")
        (self.home / "knowledge/README.md").unlink()
        self.assertEqual(self.install(bundle, *options)["facts"]["plan"]["steps"], [])
        self.assertFalse((self.home / "knowledge/README.md").exists())

    def test_install_rejects_unlisted_archive_content_and_symlink_targets(self):
        bundle = self.extract(self.archive("product")[0])
        unexpected = bundle / "private-project-index.md"
        unexpected.write_text("not in the Product Manifest")
        result = self.install(bundle, "--dry-run", code=4)
        self.assertIn(unexpected.name, result["diagnostics"][0])
        unexpected.unlink()

        external = self.root / "external"
        external.mkdir()
        (external / "sentry").write_text("User owned\n")
        self.bin_dir.symlink_to(external, target_is_directory=True)
        result = self.install(bundle, "--dry-run", code=4)
        self.assertIn("Symbolic link", result["diagnostics"][0])
        self.bin_dir.unlink()

        template = bundle / "templates/AGENTS.md"
        template.unlink()
        template.symlink_to(external / "sentry")
        result = self.install(bundle, "--dry-run", code=4)
        self.assertIn("Symbolic link", result["diagnostics"][0])
        self.assertEqual(list(external.iterdir()), [external / "sentry"])
        self.assertFalse((self.root / "state").exists())
        self.assertFalse(self.home.exists())
        self.assertFalse(self.bin_dir.exists())

    def test_later_opt_in_preserves_user_launcher_and_backs_up_receipt(self):
        bundle = self.extract(self.archive("product")[0])
        base = self.install(bundle)["facts"]["plan"]
        self.install(bundle, "--apply", base["digest"])
        receipt = self.root / "state/agent-lounge/install-receipt.json"
        previous_receipt = receipt.read_bytes()

        commands = self.root / "available commands"
        commands.mkdir()
        (commands / "python3").symlink_to(sys.executable)
        native = commands / "claude"
        native.write_text("#!/bin/sh\nexit 0\n")
        native.chmod(0o755)
        self.env["PATH"] = f"{commands}:/usr/bin:/bin"
        options = ("--harness", "claude")
        launcher = self.bin_dir / "lounge-claude"
        launcher.write_text("user launcher")
        result = self.install(bundle, *options, code=4)
        self.assertIn("user content", result["diagnostics"][0])
        self.assertEqual(launcher.read_text(), "user launcher")
        launcher.unlink()
        plan = self.install(bundle, *options)["facts"]["plan"]
        self.assertEqual(plan["steps"][0]["owner"], "local-state")
        self.assertFalse((self.home / "CLAUDE.md").exists())

        launcher.write_text("user launcher created after preview")
        self.install(bundle, *options, "--apply", plan["digest"], code=4)
        self.assertEqual(launcher.read_text(), "user launcher created after preview")
        self.assertEqual(receipt.read_bytes(), previous_receipt)
        launcher.unlink()

        self.install(bundle, *options, "--apply", plan["digest"])
        self.assertEqual((self.home / "CLAUDE.md").read_text(), "@AGENTS.md\n")
        updated = self.installed("status")["facts"]["installation"]
        backup, = updated["backups"]
        backup_path = receipt.parent / backup
        self.assertEqual(backup_path.read_bytes(), previous_receipt)
        self.assertEqual(stat.S_IMODE(backup_path.stat().st_mode), 0o600)
        launcher.write_text("modified product launcher")
        health = self.installed("doctor", code=4)["facts"]["installation"]
        self.assertEqual(health["adapters"]["claude"]["state"], "drift")
        self.assertEqual(launcher.read_text(), "modified product launcher")

    @unittest.skipUnless(os.environ.get("LOUNGE_TEST_KIMI") == "1", "requires the Kimi Code CLI")
    def test_clean_archive_install_runs_native_kimi_task(self):
        self.assertIsNotNone(shutil.which("kimi"))
        archive, manifest_digest = self.archive("product")
        bundle = self.extract(archive)
        options = ("--harness", "kimi")
        self.install(bundle, *options, "--dry-run")
        self.assertFalse(self.home.exists())
        self.assertFalse(self.bin_dir.exists())
        self.assertFalse((self.root / "state").exists())
        plan = self.install(bundle, *options)["facts"]["plan"]
        self.install(bundle, *options, "--apply", plan["digest"])
        status = self.installed("status")["facts"]["installation"]
        self.assertEqual(status["manifestDigest"], manifest_digest)
        self.assertEqual(self.installed("doctor")["facts"]["installation"]["state"], "healthy")
        self.assertEqual(self.installed("project", "list")["facts"]["projects"], [])
        self.assertFalse((self.home / "CLAUDE.md").exists())
        self.assertFalse((self.home / "presets").exists())

        note = self.home / "knowledge/README.md"
        with HTTPServer(("127.0.0.1", 0), OfflineModel) as server:
            server.requests = []
            server.responses = [
                tool_call("read-home-guidance", "Read", path=str(note)),
                {"content": "The guide says to keep durable guidance shared across projects."},
            ]
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                env = {
                    **self.env, "KIMI_CODE_HOME": str(self.user / ".kimi-code"),
                    "KIMI_DISABLE_TELEMETRY": "1", "KIMI_CODE_REGION_MARKER": "off",
                    "KIMI_MODEL_NAME": "lounge-offline", "KIMI_MODEL_API_KEY": "local-fixture-only",
                    "KIMI_MODEL_PROVIDER_TYPE": "openai",
                    "KIMI_MODEL_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                }
                output = self.run_command(
                    str(self.bin_dir / "lounge-kimi"), "--output-format", "stream-json",
                    "-p", "Read knowledge/README.md and tell me what belongs in the shared bookshelf.",
                    env=env,
                )
                self.assertEqual(server.responses, [])
            finally:
                server.shutdown()
                worker.join()
        events = [json.loads(line) for line in output.splitlines()]
        evidence = next(event for event in events if event.get("tool_call_id") == "read-home-guidance")
        self.assertIn(note.read_text().strip().splitlines()[-1], evidence["content"])

    def historical_installation(self):
        ref = "4e787abf604f5cdcda7dc7f23df11637401798d0"
        historical_builder = self.run_command("git", "-C", str(ROOT), "show", f"{ref}:tools/build-product.py")
        archive = self.root / "historical.tar.gz"
        previous_digest = self.run_command(
            sys.executable, "-c", f"__file__ = {str(BUILDER)!r}\nexec(compile({historical_builder!r}, __file__, 'exec'))",
            "--ref", ref, "--version", "1.0.0-rc.0", "--output", str(self.root / "historical.bundle"),
            "--archive", str(archive),
        ).strip()
        bundle = self.extract(archive)
        plan = self.install(bundle)["facts"]["plan"]
        self.install(bundle, "--apply", plan["digest"])
        return previous_digest, self.installed("status")["facts"]["installation"]

    def test_upgrade_switches_to_fixed_product_and_preserves_home(self):
        previous_digest, previous = self.historical_installation()
        bundle = self.extract(self.archive("upgrade")[0])
        note = self.home / "knowledge/README.md"
        note.write_text("Personal content created after installation\n")
        command = (str(bundle / "bin/lounge"), "--home", str(self.home), "upgrade", "--from", str(bundle), "--json")
        plan = json.loads(self.run_command(*command))["facts"]["plan"]
        self.assertTrue(plan["approvable"])
        self.assertEqual(plan["intent"]["previousManifestDigest"], previous_digest)
        self.assertFalse(any(step["owner"] == "home" for step in plan["steps"]))
        self.assertEqual(self.installed("version")["facts"]["version"], "1.0.0-rc.0")
        self.run_command(*command, "--apply", plan["digest"])
        current = self.installed("status")["facts"]["installation"]
        self.assertEqual(current["previousProduct"], previous_digest)
        self.assertNotEqual(current["manifestDigest"], previous_digest)
        self.assertTrue((Path(previous["product"]) / "product-manifest.json").is_file())
        self.assertEqual(note.read_text(), "Personal content created after installation\n")
        self.assertEqual(self.installed("doctor")["facts"]["installation"]["state"], "healthy")
        self.run_command(*command, "--apply", plan["digest"])
        self.assertEqual(json.loads(self.run_command(*command))["facts"]["plan"]["steps"], [])

    def interrupt_after_change(self, command, key, path, method="replace"):
        fault = self.root / f"interrupt after {method}"
        fault.mkdir()
        (fault / "sitecustomize.py").write_text(
            "import os, signal\n"
            f"change = os.{method}\n"
            "def interrupt(*args, **kwargs):\n"
            "    result = change(*args, **kwargs)\n"
            "    if os.fspath(args[-1]) == os.environ['LOUNGE_INTERRUPT_AFTER_CHANGE']:\n"
            "        os.kill(os.getpid(), signal.SIGKILL)\n"
            "    return result\n"
            f"os.{method} = interrupt\n"
        )
        self.run_command(*command, "--apply", key, code=-signal.SIGKILL,
                         env={**self.env, "PYTHONPATH": str(fault),
                              "LOUNGE_INTERRUPT_AFTER_CHANGE": str(path)})

    def test_interrupted_upgrade_resumes_only_when_inputs_still_match(self):
        previous_digest, previous = self.historical_installation()
        bundle = self.extract(self.archive("interrupted-upgrade")[0])
        command = (str(bundle / "bin/lounge"), "--home", str(self.home))
        upgrade = (*command, "upgrade", "--from", str(bundle), "--json")
        plan = json.loads(self.run_command(*upgrade))["facts"]["plan"]
        launcher = Path(previous["launcher"])
        old_launcher = launcher.read_bytes()
        key = plan["digest"]
        self.interrupt_after_change(upgrade, key, launcher)
        repair = (*command, "repair", "--operation", key, "--json")
        self.assertNotEqual(launcher.read_bytes(), old_launcher)
        self.assertEqual(self.installed("status")["facts"]["installation"]["manifestDigest"], previous_digest)
        self.assertTrue(json.loads(self.run_command(*repair))["facts"]["canResume"])
        self.run_command(*repair, "--apply", key)
        self.assertEqual(self.installed("doctor")["facts"]["installation"]["state"], "healthy")
        self.assertEqual(self.installed("status")["facts"]["installation"]["previousProduct"], previous_digest)

    def test_interrupted_upgrade_rolls_back_from_a_new_plan_when_bundle_drifts(self):
        previous_digest, previous = self.historical_installation()
        bundle = self.extract(self.archive("rollback-upgrade")[0])
        command = (str(bundle / "bin/lounge"), "--home", str(self.home))
        upgrade = (*command, "upgrade", "--from", str(bundle), "--json")
        plan = json.loads(self.run_command(*upgrade))["facts"]["plan"]
        launcher = Path(previous["launcher"])
        old_launcher = launcher.read_bytes()
        key = plan["digest"]
        self.interrupt_after_change(upgrade, key, launcher)
        bundled_template = bundle / "templates/AGENTS.md"
        bundled_template.write_text("Candidate changed after interruption\n")
        repair = (*command, "repair", "--operation", key, "--json")
        self.assertFalse(json.loads(self.run_command(*repair))["facts"]["canResume"])
        self.run_command(*repair, "--apply", key, code=4)
        rollback = json.loads(self.run_command(*repair, "--rollback"))["facts"]["plan"]
        self.assertNotEqual(rollback["digest"], key)
        self.assertIn(str(launcher), {step["target"] for step in rollback["steps"]})
        self.run_command(*repair, "--rollback", "--apply", rollback["digest"])
        self.assertEqual(launcher.read_bytes(), old_launcher)
        self.assertEqual(self.installed("status")["facts"]["installation"]["manifestDigest"], previous_digest)
        self.assertEqual(self.installed("doctor")["facts"]["installation"]["state"], "healthy")
        self.assertEqual(bundled_template.read_text(), "Candidate changed after interruption\n")
        self.run_command(*repair, "--rollback", "--apply", rollback["digest"])

    def test_upgrade_holds_installation_lock_across_running_processes(self):
        _, previous = self.historical_installation()
        bundle = self.extract(self.archive("concurrent-upgrade")[0])
        command = (str(bundle / "bin/lounge"), "--home", str(self.home), "upgrade", "--from", str(bundle), "--json")
        plan = json.loads(self.run_command(*command))["facts"]["plan"]
        fault = self.root / "hold launcher switch"
        fault.mkdir()
        (fault / "sitecustomize.py").write_text(
            "import os\n"
            "replace = os.replace\n"
            "def pause(source, destination):\n"
            "    if os.fspath(destination) == os.environ['LOUNGE_PAUSE_AT']:\n"
            "        print('holding installation lock', flush=True)\n"
            "        input()\n"
            "    return replace(source, destination)\n"
            "os.replace = pause\n"
        )
        apply = (*command, "--apply", plan["digest"])
        with subprocess.Popen(
            apply, cwd=self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env={**self.env, "PYTHONPATH": str(fault), "LOUNGE_PAUSE_AT": previous["launcher"]},
        ) as first:
            try:
                self.assertTrue(select.select([first.stdout], [], [], 10)[0])
                self.assertEqual(first.stdout.readline().strip(), "holding installation lock")
                result = json.loads(self.run_command(*apply, code=3))
                self.assertIn("holds the installation lock", result["diagnostics"][0])
                stdout, stderr = first.communicate(input="continue\n", timeout=10)
                self.assertEqual(first.returncode, 0, stdout + stderr)
            finally:
                if first.poll() is None:
                    first.kill()
        self.assertEqual(self.installed("doctor")["facts"]["installation"]["state"], "healthy")
        self.run_command(*apply)

    def test_upgrade_conflicts_preserve_installed_product_and_changed_files(self):
        previous_digest, previous = self.historical_installation()
        bundle = self.extract(self.archive("conflicts")[0])
        command = (str(bundle / "bin/lounge"), "--home", str(self.home), "upgrade", "--from", str(bundle), "--json")
        leaf = Path(previous["product"]) / "templates/AGENTS.md"
        original = leaf.read_bytes()
        leaf.write_bytes(b"user change before preview\n")
        conflict = json.loads(self.run_command(*command, code=4))
        self.assertIn(str(leaf), conflict["diagnostics"][0])
        leaf.write_bytes(original)
        plan = json.loads(self.run_command(*command))["facts"]["plan"]
        leaf.write_bytes(b"user change after preview\n")
        conflict = json.loads(self.run_command(*command, "--apply", plan["digest"], code=4))
        self.assertIn(str(leaf), conflict["diagnostics"][0])
        self.assertEqual(leaf.read_bytes(), b"user change after preview\n")
        self.assertEqual(self.installed("status")["facts"]["installation"]["manifestDigest"], previous_digest)
        self.assertFalse(Path(plan["intent"]["productRoot"]).exists())

    def test_uninstall_preserves_user_entries_and_reinstall_reuses_verified_product(self):
        bundle = self.extract(self.archive("uninstall")[0])
        commands = self.root / "harnesses"
        commands.mkdir()
        (commands / "python3").symlink_to(sys.executable)
        native = commands / "claude"
        native.write_text("#!/bin/sh\nexit 0\n")
        native.chmod(0o755)
        self.env["PATH"] = f"{commands}:/usr/bin:/bin"
        native_session = self.user / ".claude/session.json"
        native_session.parent.mkdir()
        native_session.write_text("Native session fixture\n")
        plan = self.install(bundle, "--harness", "claude")["facts"]["plan"]
        self.install(bundle, "--harness", "claude", "--apply", plan["digest"])
        user_entry = self.bin_dir / "lounge-claude"
        user_entry.write_text("My edited launcher\n")
        note = self.home / "AGENTS.md"
        note.write_text("My edited Home\n")
        project = self.root / "project.txt"
        project.write_text("My unrelated project\n")
        preview = self.installed("uninstall", "--dry-run")["facts"]
        self.assertFalse(preview["plan"]["approvable"])
        self.assertEqual(preview["preservedEntries"], [str(user_entry)])
        self.assertTrue((self.bin_dir / "lounge").is_file())
        uninstall = self.installed("uninstall")["facts"]["plan"]
        self.installed("uninstall", "--apply", uninstall["digest"])
        self.assertFalse((self.bin_dir / "lounge").exists())
        self.assertEqual(user_entry.read_text(), "My edited launcher\n")
        self.assertEqual(native_session.read_text(), "Native session fixture\n")
        self.assertEqual(project.read_text(), "My unrelated project\n")
        self.assertEqual(note.read_text(), "My edited Home\n")
        command = (str(bundle / "bin/lounge"), "--home", str(self.home), "uninstall", "--json")
        self.assertEqual(json.loads(self.run_command(*command))["facts"]["installation"], "absent")
        self.run_command(*command, "--apply", uninstall["digest"])
        self.install(bundle, "--harness", "claude", code=4)
        user_entry.rename(user_entry.with_suffix(".preserved"))
        reinstall = self.install(bundle, "--harness", "claude")["facts"]["plan"]
        self.install(bundle, "--harness", "claude", "--apply", reinstall["digest"])
        self.assertEqual(self.installed("doctor")["facts"]["installation"]["state"], "healthy")
        self.assertEqual(self.install(bundle, "--harness", "claude")["facts"]["plan"]["steps"], [])

    def test_interrupted_uninstall_rolls_back_the_deleted_launcher(self):
        bundle = self.extract(self.archive("interrupted-uninstall")[0])
        plan = self.install(bundle)["facts"]["plan"]
        self.install(bundle, "--apply", plan["digest"])
        existing = self.installed("status")["facts"]["installation"]
        launcher = Path(existing["launcher"])
        original = launcher.read_bytes()
        command = (str(bundle / "bin/lounge"), "--home", str(self.home))
        uninstall = (*command, "uninstall", "--json")
        key = json.loads(self.run_command(*uninstall))["facts"]["plan"]["digest"]
        fault = self.root / "fault injection"
        fault.mkdir()
        (fault / "sitecustomize.py").write_text(
            "import os, signal\n"
            "unlink = os.unlink\n"
            "def interrupt(path, *args, **kwargs):\n"
            "    unlink(path, *args, **kwargs)\n"
            "    if os.fspath(path) == os.environ['LOUNGE_INTERRUPT_AFTER_UNLINK']:\n"
            "        os.kill(os.getpid(), signal.SIGKILL)\n"
            "os.unlink = interrupt\n"
        )
        self.run_command(*uninstall, "--apply", key, code=-signal.SIGKILL,
                         env={**self.env, "PYTHONPATH": str(fault), "LOUNGE_INTERRUPT_AFTER_UNLINK": str(launcher)})
        self.assertFalse(launcher.exists())
        repair = (*command, "repair", "--operation", key, "--json")
        self.assertTrue(json.loads(self.run_command(*repair))["facts"]["canResume"])
        rollback = json.loads(self.run_command(*repair, "--rollback"))["facts"]["plan"]
        self.assertIn(str(launcher), {step["target"] for step in rollback["steps"]})
        self.run_command(*repair, "--rollback", "--apply", rollback["digest"])
        self.assertEqual(launcher.read_bytes(), original)
        self.assertEqual(self.installed("status")["facts"]["installation"], existing)
        self.assertEqual(self.installed("doctor")["facts"]["installation"]["state"], "healthy")

    def test_interrupted_product_write_can_resume_without_changing_repeat_plan(self):
        bundle = self.extract(self.archive("product")[0])
        plan = self.install(bundle)["facts"]["plan"]
        key = plan["digest"]
        product_step = next(step for step in plan["steps"] if step["owner"] == "product")
        fault = self.root / "fault injection"
        fault.mkdir()
        (fault / "sitecustomize.py").write_text(
            "import os, signal\n"
            "replace = os.replace\n"
            "def interrupt(source, destination):\n"
            "    if os.fspath(destination) == os.environ['LOUNGE_INTERRUPT_BEFORE_REPLACE']:\n"
            "        os.kill(os.getpid(), signal.SIGKILL)\n"
            "    return replace(source, destination)\n"
            "os.replace = interrupt\n"
        )
        self.run_command(*self.install_command(bundle), "--apply", key, "--json",
                         code=-signal.SIGKILL,
                         env={**self.env, "PYTHONPATH": str(fault),
                              "LOUNGE_INTERRUPT_BEFORE_REPLACE": product_step["target"]})

        command = (str(bundle / "bin/lounge"), "--home", str(self.home))
        doctor = json.loads(self.run_command(*command, "doctor", "--json", code=3))
        self.assertEqual(doctor["facts"]["incompleteOperations"][0]["digest"], key)
        repair = (*command, "repair", "--operation", key, "--json")
        self.assertTrue(json.loads(self.run_command(*repair))["facts"]["canResume"])
        resumed = json.loads(self.run_command(*repair, "--apply", key))
        self.assertEqual(resumed["facts"]["operation"]["state"], "completed")
        self.assertEqual(self.installed("doctor")["facts"]["installation"]["state"], "healthy")
        self.assertEqual(self.install(bundle)["facts"]["plan"]["steps"], [])

    def large_bundle(self, name):
        bundle = self.extract(self.archive(name)[0])
        manifest_path = bundle / "product-manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        for index in range(260):
            name = f"fixture/{index:04d}.txt"
            target = bundle / name
            target.parent.mkdir(exist_ok=True)
            file = File(f"fixture {index}\n".encode())
            target.write_bytes(file.content)
            manifest["files"].append({"path": name, "kind": "product", "license": "MIT", **file.state()})
        manifest_path.write_bytes(payload(manifest))
        return bundle

    def test_large_product_keeps_exact_recovery_state_after_file_write(self):
        bundle = self.large_bundle("large-product")
        plan = self.install(bundle)["facts"]["plan"]
        fixture = [step for step in plan["steps"] if step["path"].startswith("fixture/")]
        previous, interrupted, pending = (Path(step["target"]) for step in fixture[39:42])
        command = (*self.install_command(bundle), "--json")
        self.interrupt_after_change(command, plan["digest"], interrupted)
        self.assertTrue(previous.is_file())
        self.assertTrue(interrupted.is_file())
        self.assertFalse(pending.exists())
        repair = (str(bundle / "bin/lounge"), "--home", str(self.home), "repair", "--operation", plan["digest"], "--json")
        facts = json.loads(self.run_command(*repair))["facts"]
        self.assertTrue(facts["canResume"])
        steps = {step["target"]: step["state"] for step in facts["operation"]["steps"]}
        self.assertEqual([steps[str(path)] for path in (previous, interrupted, pending)],
                         ["completed", "writing", "pending"])
        updates = next((Path(self.env["XDG_STATE_HOME"]) / "agent-lounge/operations").glob("*.updates"))
        with updates.open("ab") as stream:
            stream.write(b"\x00")  # An interruption before a complete journal record.
        self.run_command(*repair, "--apply", plan["digest"])
        self.assertEqual(self.installed("doctor")["facts"]["installation"]["state"], "healthy")

    def test_incoming_archive_recovers_large_upgrade_without_legacy_launcher_modifying_it(self):
        _, previous = self.historical_installation()
        bundle = self.large_bundle("large-upgrade")
        command = (str(bundle / "bin/lounge"), "--home", str(self.home))
        upgrade = (*command, "upgrade", "--from", str(bundle), "--json")
        plan = json.loads(self.run_command(*upgrade))["facts"]["plan"]
        key = plan["digest"]
        candidate = Path(plan["intent"]["productRoot"])
        interrupted = candidate / "fixture/0039.txt"
        self.interrupt_after_change(upgrade, key, interrupted)
        self.assertEqual(self.installed("status")["facts"]["installation"], previous)
        self.assertEqual(interrupted.read_text(), "fixture 39\n")

        legacy = self.installed("repair", "--operation", key, "--rollback", "--apply", key, code=4)
        self.assertIn("Unsupported operation journal schemaVersion", legacy["diagnostics"][0])
        repair = (*command, "repair", "--operation", key, "--json")
        self.assertTrue(json.loads(self.run_command(*repair))["facts"]["canResume"])
        rollback = json.loads(self.run_command(*repair, "--rollback"))["facts"]["plan"]
        self.assertIn(str(interrupted), {step["target"] for step in rollback["steps"]})
        self.interrupt_after_change((*repair, "--rollback"), rollback["digest"], interrupted, method="unlink")
        recovery = json.loads(self.run_command(*repair))["facts"]
        self.assertEqual(recovery["operation"]["state"], "rolling-back")
        self.assertFalse(recovery["canResume"])
        self.assertTrue(recovery["canRollback"])
        self.assertFalse(interrupted.exists())
        self.assertTrue((candidate / "fixture/0038.txt").is_file())

        result = json.loads(self.run_command(*repair, "--rollback", "--apply", rollback["digest"]))["facts"]
        self.assertEqual(result["operation"]["state"], "rolled-back")
        self.assertFalse(any(path.is_file() for path in candidate.rglob("*")))
        self.assertEqual(self.installed("doctor")["facts"]["installation"]["state"], "healthy")
        self.assertEqual(self.installed("status")["facts"]["installation"], previous)
