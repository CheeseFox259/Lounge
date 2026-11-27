import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


LOUNGE = Path(__file__).resolve().parents[1]
LEGACY = "skills/implement"
UPSTREAM = "skills/engineering/implement"
ORIGINAL = "# implement\n\nLocal workflow: standard\n\nShared check one\nShared check two\n\nUpstream check: before\n"
LOCAL = ORIGINAL.replace("Local workflow: standard", "Local workflow: Pi")
PI_GUIDE = "Perfect Pi keeps this guide in its own customization.\n"


class SkillPreviewTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.sandbox = Path(temporary.name).resolve()
        self.root = self.sandbox / "lounge"
        self.home = self.sandbox / "home"
        self.upstream = self.sandbox / "upstream"
        self.pi = self.home / "perfect-pi"
        self.env = dict(os.environ, HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1")
        shutil.copytree(LOUNGE / "tools", self.root / "tools")
        for repo in (self.upstream, self.pi):
            repo.mkdir(parents=True)
            self.git(repo, "init", "--quiet")
        self.write(self.upstream, f"{LEGACY}/SKILL.md", ORIGINAL)
        self.write(self.upstream, f"{LEGACY}/obsolete.md", "Old instructions\n")
        self.pi_base = self.commit(self.upstream)
        (self.upstream / UPSTREAM).parent.mkdir()
        (self.upstream / LEGACY).rename(self.upstream / UPSTREAM)
        self.baseline = self.commit(self.upstream)
        vendored = self.root / "skills/upstream/matt/implement"
        shutil.copytree(self.upstream / UPSTREAM, vendored)
        digest = hashlib.sha256(b"SKILL.md" + (vendored / "SKILL.md").read_bytes()
                                + b"obsolete.md" + (vendored / "obsolete.md").read_bytes()).hexdigest()
        self.write_json(self.root, "skills/upstream/matt.lock.json", {
            "source": "mattpocock/skills", "ref": self.baseline, "skills": {"implement": {"sha256": digest}},
        })
        link = self.root / ".agents/skills/implement"
        link.parent.mkdir(parents=True)
        link.symlink_to("../../skills/upstream/matt/implement")
        self.write(self.pi, f"{LEGACY}/SKILL.md", LOCAL)
        self.write(self.pi, f"{LEGACY}/local-guide.md", PI_GUIDE)
        self.write_json(self.pi, "components.json", {"skills": {"implement": {
            "type": "override", "upstream": "mattpocock/skills", "baseRef": self.pi_base,
            "localPath": f"{LEGACY}/SKILL.md", "upstreamRelPath": f"{LEGACY}/SKILL.md",
        }}})
        self.pi_revision = self.commit(self.pi)
        self.write_json(self.root, "skills/resources/implement.json", {
            "baseline": self.baseline,
            "perfectPi": {
                "revision": self.pi_revision, "base": self.pi_base, "path": f"{LEGACY}/SKILL.md",
                "sha256": hashlib.sha256(LOCAL.encode()).hexdigest(),
            },
            "customizations": [{
                "id": "pi-workflow", "scope": {"harness": "pi"}, "baseline": self.baseline,
                "changes": {"implementation": "perfect-pi"},
            }],
        })
        self.write(self.home, ".pi/agent/skills/implement/SKILL.md", LOCAL)
        self.write(self.home, ".pi/agent/settings.json", '{"default": "current"}')
        self.write(self.home, ".codex/skills/implement/SKILL.md", "Codex installed copy\n")
        self.write(self.home, ".codex/config.toml", 'model = "current"\n')

    def git(self, repo, *args):
        return subprocess.run(["git", "-C", str(repo), *args], env=self.env,
                              capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, repo):
        self.git(repo, "add", "--all")
        self.git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.org",
                 "-c", "commit.gpgsign=false", "commit", "--quiet", "--message", "Fixture")
        return self.git(repo, "rev-parse", "HEAD")

    def write(self, root, relative, contents):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
        return path

    def write_json(self, root, relative, value):
        return self.write(root, relative, json.dumps(value))

    def preview(self, target, *options, code=0):
        result = subprocess.run(
            ["bash", str(self.root / "tools/preview-skill.sh"), "implement",
             "--upstream-repo", str(self.upstream), "--target", target, *options],
            env=self.env, cwd=self.root, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        return json.loads(result.stdout)

    def test_a_target_with_identical_upstream_content_finishes_without_a_candidate(self):
        self.git(self.upstream, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.org",
                 "-c", "commit.gpgsign=false", "commit", "--quiet", "--allow-empty", "-m", "Unrelated")
        result = self.preview(self.git(self.upstream, "rev-parse", "HEAD"))
        self.assertEqual(result["status"], "NO_CHANGES")
        self.assertFalse((self.root / ".scratch/workbench").exists())

    def test_preview_records_the_actual_pinned_path_after_a_known_upstream_move(self):
        self.write_json(self.pi, "components.json", {"skills": {"implement": {
            "type": "override", "upstream": "mattpocock/skills", "baseRef": self.baseline,
            "localPath": f"{LEGACY}/SKILL.md", "upstreamRelPath": f"{LEGACY}/SKILL.md",
        }}})
        revision = self.commit(self.pi)
        registry_path = self.root / "skills/resources/implement.json"
        registry = json.loads(registry_path.read_text())
        registry["perfectPi"].update(base=self.baseline, revision=revision)
        registry_path.write_text(json.dumps(registry))
        self.write(self.upstream, f"{UPSTREAM}/SKILL.md", ORIGINAL.replace("check: before", "check: after"))

        _, manifest = self.manifest(self.preview(self.commit(self.upstream)))
        perfect_pi = manifest["sources"]["perfect-pi"]
        self.assertEqual(perfect_pi["baseline"], self.baseline)
        self.assertEqual(perfect_pi["baselinePath"], UPSTREAM)
        self.assertEqual(perfect_pi["registeredBaselinePath"], LEGACY)

    def manifest(self, result):
        location = Path(result["workbenchDirectory"])
        self.assertEqual(location.parent, self.root / ".scratch/workbench")
        return location, json.loads((location / "manifest.json").read_text())

    def test_nonoverlapping_pinned_update_materializes_the_two_editions_for_review(self):
        target_text = ORIGINAL.replace("Upstream check: before", "Upstream check: after")
        skills = {"tdd", "code-review", "verify-product", "setup-matt-pocock-skills"}
        target_text += "\nUse " + ", ".join(sorted(skills)) + " as needed.\n"
        self.write(self.upstream, f"{UPSTREAM}/SKILL.md", target_text)
        self.write(self.upstream, f"{UPSTREAM}/scripts/check.sh",
                   '#!/bin/sh\ntouch "$HOME/preview-executed"\n')
        self.write_json(self.upstream, f"{UPSTREAM}/package.json", {
            "dependencies": {"check": "1.2.3"}, "scripts": {"postinstall": "sh scripts/check.sh"},
        })
        target = self.commit(self.upstream)
        self.write(self.upstream, f"{UPSTREAM}/SKILL.md", "Uncommitted working copy\n")
        self.write(self.pi, f"{LEGACY}/SKILL.md", "Uncommitted Pi copy\n")
        result = self.preview(target)
        path, manifest = self.manifest(result)
        self.assertEqual(result["status"], "PENDING_REVIEW")
        self.assertEqual(manifest["sources"]["upstream"]["baseline"], self.baseline)
        self.assertEqual(manifest["sources"]["perfect-pi"]["baseline"], self.pi_base)
        self.assertEqual(manifest["sources"]["upstream"]["target"], target)
        rows = {item["resource"]: item for item in manifest["decisions"]}
        self.assertEqual(rows["upstream/SKILL.md"]["decision"], "adopt")
        self.assertEqual(rows["perfect-pi/SKILL.md"]["decision"], "adapt")
        self.assertEqual(rows["perfect-pi/local-guide.md"]["decision"], "keep-local")
        self.assertEqual((path / "artifacts/upstream/SKILL.md").read_text(), target_text)
        self.assertEqual((path / "artifacts/perfect-pi/SKILL.md").read_text(),
                         target_text.replace("Local workflow: standard", "Local workflow: Pi"))
        self.assertEqual((path / "artifacts/perfect-pi/local-guide.md").read_text(), PI_GUIDE)
        plan = manifest["installationPlan"]
        self.assertEqual(plan["scripts"],
                         ["artifacts/upstream/package.json#postinstall", "artifacts/upstream/scripts/check.sh"])
        self.assertIn({"artifact": "artifacts/upstream/package.json", "kind": "dependencies",
                       "declarations": {"check": "1.2.3"}}, plan["dependencies"])
        for edition in ("upstream", "perfect-pi"):
            self.assertEqual({item["reference"] for item in plan["dependencies"]
                              if item["artifact"] == f"artifacts/{edition}/SKILL.md"
                              and item["kind"] == "skill-reference"}, skills)
        self.assertFalse((self.home / "preview-executed").exists())
        self.assertTrue(manifest["installationPlan"]["executionApprovalRequired"])


    def test_overlap_preserves_evidence_and_explicit_deferral_retains_the_pi_base(self):
        target_text = ORIGINAL.replace("Local workflow: standard", "Local workflow: upstream policy")
        self.write(self.upstream, f"{UPSTREAM}/SKILL.md", target_text)
        (self.upstream / UPSTREAM / "obsolete.md").unlink()
        target = self.commit(self.upstream)
        before = self.current_environment()

        result = self.preview(target, code=1)
        blocked_path, blocked = self.manifest(result)
        self.assertEqual(result["status"], "NEEDS_REPAIR")
        rows = {item["resource"]: item for item in blocked["decisions"]}
        self.assertEqual(rows["upstream/obsolete.md"]["decision"], "retire")
        pi = rows["perfect-pi/SKILL.md"]
        self.assertEqual(pi["decision"], "conflict")
        self.assertEqual(pi["inputs"]["old"]["content"], ORIGINAL)
        self.assertEqual(pi["inputs"]["local"]["content"], LOCAL)
        self.assertEqual(pi["inputs"]["new"]["content"], target_text)
        self.assertIn("defer", pi["conflict"]["options"])
        self.assertTrue(pi["conflict"]["impact"])
        self.assertFalse((blocked_path / "artifacts/perfect-pi/SKILL.md").exists())
        original_manifest = (blocked_path / "manifest.json").read_bytes()
        directives = self.write_json(self.sandbox, "decisions.json", {"perfect-pi/SKILL.md": "defer"})
        deferred_path, deferred = self.manifest(self.preview(target, "--decisions", str(directives)))
        self.assertEqual(deferred["status"], "PENDING_REVIEW")
        decision = next(row for row in deferred["decisions"] if row["resource"] == "perfect-pi/SKILL.md")
        self.assertEqual(decision["decision"], "defer")
        self.assertEqual(decision["effectiveBaseline"], self.pi_base)
        self.assertEqual(deferred["sources"]["upstream"]["target"], target)
        self.assertEqual((deferred_path / "artifacts/perfect-pi/SKILL.md").read_text(), LOCAL)
        self.assertEqual((blocked_path / "manifest.json").read_bytes(), original_manifest)
        self.assertEqual(self.current_environment(), before)

    def current_environment(self):
        files = [
            self.root / "skills/upstream/matt/implement/SKILL.md",
            self.root / "skills/upstream/matt.lock.json",
            self.root / "skills/resources/implement.json",
            self.home / ".pi/agent/skills/implement/SKILL.md",
            self.home / ".pi/agent/settings.json",
            self.home / ".codex/skills/implement/SKILL.md",
            self.home / ".codex/config.toml",
            self.pi / LEGACY / "SKILL.md",
            self.upstream / UPSTREAM / "SKILL.md",
        ]
        files = {str(file): file.read_bytes() for file in files if file.exists()}
        return files, (self.root / ".agents/skills/implement").readlink(), self.git(self.pi, "status", "--porcelain")


    def test_deleted_upstream_skill_conflicts_with_the_pinned_pi_override(self):
        shutil.rmtree(self.upstream / UPSTREAM)
        target = self.commit(self.upstream)
        _, manifest = self.manifest(self.preview(target, code=1))
        decisions = {item["resource"]: item for item in manifest["decisions"]}
        self.assertEqual(decisions["upstream/SKILL.md"]["decision"], "retire")
        pi = decisions["perfect-pi/SKILL.md"]
        self.assertEqual(pi["decision"], "conflict")
        self.assertIsNone(pi["inputs"]["new"])
        self.assertEqual(pi["inputs"]["local"]["content"], LOCAL)
        self.assertIn("retire", pi["conflict"]["options"])
        choices = self.write_json(self.sandbox, "decisions.json", {"perfect-pi/SKILL.md": "retire"})
        _, incomplete = self.manifest(self.preview(target, "--decisions", str(choices), code=1))
        self.assertIn("without SKILL.md", incomplete["diagnostics"][0])
        self.write_json(self.sandbox, "decisions.json", {
            "perfect-pi/SKILL.md": "retire", "perfect-pi/local-guide.md": "retire",
        })
        _, retired = self.manifest(self.preview(target, "--decisions", str(choices)))
        self.assertEqual(retired["artifacts"], [])

    def test_invalid_or_missing_pins_preserve_diagnostics_for_a_targeted_retry(self):
        before = self.current_environment()
        for target, message in [("HEAD", "expected a full commit SHA"), ("f" * 40, "cannot read Git objects")]:
            with self.subTest(target=target):
                result = self.preview(target, code=1)
                path, investigation = self.manifest(result)
                self.assertEqual(result["status"], "INVESTIGATION_FAILED")
                self.assertEqual(investigation["request"]["target"], target)
                self.assertIn(message, investigation["diagnostics"][0])
                self.assertTrue(path.name.startswith("investigation-"))
        self.assertEqual(self.current_environment(), before)
        self.assertFalse(list((self.root / ".scratch/workbench").glob("candidate-*")))
        self.assertEqual(self.preview(self.baseline)["status"], "NO_CHANGES")


if __name__ == "__main__":
    unittest.main()
