import json
import os
from pathlib import Path
import subprocess
import tempfile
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
