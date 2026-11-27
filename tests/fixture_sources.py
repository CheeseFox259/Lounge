import json
import os
import subprocess


def git(cwd, *args):
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    ).stdout.strip()


def commit_fixture(repo):
    git(repo, "add", "--all")
    git(
        repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
        "-c", "commit.gpgsign=false", "commit", "--quiet", "--message", "Add fixture source",
    )
    return git(repo, "rev-parse", "HEAD")


def create_perfect_pi_fixture(home, base, source):
    repo = home / "perfect-pi"
    skill = repo / "skills/implement/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_bytes(source)
    (repo / "components.json").write_text(json.dumps({"skills": {"implement": {
        "type": "override",
        "upstream": "mattpocock/skills",
        "baseRef": base,
        "localPath": "skills/implement/SKILL.md",
    }}}))
    git(repo, "init", "--quiet")
    return commit_fixture(repo)
