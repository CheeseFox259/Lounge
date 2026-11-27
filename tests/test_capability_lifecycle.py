import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from fixture_pdf import make_pdf


CLI = Path(__file__).resolve().parents[1] / "bin/lounge"


class CapabilityLifecycleTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.cli = CLI
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(self.root / "user"),
            "XDG_STATE_HOME": str(self.root / "state"), "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
        }
        self.home = self.root / "home"
        self.home.mkdir()
        self.skill = self.root / "external/SKILL.md"
        self.skill.parent.mkdir()
        self.skill.write_text("---\nname: teamwork\n---\nCheck assumptions first.\n")
        self.definition = self.root / "teamwork.json"
        self.identity = "example/teamwork"
        self.write_definition()

    def write_definition(self, **overrides):
        definition = {
            "schemaVersion": 1, "id": self.identity, "title": "Teamwork", "description": "Review assumptions",
            "owner": "Example upstream", "source": "https://example.com/teamwork", "revision": "v1",
            "defaultExposure": "hidden", "inputs": ["a draft"], "outputs": ["review notes"], "dependencies": [],
            "resources": {"skill": {"root": "external", "path": str(self.skill),
                                    "sha256": hashlib.sha256(self.skill.read_bytes()).hexdigest()}},
            "strategies": [{"harness": "codex", "method": "on-demand-read", "resource": "skill",
                            "command": None, "args": [], "operations": ["read"]}],
        }
        self.definition.write_text(json.dumps({**definition, **overrides}))

    def lounge(self, *args, code=0):
        result = subprocess.run([str(self.cli), "--home", str(self.home), *args, "--json"], cwd=self.root,
                                env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def approve(self, *args):
        plan = self.lounge(*args)["facts"]["plan"]
        return self.lounge(*args, "--apply", plan["digest"])["facts"]

    def test_register_a_fixed_external_resource_without_exposing_it(self):
        args = ("capability", "add", str(self.definition))
        self.assertEqual(self.lounge("capability", "validate", str(self.definition))["facts"]["definition"]["id"],
                         self.identity)
        preview = self.lounge(*args, "--dry-run")["facts"]["plan"]
        self.assertFalse(preview["approvable"])
        self.assertFalse((self.root / "state").exists())
        plan = self.lounge(*args)["facts"]["plan"]
        self.assertEqual(self.lounge("capability", "search", "teamwork")["facts"]["capabilities"], [])
        self.skill.write_text("A different upstream revision")
        self.lounge(*args, "--apply", plan["digest"], code=4)
        self.write_definition(revision="v2")
        self.approve(*args)
        found = self.lounge("capability", "show", "teamwork")["facts"]["capability"]
        self.assertEqual(found["owner"], "Example upstream")
        self.assertEqual(found["defaultExposure"], "hidden")
        self.assertEqual(found["revision"], "v2")
        observed = self.lounge("status", "--capability", "teamwork")["facts"]["capability"]
        self.assertEqual(observed["registration"], "home")
        self.assertEqual(observed["installation"], "absent")
        self.assertEqual(observed["visibility"], "unknown")
        self.assertEqual(observed["activation"], "unknown")
        self.assertEqual(observed["invocation"], "unknown")
        self.assertEqual(self.skill.read_text(), "A different upstream revision")

    def task(self, harness="codex", role="daily-coding", operations=("read",)):
        project = self.root / "project"
        project.mkdir()
        self.approve("project", "add", "example", "--path", str(project), "--category", "applications")
        permission_args = tuple(flag for operation in operations for flag in ("--operation", operation))
        self.approve("project", "grant", "example", "--harness", harness, *permission_args)
        self.approve("door", "scope", "example-task", "--project", "example", "--harness", harness,
                     "--role", role, *permission_args)
        return project

    def test_install_acquire_release_and_remove_registered_skill(self):
        self.approve("capability", "add", str(self.definition))
        use = ("capability", "use", self.identity, "--harness", "codex", "--task", "example-task")
        self.lounge(*use, code=3)
        self.approve("capability", "install", self.identity)
        self.lounge(*use, code=3)
        project = self.task()
        draft = self.lounge(*use)["facts"]["plan"]
        self.approve("project", "revoke", "example", "--harness", "codex")
        self.lounge(*use, "--apply", draft["digest"], code=4)
        self.approve("project", "grant", "example", "--harness", "codex")
        self.approve("door", "scope", "example-task", "--project", "example", "--harness", "codex",
                     "--role", "daily-coding", "--operation", "read")
        acquisition = self.approve(*use)["acquisition"]
        self.assertEqual(acquisition["method"], "on-demand-read")
        self.assertEqual(acquisition["resource"], str(self.skill))
        self.assertEqual(acquisition["projectPath"], str(project))
        self.assertIsNone(acquisition["argv"])
        status = ("status", "--capability", self.identity, "--harness", "codex", "--task", "example-task")
        state = self.lounge(*status)["facts"]["capability"]
        self.assertEqual(state["installation"], "prepared")
        self.assertEqual(state["acquisition"], "recorded")
        self.assertEqual(state["activation"], "unknown")
        self.lounge("capability", "remove", self.identity, code=3)
        release = ("capability", "release", self.identity, "--harness", "codex", "--task", "example-task")
        self.approve(*release)
        self.assertEqual(self.lounge(*status)["facts"]["capability"]["acquisition"], "absent")
        self.approve("capability", "remove", self.identity)
        self.assertEqual(self.lounge("capability", "search", "teamwork")["facts"]["capabilities"], [])
        self.assertTrue(self.skill.is_file())

    def test_pdf_native_handoff_binds_project_file_without_shell(self):
        project = self.task(harness="antigravity", role="reviewer")
        sample = project / "sample.pdf"
        sample.write_bytes(b"PDF first approved content")
        link = project / "escape.pdf"
        link.symlink_to(self.skill)
        self.approve("capability", "install", "pdf-text")
        args = ("capability", "use", "pdf-text", "--harness", "antigravity", "--task", "example-task")
        self.lounge(*args, "--input", "../outside.pdf", code=4)
        self.lounge(*args, "--input", str(sample), code=4)
        self.lounge(*args, "--input", "escape.pdf", code=4)
        self.lounge(*args, "--input", "missing.pdf", code=3)
        args += ("--input", "sample.pdf")
        plan = self.lounge(*args)["facts"]["plan"]
        sample.write_bytes(b"PDF replaced after review")
        self.lounge(*args, "--apply", plan["digest"], code=4)
        acquisition = self.approve(*args)["acquisition"]
        self.assertEqual(acquisition["method"], "native")
        self.assertEqual(acquisition["inputs"], ["sample.pdf"])
        self.assertEqual(acquisition["operations"], ["read"])
        self.assertIsNone(acquisition["argv"])

    def test_executable_handoff_requires_separate_script_opt_in_and_shell_scope(self):
        binaries = self.root / "bin"
        binaries.mkdir()
        self.env["PATH"] = f"{binaries}:{self.env['PATH']}"
        for name in ("selected-node", "pdftotext"):
            path = binaries / name
            path.write_text("#!/bin/sh\nexit 42\n")
            path.chmod(0o700)
        executable = binaries / "node"
        executable.symlink_to("selected-node")
        project = self.task(operations=("read", "shell"))
        (project / "sample.pdf").write_bytes(b"PDF selected content")
        self.approve("capability", "install", "pdf-text")
        args = ("capability", "use", "pdf-text", "--harness", "codex", "--task", "example-task", "--input", "sample.pdf")
        blocked = self.lounge(*args, code=3)
        self.assertIn("--allow-script", blocked["diagnostics"][0])
        reviewed = self.lounge(*args, "--allow-script")["facts"]
        self.lounge(*args, "--apply", reviewed["plan"]["digest"], code=4)
        (binaries / "selected-node").write_text("#!/bin/sh\nexit 43\n")
        self.lounge(*args, "--allow-script", "--apply", reviewed["plan"]["digest"], code=4)
        self.approve("door", "scope", "example-task", "--project", "example", "--harness", "codex",
                     "--role", "reviewer", "--operation", "read", "--operation", "shell")
        self.lounge(*args, "--allow-script", code=3)
        self.approve("door", "scope", "example-task", "--project", "example", "--harness", "codex",
                     "--role", "daily-coding", "--operation", "read", "--operation", "shell")
        acquisition = self.approve(*args, "--allow-script")["acquisition"]
        self.assertEqual(acquisition["argv"][0], str(self.cli))
        self.assertIn("invoke", acquisition["argv"])
        self.assertTrue(acquisition["scriptAuthorized"])
        self.assertEqual(acquisition["nativeState"], "unknown")

    def test_managed_pdf_invokes_only_the_approved_input_until_released(self):
        if not all(shutil.which(name) for name in ("node", "pdftotext")):
            self.skipTest("requires PDF extraction dependencies")
        project = self.task(operations=("read", "shell"))
        sample = project / "sample.pdf"
        make_pdf(sample, "Approved PDF marker")
        make_pdf(project / "other.pdf", "Unapproved PDF marker")
        self.approve("capability", "install", "pdf-text")
        scope = ("--harness", "codex", "--task", "example-task")
        args = ("capability", "use", "pdf-text", *scope, "--allow-script")
        self.lounge(*args, code=2)
        self.lounge(*args, "--input", "sample.pdf", "--input", "other.pdf", code=2)
        argv = self.approve(*args, "--input", "sample.pdf")["acquisition"]["argv"]

        def invoke(*extra, code=0):
            result = subprocess.run([*argv, *extra], cwd=project, env=self.env, capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, code, result.stdout + result.stderr)
            return json.loads(result.stdout)

        self.assertIn("Approved PDF marker", invoke()["facts"]["document"]["text"])
        invoke("--input", "other.pdf", code=2)
        first = sample.read_bytes()
        make_pdf(sample, "Drifted PDF content")
        invoke(code=4)
        sample.unlink()
        sample.symlink_to(project / "other.pdf")
        invoke(code=4)
        sample.unlink()
        sample.write_bytes(first)
        self.approve("capability", "release", "pdf-text", *scope)
        invoke(code=3)

    def test_external_script_handoff_pins_the_script_and_requires_shell_and_explicit_opt_in(self):
        marker = self.root / "external-script-started"
        self.skill.write_text('printf "%s\\n" "$1"\n')
        route = {"harness": "codex", "method": "on-demand-read", "resource": "skill", "command": "sh",
                 "args": ["{resource}", str(marker)], "operations": ["read", "shell"]}
        self.write_definition(strategies=[{**route, "args": ["-c", "{resource}"]}])
        self.lounge("capability", "validate", str(self.definition), code=4)
        self.write_definition(strategies=[{**route, "operations": ["read", "shell", "write"]}])
        self.lounge("capability", "validate", str(self.definition), code=4)
        self.write_definition(strategies=[route])
        self.lounge("capability", "validate", str(self.definition))
        self.approve("capability", "add", str(self.definition))
        self.approve("capability", "install", self.identity)
        project = self.task()
        use = ("capability", "use", self.identity, "--task", "example-task", "--harness", "codex")
        self.lounge(*use, "--allow-script", code=3)
        self.approve("project", "grant", "example", "--harness", "codex", "--operation", "read", "--operation", "shell")
        self.approve("door", "scope", "example-task", "--project", "example", "--harness", "codex",
                     "--role", "daily-coding", "--operation", "read", "--operation", "shell")
        self.lounge(*use, code=3)
        self.lounge(*use, "--allow-script", "--output", "unapproved.out", code=3)
        plan = self.lounge(*use, "--allow-script")["facts"]["plan"]
        original = self.skill.read_bytes()
        self.skill.write_text(f'touch "{marker}"\n')
        self.lounge(*use, "--allow-script", "--apply", plan["digest"], code=4)
        self.assertFalse(marker.exists())
        self.skill.write_bytes(original)
        acquired = self.approve(*use, "--allow-script")["acquisition"]
        self.assertEqual(acquired["executionPolicy"], "manual-external")
        self.assertEqual(acquired["argv"][1:], [str(self.skill), str(marker)])
        manual = subprocess.run(acquired["argv"], cwd=project, env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual((manual.returncode, manual.stdout.strip()), (0, str(marker)))
        self.approve("capability", "release", self.identity, "--task", "example-task", "--harness", "codex")
        self.assertFalse(marker.exists())
        self.assertEqual(list(project.iterdir()), [])

    def test_managed_docx_invocation_binds_operation_paths_and_current_approval(self):
        try:
            from docx import Document
        except ImportError:
            self.skipTest("requires python-docx")
        if not shutil.which("python3") or subprocess.run(
            ["python3", "-I", "-B", "-c", "from docx.document import Document; assert Document.iter_inner_content"],
            capture_output=True,
        ).returncode:
            self.skipTest(f"requires python-docx in the selected python3 (tests use {sys.executable})")
        project = self.task(operations=("read", "write", "shell"))
        original = project / "report.docx"
        unrelated = project / "unapproved.docx"
        document = Document()
        document.add_paragraph("Approved body")
        document.save(original)
        original_bytes = original.read_bytes()
        Document().save(unrelated)
        self.approve("capability", "install", "docx")
        use = ("capability", "use", "docx", "--harness", "codex", "--task", "example-task", "--allow-script")
        self.lounge(*use, code=2)
        self.lounge(*use, "--input", original.name, "--input", unrelated.name, code=2)
        acquisition = self.approve(*use, "--input", original.name)["acquisition"]
        self.assertNotIn("adapterArgv", acquisition)
        read = acquisition["argv"]
        self.assertIn("invoke", read)

        def invoke(argv, *args, code=0):
            result = subprocess.run([*argv, *args], cwd=project, env=self.env, text=True,
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, code, result.stdout + result.stderr)
            return json.loads(result.stdout)

        self.assertEqual(invoke(read)["facts"]["document"]["blocks"], [{"paragraph": "Approved body"}])
        invoke(read, "--input", unrelated.name, code=2)
        invoke(read, "--output", "unapproved-output.docx", "--text", "Unsafe write", code=2)
        invoke(read, "--operation", "write", "--text", "Unsafe write", code=3)
        original.write_bytes(unrelated.read_bytes())
        invoke(read, code=4)
        original.write_bytes(original_bytes)
        release = ("capability", "release", "docx", "--harness", "codex", "--task", "example-task")
        self.approve(*release)
        invoke(read, code=3)
        write = self.approve(*use, "--input", original.name, "--output", "approved.docx")["acquisition"]["argv"]
        self.assertNotEqual(read, write)
        invoke(write, "--output", "unapproved-output.docx", "--text", "Unsafe write", code=2)
        self.assertEqual(invoke(write, "--text", "Approved addition")["facts"]["document"], {"output": "approved.docx"})
        edited = Document(project / "approved.docx")
        self.assertEqual([paragraph.text for paragraph in edited.paragraphs], ["Approved body", "Approved addition"])
        self.assertEqual(original.read_bytes(), original_bytes)
        self.assertFalse((project / "unapproved-output.docx").exists())
        (project / "approved.docx").unlink()
        self.approve("project", "revoke", "example", "--harness", "codex")
        invoke(write, "--text", "Unsafe write", code=3)
        self.assertFalse((project / "approved.docx").exists())

    def test_update_and_repair_use_exact_references_and_keep_external_owner(self):
        self.approve("capability", "add", str(self.definition))
        self.approve("capability", "install", self.identity)
        self.skill.write_text("A fixed upstream v2")
        self.lounge("capability", "repair", self.identity, code=4)
        self.write_definition(revision="v2")
        self.approve("capability", "update", self.identity, "--from", str(self.definition))
        repaired = self.lounge("capability", "repair", self.identity)["facts"]["plan"]
        self.assertEqual(repaired["steps"], [])
        self.assertEqual(self.lounge("capability", "show", self.identity)["facts"]["capability"]["revision"], "v2")
        self.assertEqual(self.skill.read_text(), "A fixed upstream v2")

    def test_missing_dependencies_and_duplicate_names_block_preparation(self):
        self.write_definition(dependencies=["command:unavailable-agent-lounge-test-1850"])
        self.approve("capability", "add", str(self.definition))
        blocked = self.lounge("capability", "install", self.identity, code=3)
        self.assertIn("unavailable-agent-lounge-test-1850", blocked["diagnostics"][0])
        self.identity = "another/Teamwork"
        self.write_definition()
        self.lounge("capability", "add", str(self.definition), code=4)

    def test_output_requires_write_scope_an_existing_parent_and_a_new_file(self):
        product = self.root / "isolated-product"
        shutil.copytree(CLI.parents[1] / "lounge", product / "lounge")
        (product / "tools").mkdir()
        for name in ("skill_resources.py", "presets.py", "preset_bindings.py", "preset_share.py"):
            shutil.copy2(CLI.parents[1] / "tools" / name, product / "tools")
        self.cli = product / "bin/lounge"
        self.cli.parent.mkdir()
        shutil.copy2(CLI, self.cli)
        entry = product / "capabilities/writer"
        entry.mkdir(parents=True)
        script = entry / "write.py"
        script.write_text("raise SystemExit('this fixture must never execute')\n")
        definition = json.loads(self.definition.read_text())
        definition.update(id="agent-lounge/writer", owner="Agent Lounge", resources={
            "script": {"root": "product", "path": "capabilities/writer/write.py",
                       "sha256": hashlib.sha256(script.read_bytes()).hexdigest()},
        }, strategies=[{"harness": "codex", "method": "on-demand-read", "resource": "script",
                       "command": "python3", "args": ["{resource}"], "operations": ["read", "write", "shell"]}])
        (entry / "capability.json").write_text(json.dumps(definition))
        project = self.task(operations=("read", "write", "shell"))
        self.approve("capability", "install", "writer")
        base = ("capability", "use", "writer", "--harness", "codex", "--task", "example-task", "--allow-script")
        self.lounge(*base, code=3)
        self.lounge(*base, "--output", "../out.docx", code=4)
        self.lounge(*base, "--output", "missing/out.docx", code=3)
        output = project / "out.docx"
        output.symlink_to(self.root / "not-created.docx")
        self.lounge(*base, "--output", output.name, code=4)
        output.unlink()
        args = (*base, "--output", output.name)
        plan = self.lounge(*args)["facts"]["plan"]
        output.write_text("An independently created output")
        self.lounge(*args, "--apply", plan["digest"], code=4)
        self.lounge(*args, code=4)
        self.assertEqual(output.read_text(), "An independently created output")
        output.unlink()
        acquisition = self.approve(*args)["acquisition"]
        self.assertEqual(acquisition["outputs"], [output.name])
        self.assertFalse(output.exists())
