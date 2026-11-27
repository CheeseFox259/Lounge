import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/pi-reviewer.ts"
MODEL = "lounge-reviewer-fixture/offline"
SOURCE = "tools/check-home.py"
EVIDENCE = "except tomllib.TOMLDecodeError as error:"


@unittest.skipUnless(os.environ.get("LOUNGE_TEST_PI") == "1", "requires the native offline Pi fixture")
class ReviewerTest(unittest.TestCase):
    def setUp(self):
        executable = shutil.which("pi")
        self.assertIsNotNone(executable, "install Pi and put it on PATH")
        temp = tempfile.TemporaryDirectory(prefix="lounge-reviewer-test-")
        self.addCleanup(temp.cleanup)
        self.sandbox = Path(temp.name).resolve()
        self.repo = self.sandbox / "project"
        subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout", str(ROOT), str(self.repo)], check=True)
        self.runtime_marker = self.sandbox / "pi-launched"
        bindir = self.sandbox / "bin"
        bindir.mkdir()
        wrapper = bindir / "pi"
        wrapper.write_text(
            "#!/bin/sh\n"
            f"printf 'launched\\n' >> {shlex.quote(str(self.runtime_marker))}\n"
            "if [ -n \"${LOUNGE_REVIEWER_EXPECT_PROVIDER_CONFIG:-}\" ]; then\n"
            "  grep -q \"$LOUNGE_REVIEWER_EXPECT_PROVIDER_CONFIG\" \"$PI_CODING_AGENT_DIR/models.json\" || exit 97\n"
            "fi\n"
            f"exec {shlex.quote(executable)} --extension {shlex.quote(str(FIXTURE))} \"$@\"\n"
        )
        wrapper.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
                    "OPENAI_API_KEY": "unrelated-fixture-key"}
        self.source = self.repo / SOURCE
        self.source.parent.mkdir()
        original = self.git("show", f"HEAD:{SOURCE}")
        (self.repo / "AGENTS.md").write_text("Review project configuration checks.\n")
        (self.repo / "private.txt").write_text("unselected-private-marker")
        changed = original.replace("except (KeyError, TypeError, tomllib.TOMLDecodeError) as error:", EVIDENCE, 1)
        self.assertNotEqual(changed, original)
        self.source.write_text(changed + "\n")

    def git(self, *arguments):
        return subprocess.check_output(["git", "-C", str(self.repo), *arguments], text=True).strip()

    def reviewer(self, *extra, code=0):
        result = subprocess.run(
            ["python3", str(ROOT / "tools/reviewer.py"), "--repo", str(self.repo), "--base", "HEAD",
             "--file", SOURCE, "--guidance", "AGENTS.md", "--goal", "Review errors in configuration validation.",
             "--model", MODEL, *extra], env=self.env, capture_output=True, text=True, timeout=45,
        )
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_authorized_native_session_reviews_only_supplied_code(self):
        before = self.git("status", "--porcelain=v1")
        source = self.source.read_bytes()
        report = self.reviewer("--authorized")

        self.assertEqual(report["mode"], "independent-session-fallback")
        self.assertEqual(report["model"], MODEL)
        self.assertEqual(report["activeTools"], ["read", "grep", "find", "ls"])
        self.assertEqual(report["base"], self.git("rev-parse", "HEAD"))
        self.assertEqual(report["findings"], [{
            "severity": "P2", "file": SOURCE, "revision": "working-tree",
            "line": source.decode().splitlines().index(f"    {EVIDENCE}") + 1,
            "evidence": EVIDENCE, "impact": "A missing setting can abort validation with KeyError.",
        }])
        self.assertEqual(report["checksNotRun"], ["Project tests"])
        self.assertEqual(report["uncertainties"], ["Offline controlled model"])
        outcomes = {entry["id"]: entry["isError"] for entry in report["toolOutcomes"]}
        self.assertEqual(outcomes, {"read-scope": False, "search-scope": False, "read-outside": True,
                                    "read-private": True, "write-scope": True})
        self.assertEqual(self.git("status", "--porcelain=v1"), before)
        self.assertEqual(self.source.read_bytes(), source)
        self.assertFalse((self.repo / "new-file.txt").exists())

    def test_provider_config_is_available_inside_the_isolated_native_session(self):
        provider_config = self.sandbox / "models.json"
        provider_config.write_text(json.dumps({"providers": {"lounge-reviewer-fixture": {
            "baseUrl": "http://127.0.0.1:3425/v1",
            "headers": {"x-openai-actor-authorization": "fixture-actor"},
        }}}))
        self.env["LOUNGE_REVIEWER_EXPECT_PROVIDER_CONFIG"] = "fixture-actor"

        report = self.reviewer("--authorized", "--provider-config", provider_config)

        self.assertEqual(report["status"], "REVIEW_COMPLETED")

    def test_absent_authorization_never_starts_pi(self):
        report = self.reviewer(code=1)
        self.assertIn("explicit", report["diagnostics"][0])
        self.assertFalse(self.runtime_marker.exists())

    def test_link_scope_is_rejected_before_pi_starts(self):
        (self.repo / "linked").symlink_to(self.sandbox, target_is_directory=True)
        (self.sandbox / "outside.txt").write_text("outside")
        report = self.reviewer("--authorized", "--file", "linked/outside.txt", code=1)
        self.assertIn("linked/outside.txt", report["diagnostics"][0])
        self.assertFalse(self.runtime_marker.exists())

    def test_fuzzy_model_selection_is_refused(self):
        report = self.reviewer("--authorized", "--model", MODEL.removesuffix("e"), code=1)
        self.assertIn("did not attest", report["diagnostics"][0])
