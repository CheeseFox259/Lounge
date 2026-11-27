from __future__ import annotations

import json
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from fixture_pdf import make_pdf


CLI = Path(__file__).resolve().parents[1] / "bin/lounge"
OPERATIONS = ("--operation", "read", "--operation", "shell")


@unittest.skipUnless(Path("/usr/bin/sandbox-exec").is_file(), "macOS native route")
class ResearcherPresetTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix="lounge-researcher-test-")
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()
        self.provider = self.root / "claude"
        self.env = {"PATH": f"{self.root}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.root / "user"),
                    "XDG_STATE_HOME": str(self.root / "state"), "XDG_DATA_HOME": str(self.root / "data"),
                    "XDG_CACHE_HOME": str(self.root / "cache")}
        self.launch = ("door", "launch", "claude", "--project", "research", "--task", "study",
                       "--preset", "researcher", "--prompt", "Which public notice was issued?")

    def command(self, *args, code=0):
        run = subprocess.run([str(CLI), "--home", str(self.home), *args, "--json"], env=self.env, cwd=self.root,
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        return json.loads(run.stdout)

    def approve(self, *args):
        plan = self.command(*args)["facts"]["plan"]
        self.assertTrue(plan["approvable"])
        return self.command(*args, "--apply", plan["digest"])["facts"]

    def fake_claude(self):
        self.provider.write_text('''#!/usr/bin/env python3
import json, sys
if "--version" in sys.argv:
    print("2.1.332 (controlled)")
    raise SystemExit
assert sys.argv[sys.argv.index("--tools") + 1] == ""
assert "--strict-mcp-config" in sys.argv
request = json.load(sys.stdin)
assert "Which public notice" in request["question"]
assert "Public transit notice" in json.dumps(request["evidence"])
assert "unapproved-marker" not in json.dumps(request)
print(json.dumps({"type":"system","subtype":"init","tools":[],"mcp_servers":[],"model":"controlled"}))
quote = "Fabricated notice" if "bad quote" in request["question"] else "Public transit notice"
answer = {"claims":[{"claim":"The public transit notice was issued.","citations":[
    {"source":"notice.pdf","locator":"page 1","quote":quote}]}],"limitations":[]}
print(json.dumps({"type":"result","subtype":"success","result":json.dumps(answer)}))
''')
        self.provider.chmod(0o700)

    def prepare(self):
        if not all(shutil.which(name) for name in ("node", "pdftotext")):
            self.skipTest("requires Toolbox PDF dependencies")
        self.fake_claude()
        make_pdf(self.project / "notice.pdf", "Public transit notice")
        (self.project / "unapproved.txt").write_text("unapproved-marker")
        self.approve("project", "add", "research", "--path", str(self.project), "--category", "research-and-work")
        self.approve("project", "grant", "research", "--harness", "claude", *OPERATIONS)
        self.approve("door", "scope", "study", "--project", "research", "--harness", "claude", "--role", "researcher",
                     *OPERATIONS)
        self.command(*self.launch, code=3)
        self.approve("preset", "install", "researcher", "--harness", "claude")
        choose = ("preset", "use", "researcher", "--harness", "claude", "--task", "study", "--allow-fallback")
        self.command(*choose, code=3)
        self.approve("capability", "install", "pdf-text")
        self.approve("capability", "use", "pdf-text", "--harness", "claude", "--task", "study", "--allow-script",
                     "--input", "notice.pdf")
        return (*choose, "--capability", "pdf-text")

    def test_only_explicit_offline_evidence_reaches_native_session_and_citations_are_checked(self):
        selected = self.approve(*self.prepare())["environment"]
        observed = self.command(*self.launch)["facts"]["research"]
        self.assertEqual(observed["retrieval"], "local-only")
        self.assertEqual(observed["claims"][0]["citations"][0]["locator"], "page 1")

        self.approve("preset", "release", "study")
        self.command(*self.launch, code=3)
        restored = self.approve("preset", "restore", "study")["environment"]
        self.assertEqual(restored["preset"], selected["preset"])
        self.assertEqual(restored["capabilities"], selected["capabilities"])

        self.command(*self.launch[:-1], "Which public notice was issued? Return bad quote", code=4)
        make_pdf(self.project / "notice.pdf", "Updated notice")
        self.command(*self.launch, code=4)

    def test_archive_provenance_needs_an_explicit_acquisition_and_exact_document_hash(self):
        choose = self.prepare()
        archive = ("--capability", "source-register")
        source = {"path": "notice.pdf", "sha256": "0" * 64, "url": "https://example.org/transit-notice.pdf",
                  "title": "Public transit notice", "version": "2026-11-27"}
        register = self.project / "sources.json"
        register.write_text(json.dumps({"schemaVersion": 1, "sources": [source]}))
        self.approve("capability", "install", "source-register")
        self.command(*choose, *archive, code=3)
        acquire = ("capability", "use", "source-register", "--task", "study", "--harness", "claude",
                   "--input", "sources.json")
        self.approve(*acquire)
        self.approve(*choose, *archive)
        blocked = self.command(*self.launch, code=4)
        self.assertIn("Source register", blocked["diagnostics"][0])

    def test_matching_archive_carries_source_url_without_changing_coding_defaults(self):
        choose = self.prepare()
        source = {"path": "notice.pdf", "sha256": sha256((self.project / "notice.pdf").read_bytes()).hexdigest(),
                  "url": "https://example.org/transit-notice.pdf", "title": "Public transit notice",
                  "version": "2026-11-27"}
        (self.project / "sources.json").write_text(json.dumps({"schemaVersion": 1, "sources": [source]}))
        self.approve("capability", "install", "source-register")
        self.approve("capability", "use", "source-register", "--task", "study", "--harness", "claude",
                     "--input", "sources.json")
        self.approve(*choose, "--capability", "source-register")
        observed = self.command(*self.launch)["facts"]["research"]
        self.assertEqual(observed["retrieval"], "approved-archive")
        self.assertEqual(observed["sources"]["notice.pdf"]["primarySource"]["url"], source["url"])
        self.assertEqual(observed["sources"]["notice.pdf"]["sha256"], source["sha256"])

        self.assertIsNone(self.command("preset", "default", "--harness", "claude")["facts"]["default"])
        for identity in ("daily-coding", "minimal-coding"):
            facts = self.command("preset", "show", identity)["facts"]
            self.assertFalse(facts["preset"].get("toolboxCapabilities"))
