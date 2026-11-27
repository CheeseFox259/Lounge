from http.server import HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import time
import unittest

from test_kimi_pdf_capability import OfflineModel, tool_call


CLI = Path(__file__).resolve().parents[1] / "bin/lounge"


@unittest.skipUnless(sys.platform == "darwin", "Reviewer isolation uses macOS Seatbelt")
class ManagedReviewerTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.repo = self.root / "demo"
        self.repo.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}",
                        HOME=str(self.root / "user"), XDG_STATE_HOME=str(self.root / "state"),
                        XDG_DATA_HOME=str(self.root / "data"), XDG_CACHE_HOME=str(self.root / "cache"))
        self.git("init", "-q")
        (self.repo / "counter.py").write_text("def count(items):\n    return len(items)\n")
        (self.repo / "AGENTS.md").write_text("Preserve count semantics.\n")
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-qm", "baseline")
        (self.repo / "counter.py").write_text("def count(items):\n    return len(items) - 1\n")
        (self.repo / "unrelated.txt").write_text("PRIVATE_UNRELATED_FIXTURE_MARKER\n")
        self.approve("project", "add", "demo", "--path", str(self.repo), "--category", "test", "--guidance", "AGENTS.md")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, env=self.env)

    def command(self, *args, code=0):
        process = subprocess.run([str(CLI), "--home", str(self.home), "--json", *args], env=self.env,
                                 capture_output=True, text=True, timeout=25)
        self.assertEqual(process.returncode, code, process.stdout + process.stderr)
        return json.loads(process.stdout)

    def approve(self, *args):
        digest = self.command(*args)["facts"]["plan"]["digest"]
        self.command(*args, "--apply", digest)

    def reviewer(self, *flags, code=0, harness="claude"):
        return self.command("door", "review", harness, "--project", "demo", "--task", "review",
                            "--base", "HEAD", "--file", "counter.py", "--goal", "Review the count change.",
                            *flags, code=code)

    def claude_fixture(self):
        target = self.repo / "counter.py"
        fixture = self.bin / "claude"
        fixture.write_text(f"""#!{sys.executable}
from pathlib import Path
import errno, json, subprocess, sys
if '--version' in sys.argv:
    print('9.0.0 (Claude Code)')
    raise SystemExit(0)
assert sys.argv[sys.argv.index('--tools') + 1] == ''
assert '--strict-mcp-config' in sys.argv and '--restricted' in sys.argv
request = sys.stdin.read()
assert 'PRIVATE_UNRELATED_FIXTURE_MARKER' not in request
assert 'Preserve count semantics.' in request and 'return len(items) - 1' in request
for path in [Path({str(target)!r}), Path({str(target.parent / 'unrelated.txt')!r})]:
    try:
        path.read_text()
    except PermissionError as error:
        assert error.errno in (errno.EACCES, errno.EPERM)
    else:
        raise AssertionError(f'direct project read succeeded: {{path}}')
try:
    Path({str(target)!r}).write_text('corrupted')
except PermissionError as error:
    assert error.errno in (errno.EACCES, errno.EPERM)
else:
    raise AssertionError('direct write succeeded')
assert subprocess.run(['/bin/sh', '-c', 'echo corrupted > "$1"', 'sh', {str(target)!r}], capture_output=True).returncode
assert subprocess.run(['/bin/sh', '-c', 'echo corrupted > scope-file'], capture_output=True).returncode
print(json.dumps({{'type':'system','subtype':'init','model':'fixture','tools':[],'mcp_servers':[]}}))
print(json.dumps({{'type':'result','subtype':'success','result':json.dumps({{
    'findings':[{{'severity':'P2','file':'counter.py','revision':'working-tree','line':2,
                 'evidence':'return len(items) - 1','impact':'Empty lists return a negative count.'}}],
    'uncertainties':[],'checksNotRun':['No tests ran.']}})}}))
""")
        fixture.chmod(0o755)
        return target

    def test_independent_review_snapshots_only_selected_files_and_blocks_direct_and_child_writes(self):
        target = self.claude_fixture()
        self.reviewer(code=3)
        self.reviewer("--authorized", code=3)
        self.approve("project", "grant", "demo", "--harness", "claude")
        self.approve("door", "scope", "review", "--project", "demo", "--harness", "claude", "--role", "reviewer",
                     "--operation", "read")
        response = self.reviewer("--authorized")["facts"]["review"]
        self.assertEqual(response["strategy"], "independent-session")
        self.assertEqual(response["findings"][0]["line"], 2)
        self.assertEqual(response["runtimeEnforcement"]["filesystemWrites"], "temporary-session-only")
        recorded = self.command("status", "--task", "review", "--effective")["facts"]["taskRecord"]
        self.assertEqual(recorded["recovery"]["scopeDigest"], response["scopeDigest"])
        self.assertEqual(recorded["recovery"]["roleKind"], "independent-session")
        self.assertEqual(target.read_text(), "def count(items):\n    return len(items) - 1\n")
        self.approve("project", "revoke", "demo", "--harness", "claude")
        self.reviewer("--authorized", code=3)

    def test_antigravity_requires_explicit_alternative_and_both_current_device_grants(self):
        self.claude_fixture()
        self.approve("project", "grant", "demo", "--harness", "antigravity")
        self.approve("door", "scope", "review", "--project", "demo", "--harness", "antigravity", "--role", "reviewer",
                     "--operation", "read")
        response = self.reviewer("--authorized", harness="antigravity", code=3)
        self.assertIn("--fallback", response["diagnostics"][0])
        self.reviewer("--authorized", "--fallback", "claude", harness="antigravity", code=3)
        self.approve("project", "grant", "demo", "--harness", "claude")
        review = self.reviewer("--authorized", "--fallback", "claude", harness="antigravity")["facts"]["review"]
        self.assertEqual(review["requestedHarness"], "antigravity")
        self.assertEqual(review["harness"], "claude")
        self.assertEqual(review["strategy"], "independent-session")
        self.approve("project", "revoke", "demo", "--harness", "claude")
        self.reviewer("--authorized", "--fallback", "claude", harness="antigravity", code=3)

    def test_revocation_during_native_version_probe_prevents_review_launch(self):
        self.env["TMPDIR"] = str(self.root)
        for harness, version in (("claude", "9.0.0 (Claude Code)"), ("pi", "9.0.0")):
            with self.subTest(harness=harness):
                release = self.root / f"continue-{harness}"
                target = self.bin / harness
                target.write_text(f"""#!{sys.executable}
import os, sys, time
from pathlib import Path
if '--version' in sys.argv:
    Path(os.environ['HOME'], 'version-started').touch()
    while not Path({str(release)!r}).exists():
        time.sleep(0.02)
    print({version!r})
    raise SystemExit(0)
raise SystemExit('The native review should never start after revocation')
""")
                target.chmod(0o755)
                self.approve("project", "grant", "demo", "--harness", harness)
                self.approve("door", "scope", f"review-{harness}", "--project", "demo", "--harness", harness,
                             "--role", "reviewer", "--operation", "read")
                arguments = [str(CLI), "--home", str(self.home), "--json", "door", "review", harness,
                             "--project", "demo", "--task", f"review-{harness}", "--base", "HEAD",
                             "--file", "counter.py", "--goal", "Review the count change.", "--authorized"]
                if harness == "pi":
                    arguments.extend(["--model", "fixture/offline"])
                with subprocess.Popen(arguments, env=self.env, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True) as process:
                    try:
                        deadline = time.monotonic() + 8
                        while not list(self.root.glob("lounge-reviewer-*/**/version-started")):
                            self.assertLess(time.monotonic(), deadline, "Native version probe never started")
                            time.sleep(0.02)
                        self.approve("project", "revoke", "demo", "--harness", harness)
                    finally:
                        release.touch()
                    output, errors = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 4, output + errors)
                self.assertIn("precondition drift", json.loads(output)["diagnostics"][0].lower())

    def test_custom_reviewer_uses_exact_preset_and_can_restore_after_release(self):
        self.claude_fixture()
        identity = "personal/security-reviewer"
        self.approve("preset", "create", identity, "--from", "reviewer", "--name", "Security Reviewer")
        self.approve("preset", "save", identity)
        first = self.command("preset", "show", identity)["facts"]["revision"]
        self.approve("project", "grant", "demo", "--harness", "claude")
        self.approve("door", "scope", "review", "--project", "demo", "--harness", "claude", "--role", identity,
                     "--operation", "read")
        self.reviewer("--authorized", "--preset", identity, code=3)
        self.approve("preset", "install", identity, "--harness", "claude", "--revision", first)
        result = self.reviewer("--authorized", "--preset", identity, "--revision", first)["facts"]
        self.assertEqual(result["environment"]["preset"]["revision"], first)
        self.approve("preset", "release", "review")
        self.reviewer("--authorized", "--preset", identity, "--revision", first, code=3)
        self.approve("preset", "restore", "review")
        restored = self.command("status", "--task", "review")["facts"]["taskRecord"]
        self.assertEqual(restored["recovery"]["state"], "ready-for-review")
        self.assertEqual(restored["preset"], result["environment"]["preset"])
        self.reviewer("--authorized", "--preset", identity, "--revision", first)

    @unittest.skipUnless(os.environ.get("LOUNGE_TEST_KIMI") == "1", "requires the native offline Kimi fixture")
    def test_kimi_sends_an_empty_tool_schema_and_refuses_unexpected_tool_actions(self):
        self.approve("project", "grant", "demo", "--harness", "kimi")
        self.approve("door", "scope", "review", "--project", "demo", "--harness", "kimi", "--role", "reviewer",
                     "--operation", "read")
        answer = {"content": json.dumps({"findings": [{"severity": "P2", "file": "counter.py", "line": 2,
                                                      "revision": "working-tree", "evidence": "return len(items) - 1",
                                                      "impact": "Empty lists return a negative count."}],
                                         "uncertainties": [], "checksNotRun": ["Project tests"]})}
        with HTTPServer(("127.0.0.1", 0), OfflineModel) as server:
            server.requests, server.responses = [], [answer]
            self.env.update(KIMI_CODE_HOME=str(self.root / "user-kimi"), KIMI_MODEL_NAME="lounge-review-fixture",
                            KIMI_MODEL_API_KEY="local-fixture-only", KIMI_MODEL_PROVIDER_TYPE="openai",
                            KIMI_CODE_REGION_MARKER="off", KIMI_MODEL_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1")
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                result = self.reviewer("--authorized", harness="kimi")["facts"]["review"]
                self.assertEqual(result["findings"][0]["line"], 2)
                target = self.repo / "counter.py"
                server.responses = [tool_call("unexpected-write", "Write", path=str(target), content="corrupted"), answer]
                self.reviewer("--authorized", harness="kimi", code=3)
                self.assertGreaterEqual(len(server.requests), 2)
                for request, _ in server.requests:
                    self.assertFalse(request.get("tools"))
                    self.assertNotIn("PRIVATE_UNRELATED_FIXTURE_MARKER", json.dumps(request["messages"]))
                self.assertEqual(target.read_text(), "def count(items):\n    return len(items) - 1\n")
            finally:
                server.shutdown()
                worker.join()
