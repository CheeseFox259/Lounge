import hashlib
from http.server import HTTPServer
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
from threading import Thread
import unittest

from test_kimi_pdf_capability import OfflineModel, tool_call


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
        directory = self.root / "extracted"
        directory.mkdir()
        with tarfile.open(archive) as distribution:
            distribution.extractall(directory, filter="data")
        return directory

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
        listed = {entry["path"] for entry in json.loads(manifest)["files"]}
        self.assertEqual(
            {item.relative_to(extracted).as_posix() for item in extracted.rglob("*") if item.is_file()},
            listed | {"product-manifest.json"},
        )
        self.assertTrue({"bin/lounge", "docs/install.md", "docs/third-party.md"} <= listed)
        self.assertTrue({"capabilities/docx/README.md", "capabilities/docx/capability.json",
                         "capabilities/docx/document.py"} <= listed)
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
