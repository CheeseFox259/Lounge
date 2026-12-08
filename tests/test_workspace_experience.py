from contextlib import closing
import json
import os
from pathlib import Path
import shlex
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest

from test_task_session import CLI, TaskSessionFixture


def bare_terminal(test, *args, command=None, height=24, width=100):
    return test.terminal(command=command or [CLI, "--home", test.home, *args], height=height, width=width)


@unittest.skipUnless(
    shutil.which("node") and (CLI.parents[1] / "runtime/node_modules/@earendil-works/pi-tui").is_dir(),
    "Install the locked task runtime with npm ci --prefix runtime",
)
class WorkspaceExperienceTest(TaskSessionFixture, unittest.TestCase):
    def rpc_raw(self, payload):
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(8)
            client.connect(str(self.daemon_socket()))
            client.sendall(json.dumps(payload).encode() + b"\n")
            with client.makefile("rb") as replies:
                return json.load(replies)

    def test_bare_cli_onboarding_scan_direct_edit_and_project_entry_no_task(self):
        uninit_home = self.root / "empty-home"
        uninit_home.mkdir()
        scan_root = self.root / "scan-area"
        repo_a = scan_root / "alpha"
        repo_b = scan_root / "nested" / "beta"
        for repo, guide in ((repo_a, "README.md"), (repo_b, "AGENTS.md")):
            repo.mkdir(parents=True)
            subprocess.run(["git", "init", "-q", repo], check=True)
            (repo / guide).write_text("guide\n")

        terminal = self.terminal(command=[CLI, "--home", uninit_home], width=110, height=28)
        self.addCleanup(lambda: subprocess.run([CLI, "--home", uninit_home, "task", "stop"], env=self.env,
                                               cwd=self.root, capture_output=True, timeout=8))
        self.expect(terminal, ("欢迎使用 Agent Lounge", "待初始化", "0 个"))

        os.write(terminal[1], b"/projects\r")
        self.expect(terminal, ("Home 目录", "初始化 Home"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "已初始化 Home Repo")

        os.write(terminal[1], b"\r")
        self.expect(terminal, "扫描目录")
        os.write(terminal[1], b"\x15" + os.fsencode(scan_root) + b"\r")
        self.expect(terminal, ("勾选需要导入的 Git 仓库", "alpha", "beta"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, ("已登记 2 个项目", "alpha", "beta"))
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, ("2 已登记项目", "2 个"))
        os.write(terminal[1], b"\t")
        self.expect(terminal, ("Home 与项目导航", "alpha", "beta"))
        os.write(terminal[1], b"\x03")
        self.assertEqual(self.wait_terminal(terminal), 0)

        projects = subprocess.run([CLI, "--home", uninit_home, "project", "list", "--json"],
                                  env=self.env, cwd=self.root, capture_output=True, text=True, check=True)
        ids = {row["id"] for row in json.loads(projects.stdout)["facts"]["projects"]}
        self.assertEqual(ids, {"alpha", "beta"})

        # --project opens environment without creating a task; Esc returns to blank homepage
        proj = self.terminal(command=[CLI, "--home", uninit_home, "--project", "alpha"], width=110, height=26)
        self.expect(proj, ("环境与范围", "仓库 · alpha"))
        tasks = subprocess.run([CLI, "--home", uninit_home, "task", "list", "--json"],
                               env=self.env, cwd=self.root, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(tasks.stdout)["facts"]["tasks"], [])
        os.write(proj[1], b"\x1b")
        self.expect(proj, ("首页对话", "准备就绪，开始新对话"))
        os.write(proj[1], b"\x03")
        self.assertEqual(self.wait_terminal(proj), 0)

    def test_settings_configure_sidebar_width_and_ignore_size_floor(self):
        self.addCleanup(lambda: self.command("task", "stop"))
        terminal = bare_terminal(self, width=100, height=28)
        self.expect(terminal, "发送给 Lounge")
        os.write(terminal[1], b"/settings\r")
        self.expect(terminal, ("设置", "侧栏宽度", "38 列"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "侧栏宽度 (24–80)")
        os.write(terminal[1], b"\x1546\r")
        self.expect(terminal, ("侧栏宽度", "46 列"))
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "1 已登记项目")
        self.assertEqual(self.command("task", "settings")["settings"]["sidebarWidth"], 46)
        os.write(terminal[1], b"\t")
        self.expect(terminal, "Home 与项目导航")
        os.write(terminal[1], b"\x03")
        self.assertEqual(self.wait_terminal(terminal), 0)

        blocked = self.terminal("task", "connect", "--project", "demo", width=40, height=20)
        self.expect(blocked, "at least 48 columns")
        self.assertEqual(self.wait_terminal(blocked), 3)

        bypassed = self.terminal("task", "connect", "--project", "demo", "--ignore-size", width=40, height=20)
        self.expect(bypassed, "发送给 Lounge")
        os.write(bypassed[1], b"\x03")
        self.assertEqual(self.wait_terminal(bypassed), 0)

    def test_read_only_qa_stays_in_memory_even_against_live_daemon_and_blocks_writes(self):
        self.model_endpoint()
        self.release.set()
        self.addCleanup(lambda: self.command("task", "stop"))
        self.command("task", "start", "demo", "--id", "anchor-task")
        before_tasks = self.command("task", "list")["tasks"]
        home_snapshot = {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob("*") if p.is_file()}

        # Server-side enforcement rejects mutating RPCs when readOnly=True is attached
        blocked = self.rpc_raw({"method": "start", "params": {"project": "demo", "id": "must-fail"}, "readOnly": True})
        self.assertIn("只读模式", blocked["error"]["message"])
        self.assertEqual(self.command("task", "list")["tasks"], before_tasks)

        ro = bare_terminal(self, "--read-only", width=105, height=26)
        self.expect(ro, ("只读内存问答模式", "只读提问"))
        os.write(ro[1], b"Explain the project architecture\r")
        self.expect(ro, "first-portion final-portion")
        os.write(ro[1], b"\x03")
        self.assertEqual(self.wait_terminal(ro), 0)

        self.assertEqual(self.command("task", "list")["tasks"], before_tasks)
        self.assertEqual({p.relative_to(self.home): p.read_bytes() for p in self.home.rglob("*") if p.is_file()},
                         home_snapshot)

    def test_queue_overflow_merge_retrieve_clear_send_error_and_non_disruptive_cuckoo(self):
        self.model_endpoint()
        self.addCleanup(lambda: self.command("task", "stop"))
        for identity in ("bg-task", "active-task"):
            self.command("task", "start", "demo", "--id", identity)
        self.release.set()
        self.command("task", "send", "bg-task", "--message", "generate notice")
        self.wait_for(lambda: any(n["locator"]["taskId"] == "bg-task" for n in self.rpc("notices")["result"]["notices"]))

        self.release.clear()
        terminal = self.terminal("task", "connect", "active-task", width=105, height=28)
        self.expect(terminal, ("Cuckoo 1", "发送给 Lounge"))

        # Cuckoo overlay preserves composer draft; /settings Tab 3 visible=false hides top badge; Ctrl+E merges queued item
        os.write(terminal[1], b"draft stays\x1d")
        self.expect(terminal, ("Cuckoo · 1 条", "回复已就绪 · demo · bg-task", "draft stays"))
        os.write(terminal[1], b"\x1b")
        time.sleep(0.1)
        os.write(terminal[1], b"!\r")
        out = self.expect(terminal, "first-portion")
        self.assertIn("draft stays!".encode(), out)

        os.write(terminal[1], b"/settings\r")
        self.expect(terminal, "设置")
        os.write(terminal[1], b"3")
        self.expect(terminal, ("3 提醒", "状态栏角标", "开启"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, ("状态栏角标", "关闭"))
        os.write(terminal[1], b"\x1b")
        time.sleep(0.1)
        os.write(terminal[1], b"quiet")
        out = self.expect(terminal, "quiet")
        self.assertNotIn("Cuckoo 1".encode(), out)

        os.write(terminal[1], b"\x15/queue\r")
        self.expect(terminal, "用法：/queue")
        os.write(terminal[1], b"\x7f" * 8)
        for idx in range(1, 4):
            os.write(terminal[1], f"/queue item-{idx}\r".encode())
            self.expect(terminal, ("已排队", "item-1", "Ctrl+E 取回") if idx == 1 else (
                ("已排队", f"item-{idx}") if idx == 2 else "… 另有 1 条待发，共 3 条"))

        os.write(terminal[1], b"partial")
        os.write(terminal[1], b"\x05")
        self.expect(terminal, ("partial", "item-1"))
        os.write(terminal[1], b"\t")
        self.expect(terminal, "Home 与项目导航")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, ("partial", "item-1"))
        os.write(terminal[1], b"\x15\x7f\x15/review\r")
        self.expect(terminal, ("独立只读审查", "审查 CLI"))
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "发送给 Lounge")
        self.release.set()
        os.write(terminal[1], b"\x03")
        self.assertEqual(self.wait_terminal(terminal), 0)

    def test_in_place_single_writer_and_concurrent_worktree_auto_switch_with_cleanup(self):
        self.model_endpoint()
        self.release.set()
        self.prepare_dispatch()
        self.command("task", "start", "demo", "--id", "auto-dispatch")
        self.addCleanup(lambda: self.command("task", "stop"))

        # ADR-0004 (GOV-01): auto-approve stays disabled; legacy DB flags never bypass pending approval
        rejected = self.rpc("task.auto-approve", id="auto-dispatch", enabled=True)
        self.assertEqual(rejected["error"]["code"], 4)

        db_path = next((self.root / "state").rglob("tasks.sqlite"))
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute("UPDATE task SET auto_approve_sandbox = 1 WHERE id = ?", ("auto-dispatch",))
            conn.commit()
        legacy = self.rpc("show", id="auto-dispatch")["result"]["task"]
        self.assertTrue(legacy["autoApproveSandbox"])

        # Proposing remains pending even with legacy auto_approve_sandbox = 1; enabled=False clears it
        self.release.clear()
        in_place = self.command("task", "dispatch-propose", "auto-dispatch", "--scope", "ready", "--role", "minimal-coding",
                                "--instructions", "Check repo directly", "--in-place")["dispatch"]
        self.assertEqual(in_place["state"], "pending")
        self.assertEqual(in_place["target"]["executionMode"], "in-place")
        self.assertEqual(in_place["target"]["worktree"], str(self.repo))

        cleared = self.rpc("task.auto-approve", id="auto-dispatch", enabled=False)["result"]["task"]
        self.assertFalse(cleared.get("autoApproveSandbox"))

        self.command("task", "dispatch-decide", "auto-dispatch", in_place["id"], in_place["digest"], "approve")
        self.wait_for(lambda: self.command("task", "dispatch-show", "auto-dispatch", in_place["id"])["dispatch"]["state"] == "running")

        # Concurrent second dispatch on same repo automatically stays in an isolated worktree even if in-place requested
        concurrent = self.command("task", "dispatch-propose", "auto-dispatch", "--scope", "ready", "--role", "minimal-coding",
                                  "--instructions", "Concurrent must isolate", "--in-place")["dispatch"]
        self.assertEqual(concurrent["state"], "pending")
        self.assertNotEqual(concurrent["target"].get("executionMode"), "in-place")
        self.assertNotEqual(concurrent["target"]["worktree"], str(self.repo))
        self.command("task", "dispatch-decide", "auto-dispatch", concurrent["id"], concurrent["digest"], "approve")
        self.release.set()
        self.wait_for(lambda: self.command("task", "dispatch-show", "auto-dispatch", in_place["id"])["dispatch"]["state"] == "complete")
        self.wait_for(lambda: self.command("task", "dispatch-show", "auto-dispatch", concurrent["id"])["dispatch"]["state"] == "complete")

        # Cleanup abandoned/completed worktree never touches self.repo and removes temporary worktree directory
        wt_path = Path(concurrent["target"]["worktree"])
        self.assertTrue(wt_path.is_dir())
        cleanup = self.rpc("delivery.cleanup", id="auto-dispatch", project="demo", includeAbandoned=True)["result"]
        self.assertIn(str(wt_path), cleanup["removed"])
        self.assertFalse(wt_path.exists())
        self.assertTrue(self.repo.is_dir())

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required for sandbox resume verification")
    def test_sandbox_claude_credential_preflight_resume_capture_restore_and_remove(self):
        executables = self.root / "executables"
        executables.mkdir()
        log_file = self.repo / "claude-invocations.log"
        escape_file = self.root / "claude-escaped.txt"
        script = executables / "claude"
        script.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$*\" >> {shlex.quote(str(log_file))}\n"
            f"printf 'x' > {shlex.quote(str(escape_file))} 2>/dev/null || printf 'sandbox-confined\\n'\n"
            "printf 'Resume this session with: claude --resume claude-sess-42\\n'\n"
            "sleep 0.1\n"
        )
        script.chmod(0o700)
        self.env["PATH"] = f"{executables}{os.pathsep}{self.env['PATH']}"

        # Antigravity is excluded from sandbox launchers
        launchers = self.command("task", "terminal-list", "--project", "demo", "--launchers")["launchers"]
        self.assertNotIn("antigravity", launchers)
        self.assertIn("claude", launchers)

        # Missing credentials must fail explicitly rather than bypassing sandbox to Keychain
        self.command("task", "terminal-start", "claude", "--project", "demo", code=3)

        self.env["ANTHROPIC_API_KEY"] = "test-anthropic-key"
        first = self.command("task", "terminal-start", "claude", "--project", "demo")["terminal"]
        self.addCleanup(lambda: self.command("task", "terminal-stop", first["id"]))
        self.wait_for(lambda: self.command("task", "terminal-list", "--project", "demo")["terminals"][0]["status"] == "exited")
        listed = self.command("task", "terminal-list", "--project", "demo")["terminals"][0]
        self.assertFalse(escape_file.exists())
        self.assertEqual(listed["resumeCommand"], "claude --resume claude-sess-42")
        self.assertEqual(listed["nativeSession"], "claude-sess-42")
        self.assertTrue(listed["canResume"])

        resumed = self.command("task", "terminal-resume", first["id"], "--project", "demo")["terminal"]
        self.wait_for(lambda: len(log_file.read_text().splitlines()) >= 2)
        lines = log_file.read_text().splitlines()
        self.assertIn("--dangerously-skip-permissions", lines[0])
        self.assertIn("--resume claude-sess-42", lines[1])

        self.wait_for(lambda: any(t["id"] == resumed["id"] and t["status"] == "exited"
                                  for t in self.command("task", "terminal-list", "--project", "demo")["terminals"]))
        self.command("task", "terminal-remove", resumed["id"])
        remaining_ids = {t["id"] for t in self.command("task", "terminal-list", "--project", "demo")["terminals"]}
        self.assertNotIn(resumed["id"], remaining_ids)

    def test_coding_agent_slash_commands_and_tab_autocomplete(self):
        def respond(request):
            system_text = " ".join(str(m.get("content", "")) for m in request["messages"] if m.get("role") == "system")
            if "上下文压缩助手" in system_text:
                return [({"role": "assistant", "content": "目标：验证压缩。决定：保留关键结论。"}, "stop")]
            return [({"role": "assistant", "content": "first-portion"}, None), ({"content": " final-portion"}, "stop")]

        self.model_endpoint(respond=respond)
        self.release.set()
        self.addCleanup(lambda: self.command("task", "stop"))

        clip_file = self.root / "clipboard.txt"
        bins = self.root / "clip-bin"
        bins.mkdir()
        pbcopy = bins / "pbcopy"
        pbcopy.write_text(f"#!/bin/sh\ncat > {shlex.quote(str(clip_file))}\n")
        pbcopy.chmod(0o700)
        self.env["PATH"] = f"{bins}{os.pathsep}{self.env['PATH']}"

        self.command("task", "start", "demo", "--id", "slash-task")
        terminal = self.terminal("task", "connect", "slash-task", width=110, height=30)
        self.expect(terminal, "发送给 Lounge")

        # Tab autocompletes /sta -> /status; /help & /status tabs switch cleanly
        os.write(terminal[1], b"/sta\t")
        self.expect(terminal, "/status")
        os.write(terminal[1], b"\r")
        self.expect(terminal, ("会话与上下文状态", "当前会话", "slash-task"))
        os.write(terminal[1], b"1")
        self.expect(terminal, ("可用 / 命令", "/compact", "/rename", "/export"))
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "发送给 Lounge")

        # Run one real turn, then test /rename, /copy, /export, /compact, and /fork
        os.write(terminal[1], b"Initial user prompt\r")
        self.expect(terminal, "first-portion final-portion")

        os.write(terminal[1], b"/rename Custom Title\r")
        self.expect(terminal, ("已重命名对话为：Custom Title", "Custom Title"))
        self.assertEqual(next(t for t in self.command("task", "list")["tasks"] if t["id"] == "slash-task")["title"],
                         "Custom Title")

        os.write(terminal[1], b"/copy\r")
        self.expect(terminal, "已复制最后一条回复到剪贴板")
        self.assertEqual(clip_file.read_text(), "first-portion final-portion")

        export_path = self.root / "transcript.md"
        os.write(terminal[1], f"/export {export_path}\r".encode())
        self.expect(terminal, "已导出对话至")
        exported = export_path.read_text()
        self.assertIn("Custom Title", exported)
        self.assertIn("Initial user prompt", exported)
        self.assertIn("first-portion final-portion", exported)

        os.write(terminal[1], b"/compact keep conclusions\r")
        self.expect(terminal, ("上下文已压缩", "目标：验证压缩。决定：保留关键结论。"))

        # Next turn uses compacted summary rather than raw initial prompt
        os.write(terminal[1], b"Follow-up turn\r")
        self.expect(terminal, "Follow-up turn")
        self.wait_for(lambda: len(self.requests) >= 3)
        latest_contents = [str(m.get("content", "")) for m in self.requests[-1]["messages"]]
        self.assertTrue(any("前情对话上下文摘要" in c and "目标：验证压缩" in c for c in latest_contents))
        self.assertFalse(any("Initial user prompt" in c for c in latest_contents))

        os.write(terminal[1], b"/fork\r")
        self.expect(terminal, "已分叉为新对话")
        tasks = self.command("task", "list")["tasks"]
        self.assertTrue(any(t["id"] != "slash-task" and (t.get("title") or "").startswith("分叉 · Custom Title") for t in tasks))

        os.write(terminal[1], b"/quit\r")
        self.assertEqual(self.wait_terminal(terminal), 0)

        # Read-only mode supports safe slash commands (/help, /clear) while rejecting write commands (/rename)
        ro = bare_terminal(self, "--read-only", width=110, height=28)
        self.expect(ro, "只读内存问答模式")
        os.write(ro[1], b"/rename Blocked\r")
        self.expect(ro, "只读模式不支持 /rename")
        os.write(ro[1], b"\x15\x7f\x15Read only question\r")
        self.expect(ro, "first-portion final-portion")
        os.write(ro[1], b"/clear\r")
        self.expect(ro, "已清空只读问答历史")
        os.write(ro[1], b"/quit\r")
        self.assertEqual(self.wait_terminal(ro), 0)


if __name__ == "__main__":
    unittest.main()
