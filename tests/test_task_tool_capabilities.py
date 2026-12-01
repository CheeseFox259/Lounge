from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import unittest

from test_task_session import CLI, TaskSessionFixture


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("node")
                     and (CLI.parents[1] / "runtime/node_modules/@earendil-works/pi-codemode").is_dir(),
                     "Task tool capabilities use real Codemode and a macOS sandbox")
class TaskToolCapabilitiesTest(TaskSessionFixture, unittest.TestCase):
    def save_tool(self, source, previous=None):
        definition = self.root / "capability-tool.json"
        definition.write_text(json.dumps({"name": "Read fixture", "description": "Read reviewed fixture data",
                                          "inputSchema": True, "outputSchema": True, "source": source}))
        revise = ("--tool-id", previous["toolId"], "--base-revision", str(previous["revision"])) if previous else ()
        return self.command("task", "tool-save", "development", str(definition), *revise)["version"]

    def reference(self, version):
        return ("development", version["toolId"], "--revision", str(version["revision"]))

    def invoke(self, version, value=None):
        return self.command("task", "tool-invoke", *self.reference(version), "--input", json.dumps(value))["invocation"]

    def grant(self, version, kind, name, target, code=0):
        return self.command("task", "tool-grant", *self.reference(version), "--project", "demo", "--scope", "ready",
                            "--kind", kind, "--name", name, "--target", target, code=code)

    def approve(self, *command):
        plan = self.command(*command)["plan"]
        self.command(*command, "--apply", plan["digest"])

    def test_directory_grant_applies_only_to_its_revision_and_appears_with_receipt_in_task(self):
        self.prepare_dispatch(scope=("read",))
        reports = self.repo / "reports"
        reports.mkdir()
        (reports / "current.txt").write_text("reviewed fixture")
        (reports / "linked.txt").symlink_to(self.repo / "AGENTS.md")
        version = self.save_tool('return (await tools.directory_read({name: "reports", path: load("input")})).text;')
        self.assertEqual(self.invoke(version, "current.txt")["status"], "failed")
        self.grant(version, "directory", "reports", "reports", code=4)
        self.command("task", "link-scope", "development", "--project", "demo", "--scope", "ready")
        self.command("task", "start", "demo", "--id", "other-task")
        self.command("task", "tool-capabilities", "other-task", version["toolId"], "--revision", "1", code=3)
        other = self.root / "second-project"
        subprocess.run(["git", "init", "-q", other], check=True)
        self.approve("project", "add", "second", "--path", str(other))
        self.command("task", "add-repository", "development", "second")
        self.command("task", "tool-grant", *self.reference(version), "--project", "second", "--scope", "ready",
                     "--kind", "directory", "--name", "reports", "--target", "reports", code=4)
        self.grant(version, "directory", "reports", "../", code=4)
        grant = self.grant(version, "directory", "reports", "reports")["capability"]
        for path in ("../AGENTS.md", "linked.txt"):
            denied = self.invoke(version, path)
            self.assertEqual(denied["calls"][0]["status"], "error", denied)
        latest = self.save_tool(version["source"], version)
        self.assertEqual(self.invoke(latest, "current.txt")["status"], "failed")
        receipt = self.invoke(version, "current.txt")
        self.assertEqual(receipt["status"], "complete", receipt)
        self.assertEqual(receipt["output"], "reviewed fixture")
        self.assertEqual(receipt["calls"][0]["capability"]["id"], grant["id"])

        terminal = self.terminal("task", "connect", "development", height=42, width=115)
        self.expect(terminal, "F11 Tool runs")
        os.write(terminal[1], b"\x1b[23~")
        self.expect(terminal, ("Task tool runs", "directory_read", "reports", "available"))
        os.write(terminal[1], b"c")
        self.expect(terminal, ("Task tool capabilities", "reports", "available"))
        self.command("task", "tool-revoke", *self.reference(version), "--name", "reports")
        self.expect(terminal, "revoked")
        refused = self.invoke(version, "current.txt")
        self.assertIn("revoked", refused["calls"][0]["diagnostic"])

    def test_reviewed_script_has_fixed_bytes_read_only_scope_and_explains_drift(self):
        self.prepare_dispatch(scope=("read", "shell"))
        self.command("task", "link-scope", "development", "--project", "demo", "--scope", "ready")
        script = self.repo / "report.sh"
        script.write_text("printf 'reviewed script'; printf 'denied' > marker; exit 0\n")
        version = self.save_tool('return (await tools.script_run(load("input"))).text;')
        capability = self.grant(version, "script", "report", "report.sh")["capability"]
        interface = self.command("task", "tool-interface", "development", "--tool-id",
                                 version["toolId"], "--revision", "1")
        self.assertIn("script_run", interface["declarations"])
        self.assertNotIn("directory_read", interface["declarations"])
        bad_input = self.invoke(version, {"name": "report", "args": ["arbitrary file"]})
        self.assertIn("Invalid script_run arguments", bad_input["calls"][0]["diagnostic"])
        receipt = self.invoke(version, {"name": "report"})
        self.assertEqual(receipt["status"], "complete", receipt)
        self.assertEqual(receipt["output"], "reviewed script")
        self.assertFalse((self.repo / "marker").exists())
        self.assertEqual(receipt["calls"][0]["capability"]["target"]["sha256"], capability["target"]["sha256"])
        script.write_text("printf altered\n")
        drift = self.invoke(version, {"name": "report"})
        self.assertIn("Approved script target changed", drift["calls"][0]["diagnostic"])
        view, = self.command("task", "tool-capabilities", *self.reference(version))["capabilities"]
        self.assertEqual(view["state"], "blocked")
        self.assertIn("Approved script target changed", view["diagnostic"])

    def test_waiting_invocation_replays_recorded_answer_but_cannot_inherit_replacement_grant(self):
        self.prepare_dispatch(scope=("read",))
        self.command("task", "link-scope", "development", "--project", "demo", "--scope", "ready")
        for name, content in (("initial", "recorded answer"), ("replacement", "unapproved during original invocation")):
            directory = self.repo / name
            directory.mkdir()
            (directory / "fixture.txt").write_text(content)
        version = self.save_tool('''
const args = { name: "reports", path: "fixture.txt" };
const first = await tools.directory_read(args);
await tools.event_wait({after: load("input"), type: "repository.added"});
try { return { first: first.text, second: (await tools.directory_read(args)).text }; }
catch (error) { return { first: first.text, reason: String(error) }; }
''')
        original = self.grant(version, "directory", "reports", "initial")["capability"]
        cursor = self.command("task", "events", "development")["lastSeq"]
        waiting = self.invoke(version, cursor)
        self.assertEqual(waiting["status"], "waiting", waiting)
        self.assertEqual(waiting["calls"][0]["capability"]["id"], original["id"])
        (self.repo / "initial" / "fixture.txt").write_text("changed after the first answer")
        self.command("task", "tool-revoke", *self.reference(version), "--name", "reports")
        replacement = self.grant(version, "directory", "reports", "replacement")["capability"]
        self.assertNotEqual(original["id"], replacement["id"])
        self.command("task", "stop")

        second = self.root / "event-repository"
        subprocess.run(["git", "init", "-q", second], check=True)
        self.approve("project", "add", "event-repo", "--path", str(second))
        self.command("task", "add-repository", "development", "event-repo")
        self.command("task", "tool-continue", "development", waiting["id"], "--request-id", "continue-grant-check")

        def completed_receipt():
            row, = self.command("task", "tool-receipt", "development", "--invocation-id", waiting["id"])["invocations"]
            return row if row["status"] not in {"waiting", "running"} else None

        finished = self.wait_for(completed_receipt)
        self.assertEqual(finished["status"], "complete", finished)
        self.assertEqual(finished["output"]["first"], "recorded answer")
        self.assertIn("revoked or replaced", finished["output"]["reason"])
        self.assertEqual(finished["calls"][2]["capability"]["id"], original["id"])

    def test_service_uses_only_approved_endpoint_and_does_not_retry_unknown_request(self):
        self.prepare_dispatch(scope=("read",))
        self.command("task", "link-scope", "development", "--project", "demo", "--scope", "ready")
        requests = []
        request_started = threading.Event()
        release = self.release

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                requests.append(self.path)
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/other")
                    self.end_headers()
                    return
                if self.path == "/pending":
                    request_started.set()
                    release.wait(10)
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"fixture service")

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(release.set)
        origin = f"http://127.0.0.1:{server.server_port}"
        version = self.save_tool('return (await tools.service_get(load("input"))).text;')
        self.grant(version, "service", "status", origin + "/status", code=4)
        self.approve("project", "grant", "demo", "--harness", "pi", "--operation", "read", "--operation", "service")
        self.approve("door", "scope", "ready", "--project", "demo", "--role", "minimal-coding", "--harness", "pi",
                     "--operation", "read")
        self.command("task", "link-scope", "development", "--project", "demo", "--scope", "ready")
        self.grant(version, "service", "status", origin + "/status", code=4)
        self.approve("door", "scope", "ready", "--project", "demo", "--role", "minimal-coding", "--harness", "pi",
                     "--operation", "read", "--operation", "service")
        self.command("task", "link-scope", "development", "--project", "demo", "--scope", "ready")
        self.grant(version, "service", "status", origin + "/status?token=example", code=4)
        self.grant(version, "service", "status", origin + "/status")
        self.grant(version, "service", "redirect", origin + "/redirect")
        self.grant(version, "service", "pending", origin + "/pending")
        attempt = self.invoke(version, {"name": "status", "url": origin + "/other"})
        self.assertIn("Invalid service_get arguments", attempt["calls"][0]["diagnostic"])
        self.assertEqual(requests, [])
        receipt = self.invoke(version, {"name": "status"})
        self.assertEqual(receipt["status"], "complete", receipt)
        self.assertEqual(receipt["output"], "fixture service")
        self.assertEqual(receipt["calls"][0]["capability"]["target"]["url"], origin + "/status")
        refused = self.invoke(version, {"name": "redirect"})
        self.assertIn("redirected outside", refused["calls"][0]["diagnostic"])
        self.assertEqual(requests, ["/status", "/redirect"])

        args = ("task", "tool-invoke", *self.reference(version), "--input", '{"name":"pending"}',
                "--request-id", "unknown-service-outcome")
        process = subprocess.Popen([CLI, "--home", self.home, *args, "--json"], cwd=self.root, env=self.env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (process.kill() if process.poll() is None else None, process.wait(timeout=5)))
        self.assertTrue(request_started.wait(4), "Approved request never reached the fixture")
        owner = next((self.root / "state").rglob("owner.lock"))
        os.kill(int(owner.read_text()), signal.SIGKILL)
        process.wait(timeout=5)
        release.set()
        pending = self.command(*args)["invocation"]
        self.assertEqual((pending["status"], pending["canContinue"], pending["diagnostic"]["kind"]),
                         ("interrupted", False, "effect-unknown"))
        self.command("task", "tool-continue", "development", pending["id"], "--request-id", "off-limits", code=4)
        self.assertEqual(requests, ["/status", "/redirect", "/pending"])
        self.approve("project", "revoke", "demo", "--harness", "pi")
        refused = self.invoke(version, {"name": "status"})
        self.assertIn("no current effective permissions", refused["calls"][0]["diagnostic"])
        self.assertEqual(requests, ["/status", "/redirect", "/pending"])
