import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from fixture_sources import create_perfect_pi_fixture


LOUNGE = Path(__file__).resolve().parents[1]


class SkillInspectionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "lounge"
        self.home = Path(temporary.name) / "home"
        shutil.copytree(LOUNGE / "tools", self.root / "tools")
        self.home.mkdir()
        self.env = dict(os.environ, HOME=str(self.home))
        self.upstream = "c" * 40
        self.pi_base = "a" * 40
        source = self.write("skills/upstream/matt/implement/SKILL.md", "# upstream implementation\n")
        digest = hashlib.sha256(b"SKILL.md" + source.read_bytes()).hexdigest()
        self.write_json("skills/upstream/matt.lock.json", {
            "source": "mattpocock/skills", "ref": self.upstream, "skills": {"implement": {"sha256": digest}},
        })
        self.link = self.root / ".agents/skills/implement"
        self.link.parent.mkdir(parents=True)
        self.link.symlink_to("../../skills/upstream/matt/implement")

        self.pi_source = b"# Perfect Pi implementation\n"
        installed = self.home / ".pi/agent/skills/implement/SKILL.md"
        installed.parent.mkdir(parents=True)
        installed.write_bytes(self.pi_source)
        self.pi_revision = create_perfect_pi_fixture(self.home, self.pi_base, self.pi_source)
        self.resource = {
            "baseline": self.upstream,
            "perfectPi": {
                "revision": self.pi_revision,
                "base": self.pi_base,
                "path": "skills/implement/SKILL.md",
                "sha256": hashlib.sha256(self.pi_source).hexdigest(),
            },
            "customizations": [{
                "id": "pi-workflow", "scope": {"harness": "pi"}, "baseline": self.upstream,
                "changes": {"implementation": "perfect-pi"},
            }],
        }
        self.save_resource()

    def write(self, relative, data):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
        return path

    def write_json(self, relative, data):
        return self.write(relative, json.dumps(data))

    def save_resource(self):
        self.write_json("skills/resources/implement.json", self.resource)

    def run_home(self, *args):
        return subprocess.run([str(self.root / "tools/check-home.sh"), *args], cwd=self.root,
                              env=self.env, capture_output=True, text=True)

    def inspect(self, harness, *args):
        return self.run_home("--inspect-skill", "implement", "--harness", harness, *args)

    def receipt(self, harness, *args):
        result = self.inspect(harness, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_each_harness_selects_one_implementation_from_distinct_owners(self):
        pi = self.receipt("pi")
        codex = self.receipt("codex")
        self.assertEqual(pi["resolved"]["implementations"], ["perfect-pi"])
        self.assertEqual(codex["resolved"]["implementations"], ["upstream"])
        self.assertEqual(pi["sources"]["upstream"]["revision"], self.upstream)
        self.assertEqual(pi["sources"]["perfect-pi"]["owner"], "Perfect Pi")
        self.assertEqual(pi["sources"]["perfect-pi"]["upstreamRevision"], self.pi_base)
        self.assertEqual(pi["native"]["visibility"], "unknown")
        self.assertEqual(codex["native"]["activation"], "unknown")


    def add_change(self, identity, scope, changes, **options):
        self.resource["customizations"].append({
            "id": identity, "scope": scope, "baseline": self.upstream, "changes": changes, **options,
        })
        self.save_resource()

    def test_scopes_compose_using_reported_model_and_original_permissions(self):
        allowed = self.home / "allowed"
        self.add_change("shared", {}, {"verify": "test"})
        self.add_change("model", {"model": "reported"}, {"response": "concise"})
        self.add_change("model-pi", {"harness": "pi", "model": "reported"}, {"command": "/skill:implement"})
        self.add_change("project", {"project": "demo"}, {"review": "required"},
                        restrictWrites=[str(allowed / "project"), str(self.home / "outside")])
        self.add_change("task", {"task": "issue-42"}, {"task-check": "check-home"},
                        restrictWrites=[str(allowed / "project" / "docs")])
        report = self.write_json("native.json", {"model": "reported", "writableRoots": [str(allowed)]})
        pi = self.receipt("pi", "--native-report", str(report), "--model-preference", "preferred",
                          "--project", "demo", "--task", "issue-42")
        self.assertEqual(pi["native"]["model"], "reported")
        self.assertEqual(pi["modelPreference"], "preferred")
        self.assertEqual(pi["resolved"]["changes"], {
            "implementation": "perfect-pi", "verify": "test", "response": "concise",
            "command": "/skill:implement", "review": "required", "task-check": "check-home",
        })
        self.assertEqual(pi["resolved"]["writableRoots"], [str((allowed / "project" / "docs").resolve())])
        unknown = self.receipt("pi", "--model-preference", "reported")
        self.assertIsNone(unknown["native"]["model"])
        self.assertIsNone(unknown["resolved"]["writableRoots"])
        self.assertEqual(unknown["resolved"]["changes"], {"implementation": "perfect-pi", "verify": "test"})
        codex = self.receipt("codex", "--native-report", str(report))
        self.assertEqual(codex["resolved"]["changes"], {"verify": "test", "response": "concise"})
        self.add_change("unknown-model", {"model": "unknown"}, {"verify": "skip"})
        report = self.write_json("native.json", {"model": "unknown"})
        unknown = self.receipt("pi", "--native-report", str(report))
        self.assertIsNone(unknown["native"]["model"])
        self.assertEqual(unknown["resolved"]["changes"], {"implementation": "perfect-pi", "verify": "test"})

    def test_product_cli_explains_six_scopes_without_a_workspace_symlink(self):
        self.link.unlink()
        shutil.copytree(LOUNGE / "lounge", self.root / "lounge")
        (self.root / "bin").mkdir()
        launcher = shutil.copy2(LOUNGE / "bin/lounge", self.root / "bin/lounge")
        changes = self.write_json("customizations.json", [
            {"id": identity, "scope": scope, "baseline": self.upstream, "changes": {identity: "on"}}
            for identity, scope in (
                ("shared", {}), ("codex-workflow", {"harness": "codex"}),
                ("model", {"model": "observed"}), ("pi-model", {"harness": "pi", "model": "observed"}),
                ("codex-model", {"harness": "codex", "model": "observed"}),
                ("project", {"project": "demo"}), ("task", {"task": "issue-42"}),
            )
        ])
        native = self.write_json("native.json", {"model": "observed", "writableRoots": []})
        scopes = {"shared", "harness", "model", "harness × model", "project", "task"}
        for harness, expected in (("pi", "perfect-pi"), ("codex", "upstream")):
            with self.subTest(harness=harness):
                command = [launcher, "maintain", "inspect", "matt/implement", "--harness", harness,
                           "--project", "demo", "--task", "issue-42", "--model-preference", "observed",
                           "--customizations", str(changes), "--json"]
                reported = subprocess.run([*command, "--native-report", str(native)], env=self.env,
                                          capture_output=True, text=True, check=True)
                facts = json.loads(reported.stdout)["facts"]["inspection"]
                self.assertEqual(facts["native"]["source"], "caller-supplied-native-report")
                self.assertEqual(facts["resolved"]["implementations"], [expected])
                applicable = [rule for rule in facts["resolved"]["customizations"] if rule["status"] == "applicable"]
                self.assertEqual({rule["scope"] for rule in applicable}, scopes)
                self.assertIn(str(changes.resolve()), {rule["source"] for rule in applicable})
                unknown = subprocess.run(command, env=self.env, capture_output=True, text=True, check=True)
                report = json.loads(unknown.stdout)
                self.assertIn("native.model", report["unknowns"])
                excluded = {rule["scope"] for rule in report["facts"]["inspection"]["resolved"]["customizations"]
                            if "model" in rule["mismatchedOrUnknown"]}
                self.assertEqual(excluded, {"model", "harness × model"})


    def test_conflicting_keys_list_evidence_and_do_not_select_an_implementation(self):
        self.add_change("shared-workflow", {}, {"implementation": "upstream", "verify": "test"})
        self.add_change("shared-checks", {}, {"verify": "test"})
        result = self.inspect("pi")
        self.assertEqual(result.returncode, 1)
        resolved = json.loads(result.stdout)["resolved"]
        self.assertEqual(resolved["state"], "conflicted")
        self.assertEqual(resolved["implementations"], [])
        self.assertEqual(resolved["conflicts"][0]["key"], "implementation")
        self.assertEqual(resolved["conflicts"][0]["values"], {
            "perfect-pi": ["pi-workflow"], "upstream": ["shared-workflow"],
        })
        self.assertEqual(resolved["changes"], {"verify": "test"})
        self.assertEqual(self.receipt("codex")["resolved"]["implementations"], ["upstream"])

    def test_health_failures_leave_the_registration_and_files_untouched(self):
        for field, value, message in [
            ("id", "upstream", "duplicate resource or customization identity"),
            ("baseline", "b" * 40, "stale customization baseline"),
            ("path", "../outside/SKILL.md", "escaping resource reference"),
            ("revision", "d" * 40, "cannot be rebuilt"),
            ("sha256", "0" * 64, "cannot be rebuilt with the recorded content digest"),
        ]:
            with self.subTest(field=field):
                record = (self.resource["customizations"][0] if field in {"id", "baseline"}
                          else self.resource["perfectPi"])
                original = record[field]
                record[field] = value
                self.save_resource()
                registration = self.root / "skills/resources/implement.json"
                before = registration.read_bytes()
                link_before = self.link.readlink()
                result = self.inspect("pi")
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertEqual(registration.read_bytes(), before)
                self.assertEqual(self.link.readlink(), link_before)
                record[field] = original

    def test_health_rejects_an_escaping_link_and_an_unrebuildable_workspace_copy(self):
        self.link.unlink()
        outside = self.home / "perfect-pi/skills/implement"
        self.link.symlink_to(outside)
        result = self.inspect("codex")
        self.assertEqual(result.returncode, 1)
        self.assertIn("escaping resource reference", result.stderr)
        self.assertEqual(self.link.readlink(), outside)

        self.link.unlink()
        shutil.copytree(self.root / "skills/upstream/matt/implement", self.link)
        result = self.inspect("codex")
        self.assertEqual(result.returncode, 1)
        self.assertIn("workspace copy cannot be rebuilt", result.stderr)
        self.assertTrue((self.link / "SKILL.md").is_file())


if __name__ == "__main__":
    unittest.main()
