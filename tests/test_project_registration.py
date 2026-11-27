import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fixture_sources import commit_fixture, create_perfect_pi_fixture, git


LOUNGE = Path(__file__).resolve().parent.parent


class ProjectRegistrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.sandbox = Path(temporary.name).resolve()
        self.home = self.sandbox / "lounge"
        self.home.mkdir()
        self.device_home = self.sandbox / "device"
        for directory in (".agents", "capabilities", "harnesses", "presets", "skills"):
            shutil.copytree(LOUNGE / directory, self.home / directory, symlinks=True)
        registry = self.home / "skills/resources/implement.json"
        resource = json.loads(registry.read_text())
        source = b"# Isolated Perfect Pi skill\n"
        perfect_pi = resource["perfectPi"]
        perfect_pi["revision"] = create_perfect_pi_fixture(self.device_home, perfect_pi["base"], source)
        perfect_pi["sha256"] = hashlib.sha256(source).hexdigest()
        registry.write_text(json.dumps(resource))
        for directory in (".claude", ".codex", ".kimi-code", "docs", "repos"):
            (self.home / directory).mkdir()
        for file in ("AGENTS.md", "README.md", "docs/retro-ownership.md"):
            shutil.copy2(LOUNGE / file, self.home / file)
        (self.home / ".claude/skills").symlink_to("../.agents/skills")
        self.project = self.sandbox / "project"
        self.project.mkdir()
        self.index = self.home / "repos/projects.md"

    def write_grants(self, *paths):
        directories = [str(path) for path in paths]
        (self.home / "repos/workspaces.txt").write_text(
            "".join(f"{directory}\n" for directory in directories)
        )
        (self.home / ".claude/settings.json").write_text(
            json.dumps({"permissions": {"additionalDirectories": directories}})
        )
        (self.home / ".codex/config.toml").write_text(
            'sandbox_mode = "workspace-write"\n[sandbox_workspace_write]\n'
            f"writable_roots = {json.dumps(directories)}\n"
        )
        (self.home / ".kimi-code/local.toml").write_text(
            f"[workspace]\nadditional_dir = {json.dumps(directories)}\n"
        )

    def check_home(self):
        return subprocess.run(
            [sys.executable, "-B", str(LOUNGE / "tools/check-home.py"), str(self.home)],
            env={**os.environ, "HOME": str(self.device_home)},
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_project_status_supports_the_four_lifecycle_values(self):
        self.write_grants(self.project)
        pointer = f"# Projects\n\n## Project\n\n- 路径：`{self.project}`\n"
        for status in (None, "active", "maintenance", "paused", "archived"):
            with self.subTest(status=status):
                field = f"- 状态：`{status}`\n" if status is not None else ""
                self.index.write_text(pointer + field)
                result = self.check_home()
                self.assertEqual(result.returncode, 0, result.stderr)

        self.index.write_text(pointer + "- 状态：`recently-active`\n")
        result = self.check_home()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("invalid project status", result.stderr)
        self.assertIn("recently-active", result.stderr)

        self.index.write_text(pointer + "- 状态：`active`\n- 状态：`paused`\n")
        result = self.check_home()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("project status requires one pointer and one status field", result.stderr)

    def test_removing_registration_leaves_local_and_remote_code_intact(self):
        git(self.project, "init", "-q")
        source = self.project / "example.txt"
        source.write_text("project source\n")
        revision = commit_fixture(self.project)
        remote = self.sandbox / "remote.git"
        git(self.sandbox, "clone", "-q", "--bare", str(self.project), str(remote))
        git(self.project, "remote", "add", "origin", str(remote))
        source.write_text("uncommitted source change\n")

        self.index.write_text(f"# Projects\n\n## Project\n\n- 路径：`{self.project}`\n")
        self.write_grants(self.project)
        registered = self.check_home()
        self.assertEqual(registered.returncode, 0, registered.stderr)
        self.assertIn("1 project pointers", registered.stdout)

        self.index.write_text("# Projects\n")
        partial = self.check_home()
        self.assertEqual(partial.returncode, 1, partial.stderr)
        self.assertIn("granted directory has no project pointer", partial.stderr)

        self.write_grants()
        removed = self.check_home()
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertIn("0 project pointers and 0 scoped directories", removed.stdout)
        self.assertEqual(source.read_text(), "uncommitted source change\n")
        self.assertEqual(git(self.project, "rev-parse", "HEAD"), revision)
        self.assertEqual(git(self.project, "remote", "get-url", "origin"), str(remote))
        self.assertEqual(git(remote, "rev-parse", "HEAD"), revision)
        self.assertEqual(git(remote, "show", f"HEAD:{source.name}"), "project source")

    def test_unregistered_workspace_stays_untouched(self):
        self.index.write_text("# Projects\n")
        self.write_grants()
        (self.project / "README.md").write_text("project notes\n")

        result = self.check_home()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([path.name for path in self.project.iterdir()], ["README.md"])

    def test_home_is_rejected_as_a_project_grant_even_when_indexed(self):
        self.index.write_text(f"# Projects\n\n## Lounge\n\n- 路径：`{self.home}`\n")
        self.write_grants(self.home)

        result = self.check_home()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"broad directory grant is not allowed: {self.home}", result.stderr)

    def test_container_nested_repository_and_linked_checkout_have_correct_roots(self):
        nested = self.project / "nested repository"
        nested.mkdir()
        git(nested, "init", "--quiet")
        (nested / "AGENTS.md").write_text("# Nested project\n")
        revision = commit_fixture(nested)
        linked = self.sandbox / "linked checkout"
        git(nested, "worktree", "add", "--quiet", "--detach", str(linked), revision)

        container = f"# Projects\n\n## Container\n\n- 路径：`{self.project}`\n"
        worktree = f"\n## Worktree\n\n- 路径：`{linked}`\n"
        self.index.write_text(container + worktree)
        self.write_grants(self.project, linked)
        result = self.check_home()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"nested Git repository is not indexed: {nested}", result.stderr)

        self.index.write_text(container + f"\n## Nested\n\n- 路径：`{nested}`\n" + worktree)
        self.write_grants(self.project, nested, linked)
        result = self.check_home()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("3 project pointers and 3 scoped directories", result.stdout)
        self.assertIn(f"linked worktree {linked} -> main project {nested} (detached HEAD)", result.stdout)
        self.assertFalse((self.project / ".git").exists())
        self.assertEqual((linked / "AGENTS.md").read_text(), "# Nested project\n")

    def test_linked_worktree_can_use_a_bare_main_repository(self):
        git(self.project, "init", "--quiet")
        (self.project / "README.md").write_text("# Project\n")
        revision = commit_fixture(self.project)
        bare = self.sandbox / "bare repository.git"
        git(self.sandbox, "clone", "--quiet", "--bare", str(self.project), str(bare))
        linked = self.sandbox / "linked checkout"
        git(bare, "worktree", "add", "--quiet", "--detach", str(linked), revision)
        self.index.write_text(f"# Projects\n\n## Worktree\n\n- 路径：`{linked}`\n")
        self.write_grants(linked)

        result = self.check_home()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"linked worktree {linked} -> bare main project {bare} (detached HEAD)", result.stdout)
        self.assertIn("1 project pointers and 1 scoped directories", result.stdout)

    def test_linked_worktree_keeps_its_scope_when_main_checkout_is_unavailable(self):
        metadata = self.sandbox / "shared Git directory"
        git(self.project, "init", "--quiet", "--separate-git-dir", str(metadata))
        (self.project / "README.md").write_text("# Project\n")
        commit_fixture(self.project)
        linked = self.sandbox / "linked checkout"
        git(self.project, "worktree", "add", "--quiet", "-b", "task/worktree", str(linked))
        self.project.rename(self.sandbox / "moved main checkout")
        self.index.write_text(f"# Projects\n\n## Worktree\n\n- 路径：`{linked}`\n")
        self.write_grants(linked)

        result = self.check_home()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"linked worktree {linked} -> main checkout unavailable", result.stdout)
        self.assertIn(f"Git common directory {metadata}", result.stdout)
        self.assertIn("branch task/worktree", result.stdout)
        self.assertIn("1 project pointers and 1 scoped directories", result.stdout)

    def test_cross_repo_task_limits_grants_to_the_selected_worktrees(self):
        check_protocol = (
            "import sys\n"
            "from pathlib import Path\n"
            "version = Path('protocol.txt').read_text().strip()\n"
            "assert version in {'v1', 'v2'}, version\n"
            "if len(sys.argv) > 1:\n"
            "    assert version == Path(sys.argv[1]).read_text().strip(), 'protocol mismatch'\n"
            "print(version)\n"
        )
        projects = {}
        for name in ("producer", "consumer"):
            original = self.sandbox / name
            original.mkdir()
            git(original, "init", "--quiet")
            (original / "AGENTS.md").write_text(f"Run {name} checks with `python3 check.py`.\n")
            (original / "check.py").write_text(check_protocol)
            (original / "protocol.txt").write_text("v1\n")
            revision = commit_fixture(original)
            worktree = self.sandbox / f"{name}-task"
            git(original, "worktree", "add", "--quiet", "-b", f"task/{name}", str(worktree))
            (original / "protocol.txt").write_text(f"in-progress on {name}\n")
            projects[name] = original, revision, worktree

        producer = projects["producer"][2]
        consumer = projects["consumer"][2]
        self.index.write_text(
            f"# Task projects\n\n## Producer\n\n- 路径：`{producer}`\n"
            f"\n## Consumer\n\n- 路径：`{consumer}`\n"
        )
        self.write_grants(producer, consumer)
        result = self.check_home()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("2 project pointers and 2 scoped directories", result.stdout)
        for name, (original, _, worktree) in projects.items():
            self.assertIn(f"linked worktree {worktree} -> main project {original} (branch task/{name})", result.stdout)

        claude_settings = self.home / ".claude/settings.json"
        claude_settings.write_text(json.dumps({"permissions": {"additionalDirectories": [
            str(producer), str(consumer), str(projects["producer"][0]),
        ]}}))
        drift = self.check_home()
        self.assertEqual(drift.returncode, 1, drift.stderr)
        self.assertIn("Claude directory grants differ from workspaces", drift.stderr)
        self.write_grants(producer, consumer)

        def run_check(worktree, *arguments):
            return subprocess.run(
                [sys.executable, "-B", "check.py", *map(str, arguments)],
                cwd=worktree, capture_output=True, text=True, timeout=10,
            )

        (producer / "protocol.txt").write_text("v2\n")
        for worktree in (producer, consumer):
            result = run_check(worktree)
            self.assertEqual(result.returncode, 0, result.stderr)
        incompatible = run_check(consumer, producer / "protocol.txt")
        self.assertNotEqual(incompatible.returncode, 0)
        self.assertIn("protocol mismatch", incompatible.stderr)
        (consumer / "protocol.txt").write_text("v2\n")
        compatible = run_check(consumer, producer / "protocol.txt")
        self.assertEqual(compatible.returncode, 0, compatible.stderr)
        self.assertEqual(compatible.stdout.strip(), "v2")

        for name, (original, revision, worktree) in projects.items():
            self.assertEqual((original / "protocol.txt").read_text(), f"in-progress on {name}\n")
            self.assertEqual(git(original, "rev-parse", "HEAD"), revision)
            self.assertEqual(git(worktree, "rev-parse", "HEAD"), revision)
            self.assertEqual(git(worktree, "branch", "--show-current"), f"task/{name}")

    def test_shared_knowledge_requires_a_single_link_to_its_authority(self):
        self.write_grants()
        guide = self.home / "AGENTS.md"
        single_link = "# Test guide\n\n- [Shared guidance](docs/retro-ownership.md)\n"
        guide.write_text(single_link)
        result = self.check_home()
        self.assertEqual(result.returncode, 0, result.stderr)

        for links in ("- [Incorrect target](harnesses/antigravity/README.md)\n", single_link * 2):
            with self.subTest(links=links):
                guide.write_text(links)
                result = self.check_home()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("AGENTS.md must link once to docs/retro-ownership.md", result.stderr)

        guide.write_text(single_link)
        authority = self.home / "docs/retro-ownership.md"
        authority.unlink()
        result = self.check_home()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("missing rebuild or ownership documentation: docs/retro-ownership.md", result.stderr)

        authority.symlink_to("../harnesses/antigravity/README.md")
        result = self.check_home()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("shared knowledge guide must live at docs/retro-ownership.md", result.stderr)

    def test_home_validates_builtin_presets_and_capability_artifacts(self):
        self.write_grants()
        reviewer = self.home / "presets/reviewer.json"
        value = json.loads(reviewer.read_text())
        value["capabilities"].append("shell")
        reviewer.write_text(json.dumps(value))
        (self.home / "capabilities/pdf-text/extract.mjs").unlink()
        (self.home / "harnesses/pi/pdf-text.ts").unlink()

        result = self.check_home()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("built-in Preset reviewer: a read-only Preset cannot grant editing or shell tools", result.stderr)
        self.assertIn("missing Capability resource: capabilities/pdf-text/extract.mjs", result.stderr)
        self.assertIn("missing Capability resource: harnesses/pi/pdf-text.ts", result.stderr)


if __name__ == "__main__":
    unittest.main()
