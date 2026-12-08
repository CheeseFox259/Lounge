import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

from test_task_session import CLI, TaskSessionFixture


def tool_call(name, arguments, identity):
    return {"index": 0, "id": identity, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}


def content_text(content):
    return content if isinstance(content, str) else "".join(part["text"] for part in content if part["type"] == "text")


def plan_content(plan):
    return {key: value for key, value in plan.items()
            if key not in {"operationId", "digest", "createdAt", "expiresAt", "approvable"}}


@unittest.skipUnless(shutil.which("node") and (CLI.parents[1] / "runtime/node_modules/@earendil-works/pi-tui").is_dir(),
                     "Install the locked task runtime with npm ci --prefix runtime")
class HomeChangePlanTest(TaskSessionFixture, unittest.TestCase):
    def ask(self, terminal, prompt, name, arguments):
        identity = f"call_{len(self.model_calls) + 1}"
        self.model_calls[prompt] = (name, arguments, identity)
        os.write(terminal[1], prompt.encode() + b"\r")
        self.expect(terminal, f"Fixture received {identity}")
        reply = next(request for request in reversed(self.requests)
                     if request["messages"][-1].get("tool_call_id") == identity)
        return json.loads(content_text(reply["messages"][-1]["content"]))

    def assert_matching_plan(self, conversational, conventional):
        self.assertEqual(plan_content(conversational), plan_content(conventional))
        saved = next(item for item in self.command("status", "--operations")["operations"]
                     if item["digest"] == conversational["digest"])
        self.assertEqual(saved["plan"], {key: value for key, value in conversational.items()
                                         if key not in {"digest", "approvable"}})

    def home_files(self):
        return {path.relative_to(self.home): path.read_bytes()
                for path in self.home.rglob("*") if path.is_file()}

    def conversation(self):
        self.model_calls = {}

        def respond(request):
            message = request["messages"][-1]
            if message["role"] == "tool":
                return [({"role": "assistant", "content": f"Fixture received {message['tool_call_id']}"}, None),
                        ({}, "stop")]
            name, arguments, identity = self.model_calls[content_text(message["content"])]
            return [({"role": "assistant", "tool_calls": [tool_call(name, arguments, identity)]}, None),
                    ({}, "tool_calls")]

        self.model_endpoint(respond)
        self.addCleanup(lambda: self.command("task", "stop"))
        terminal = self.terminal("task", "connect", "--project", "demo")
        self.expect(terminal, "发送给 Lounge")
        return terminal

    def test_conversation_and_home_controls_share_the_project_plan(self):
        terminal = self.conversation()
        before = self.home_files()
        registered = self.ask(terminal, "查看 demo 的项目登记", "home_project_read", {"id": "demo"})
        self.assertEqual(registered["facts"], self.command("project", "show", "demo"))
        response = self.ask(
            terminal, "把 demo 的项目登记改名为新的项目名称", "home_project_preview",
            {"action": "update", "id": "demo", "name": "新的项目名称"},
        )
        conversational = response["facts"]["plan"]
        self.assertEqual(self.command("project", "show", "demo")["project"]["name"], "demo")
        conventional = self.command("project", "update", "demo", "--name", "新的项目名称")["plan"]
        self.assert_matching_plan(conversational, conventional)
        self.assertEqual(self.home_files(), before)
        task = self.command("task", "list")["tasks"][0]["id"]
        self.assertEqual(self.command("task", "show", task)["homePlans"][-1]["digest"], conversational["digest"])
        os.write(terminal[1], b"\x03")
        self.assertEqual(self.wait_terminal(terminal), 0)
        self.command("task", "stop")
        terminal = self.terminal("task", "connect", task)
        self.expect(terminal, ("Home 计划", conversational["digest"], "1 待审批"))
        self.assertEqual(self.command("task", "repositories", task)["pendingApprovals"], 1)

        os.write(terminal[1], b"/approvals\r")
        self.expect(terminal, ("更新项目登记", conversational["digest"], "确认并应用此变更计划"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "已应用")
        self.assertEqual(self.command("project", "show", "demo")["project"]["name"], "新的项目名称")
        operations = {item["digest"]: item["state"] for item in self.command("status", "--operations")["operations"]}
        self.assertEqual(operations[conversational["digest"]], "completed")
        self.assertEqual(operations[conventional["digest"]], "awaiting")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, ("更新项目登记", f"指纹 {conversational['digest'][:12]}", "已完成"))
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, ("发送给 Lounge", "0 待审批"))
        self.assertEqual(self.command("task", "repositories", task)["pendingApprovals"], 0)
        removed = self.command("project", "remove", "demo")["plan"]
        self.command("project", "remove", "demo", "--apply", removed["digest"])
        os.write(terminal[1], b"/home\r")
        self.expect(terminal, ("Home 管理台", "2 知识库", "4 变更审批"))
        os.write(terminal[1], b"2")
        self.expect(terminal, ("2 知识库", "新建笔记"))
        os.write(terminal[1], b"4")
        self.expect(terminal, ("4 变更审批", "更新项目登记"))
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "发送给 Lounge")

    def test_bookshelf_rejects_candidate_drift_and_applies_a_new_preview(self):
        terminal = self.conversation()
        name = "team/guide.md"
        markdown = "# Team guide\n\nVerify the shared workflow.\n"
        before = self.home_files()
        notes = self.ask(terminal, "列出共享知识", "home_knowledge_read", {})
        self.assertEqual(notes["facts"], self.command("bookshelf", "list"))

        args = {"action": "add", "id": name, "markdown": markdown}
        result = self.ask(terminal, "准备这份共享知识的添加计划", "home_knowledge_preview", args)
        plan = result["facts"]["plan"]
        source = Path(plan["intent"]["source"])
        self.assertEqual(source.read_text(), markdown)
        self.assertEqual(source.stat().st_mode & 0o077, 0)
        other = self.command("bookshelf", "add", name, "--from", str(source))["plan"]
        self.assert_matching_plan(plan, other)
        self.assertEqual(self.home_files(), before)

        approval = self.terminal("tui", "--approval", plan["digest"], height=46)
        self.expect(approval, ("新增共享知识笔记", plan["digest"], "Verify the shared workflow."))
        source.write_text("Changed after review\n")
        os.write(approval[1], b"a")
        self.expect(approval, "precondition drift")
        self.assertEqual(self.home_files(), before)
        self.command("bookshelf", "add", name, "--from", str(source), "--apply", plan["digest"], code=4)
        os.write(approval[1], b"\x1b")
        self.assertEqual(self.wait_terminal(approval), 0)

        result = self.ask(terminal, "用原内容重新预览共享知识", "home_knowledge_preview", args)
        fresh = result["facts"]["plan"]
        self.assertNotEqual(fresh["digest"], plan["digest"])
        os.write(terminal[1], b"/approvals\r")
        self.expect(terminal, ("新增共享知识笔记", fresh["digest"], "确认并应用此变更计划"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "已应用")
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, ("新增共享知识笔记", f"指纹 {fresh['digest'][:12]}", "已完成"))
        os.write(terminal[1], b"\x1b")
        self.expect(terminal, "发送给 Lounge")
        read = self.ask(terminal, "读取刚批准的共享知识", "home_knowledge_read", {"id": name})
        self.assertEqual(read["facts"], self.command("bookshelf", "show", name))
        self.assertEqual(read["facts"]["content"], markdown)

    def test_preset_definition_read_preview_and_save_use_existing_contracts(self):
        terminal = self.conversation()
        source = "agent-lounge/daily-coding"
        original = self.ask(terminal, "查看 daily-coding Preset", "home_preset_read",
                            {"action": "show", "id": source})
        self.assertEqual(original["facts"], self.command("preset", "show", source))
        before = self.home_files()
        identity = "team/task-planning"
        definition = {**original["facts"]["preset"], "purpose": "Review changes to planning workflows."}
        created = self.ask(
            terminal, "预览团队任务规划 Preset 草稿", "home_preset_preview",
            {"action": "create", "id": identity, "name": "Task Planning", "definition": json.dumps(definition)},
        )
        plan = created["facts"]["plan"]
        conventional = self.command("preset", "create", identity, "--name", "Task Planning",
                                    "--from", plan["intent"]["source"])
        self.assert_matching_plan(plan, conventional["plan"])
        self.assertEqual(created["facts"]["review"], conventional["review"])
        self.assertEqual(self.home_files(), before)

        approval = self.terminal("tui", "--approval", plan["digest"], height=46)
        self.expect(approval, ("创建预设草稿", plan["digest"]))
        os.write(approval[1], b"a")
        self.expect(approval, "已应用")
        review = self.ask(terminal, "审阅刚批准的 Preset 草稿", "home_preset_read",
                          {"action": "review", "id": identity})
        self.assertEqual(review["facts"], self.command("preset", "review", identity))

        before_save = self.home_files()
        result = self.ask(terminal, "预览保存这个 Preset 草稿", "home_preset_preview",
                          {"action": "save", "id": identity})
        saved = result["facts"]["plan"]
        self.assert_matching_plan(saved, self.command("preset", "save", identity)["plan"])
        self.assertEqual(self.home_files(), before_save)
        os.write(terminal[1], b"/approvals\r")
        self.expect(terminal, ("保存预设", saved["digest"], "确认并应用此变更计划"))
        os.write(terminal[1], b"\r")
        self.expect(terminal, "已应用")
        self.assertEqual(self.command("preset", "show", identity)["preset"]["name"], "Task Planning")

    def test_model_has_preview_tools_and_receives_cli_failure_diagnostics(self):
        terminal = self.conversation()
        forbidden = self.ask(terminal, "移除登记并批准变更", "home_project_preview",
                             {"action": "remove", "id": "--apply"})
        self.assertNotEqual(forbidden["status"], "ok")
        self.assertTrue(forbidden["diagnostics"])
        self.assertEqual(self.command("project", "show", "demo")["project"]["name"], "demo")
        self.assertEqual({tool["function"]["name"] for tool in self.requests[0]["tools"]
                          if tool["function"]["name"].startswith("home_")}, {
            "home_project_read", "home_project_preview", "home_knowledge_read", "home_knowledge_preview",
            "home_preset_read", "home_preset_preview",
        })

    def test_home_project_direct_edit_records_change_plan_journal(self):
        extra_repo = self.home.parent / "extra-repo"
        extra_repo.mkdir()
        subprocess.run(["git", "init", "-q", extra_repo], check=True)
        added = self.command("task", "home-project-add", "extra", "--path", str(extra_repo), "--name", "Extra Repo")
        self.assertEqual(added["action"], "add")
        self.assertEqual(added["operation"]["state"], "completed")
        digest = added["plan"]["digest"]
        search_root = getattr(self, "root", self.home.parent)
        self.assertTrue(any(search_root.rglob(f"{digest}.plan.json")))
        journal_path = next(search_root.rglob(f"{digest}.log.json"))
        self.assertEqual(json.loads(journal_path.read_text())["state"], "completed")

        updated = self.command("task", "home-project-update", "extra", "--name", "Extra Updated")
        self.assertEqual(updated["operation"]["state"], "completed")
        self.assertEqual(self.command("project", "show", "extra")["project"]["name"], "Extra Updated")

        removed = self.command("task", "home-project-remove", "extra")
        self.assertEqual(removed["operation"]["state"], "completed")
        self.command("project", "show", "extra", code=3)
