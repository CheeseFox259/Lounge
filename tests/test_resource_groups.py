import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


PRODUCT = Path(__file__).resolve().parents[1]
GROUP = "matt/implementation-workflow"
SKILLS = ("implement", "tdd", "code-review", "setup-matt-pocock-skills")


class ResourceGroupsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.product = self.root / "product"
        self.product.mkdir()
        for directory in ("bin", "lounge", "tools", "presets"):
            shutil.copytree(PRODUCT / directory, self.product / directory)
        self.upstream = self.root / "upstream"
        self.upstream.mkdir()
        self.env = {"HOME": str(self.root / "user"), "PATH": os.environ["PATH"],
                    "XDG_STATE_HOME": str(self.root / "state"), "XDG_CACHE_HOME": str(self.root / "cache"),
                    "XDG_DATA_HOME": str(self.root / "data"), "GIT_CONFIG_NOSYSTEM": "1"}
        self.git("init", "--quiet")
        self.old_text = {}
        for name in SKILLS:
            body = "Use /setup-matt-pocock-skills.\n" if name == "implement" else ""
            self.old_text[name] = f"---\nname: {name}\ndescription: A fixture for {name}.\n---\n\n{body}Old workflow.\n"
            self.write(self.upstream, f"skills/engineering/{name}/SKILL.md", self.old_text[name])
        self.baseline = self.commit()
        self.write(self.product, "skills/upstream/matt.lock.json", json.dumps({
            "source": "mattpocock/skills", "ref": self.baseline,
            "skills": {name: {"sha256": hashlib.sha256(b"SKILL.md" + content.encode()).hexdigest()}
                       for name, content in self.old_text.items()},
        }))
        for name in SKILLS:
            self.write(self.upstream, f"skills/engineering/{name}/SKILL.md",
                       self.old_text[name].replace("Old workflow", "New workflow"))
        self.target = self.commit()

    def write(self, root, relative, text):
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        return target

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.upstream), *args], env=self.env,
                              capture_output=True, check=True, text=True).stdout.strip()

    def commit(self):
        self.git("add", "--all")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.com",
                 "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "Fixture")
        return self.git("rev-parse", "HEAD")

    def lounge(self, *args, code=0):
        process = subprocess.run([str(self.product / "bin/lounge"), "--source", "maintain", *args, "--json"],
                                 env=self.env, cwd=self.root, capture_output=True, text=True, timeout=45)
        self.assertEqual(process.returncode, code, process.stdout + process.stderr)
        return json.loads(process.stdout)

    def preview(self, target, *args, code=0):
        return self.lounge("preview", GROUP, "--upstream-repo", str(self.upstream), "--ref", target, *args, code=code)

    def test_preview_lists_three_way_inputs_and_a_fixed_transitive_dependency(self):
        decisions = self.write(self.root, "choices.json", '{"matt/tdd": "defer"}')
        manifest = self.preview(self.target, "--decisions", str(decisions))["facts"]["candidate"]
        self.assertEqual(manifest["status"], "PENDING_REVIEW")
        self.assertEqual(manifest["groups"], [{"id": GROUP, "resources": ["matt/implement", "matt/tdd", "matt/code-review"]}])
        rows = {row["id"]: row for row in manifest["resources"]}
        self.assertEqual(rows["matt/tdd"]["decision"], "defer")
        self.assertEqual(rows["matt/tdd"]["effectiveBaseline"], self.baseline)
        self.assertIn("Old workflow", rows["matt/implement"]["files"][0]["inputs"]["old"]["content"])
        self.assertIn("New workflow", rows["matt/implement"]["files"][0]["inputs"]["new"]["content"])
        [dependency] = manifest["installationPlan"]["pinnedDependencies"]
        self.assertEqual(dependency["id"], "matt/setup-matt-pocock-skills")
        self.assertEqual(dependency["revision"], self.target)
        self.assertRegex(dependency["files"][0]["sha256"], r"^[0-9a-f]{64}$")

    def test_no_change_is_distinct_from_unreadable_git_objects(self):
        result = self.preview(self.baseline)
        self.assertEqual(result["facts"]["candidate"]["status"], "NO_CHANGES")
        self.assertNotIn("candidateDigest", result["facts"]["candidate"])
        result = self.preview("1" * 40, code=3)
        self.assertEqual(result["facts"]["candidate"]["status"], "INVESTIGATION_FAILED")

    def test_retired_required_member_blocks_the_combination(self):
        path = "skills/engineering/implement/SKILL.md"
        self.write(self.upstream, path, self.old_text["implement"] + "\nUse /skill:tdd.\n")
        decisions = self.write(self.root, "choices.json", '{"matt/tdd": "retire"}')
        result = self.preview(self.commit(), "--decisions", str(decisions), code=4)
        self.assertEqual(result["facts"]["candidate"]["status"], "NEEDS_REPAIR")
        self.assertIn("required group member tdd was retired", result["diagnostics"][0])

    @unittest.skipUnless(os.environ.get("LOUNGE_TEST_KIMI") == "1", "requires native Kimi fixture")
    def test_native_combination_verification_is_bound_to_reviewed_files(self):
        facts = self.preview(self.target)["facts"]
        identity = facts["candidate"]["candidateDigest"]
        plan = self.lounge("verify", identity)["facts"]["plan"]
        verified = self.lounge("verify", identity, "--apply", plan["digest"])["facts"]["verification"]
        self.assertEqual(verified["status"], "READY_TO_INSTALL")
        [receipt] = verified["nativeChecks"]
        self.assertEqual(receipt["harness"], "kimi")
        self.assertEqual(set(receipt["skillReads"]), set(SKILLS))
        artifact = Path(facts["candidateDirectory"]) / "bundle/upstream/tdd/SKILL.md"
        artifact.chmod(0o644)
        artifact.write_text("unexpected bytes\n")
        blocked = self.lounge("verify", identity, "--apply", plan["digest"], code=4)
        self.assertIn("artifact inventory drift", blocked["diagnostics"][0])

    @unittest.skipUnless(os.environ.get("LOUNGE_TEST_KIMI") == "1", "requires native Kimi fixture")
    def test_inactive_owner_install_can_be_repaired_and_retains_session_references(self):
        candidate = self.preview(self.target)["facts"]["candidate"]
        identity = candidate["candidateDigest"]
        self.lounge("install", identity, "--owner", "upstream", code=3)
        self.apply("verify", identity)
        native = self.write(self.root, "user/.kimi-code/skills/tdd/SKILL.md", "Existing native customization\n")
        installed = self.apply("install", identity, "--owner", "upstream")
        self.assertEqual(installed["status"], "INSTALLED_INACTIVE")
        self.assertIsNone(installed["defaultRevision"])
        artifact = Path(installed["revisionDirectory"]) / "installed/upstream/tdd/SKILL.md"
        artifact.unlink()
        self.lounge("health", identity, code=4)
        stale = self.lounge("repair", identity)["facts"]["plan"]
        artifact.write_text("Later drift\n")
        self.lounge("repair", identity, "--apply", stale["digest"], code=4)
        self.apply("repair", identity)
        self.assertIn("New workflow", artifact.read_text())
        used = self.apply("use", identity, "--harness", "kimi")
        self.assertEqual(used["session"]["revision"], identity)
        self.assertIsNone(used["defaultRevision"])
        blocked = self.lounge("remove", identity, code=3)
        self.assertIn("referenced by session", blocked["diagnostics"][0])
        result = self.apply("rollback", identity)
        self.assertEqual(result["defaultRevision"], identity)
        self.assertEqual(native.read_text(), "Existing native customization\n")

    def apply(self, action, identity, *args):
        plan = self.lounge(action, identity, *args)["facts"]["plan"]
        return self.lounge(action, identity, *args, "--apply", plan["digest"])["facts"]

    @unittest.skipUnless(os.environ.get("LOUNGE_TEST_KIMI") == "1", "requires native Kimi fixture")
    def test_preset_receipt_consumes_verified_group_and_protects_it_from_removal(self):
        identity = self.preview(self.target)["facts"]["candidate"]["candidateDigest"]
        self.apply("verify", identity)
        installed = self.apply("install", identity, "--owner", "upstream")
        project = self.root / "project"
        project.mkdir()

        def apply(*args):
            def run(arguments):
                result = subprocess.run([str(self.product / "bin/lounge"), "--source", *arguments, "--json"],
                                        env=self.env, cwd=self.root, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return json.loads(result.stdout)["facts"]
            return run((*args, "--apply", run(args)["plan"]["digest"]))

        operations = ("--operation", "read", "--operation", "write", "--operation", "shell")
        apply("project", "add", "example", "--path", str(project))
        apply("project", "grant", "example", "--harness", "kimi", *operations)
        apply("door", "scope", "daily", "--project", "example", "--harness", "kimi", "--role", "daily-coding", *operations)
        apply("preset", "install", "daily-coding", "--harness", "kimi")
        selected = apply("preset", "use", "daily-coding", "--harness", "kimi", "--task", "daily",
                         "--allow-fallback", "--group", identity)["environment"]
        group = next(row for row in selected["resources"] if row["kind"] == "compatibility-group")
        self.assertEqual(group["revision"], identity)
        self.assertEqual(group["state"], "verified-prepared")
        self.assertEqual(group["nativeState"], "unknown")
        self.assertEqual(set(group["skills"]), set(SKILLS))
        self.assertEqual(Path(group["skills"]["tdd"]).parent.parent,
                         Path(installed["revisionDirectory"]) / "installed/upstream")
        self.assertIn("task Environment Receipt daily", self.lounge("remove", identity, code=3)["diagnostics"][0])
