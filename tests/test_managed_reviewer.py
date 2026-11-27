import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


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

    def reviewer(self, *flags, code=0):
        return self.command("door", "review", "claude", "--project", "demo", "--task", "review",
                            "--base", "HEAD", "--file", "counter.py", "--goal", "Review the count change.",
                            *flags, code=code)

    def test_independent_review_snapshots_only_selected_files_and_blocks_direct_and_child_writes(self):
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
try:
    Path({str(target)!r}).write_text('corrupted')
except PermissionError as error:
    assert error.errno in (errno.EACCES, errno.EPERM)
else:
    raise AssertionError('direct write succeeded')
assert subprocess.run(['/bin/sh', '-c', 'echo corrupted > "$1"', 'sh', {str(target)!r}], capture_output=True).returncode
print(json.dumps({{'type':'system','subtype':'init','model':'fixture','tools':[],'mcp_servers':[]}}))
print(json.dumps({{'type':'result','subtype':'success','result':json.dumps({{
    'findings':[{{'severity':'P2','file':'counter.py','revision':'working-tree','line':2,
                 'evidence':'return len(items) - 1','impact':'Empty lists return a negative count.'}}],
    'uncertainties':[],'checksNotRun':['No tests ran.']}})}}))
""")
        fixture.chmod(0o755)
        self.reviewer(code=3)
        self.reviewer("--authorized", code=3)
        self.approve("project", "grant", "demo", "--harness", "claude")
        self.approve("door", "scope", "review", "--project", "demo", "--harness", "claude", "--role", "reviewer",
                     "--operation", "read")
        response = self.reviewer("--authorized")["facts"]["review"]
        self.assertEqual(response["strategy"], "independent-session")
        self.assertEqual(response["findings"][0]["line"], 2)
        self.assertEqual(response["runtimeEnforcement"]["filesystemWrites"], "temporary-session-only")
        self.assertEqual(target.read_text(), "def count(items):\n    return len(items) - 1\n")
        self.approve("project", "revoke", "demo", "--harness", "claude")
        self.reviewer("--authorized", code=3)
