import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

from fixture_xlsx import write_workbook


ADAPTER = Path(__file__).resolve().parents[1] / "capabilities/xlsx/read.py"
LOUNGE = ADAPTER.parents[2] / "bin/lounge"
WITH_OPENPYXL = importlib.util.find_spec("openpyxl") is not None


class XlsxAdapterTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.book = self.project / "harbor.xlsx"
        write_workbook(self.book)

    def query(self, *args, python_options=("-I", "-B")):
        return subprocess.run([sys.executable, *python_options, str(ADAPTER), *args], cwd=self.project,
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"}, capture_output=True,
                              text=True, timeout=20)

    def result(self, *args):
        result = self.query(self.book.name, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def rejects(self, *args, message, python_options=("-I", "-B")):
        result = self.query(*args, python_options=python_options)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn(message, result.stderr)

    @unittest.skipUnless(WITH_OPENPYXL, "openpyxl is an optional runtime dependency")
    def test_lists_workbook_sheets_and_reads_a_named_range(self):
        metadata = self.result()
        self.assertEqual(metadata["workbook"], "harbor.xlsx")
        self.assertEqual(metadata["engine"]["name"], "openpyxl")
        self.assertEqual(metadata["worksheets"], [
            {"name": "North", "state": "visible", "declaredRange": "A1:C6"},
            {"name": "Notes", "state": "hidden", "declaredRange": "A1:A2"},
        ])
        self.assertNotIn("selection", metadata)
        notes = self.result("--sheet", "Notes", "--range", "$A$1:A2")["selection"]
        self.assertEqual(notes, {"sheet": "Notes", "range": "A1:A2", "cells": [
            {"cell": "A1", "type": "text", "value": "Harbor Ledger Azul"},
            {"cell": "A2", "type": "number", "value": 41},
        ]})

    @unittest.skipUnless(WITH_OPENPYXL, "openpyxl is an optional runtime dependency")
    def test_audits_numeric_literals_without_reusing_formula_caches(self):
        calculation = self.result("--sheet", "North", "--range", "B2:B7", "--sum")
        self.assertEqual(calculation["selection"]["cells"], [
            {"cell": "B2", "type": "number", "value": 12.4},
            {"cell": "B3", "type": "number", "value": 7.6},
            {"cell": "B4", "type": "blank", "value": None},
            {"cell": "B5", "type": "formula", "formula": "=SUM(B2:B3)", "cachedType": "number", "cachedValue": 99},
            {"cell": "B6", "type": "formula", "formula": "=Notes!A2+1", "cachedType": "blank", "cachedValue": None},
            {"cell": "B7", "type": "blank", "value": None},
        ])
        self.assertEqual(calculation["analysis"], {
            "operation": "sum-numeric-literals", "sum": "20.0",
            "operands": [{"cell": "B2", "value": "12.4"}, {"cell": "B3", "value": "7.6"}],
            "excluded": [{"cell": "B4", "type": "blank"}, {"cell": "B5", "type": "formula"},
                         {"cell": "B6", "type": "formula"}, {"cell": "B7", "type": "blank"}],
        })

    @unittest.skipUnless(WITH_OPENPYXL, "openpyxl is an optional runtime dependency")
    def test_reports_date_system_and_preserves_cell_types(self):
        for epoch, expected_date in (("1900", "2026-01-02T00:00:00"), ("1904", "2030-01-03T00:00:00")):
            with self.subTest(epoch=epoch):
                write_workbook(self.book, date_system=str(int(epoch == "1904")))
                result = self.result("--sheet", "North", "--range", "C2:C5", "--sum")
                self.assertEqual(result["dateSystem"], epoch)
                self.assertEqual(result["selection"]["cells"], [
                    {"cell": "C2", "type": "datetime", "value": expected_date},
                    {"cell": "C3", "type": "error", "value": "#DIV/0!"},
                    {"cell": "C4", "type": "boolean", "value": True},
                    {"cell": "C5", "type": "text", "value": "0042"},
                ])
                self.assertEqual(result["analysis"]["sum"], "0")
                self.assertEqual(result["analysis"]["operands"], [])

    def test_refuses_absolute_paths_traversal_symlinks_and_special_files(self):
        outside = self.root / "outside.xlsx"
        data = self.book.read_bytes()
        outside.write_bytes(data)
        (self.project / "file-link.xlsx").symlink_to(outside)
        (self.project / "directory-link").symlink_to(self.root, target_is_directory=True)
        os.mkfifo(self.project / "pipe.xlsx")
        for name in (str(outside), "../outside.xlsx", "file-link.xlsx", "directory-link/outside.xlsx", "pipe.xlsx"):
            with self.subTest(path=name):
                self.rejects(name, message="Cannot read XLSX")
        self.assertEqual(outside.read_bytes(), data)

    def test_reports_a_missing_dependency_without_opening_or_installing_it(self):
        self.rejects(self.book.name, message="Required XLSX runtime dependency is missing: openpyxl.",
                     python_options=("-I", "-S", "-B"))
        self.assertEqual(list(self.project.iterdir()), [self.book])

    @unittest.skipUnless(WITH_OPENPYXL, "openpyxl is an optional runtime dependency")
    def test_rejects_malformed_workbooks_and_xml_document_types_without_output(self):
        self.book.write_bytes(b"not an XLSX file")
        self.rejects(self.book.name, message="Cannot read XLSX")
        write_workbook(self.book)
        with ZipFile(self.book, "a", ZIP_DEFLATED) as archive:
            archive.writestr("unused-extra-part", '<?xml version="1.0"?><!DOCTYPE root><root/>'.encode("utf-16"))
        self.rejects(self.book.name, message="unsupported XML document type")

    @unittest.skipUnless(WITH_OPENPYXL, "openpyxl is an optional runtime dependency")
    def test_rejects_unbounded_ranges_and_unknown_sheets(self):
        for selection in ("A:C", "A2:A1", "A0", "XFE1", "A1:A1001"):
            with self.subTest(selection=selection):
                self.rejects(self.book.name, "--sheet", "North", "--range", selection, message="Cannot read XLSX")
        self.rejects(self.book.name, "--sheet", "Other", "--range", "A1", message="Worksheet not found")

    @unittest.skipUnless(WITH_OPENPYXL, "openpyxl is an optional runtime dependency")
    def test_toolbox_acquires_a_read_only_route_then_releases_it(self):
        home = self.root / "home"
        home.mkdir()
        environment = {"HOME": str(self.root / "user"), "XDG_STATE_HOME": str(self.root / "state"),
                       "XDG_DATA_HOME": str(self.root / "data"), "XDG_CACHE_HOME": str(self.root / "cache"),
                       "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]}

        def lounge(*command, code=0):
            result = subprocess.run([str(LOUNGE), "--home", str(home), *command, "--json"], cwd=self.project,
                                    env=environment, capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, code, result.stdout + result.stderr)
            return json.loads(result.stdout)

        def approve(*command):
            plan = lounge(*command)["facts"]["plan"]
            return lounge(*command, "--apply", plan["digest"])["facts"]

        definition = lounge("capability", "show", "xlsx")["facts"]["capability"]
        self.assertEqual(definition["defaultExposure"], "hidden")
        self.assertEqual({route["harness"] for route in definition["strategies"]},
                         {"pi", "codex", "claude", "kimi", "antigravity"})
        approve("project", "add", "harbor", "--path", str(self.project.resolve()), "--category", "applications")
        ops = ("--operation", "read", "--operation", "shell")
        approve("project", "grant", "harbor", "--harness", "codex", *ops)
        approve("door", "scope", "harbor-analysis", "--project", "harbor", "--harness", "codex",
                "--role", "daily-coding", *ops)
        approve("capability", "install", "xlsx")
        args = ("capability", "use", "xlsx", "--harness", "codex", "--task", "harbor-analysis",
                "--input", self.book.name)
        self.assertIn("--allow-script", lounge(*args, code=3)["diagnostics"][0])
        self.assertIn("no write route", lounge(*args, "--allow-script", "--output", "report.json", code=3)["diagnostics"][0])
        acquire = approve(*args, "--allow-script")["acquisition"]
        self.assertEqual(acquire["inputs"], [self.book.name])
        self.assertEqual(acquire["operations"], ["read", "shell"])
        self.assertIn("invoke", acquire["argv"])

        def invoke(*params, code=0):
            report = subprocess.run([*acquire["argv"], *params], cwd=acquire["projectPath"], env=environment,
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(report.returncode, code, report.stdout + report.stderr)
            return json.loads(report.stdout)

        self.assertEqual(invoke("--sheet", "North", "--range", "B2:B3", "--sum")["facts"]["document"]["analysis"]["sum"], "20.0")
        other_book = self.project / "unapproved.xlsx"
        other_book.write_bytes(self.book.read_bytes())
        invoke(str(other_book), code=2)
        invoke("--operation", "write", code=3)
        invoke("--text", "unapproved", code=2)
        other_book.unlink()
        self.book.write_bytes(b"changed after approval")
        invoke(code=4)
        approve("capability", "release", "xlsx", "--harness", "codex", "--task", "harbor-analysis")
        invoke(code=3)
        status = lounge("status", "--capability", "xlsx", "--harness", "codex", "--task", "harbor-analysis")["facts"]
        self.assertEqual(status["capability"]["acquisition"], "absent")
        self.assertEqual(list(self.project.iterdir()), [self.book])
