import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
import venv
import zipfile

try:
    from docx import Document
except ImportError:
    Document = None


ROOT = Path(__file__).resolve().parents[1]
ADAPTER = ROOT / "capabilities/docx/document.py"


@unittest.skipUnless(Document, "requires the optional python-docx dependency")
class DocxCapabilityTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.original = self.project / "original.docx"
        document = Document()
        document.add_heading("Approved report", level=1)
        document.add_table(rows=1, cols=1).cell(0, 0).text = "Existing table"
        document.save(self.original)
        self.content = self.original.read_bytes()

    def run_adapter(self, *args, success=True):
        result = subprocess.run([sys.executable, "-I", "-B", str(ADAPTER), *args], cwd=self.project,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        self.assertEqual(self.original.read_bytes(), self.content)
        return result

    def test_read_and_append_to_a_new_docx(self):
        result = self.run_adapter("--input", self.original.name)
        self.assertEqual(json.loads(result.stdout), {"blocks": [
            {"paragraph": "Approved report"}, {"table": [["Existing table"]]},
        ]})
        output = self.project / "edited report.docx"
        self.run_adapter("--input", self.original.name, "--output", output.name, "--text", "Follow-up approved.")
        with zipfile.ZipFile(output) as package:
            self.assertIsNone(package.testzip())
        edited = Document(output)
        self.assertEqual([paragraph.text for paragraph in edited.paragraphs], ["Approved report", "Follow-up approved."])
        self.assertEqual(edited.tables[0].cell(0, 0).text, "Existing table")

    def test_generate_a_docx_with_approved_paragraphs(self):
        output = self.project / "draft.docx"
        result = self.run_adapter("--output", output.name, "--text", "草稿", "--text", "Second paragraph.")
        self.assertEqual(json.loads(result.stdout), {"output": output.name})
        with zipfile.ZipFile(output) as package:
            self.assertIsNone(package.testzip())
        self.assertEqual([paragraph.text for paragraph in Document(output).paragraphs], ["草稿", "Second paragraph."])

    def test_reject_bad_paths_and_preserve_existing_files(self):
        outside = self.root / "outside.docx"
        outside.write_bytes(self.content)
        (self.project / "external.docx").symlink_to(outside)
        (self.project / "folder").symlink_to(self.root, target_is_directory=True)
        existing = self.project / "existing.docx"
        existing.write_text("Independent output")
        corrupt = self.project / "corrupt.docx"
        corrupt.write_text("Damaged package")
        fifo = self.project / "named-pipe.docx"
        os.mkfifo(fifo)
        for name in (str(outside), "../outside.docx", "external.docx", "folder/outside.docx", fifo.name, corrupt.name):
            with self.subTest(input=name):
                self.run_adapter("--input", name, "--output", "new.docx", "--text", "Should never appear", success=False)
        for name in (str(outside), "../outside.docx", "external.docx", "folder/new.docx", existing.name, self.original.name):
            with self.subTest(output=name):
                self.run_adapter("--input", self.original.name, "--output", name, "--text", "Should never appear", success=False)
        self.assertEqual(outside.read_bytes(), self.content)
        self.assertEqual(existing.read_text(), "Independent output")
        self.assertEqual(corrupt.read_text(), "Damaged package")
        self.assertFalse((self.root / "new.docx").exists())
        self.assertFalse((self.project / "new.docx").exists())
        self.assertEqual(list(self.project.glob(".lounge-docx-*.tmp")), [])

    def test_reject_corrupt_member_even_if_the_document_does_not_reference_it(self):
        corrupt = self.project / "corrupt-member.docx"
        corrupt.write_bytes(self.content)
        with zipfile.ZipFile(corrupt, "a") as package:
            package.writestr("unreferenced.txt", "Unique unreferenced content")
        content = corrupt.read_bytes().replace(b"Unique unreferenced content", b"Broken unreferenced content")
        corrupt.write_bytes(content)
        self.run_adapter("--input", corrupt.name, "--output", "new.docx", "--text", "Draft", success=False)
        self.assertEqual(corrupt.read_bytes(), content)
        self.assertFalse((self.project / "new.docx").exists())


class DocxDependencyTest(unittest.TestCase):
    def test_missing_library_reports_explicit_remediation_and_leaves_no_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            venv.EnvBuilder(with_pip=False).create(root / "isolated-python")
            python = root / "isolated-python/bin/python3"
            result = subprocess.run([str(python), "-I", "-B", str(ADAPTER), "--output", "new.docx", "--text", "Draft"],
                                    cwd=root, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
            self.assertIn("python-docx", result.stderr)
            self.assertIn("prepared environment", result.stderr)
            self.assertFalse((root / "new.docx").exists())


if __name__ == "__main__":
    unittest.main()
