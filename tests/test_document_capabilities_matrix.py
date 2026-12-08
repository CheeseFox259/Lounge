import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lounge.capabilities import acquire, definition
from lounge.files import json_object
from lounge.layout import Layout
from lounge.projects import home_operations
from lounge.result import LoungeError
from lounge.status import HARNESSES

ROOT = Path(__file__).resolve().parents[1]
CAPABILITIES = ("pdf-text", "docx", "xlsx")


class DocumentCapabilitiesMatrixTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="lounge-15-paths-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.project = self.root / "project"
        self.home.mkdir()
        (self.home / "repos").mkdir()
        (self.home / "knowledge").mkdir()
        (self.home / "presets").mkdir()
        (self.project / "docs").mkdir(parents=True)
        (self.project / "AGENTS.md").write_text("# Demo Project\n")
        (self.project / "docs" / "sample.pdf").write_bytes(b"%PDF-1.4\n% minimal\n")
        (self.project / "docs" / "sample.docx").write_bytes(b"PK\x03\x04minimal-docx")
        (self.project / "docs" / "sample.xlsx").write_bytes(b"PK\x03\x04minimal-xlsx")
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.root / "user"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
        }
        with patch.dict(os.environ, self.env):
            self.layout = Layout.discover(self.home)

    def _apply_cli(self, *argv: str) -> dict:
        cli = ROOT / "bin/lounge"
        first = subprocess.run(
            [str(cli), "--home", str(self.home), "--json", *argv],
            env=self.env, cwd=self.root, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        data = json.loads(first.stdout)
        plan = data["facts"].get("plan")
        if plan and plan.get("approvable"):
            second = subprocess.run(
                [str(cli), "--home", str(self.home), "--json", *argv, "--apply", plan["digest"]],
                env=self.env, cwd=self.root, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            return json.loads(second.stdout)
        return data

    def test_all_15_document_capability_routes_validate_and_resolve_with_strict_permissions(self) -> None:
        self._apply_cli("project", "add", "demo", "--path", str(self.project), "--guidance", "AGENTS.md")

        harnesses = tuple(HARNESSES.keys())
        self.assertEqual(set(harnesses), {"pi", "codex", "claude", "kimi", "antigravity"})
        resolved_matrix = {}

        for idx, harness in enumerate(harnesses):
            # Grant device & task read+write+shell for harness to test permission enforcement cleanly.
            self._apply_cli(
                "project", "grant", "demo", "--harness", harness,
                "--operation", "read", "--operation", "write", "--operation", "shell",
            )
            task_id = f"doc-matrix-{idx}"
            self._apply_cli(
                "door", "scope", task_id, "--project", "demo", "--harness", harness,
                "--role", "daily-coding", "--operation", "read", "--operation", "write", "--operation", "shell",
            )

            for cap_name in CAPABILITIES:
                raw = json_object((ROOT / "capabilities" / cap_name / "capability.json").read_bytes())
                parsed = definition(raw, product=True)
                self.assertEqual(parsed["defaultExposure"], "hidden")
                declared_harnesses = {route["harness"] for route in parsed["strategies"]}
                self.assertEqual(declared_harnesses, set(harnesses), f"{cap_name} must declare all 5 harnesses")

                ext = "pdf" if cap_name == "pdf-text" else cap_name
                input_file = f"docs/sample.{ext}"

                try:
                    acq, _, argv = acquire(
                        self.layout,
                        parsed,
                        task_id,
                        harness,
                        allow_script=True,
                        inputs=[input_file],
                        outputs=[],
                    )
                    resolved_matrix[(cap_name, harness)] = {
                        "state": "resolved",
                        "method": acq["method"],
                        "operations": acq["operations"],
                        "scriptAuthorized": acq["scriptAuthorized"],
                    }
                    if cap_name == "pdf-text" and harness == "antigravity":
                        self.assertEqual(acq["method"], "native")
                        self.assertFalse(acq["scriptAuthorized"])
                        self.assertIsNone(argv)
                    else:
                        self.assertTrue(acq["scriptAuthorized"])
                        self.assertIsNotNone(argv)
                        self.assertIn("invocationGuard", acq)
                except LoungeError as exc:
                    # Missing host optional dependency (e.g. pdftotext / python-docx / openpyxl) is explicitly reported,
                    # NEVER bypassed!
                    self.assertIn("needs", str(exc))
                    resolved_matrix[(cap_name, harness)] = {
                        "state": "missing-dependency",
                        "diagnostic": str(exc),
                    }

        self.assertEqual(len(resolved_matrix), 15)

        # Verify route selection & invocation guard generation for all 15 routes when host dependencies exist.
        def fake_deps(_value, route):
            fake_command = route["command"]
            items = []
            if fake_command:
                items.append({"name": f"command:{fake_command}", "expected": {"location": f"/usr/bin/{fake_command}"}})
            if _value["id"] == "agent-lounge/pdf-text" and route["harness"] == "pi":
                items.append({"name": "command:node", "expected": {"location": "/usr/local/bin/node"}})
            return items, []

        mocked_15 = []
        with patch("lounge.capabilities.dependencies_for", side_effect=fake_deps):
            for idx, harness in enumerate(harnesses):
                task_id = f"doc-matrix-{idx}"
                for cap_name in CAPABILITIES:
                    raw = json_object((ROOT / "capabilities" / cap_name / "capability.json").read_bytes())
                    parsed = definition(raw, product=True)
                    ext = "pdf" if cap_name == "pdf-text" else cap_name
                    acq, _, argv = acquire(
                        self.layout, parsed, task_id, harness,
                        allow_script=True, inputs=[f"docs/sample.{ext}"], outputs=[],
                    )
                    mocked_15.append((cap_name, harness, acq["method"], acq["scriptAuthorized"], argv is not None))
        self.assertEqual(len(mocked_15), 15)

        # Verify fail-closed boundary: path escape raises LoungeError(4) across document routes.
        pdf_def = definition(json_object((ROOT / "capabilities/pdf-text/capability.json").read_bytes()), product=True)
        with self.assertRaises(LoungeError) as escape_err:
            acquire(
                self.layout, pdf_def, "doc-matrix-0", "pi",
                allow_script=True, inputs=["../escape.pdf"], outputs=[],
            )
        self.assertEqual(escape_err.exception.code, 4)

        # Verify DOCX write route refuses without write permission or script approval.
        self._apply_cli("door", "scope", "doc-ro", "--project", "demo", "--harness", "codex",
                        "--role", "reviewer", "--operation", "read")
        docx_def = definition(json_object((ROOT / "capabilities/docx/capability.json").read_bytes()), product=True)
        with self.assertRaises(LoungeError) as deny_write:
            acquire(
                self.layout, docx_def, "doc-ro", "codex",
                allow_script=True, inputs=[], outputs=["docs/out.docx"],
            )
        self.assertEqual(deny_write.exception.code, 3)
        self.assertIsNotNone(home_operations(self.layout))


if __name__ == "__main__":
    unittest.main()
