import json
import fcntl
from http.server import HTTPServer
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import unittest

from test_kimi_pdf_capability import OfflineModel, tool_call


CLI = Path(__file__).resolve().parents[1] / "bin/lounge"
BUILDER = CLI.parents[1] / "tools/build-product.py"


class LoungeCliTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.root / "user"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
        }
        self.home = self.root / "home"
        self.home.mkdir()

    def lounge(self, *args):
        return subprocess.run(
            [str(CLI), *args], env=self.env, cwd=self.root,
            capture_output=True, text=True, timeout=15,
        )

    def json_command(self, *args, code=0):
        result = self.lounge("--home", str(self.home), *args, "--json")
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        document = json.loads(result.stdout)
        self.assertEqual(document["schemaVersion"], 1)
        return document

    def test_help_discovers_modules_without_an_installation(self):
        result = self.lounge("help")
        self.assertEqual(result.returncode, 0, result.stderr)
        for module in ("Bookshelf", "Noticeboard", "Workbench", "Toolbox", "Wardrobe", "Door"):
            self.assertIn(module, result.stdout)
        result = self.lounge("project", "add", "--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--apply", result.stdout)
        self.assertIn("--guidance", result.stdout)

    def test_status_separates_configured_task_and_live_observations(self):
        document = self.json_command("status", "--task", "example", "--effective")
        self.assertEqual(document["status"], "ok")
        self.assertIsNone(document["facts"]["installation"])
        self.assertIsNone(document["facts"]["taskRecord"])
        self.assertIsNone(document["facts"]["live"])
        self.assertIn("model", document["unknowns"])
        self.assertFalse((self.root / "state").exists())
        self.assertFalse((self.root / "cache").exists())

    def test_version_and_argument_errors_use_the_json_contract(self):
        self.assertEqual(self.json_command("version")["facts"]["version"], "1.0.0-dev")
        result = self.lounge("--json", "status", "--yes")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)["status"], "usage-error")
        self.assertEqual(result.stderr, "")
        plain = self.lounge("status", "--yes")
        self.assertEqual(plain.returncode, 2)
        self.assertEqual(plain.stdout, "")
        self.assertIn("--yes", plain.stderr)

    def test_unverified_support_cannot_be_promoted_without_evidence(self):
        record = self.root / "support.json"
        document = {
            "schemaVersion": 1, "harness": "codex", "frontend": "cli", "runtime": "unknown",
            "model": "unknown", "operation": "pdf-text", "strategy": "unverified",
            "evidence": [], "limits": ["Native fixture pending"], "verifiedAt": None,
            "enforcement": {"state": "unknown", "runtime": [], "guidance": []},
        }
        record.write_text(json.dumps(document))
        response = self.json_command("maintain", "support-record", str(record))
        self.assertEqual(response["facts"]["record"]["strategy"], "unverified")
        document["strategy"] = "native"
        record.write_text(json.dumps(document))
        response = self.json_command("maintain", "support-record", str(record), code=4)
        self.assertIn("requires dated evidence", response["diagnostics"][0])

    def test_install_requires_exact_approval_and_uses_the_installed_entry(self):
        arguments, executable_dir = self.install_arguments()
        original = self.home / "AGENTS.md"
        original.write_text("User-owned guidance\n")
        preview = self.json_command(*arguments, "--dry-run")["facts"]["plan"]
        self.assertFalse((self.root / "state").exists())
        self.json_command(*arguments, "--apply", preview["digest"], code=3)
        plan = self.json_command(*arguments)["facts"]["plan"]
        self.assertFalse(executable_dir.exists())
        self.assertEqual(self.json_command(*arguments, "--apply", "123", code=2)["status"], "usage-error")
        result = self.json_command(*arguments, "--apply", plan["digest"])
        self.assertEqual(result["facts"]["operation"]["state"], "completed")
        self.assertEqual(original.read_text(), "User-owned guidance\n")
        launcher = executable_dir / "lounge"
        installed = subprocess.run([str(launcher), "status", "--json"], cwd=self.root,
                                   env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertEqual(json.loads(installed.stdout)["facts"]["installation"]["home"], str(self.home))
        repeated = self.json_command(*arguments, "--apply", plan["digest"])
        self.assertEqual(repeated["facts"]["operation"]["state"], "completed")

    def install_arguments(self):
        bundle = self.root / "bundle"
        built = subprocess.run(
            [sys.executable, str(BUILDER), "--working-tree", "--output", str(bundle)],
            env=self.env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(built.returncode, 0, built.stderr)
        executable_dir = self.root / "bin"
        arguments = ("install", "--from", str(bundle), "--bin-dir", str(executable_dir))
        return arguments, executable_dir

    def test_install_rejects_drift_and_keeps_concurrent_user_input(self):
        arguments, executable_dir = self.install_arguments()
        plan = self.json_command(*arguments)["facts"]["plan"]
        guidance = self.home / "AGENTS.md"
        guidance.write_text("A new user edit")
        document = self.json_command(*arguments, "--apply", plan["digest"], code=4)
        self.assertIn(str(guidance), document["diagnostics"][0])
        self.assertFalse(executable_dir.exists())
        self.assertEqual(guidance.read_text(), "A new user edit")

    def test_install_honors_lock_and_doctor_checks_only_product_health(self):
        arguments, _ = self.install_arguments()
        plan = self.json_command(*arguments)["facts"]["plan"]
        changed = self.json_command(*arguments, "--apply", plan["digest"])
        self.assertEqual(changed["facts"]["operation"]["state"], "completed")
        locks = list((self.root / "state/agent-lounge/operations").glob("*.lock"))
        self.assertEqual(len(locks), 2)
        for path in locks:
            with path.open("r") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.json_command(*arguments, "--apply", plan["digest"], code=3)
        (self.home / "AGENTS.md").write_text("Home edits stay healthy")
        self.assertEqual(self.json_command("doctor")["facts"]["installation"]["state"], "healthy")
        product = self.json_command("status")["facts"]["installation"]["product"]
        (Path(product) / "templates/AGENTS.md").write_text("Product drift")
        self.assertEqual(self.json_command("doctor", code=4)["facts"]["installation"]["state"], "drift")

    def test_registered_project_never_grants_access_without_device_and_task_authority(self):
        repo = self.root / "demo"
        repo.mkdir()
        (repo / "AGENTS.md").write_text("Project-owned guide\n")
        command = ("project", "add", "demo", "--path", str(repo), "--category", "examples",
                   "--lifecycle", "active", "--guidance", "AGENTS.md")
        plan = self.json_command(*command)["facts"]["plan"]
        self.assertEqual(self.json_command("project", "list")["facts"]["projects"], [])
        self.json_command(*command, "--apply", plan["digest"])
        project = self.json_command("project", "show", "demo")["facts"]["project"]
        self.assertEqual(project["path"], str(repo))
        self.assertEqual(project["guidance"], "AGENTS.md")
        access = ("project", "permissions", "demo", "--harness", "codex",
                  "--task", "review-task", "--role", "reviewer")
        response = self.json_command(*access, code=3)["facts"]["permissions"]
        self.assertEqual(response["effectiveOperations"], [])
        self.assertEqual(response["device"], [])

        grant = ("project", "grant", "demo", "--harness", "codex", "--operation", "read", "--operation", "write")
        plan = self.json_command(*grant)["facts"]["plan"]
        self.json_command(*grant, "--apply", plan["digest"])
        response = self.json_command(*access, code=3)["facts"]["permissions"]
        self.assertIn("read", response["device"])
        self.assertEqual(response["effectiveOperations"], [])

        scope = ("door", "scope", "review-task", "--project", "demo", "--harness", "codex",
                 "--role", "reviewer", "--operation", "read", "--operation", "write")
        plan = self.json_command(*scope)["facts"]["plan"]
        self.json_command(*scope, "--apply", plan["digest"])
        response = self.json_command(*access)["facts"]["permissions"]
        self.assertEqual(response["effectiveOperations"], ["read"])
        self.assertEqual(response["enforcement"], "advisory")

        remove = ("project", "remove", "demo")
        plan = self.json_command(*remove)["facts"]["plan"]
        self.json_command(*remove, "--apply", plan["digest"])
        self.assertEqual(self.json_command("project", "list")["facts"]["projects"], [])
        self.assertEqual((repo / "AGENTS.md").read_text(), "Project-owned guide\n")

    def test_approved_project_identity_and_task_scope_fail_after_related_input_changes(self):
        first = self.root / "first"
        second = self.root / "second"
        first.mkdir()
        second.mkdir()
        original = ("project", "add", "demo", "--path", str(first), "--category", "one")
        duplicate = ("project", "add", "demo", "--path", str(second), "--category", "two")
        a = self.json_command(*original)["facts"]["plan"]["digest"]
        b = self.json_command(*duplicate)["facts"]["plan"]["digest"]
        self.json_command(*original, "--apply", a)
        self.json_command(*duplicate, "--apply", b, code=4)
        grant = ("project", "grant", "demo", "--harness", "codex")
        a = self.json_command(*grant)["facts"]["plan"]["digest"]
        self.json_command(*grant, "--apply", a)
        scope = ("door", "scope", "review", "--project", "demo", "--harness", "codex",
                 "--role", "reviewer", "--operation", "read")
        a = self.json_command(*scope)["facts"]["plan"]["digest"]
        revoke = ("project", "revoke", "demo", "--harness", "codex")
        b = self.json_command(*revoke)["facts"]["plan"]["digest"]
        self.json_command(*revoke, "--apply", b)
        self.json_command(*scope, "--apply", a, code=4)

    def test_repair_does_not_recreate_missing_completed_output_and_can_roll_back(self):
        arguments, executable_dir = self.install_arguments()
        key = self.json_command(*arguments)["facts"]["plan"]["digest"]
        self.json_command(*arguments, "--apply", key)
        log = self.root / "state/agent-lounge/operations" / f"{key}.log.json"
        interrupted = json.loads(log.read_text())
        interrupted["state"] = "applying"
        log.write_text(json.dumps(interrupted))
        (executable_dir / "lounge").unlink()
        guidance = self.home / "AGENTS.md"
        guidance.write_text("An edit after the interruption")
        repair = ("repair", "--operation", key)
        self.assertFalse(self.json_command(*repair)["facts"]["canResume"])
        self.json_command(*repair, "--apply", key, code=4)
        partial = self.json_command(*repair, "--rollback", "--apply", key, code=5)
        self.assertEqual(partial["facts"]["operation"]["state"], "partial")
        self.assertEqual(guidance.read_text(), "An edit after the interruption")
        guidance.unlink()
        result = self.json_command(*repair, "--rollback", "--apply", key)
        self.assertEqual(result["facts"]["operation"]["state"], "rolled-back")
        self.assertIsNone(self.json_command("status")["facts"]["installation"])

    def test_home_cannot_be_selected_inside_native_state(self):
        native = self.root / "user/.codex"
        native.mkdir(parents=True)
        result = self.lounge("--home", str(native), "doctor", "--json")
        self.assertEqual(result.returncode, 3)
        self.assertIn("Native State", json.loads(result.stdout)["diagnostics"][0])

    def test_project_update_and_worktree_discovery_preserve_original_project(self):
        repo = self.root / "source"
        checkout = self.root / "linked"
        repo.mkdir()
        nested = repo / "subdir"
        nested.mkdir()

        def git(*args):
            result = subprocess.run(["git", "-C", str(repo), *args], env=self.env,
                                    text=True, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        git("init", "--quiet")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "--allow-empty", "-q", "-m", "Initial project")
        git("worktree", "add", "--detach", "-q", str(checkout))
        self.json_command("project", "add", "bad", "--path", str(nested), code=4)
        add = ("project", "add", "linked", "--path", str(checkout), "--category", "worktrees", "--lifecycle", "active")
        plan = self.json_command(*add)["facts"]["plan"]["digest"]
        self.json_command(*add, "--apply", plan)
        update = ("project", "update", "linked", "--category", "maintenance", "--lifecycle", "maintenance")
        plan = self.json_command(*update)["facts"]["plan"]["digest"]
        self.json_command(*update, "--apply", plan)
        observed = self.json_command("project", "show", "linked")["facts"]["project"]
        self.assertEqual(observed["kind"], "worktree")
        self.assertEqual(observed["gitRoot"], str(checkout))
        self.assertEqual(observed["lifecycle"], "maintenance")
        self.assertEqual(observed["category"], "maintenance")
        self.assertTrue((repo / ".git").is_dir())

    def test_remove_refuses_to_leave_a_legacy_native_grant_behind(self):
        repo = self.root / "legacy"
        repo.mkdir()
        directory = self.home / "repos"
        directory.mkdir()
        index = directory / "legacy.md"
        index.write_text(f"# Legacy\n\n## Sample\n\n- 路径：`{repo}`\n")
        manifest = directory / "workspaces.txt"
        approval = self.json_command("project", "remove", "sample")["facts"]["plan"]["digest"]
        manifest.write_text(f"{repo}\n")
        self.json_command("project", "remove", "sample", "--apply", approval, code=4)
        blocked = self.json_command("project", "remove", "sample", code=3)
        self.assertIn("legacy workspace grant", blocked["diagnostics"][0])
        self.assertTrue(index.exists())
        self.assertEqual(manifest.read_text(), f"{repo}\n")

    def test_bookshelf_reads_existing_home_reference_and_observes_edits(self):
        authority = self.home / "docs/guide.md"
        authority.parent.mkdir()
        authority.write_text("Initial shared guidance")
        (self.home / "AGENTS.md").write_text(
            "# Agent Lounge\n\n## Shared Knowledge\n\n- [Shared guide](docs/guide.md)\n"
        )
        self.assertEqual(self.json_command("bookshelf", "list")["facts"]["notes"], ["docs/guide.md"])
        self.assertEqual(self.json_command("bookshelf", "show", "docs/guide.md")["facts"]["content"],
                         "Initial shared guidance")
        authority.write_text("Updated in this Home")
        self.assertEqual(self.json_command("bookshelf", "show", "docs/guide.md")["facts"]["content"],
                         "Updated in this Home")

    def test_bookshelf_reviewed_changes_update_the_one_shared_file(self):
        draft = self.root / "draft.md"
        draft.write_text("# First shared note\n")
        note = self.home / "knowledge" / "team" / "guide.md"
        add = ("bookshelf", "add", "team/guide.md", "--from", str(draft))
        plan = self.json_command(*add)["facts"]["plan"]
        self.assertEqual([step["path"] for step in plan["steps"]], ["knowledge/team/guide.md"])
        self.assertFalse(note.exists())
        self.json_command(*add, "--apply", plan["digest"])
        self.assertEqual(self.json_command("bookshelf", "list")["facts"]["notes"], ["team/guide.md"])

        update = ("bookshelf", "update", "team/guide.md", "--from", str(draft))
        draft.write_text("# Revised shared note\n")
        plan = self.json_command(*update)["facts"]["plan"]
        draft.write_text("Changed after review\n")
        self.json_command(*update, "--apply", plan["digest"], code=4)
        self.assertEqual(note.read_text(), "# First shared note\n")
        plan = self.json_command(*update)["facts"]["plan"]
        self.json_command(*update, "--apply", plan["digest"])
        content = self.json_command("bookshelf", "show", "team/guide.md")["facts"]["content"]
        self.assertEqual(content, draft.read_text())

        remove = ("bookshelf", "remove", "team/guide.md")
        plan = self.json_command(*remove)["facts"]["plan"]
        (self.home / "AGENTS.md").write_text(
            "# Agent Lounge\n\n## Shared Knowledge\n\n- [Guide](knowledge/team/guide.md)\n"
        )
        self.json_command(*remove, "--apply", plan["digest"], code=4)
        self.assertTrue(note.is_file())
        for link in ("[Guide](knowledge/team/guide.md)", "[Guide](./knowledge/team/guide.md#heading)",
                     "[Guide](<./knowledge/team/guide.md#heading> \"Guide\")",
                     "[Guide][team]\n\n[team]: knowledge/team/%67uide.md#heading"):
            with self.subTest(link=link):
                (self.home / "AGENTS.md").write_text(f"# Agent Lounge\n\n## Resources\n\n{link}\n")
                self.json_command(*remove, code=3)
        (self.home / "AGENTS.md").unlink()
        plan = self.json_command(*remove)["facts"]["plan"]
        self.json_command(*remove, "--apply", plan["digest"])
        self.assertEqual(self.json_command("bookshelf", "list")["facts"]["notes"], [])
        self.assertEqual(draft.read_text(), content)

    def test_bookshelf_rejects_native_state_as_draft(self):
        native = self.root / "user/.codex/auth.json"
        native.parent.mkdir(parents=True)
        native.write_text("Private native fixture\n")
        draft = self.root / "draft.md"
        draft.symlink_to(native)
        denied = self.json_command("bookshelf", "add", "private.md", "--from", str(draft), code=3)
        self.assertIn("Native State", denied["diagnostics"][0])
        self.assertFalse((self.root / "state").exists())

    def test_resource_inventory_links_pinned_skills_and_the_pdf_adapter(self):
        facts = self.json_command("maintain", "inventory")["facts"]
        by_name = {resource["id"]: resource for resource in facts["resources"]}
        implement = by_name["matt/implement"]
        self.assertEqual(implement["owner"], "Matt Pocock")
        self.assertRegex(implement["revision"], "^[0-9a-f]{40}$")
        self.assertEqual(by_name["agent-lounge/pdf-text"]["visibility"], "explicit")
        self.assertIn("agent-lounge/pdf-text", by_name["agent-lounge/pi-pdf-text"]["dependencies"])
        self.assertEqual(self.json_command("maintain", "show", "matt/implement")["facts"]["resource"], implement)
        checked = self.json_command("maintain", "check", "matt/implement")["facts"]
        self.assertEqual(checked["localVerification"], "pinned-tree-matches")

    def test_support_targets_distinguish_desktop_cli_and_unverified_models(self):
        facts = self.json_command("maintain", "support")["facts"]
        records = facts["records"]
        pi = {row["operation"]: row for row in records if row["harness"] == "pi"}
        self.assertEqual(facts["platform"]["architecture"], "arm64")
        for preset in ("minimal-coding", "daily-coding", "reviewer", "frontend", "backend",
                       "project-manager", "researcher"):
            self.assertEqual(pi[f"preset/{preset}"]["runtime"], "1.6.0")
        for harness in ("pi", "codex", "claude", "kimi", "antigravity"):
            operations = {row["operation"] for row in records
                          if row["harness"] == harness and row["frontend"] == "cli"}
            self.assertTrue({"preset/daily-coding", "preset/reviewer", "capability/pdf-text",
                             "capability/docx", "capability/xlsx"} <= operations)
        self.assertTrue(all(row["model"] == "unknown" and row["strategy"] == "unverified" for row in records))
        desktop = self.json_command("maintain", "support", "--frontend", "desktop")["facts"]["records"]
        self.assertEqual({(item["harness"], item["runtime"]) for item in desktop}, {("antigravity", "2.35.2")})
        self.assertIn("capability/pdf-text", {item["operation"] for item in desktop})

    def test_performance_targets_keep_measured_estimated_and_unknown_separate(self):
        result = self.json_command("maintain", "performance", "--harness", "pi")
        facts = result["facts"]
        self.assertEqual(facts["policyLimits"]["defaultLowFrequencyToolSchemaBytesDelta"], 0)
        self.assertEqual(facts["policyLimits"]["duplicateSkillNames"], 0)
        profiles = {item["scenario"]: item for item in facts["records"]}
        self.assertEqual(profiles["daily-draft"]["metrics"]["skillSummaries"]["kind"], "measured")
        self.assertEqual(profiles["daily-draft"]["metrics"]["skillSummaries"]["value"], 3)
        self.assertEqual(profiles["daily-draft"]["metrics"]["inputTokens"]["kind"], "unknown")
        self.assertIsNone(profiles["daily-draft"]["metrics"]["inputTokens"]["value"])
        self.assertEqual(profiles["pdf-enabled-fixture"]["metrics"]["operationSteps"]["kind"], "estimated")
        boundary = self.json_command("maintain", "performance", "--frontend", "desktop")["facts"]
        self.assertEqual(boundary["readiness"][0]["state"], "unverified")
        self.assertTrue(all(item["frontend"] == "desktop" for item in boundary["records"]))

    def test_live_inventory_isolates_missing_harnesses(self):
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "python3").symlink_to(sys.executable)
        codex = bin_dir / "codex"
        codex.write_text("#!/bin/sh\nprintf 'codex-cli 0.999.0-custom\\n'\n")
        codex.chmod(0o755)
        self.env["PATH"] = str(bin_dir)
        facts = self.json_command("maintain", "inventory", "--live")["facts"]
        self.assertEqual(facts["runtime"]["pi"]["state"], "missing")
        self.assertEqual(facts["runtime"]["codex"]["version"], "codex-cli 0.999.0-custom")
        self.assertEqual(facts["desktopRuntime"]["frontend"], "desktop")
        self.assertTrue(any(item["id"] == "perfect-pi/minimax-m3.1-flash-preview"
                            for item in facts["resources"]))

    def test_inventory_keeps_native_ownership_and_model_visibility_explicit(self):
        facts = self.json_command("maintain", "inventory")["facts"]
        resources = {item["id"]: item for item in facts["resources"]}
        habits = resources["perfect-pi/minimax-m3.1-flash-preview"]
        self.assertEqual(habits["scope"], {"harness": "pi", "model": "minimax-m3.1-flash-preview"})
        self.assertEqual(habits["visibility"], "unknown")
        self.assertEqual(habits["installedRevision"], "unknown")
        self.assertEqual(habits["classification"], "external-reference")
        self.assertEqual(resources["char/antigravity-desktop-hook"]["scope"]["frontend"], "desktop")
        context = resources["perfect-pi/context-mode-mcp"]
        self.assertEqual(context["revision"], "1.0.169")
        self.assertEqual(resources["perfect-pi/context-mode-extension"]["classification"], "inactive")
        matching = [group for group in facts["compatibilityGroups"] if group["id"] == "perfect-pi/model-habits"]
        self.assertEqual(matching[0]["resources"], ["perfect-pi/model-habits", habits["id"]])
        result = self.json_command("maintain", "check", habits["id"])
        self.assertEqual(result["facts"]["localVerification"], "external-reference")

    @unittest.skipUnless(os.environ.get("LOUNGE_TEST_PI") == "1" and os.environ.get("LOUNGE_TEST_KIMI") == "1",
                         "requires offline Kimi and Pi native processes")
    def test_kimi_changes_shared_authority_and_pi_reads_the_same_note(self):
        root = self.home / "knowledge"
        root.mkdir()
        note = root / "guide.md"
        note.write_text("Original note")
        updated = "Shared instruction from the Kimi task"
        native_kimi = shutil.which("kimi")
        native_pi = shutil.which("pi")
        self.assertIsNotNone(native_kimi)
        self.assertIsNotNone(native_pi)
        Path(self.env["HOME"]).mkdir()

        with HTTPServer(("127.0.0.1", 0), OfflineModel) as server:
            script = f"printf %s {shlex.quote(updated)} > {shlex.quote(str(note))}"
            server.responses = [
                tool_call("write-shared-note", "Bash", cwd=str(self.home), command=script),
                {"content": "Updated the shared authority."},
            ]
            server.requests = []
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                env = {
                    **self.env, "KIMI_CODE_HOME": str(self.root / "kimi"),
                    "KIMI_DISABLE_TELEMETRY": "1", "KIMI_CODE_REGION_MARKER": "off",
                    "KIMI_MODEL_NAME": "lounge-offline", "KIMI_MODEL_API_KEY": "local-fixture-only",
                    "KIMI_MODEL_PROVIDER_TYPE": "openai",
                    "KIMI_MODEL_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                }
                write = subprocess.run(
                    [native_kimi, "-p", "Update the shared guide.", "--output-format", "stream-json"],
                    cwd=self.home, env=env, text=True, capture_output=True, timeout=20,
                )
                self.assertEqual(write.returncode, 0, write.stdout + write.stderr)
                self.assertFalse(server.responses)
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(note.read_text(), updated)
        self.assertEqual(self.json_command("bookshelf", "list")["facts"]["notes"], ["guide.md"])
        self.assertEqual(self.json_command("bookshelf", "show", "guide.md")["facts"]["content"], updated)

        fixture = Path(__file__).parent / "fixtures/pi-offline-pdf.ts"
        read = subprocess.run(
            [native_pi, "--no-session", "--mode", "json", "-p", "--offline", "--no-extensions", "--no-mcp",
             "--no-skills", "--model", "lounge-fixture/offline", "--extension", str(fixture),
             "Read the shared guide from the bookshelf."],
            cwd=self.home, env={**self.env, "PI_CODING_AGENT_DIR": str(self.root / "pi"),
                                "LOUNGE_FIXTURE_READ": str(note), "PI_TELEMETRY": "0"},
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(read.returncode, 0, read.stdout + read.stderr)
        events = [json.loads(line) for line in read.stdout.splitlines() if line.strip()]
        completed = [event for event in events if event.get("type") == "tool_execution_end"]
        self.assertEqual(len(completed), 1)
        self.assertFalse(completed[0]["isError"])
        self.assertIn(updated, json.dumps(completed[0]["result"]))
