import json
from pathlib import Path
import shutil
import subprocess
import unittest

import test_skill_preview


@unittest.skipUnless(shutil.which("pi"), "requires native Pi")
class SkillWorkbenchTest(unittest.TestCase):
    def setUp(self):
        self.fixture = test_skill_preview.SkillPreviewTest()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def workbench(self, *arguments, code=0):
        result = subprocess.run(
            ["bash", str(self.fixture.root / "tools/workbench-skill.sh"), *map(str, arguments)],
            env=self.fixture.env, cwd=self.fixture.root, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        return json.loads(result.stdout)

    def reviewed_update(self, text):
        text = "---\nname: implement\ndescription: Run the reviewed implementation workflow.\n---\n\n" + text
        self.fixture.write(self.fixture.upstream, f"{test_skill_preview.UPSTREAM}/SKILL.md", text)
        return self.fixture.preview(self.fixture.commit(self.fixture.upstream))

    def test_install_requires_the_verified_materialized_candidate(self):
        fixture = self.fixture
        for repo, prefix in ((fixture.upstream, "skills/engineering"), (fixture.pi, "skills")):
            fixture.write(repo, f"{prefix}/verify-product/SKILL.md",
                          "---\nname: verify-product\ndescription: Verify behavior.\n---\n\nUse setup-matt-pocock-skills.\n")
            fixture.write(repo, f"{prefix}/setup-matt-pocock-skills/SKILL.md",
                          "---\nname: setup-matt-pocock-skills\ndescription: Configure the tracker.\n---\n")
        registry = fixture.root / "skills/resources/implement.json"
        registration = json.loads(registry.read_text())
        registration["perfectPi"]["revision"] = fixture.commit(fixture.pi)
        fixture.write_json(registry.parent, registry.name, registration)
        update = self.reviewed_update(test_skill_preview.ORIGINAL.replace("before", "after") + "\nUse verify-product.\n")
        before = self.fixture.current_environment()
        candidate = Path(update["workbenchDirectory"])
        digest = update["candidateDigest"]
        plan = json.loads((candidate / "manifest.json").read_text())["installationPlan"]
        reviewed = [{**entry, "path": entry["path"].removeprefix("pinned/")} for entry in plan["pinnedFiles"]]
        self.assertEqual({entry["path"] for entry in reviewed}, {
            f"{edition}/{skill}/SKILL.md" for edition in ("upstream", "perfect-pi")
            for skill in ("verify-product", "setup-matt-pocock-skills")
        })

        self.assertEqual(self.workbench("install", candidate, "--approve", digest, code=1)["status"], "BLOCKED")
        receipt = self.workbench("verify", candidate, "--approve", digest)
        self.assertEqual(receipt["status"], "READY_TO_INSTALL")
        self.assertEqual(receipt["candidateDigest"], digest)
        self.assertEqual([entry for entry in receipt["resolvedFiles"] if "/implement/" not in entry["path"]], reviewed)
        self.assertEqual(receipt["runtime"]["harness"], "pi")
        self.assertTrue(receipt["runtime"]["adapterSha256"])
        runtime = receipt["runtime"]["nativeRuntime"]
        self.assertRegex(runtime["nodeVersion"], r"^v\d+\.\d+\.\d+")
        self.assertRegex(runtime["nodeSha256"], r"^[0-9a-f]{64}$")
        self.assertRegex(runtime["cliSha256"], r"^[0-9a-f]{64}$")

        artifact = candidate / "artifacts/perfect-pi/SKILL.md"
        approved_content = artifact.read_bytes()
        artifact.write_bytes(approved_content + b"\nChanged after verification.\n")
        result = self.workbench("install", candidate, "--approve", digest, code=1)
        self.assertIn("artifact differs", result["diagnostics"][0])
        artifact.write_bytes(approved_content)

        installed = self.workbench("install", candidate, "--approve", digest)
        self.assertEqual(installed["status"], "INSTALLED_INACTIVE")
        self.assertEqual(installed["revision"], digest)
        self.assertIsNone(installed["defaultRevision"])
        self.assertEqual(self.fixture.current_environment(), before)

    def install_reviewed(self, update):
        options = (update["workbenchDirectory"], "--approve", update["candidateDigest"])
        self.workbench("verify", *options)
        return self.workbench("install", *options)

    def test_explicit_pi_session_repair_and_rollback_use_the_pinned_revision(self):
        original = test_skill_preview.ORIGINAL
        previous = self.install_reviewed(self.reviewed_update(original.replace("before", "known healthy")))
        current = self.install_reviewed(self.reviewed_update(original.replace("before", "latest")))
        project = self.fixture.sandbox / "isolated-project"
        business_file = self.fixture.write(project, "business.txt", "Keep the business content.\n")
        revision = previous["revision"]
        selected = self.workbench("use", "--revision", revision, "--project", project)
        self.assertEqual(selected["status"], "SESSION_COMPLETED")
        self.assertEqual(selected["revision"], revision)
        self.assertIsNone(selected["defaultRevision"])
        self.assertEqual(selected["nativeTask"]["activeTools"], ["read"])
        self.assertEqual(selected["nativeTask"]["nativeSkillCommands"], ["skill:implement"])
        self.assertTrue(Path(selected["sessionPath"]).is_file())
        self.assertIn("session", self.workbench("remove", revision, code=1)["diagnostics"][0])
        self.assertEqual(self.workbench("rollback", current["revision"])["defaultRevision"], current["revision"])
        self.assertIn("default", self.workbench("remove", current["revision"], code=1)["diagnostics"][0])

        skill = Path(previous["revisionDirectory"]) / "perfect-pi/implement/SKILL.md"
        skill.unlink()
        self.assertEqual(self.workbench("health", revision, code=1)["status"], "BLOCKED")
        self.assertEqual(self.workbench("rollback", revision, code=1)["status"], "BLOCKED")
        self.assertEqual(self.workbench("repair", revision)["revision"], revision)
        self.assertIn("known healthy", skill.read_text())
        self.assertEqual(self.workbench("health", revision)["status"], "HEALTHY")
        self.assertEqual(self.workbench("rollback", revision)["defaultRevision"], revision)
        self.assertEqual(self.workbench("use", "--project", project)["revision"], revision)
        self.assertEqual(business_file.read_text(), "Keep the business content.\n")
        self.assertEqual(self.workbench("remove", current["revision"])["status"], "REMOVED")

    def test_missing_dependency_cannot_be_marked_ready(self):
        update = self.reviewed_update(test_skill_preview.ORIGINAL + "\nRead [required](./missing.md).\n")
        before = self.fixture.current_environment()
        candidate = Path(update["workbenchDirectory"])
        digest = update["candidateDigest"]
        receipt = self.workbench("verify", candidate, "--approve", digest, code=1)
        self.assertEqual(receipt["status"], "VERIFICATION_FAILED")
        self.assertIn("missing.md", receipt["diagnostics"][0])
        receipt["status"] = "READY_TO_INSTALL"
        self.fixture.write_json(candidate, "verification.json", receipt)
        self.assertEqual(self.workbench("install", candidate, "--approve", digest, code=1)["status"], "BLOCKED")
        self.assertEqual(self.fixture.current_environment(), before)
