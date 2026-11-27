import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SHARE = ROOT / "tools" / "preset_share.py"
PRESETS = ROOT / "tools" / "presets.py"


class PresetSharingTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        self.source = self.workspace / "sender"
        self.receiving_home = self.workspace / "receiver"
        self.source.mkdir()
        self.receiving_home.mkdir()
        self.profile = json.loads((ROOT / "presets" / "reviewer.json").read_text())

    def write_json(self, path, value):
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def cli(self, *args, home=None, success=True, tool=SHARE):
        home = home or self.receiving_home
        result = subprocess.run(
            [sys.executable, str(tool), *map(str, args)], cwd=home,
            env={"HOME": str(home), "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr or result.stdout)
        return json.loads(result.stdout if success else result.stderr)

    def test_export_preview_and_import_preserve_identity_and_public_resources(self):
        profile = self.write_json(self.source / "profile.json", self.profile)
        script = "#!/bin/sh\ntouch script-ran\n"
        public = self.source / "public"
        public.mkdir()
        (public / "review.md").write_text("Review only the supplied code.\n")
        (public / "install.sh").write_text(script)
        catalog = self.write_json(self.source / "catalog.json", {"schemaVersion": 1, "resources": [
            self.resource("review", "public/review.md", ["setup"]),
            self.resource("setup", "public/install.sh", [], kind="install-script"),
        ]})
        self.profile["customizations"] = ["review"]
        self.write_json(profile, self.profile)
        (self.source / "auth.json").write_text("sender credentials")
        (self.source / "sessions.json").write_text("sender sessions")
        (self.source / "first-connection-backup.json").write_text("sender backup")
        bundle = self.workspace / "reviewer.json"
        self.cli("export", profile, bundle, "--catalog", catalog, home=self.source)
        contents = bundle.read_text()
        for private in ("sender credentials", "sender sessions", "sender backup", str(self.source)):
            self.assertNotIn(private, contents)

        preview = self.cli("preview", bundle, "--harness", "pi")
        self.assertEqual({item["id"] for item in preview["resourceChanges"]["added"]}, {"review", "setup"})
        self.assertEqual(preview["installScripts"][0]["content"], script)
        self.assertEqual(preview["installScripts"][0]["origin"]["revision"], "a" * 40)
        self.assertIn("code.read", preview["compatibility"]["adapted"])
        self.assertEqual(preview["nativeStart"], "blocked")
        self.assertIn("Customization activation: review", preview["compatibility"]["missing"])
        self.assertFalse((self.receiving_home / "script-ran").exists())

        destination = self.receiving_home / "candidate"
        imported = self.cli("import", bundle, destination, "--harness", "pi", "--reviewed", preview["reviewDigest"])
        self.assertEqual(imported["verification"], {"status": "PENDING", "harness": "pi", "receipt": None})
        self.assertEqual(imported["compatibility"], preview["compatibility"])
        self.assertEqual(json.loads((destination / "profile.json").read_text()), self.profile)
        self.assertEqual(json.loads((destination / "bundle.json").read_text()), json.loads(contents))
        self.assertFalse((self.receiving_home / "script-ran").exists())
        self.assertFalse((destination / "public").exists())

    def resource(self, identity, path, dependencies, kind="document"):
        return {
            "id": identity, "kind": kind, "dependencies": dependencies,
            "origin": {"repository": "https://example.org/public/reviewer", "revision": "a" * 40, "path": path},
            "sha256": hashlib.sha256((self.source / path).read_bytes()).hexdigest(),
        }

    def test_missing_bindings_block_launch_but_allow_editing_and_keep_local_values_out(self):
        self.profile["deviceRequirements"] = [
            {"id": "audit-helper", "purpose": "Local audit helper", "required": True, "kind": "command"},
            {"id": "accelerator", "purpose": "Optional native accelerator", "required": False},
        ]
        profile = self.write_json(self.source / "profile.json", self.profile)
        bundle = self.workspace / "reviewer.json"
        self.cli("export", profile, bundle, home=self.source)
        preview = self.cli("preview", bundle, "--harness", "pi")
        self.assertEqual(preview["nativeStart"], "blocked")
        self.assertEqual(preview["compatibility"]["missing"], ["audit-helper"])
        self.assertEqual(preview["compatibility"]["degraded"], ["accelerator"])
        destination = self.receiving_home / "candidate"
        imported = self.cli("import", bundle, destination, "--harness", "pi", "--reviewed", preview["reviewDigest"])
        self.assertEqual(imported["status"], "IMPORTED_INACTIVE")
        self.assertEqual(imported["verification"]["status"], "PENDING")
        imported_profile = destination / "profile.json"
        self.assertEqual(json.loads(imported_profile.read_text())["id"], "agent-lounge/reviewer")

        helper = self.receiving_home / "private-review-helper"
        helper.write_text("#!/bin/sh\nexit 42\n")
        helper.chmod(0o700)
        bindings = self.write_json(self.receiving_home / "bindings.json", {self.profile["id"]: {"audit-helper": str(helper)}})
        bindings.chmod(0o600)
        alias = "Local private display name"
        self.write_json(self.receiving_home / "native.json", {"aliases": {self.profile["id"]: alias}})
        available = self.cli("preview", bundle, "--harness", "pi", "--wardrobe-bindings", bindings)
        self.assertEqual(available["deviceBindings"][0]["state"], "available")
        self.assertEqual(available["compatibility"]["missing"], [])
        self.assertNotIn(str(helper), json.dumps(available))
        self.assertNotIn(alias, json.dumps(available))
        reexport = self.receiving_home / "shared-again.json"
        self.cli("export", imported_profile, reexport)
        self.assertEqual(reexport.read_bytes(), bundle.read_bytes())

        review = self.cli("review", imported_profile, tool=PRESETS)
        package = self.receiving_home / "pi-package"
        self.cli("prepare-pi", imported_profile, package, "--reviewed", review["digest"], tool=PRESETS, success=False)
        prepared = self.cli("prepare-pi", imported_profile, package, "--reviewed", review["digest"],
                            "--allow-degraded", tool=PRESETS)
        self.assertEqual(prepared["nativeStart"], "blocked")
        manifest = json.loads((package / "package.json").read_text())
        self.assertEqual(manifest["wardrobe"]["deviceBindings"], [
            {"id": "audit-helper", "name": "Local audit helper", "required": True, "kind": "command"},
        ])
        self.assertNotIn(str(helper), json.dumps(manifest))
        self.assertNotIn(alias, json.dumps(manifest))
        helper.unlink()
        stale = self.cli("preview", bundle, "--harness", "pi", "--wardrobe-bindings", bindings)
        self.assertEqual(stale["nativeStart"], "blocked")
        self.assertEqual(stale["deviceBindings"][0]["state"], "missing")

    def test_receiver_must_review_changed_bundle_and_selected_harness(self):
        profile = self.write_json(self.source / "profile.json", self.profile)
        bundle = self.workspace / "reviewer.json"
        self.cli("export", profile, bundle, home=self.source)
        pi = self.cli("preview", bundle, "--harness", "pi")
        codex = self.cli("preview", bundle, "--harness", "codex")
        self.assertEqual(codex["compatibility"]["adapted"], [])
        self.assertIn("code.read", codex["compatibility"]["missing"])
        self.assertTrue(codex["compatibility"]["pendingVerification"])
        destination = self.receiving_home / "candidate"
        self.cli("import", bundle, destination, "--harness", "codex", "--reviewed", pi["reviewDigest"], success=False)
        self.assertFalse(destination.exists())
        self.profile["name"] = "Reviewed Name"
        self.write_json(profile, self.profile)
        updated = self.workspace / "updated.json"
        self.cli("export", profile, updated, home=self.source)
        self.cli("import", updated, destination, "--harness", "pi", "--reviewed", pi["reviewDigest"], success=False)
        self.assertFalse(destination.exists())
        self.assertEqual(self.cli("preview", updated, "--harness", "pi")["preset"]["id"], pi["preset"]["id"])

    def test_export_rejects_credentials_and_local_paths_in_portable_text(self):
        profile = self.source / "profile.json"
        output = self.workspace / "not-exported.json"
        for private in ("api_key=fixture-only-secret", "ghp_mock0000000", "/Users/alice/private/data.md",
                        "~/personal/notes.md", "C:\\Users\\Alice\\secret.txt", "ssh://alice:password@example.org/repo"):
            with self.subTest(private=private):
                self.profile["purpose"] = private
                self.write_json(profile, self.profile)
                error = self.cli("export", profile, output, home=self.source, success=False)
                self.assertNotIn(private, json.dumps(error))
                self.assertFalse(output.exists())

    def test_export_rejects_unsafe_resources_and_does_not_read_other_files(self):
        self.profile["customizations"] = ["review"]
        profile = self.write_json(self.source / "profile.json", self.profile)
        public = self.source / "public"
        public.mkdir()
        secret = self.source / "outside.md"
        secret.write_text("Not intended for export.\n")
        link = public / "guide.md"
        link.symlink_to(secret)
        resource = self.resource("review", "public/guide.md", [])
        catalog = self.source / "catalog.json"
        output = self.workspace / "not-exported.json"
        self.write_json(catalog, {"schemaVersion": 1, "resources": [resource]})
        self.cli("export", profile, output, "--catalog", catalog, home=self.source, success=False)
        link.unlink()
        os.link(secret, link)
        self.cli("export", profile, output, "--catalog", catalog, home=self.source, success=False)
        link.unlink()
        link.write_text("TOKEN=fixture-secret\n")
        resource = self.resource("review", "public/guide.md", [])
        self.write_json(catalog, {"schemaVersion": 1, "resources": [resource]})
        self.cli("export", profile, output, "--catalog", catalog, home=self.source, success=False)
        for rejected in ("../outside.md", "public/../outside.md", "public/private/guide.md", "public/.env.md",
                         "public/auth.json", "public/session-notes.md", "public/first-connection-backup.md"):
            with self.subTest(path=rejected):
                resource["origin"]["path"] = rejected
                self.write_json(catalog, {"schemaVersion": 1, "resources": [resource]})
                self.cli("export", profile, output, "--catalog", catalog, home=self.source, success=False)
        self.assertFalse(output.exists())

    def test_import_rechecks_resource_bytes_and_private_store_permissions(self):
        self.profile["customizations"] = ["review"]
        profile = self.write_json(self.source / "profile.json", self.profile)
        public = self.source / "public"
        public.mkdir()
        (public / "guide.md").write_text("Review the supplied patch.\n")
        catalog = self.write_json(self.source / "catalog.json", {"schemaVersion": 1, "resources": [
            self.resource("review", "public/guide.md", []),
        ]})
        bundle = self.workspace / "reviewer.json"
        self.cli("export", profile, bundle, "--catalog", catalog, home=self.source)
        review = self.cli("preview", bundle, "--harness", "pi")
        private = self.write_json(self.receiving_home / "binding-secret.json", {})
        private.chmod(0o644)
        result = self.cli("preview", bundle, "--harness", "pi", "--wardrobe-bindings", private, success=False)
        self.assertNotIn(str(private), json.dumps(result))
        private.chmod(0o600)
        symlink = self.receiving_home / "bindings.json"
        symlink.symlink_to(private)
        self.cli("preview", bundle, "--harness", "pi", "--wardrobe-bindings", symlink, success=False)

        tampered = json.loads(bundle.read_text())
        tampered["resources"][0]["content"] = "Changed contents."
        self.write_json(bundle, tampered)
        destination = self.receiving_home / "candidate"
        self.cli("import", bundle, destination, "--harness", "pi", "--reviewed", review["reviewDigest"], success=False)
        self.assertFalse(destination.exists())


if __name__ == "__main__":
    unittest.main()
