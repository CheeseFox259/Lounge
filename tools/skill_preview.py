from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import posixpath
import re
import tempfile
from urllib.parse import unquote, urlsplit

if __package__:
    from .skill_resources import (
        RESOURCE_ERRORS, SKILL, load_resource, read_json, relative_path, require, run_git_objects, unique_fields,
    )
else:
    from skill_resources import (
        RESOURCE_ERRORS, SKILL, load_resource, read_json, relative_path, require, run_git_objects, unique_fields,
    )


UPSTREAM_PATHS = ("skills/engineering/implement", "skills/implement")
FILE_MODES = {"100644": 0o644, "100755": 0o755}
REVIEW_DECISIONS = {"adopt", "defer", "keep-local", "retire"}
EDITIONS = {"upstream", "perfect-pi"}
DEPENDENCY_SKILLS = ("tdd", "code-review", "verify-product", "setup-matt-pocock-skills")
LINK = re.compile(r"\]\(([^\s)]+)(?:\s+[^)]+)?\)")
FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
COMMIT_ID = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class SkillFile:
    mode: str
    content: bytes

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


def git_read(repo: Path, *args: str) -> bytes:
    result = run_git_objects(repo, *args)
    if result.returncode == 0:
        return result.stdout
    detail = result.stderr.decode(errors="replace").strip()
    raise ValueError(f"cannot read Git objects at {repo} with {' '.join(args)}: {detail}")


def confirm_commit(repo: Path, revision: str) -> None:
    require(COMMIT_ID.fullmatch(revision) is not None, f"expected a full commit SHA: {revision}")
    require(git_read(repo, "cat-file", "-t", revision).strip() == b"commit",
            f"expected a commit object: {revision}")


def read_tree(repo: Path, revision: str, directory: str, *, optional: bool = False) -> dict[str, SkillFile]:
    ref = f"{revision}:{directory}"
    location = git_read(repo, "ls-tree", "-z", revision, "--", directory)
    if not location and optional:
        return {}
    require(location.startswith(b"040000 tree "), f"skill source is not a directory at {ref}")
    entries = {}
    for item in git_read(repo, "ls-tree", "-r", "-z", ref).split(b"\0")[:-1]:
        header, name = item.split(b"\t", 1)
        mode, kind, oid = header.decode().split()
        path = name.decode()
        require(all(part and part not in {".", ".."} and part.casefold() != ".git"
                    for part in path.split("/")), f"invalid skill file path: {path!r}")
        require(mode in FILE_MODES and kind == "blob", f"unsupported Git entry {mode} at {ref}/{path}")
        entries[path] = SkillFile(mode, git_read(repo, "cat-file", "blob", oid))
    return entries


def upstream_tree(repo: Path, revision: str, name: str = SKILL) -> tuple[str | None, dict[str, SkillFile]]:
    paths = (f"skills/engineering/{name}", f"skills/{name}")
    found = [(path, files) for path in paths if (files := read_tree(repo, revision, path, optional=True))]
    require(len(found) <= 1, f"multiple upstream {name} skill directories at {revision}")
    return found[0] if found else (None, {})


def read_inputs(root: Path, upstream: Path, target: str) -> tuple[dict, dict, list]:
    lock = read_json(relative_path(root, "skills/upstream/matt.lock.json"))
    sources, customizations = load_resource(root, lock)
    require((upstream / ".git").exists() or ((upstream / "objects").is_dir() and (upstream / "HEAD").is_file()),
            f"expected a local Git repository at {upstream}")
    baseline = sources["upstream"]["revision"]
    pi_base = sources["perfect-pi"]["upstreamRevision"]
    for revision in dict.fromkeys((target, baseline, pi_base)):
        confirm_commit(upstream, revision)

    old_path, old = upstream_tree(upstream, baseline)
    require("SKILL.md" in old, f"missing registered upstream skill at {baseline}")
    digest = hashlib.sha256()
    for path, entry in sorted(old.items()):
        digest.update(path.encode())
        digest.update(entry.content)
    require(digest.hexdigest() == sources["upstream"]["sha256"],
            f"upstream Git tree does not match the Lounge lock at {baseline}")
    new_path, new = upstream_tree(upstream, target)
    require(not new or "SKILL.md" in new, f"missing SKILL.md in the target directory at {target}")

    pi_repo = Path.home().resolve() / "perfect-pi"
    pi_revision = sources["perfect-pi"]["revision"]
    component = json.loads(git_read(pi_repo, "cat-file", "blob", f"{pi_revision}:components.json"))["skills"][SKILL]
    pi_upstream_path = component["upstreamRelPath"]
    require(pi_upstream_path in {f"{path}/SKILL.md" for path in UPSTREAM_PATHS},
            f"unexpected Perfect Pi upstream skill path: {pi_upstream_path}")
    pi_registered_path = str(Path(pi_upstream_path).parent)
    pi_old_path, pi_old = upstream_tree(upstream, pi_base)
    require("SKILL.md" in pi_old, f"missing recorded Perfect Pi upstream file at {pi_base}:{pi_upstream_path}")
    pi_local_path = f"skills/{SKILL}"
    pi_local = read_tree(pi_repo, pi_revision, pi_local_path)
    require(pi_local["SKILL.md"].sha256 == sources["perfect-pi"]["sha256"],
            "Perfect Pi source differs from its registered content digest")

    pins = {
        "upstream": {"owner": sources["upstream"]["owner"], "repository": str(upstream),
                     "baseline": baseline, "baselinePath": old_path, "baselineSha256": sources["upstream"]["sha256"],
                     "target": target, "targetPath": new_path},
        "perfect-pi": {"owner": sources["perfect-pi"]["owner"], "repository": str(pi_repo),
                       "revision": pi_revision, "path": pi_local_path, "sha256": sources["perfect-pi"]["sha256"],
                       "baseline": pi_base, "baselinePath": pi_old_path,
                       "registeredBaselinePath": pi_registered_path, "target": target, "targetPath": new_path},
    }
    editions = {"upstream": (old, old, new), "perfect-pi": (pi_old, pi_local, new)}
    return pins, editions, customizations


def changed_upstream(editions: dict) -> bool:
    old, _, new = editions["upstream"]
    pi_old, pi_local, pi_new = editions["perfect-pi"]
    return old != new or any(pi_old.get(path) != pi_new.get(path) for path in pi_local)


def file_description(entry: SkillFile | None) -> dict | None:
    return None if entry is None else {"mode": entry.mode, "sha256": entry.sha256}


def merge_text(old: SkillFile, local: SkillFile, new: SkillFile) -> SkillFile | None:
    mode = new.mode if local.mode == old.mode else local.mode
    if old.content == local.content:
        return SkillFile(mode, new.content)
    if new.content in (old.content, local.content):
        return SkillFile(mode, local.content)
    if any(b"\0" in entry.content for entry in (old, local, new)):
        return None
    with tempfile.TemporaryDirectory(prefix="lounge-merge-") as temporary:
        directory = Path(temporary)
        for name, entry in (("old", old), ("local", local), ("new", new)):
            (directory / name).write_bytes(entry.content)
        result = run_git_objects(directory, "merge-file", "--diff3", "-p", "local", "old", "new")
    require(0 <= result.returncode < 128,
            f"git merge-file failed: {result.stderr.decode(errors='replace').strip()}")
    if result.returncode:
        return None
    return SkillFile(mode, result.stdout)


def propose(old: SkillFile | None, local: SkillFile | None, new: SkillFile | None) -> tuple[str, SkillFile | None]:
    if old == new:
        return ("adopt", new) if old == local else ("keep-local", local)
    if local == old or local == new:
        return ("retire", None) if new is None else ("adopt", new)
    if old is not None and local is not None and new is not None:
        if (merged := merge_text(old, local, new)) is not None:
            return "adapt", merged
    return "conflict", None


def read_decisions(path: Path | None) -> dict[str, str]:
    choices = {} if path is None else read_json(path)
    require(isinstance(choices, dict) and all(isinstance(value, str) and value in REVIEW_DECISIONS
                                              for value in choices.values()),
            "decisions must map resource paths to adopt, defer, keep-local or retire")
    return choices


def resolution_options(local: SkillFile | None, new: SkillFile | None) -> list[str]:
    options = ["defer"]
    if local is not None:
        options.append("keep-local")
    if new is not None:
        options.append("adopt")
    elif local is not None:
        options.append("retire")
    return options


def file_evidence(entry: SkillFile | None) -> dict | None:
    if entry is None:
        return None
    try:
        content, encoding = entry.content.decode(), "utf-8"
    except UnicodeDecodeError:
        content, encoding = base64.b64encode(entry.content).decode("ascii"), "base64"
    return {**file_description(entry), "encoding": encoding, "content": content}


def compare(sources: dict, editions: dict, choices: dict[str, str]) -> tuple[list, dict[str, SkillFile]]:
    remaining = dict(choices)
    decisions = []
    artifacts = {}
    for edition, (old, local, new) in editions.items():
        paths = old.keys() | new.keys() if edition == "upstream" else local.keys()
        for path in sorted(paths):
            source = sources[edition]
            old_file, local_file, new_file = old.get(path), local.get(path), new.get(path)
            action, result = propose(old_file, local_file, new_file)
            resource = f"{edition}/{path}"
            choice = remaining.pop(resource, None)
            options = resolution_options(local_file, new_file)
            if choice is not None:
                require(choice in options and (old_file != new_file or choice == "retire"),
                        f"invalid decision {choice} for {resource}")
            conflict = action == "conflict"
            describe = file_evidence if conflict else file_description
            decision = {
                "resource": resource,
                "decision": choice or action,
                "baseline": source["baseline"],
                "target": source["target"],
                "effectiveBaseline": (source["baseline"] if choice == "defer" or action == "keep-local"
                                      else source["target"]),
                "inputs": {"old": describe(old_file), "local": describe(local_file), "new": describe(new_file)},
            }
            if conflict:
                decision["conflict"] = {
                    "impact": f"A required decision for {resource} blocks review of the complete candidate.",
                    "options": options,
                    "resolution": choice,
                }
                if choice is None:
                    decision["effectiveBaseline"] = None
            if choice is not None:
                result = local_file if choice in {"defer", "keep-local"} else new_file
            decisions.append(decision)
            if result is not None:
                artifacts[f"artifacts/{resource}"] = result
    require(not remaining, f"unknown resources in decisions: {', '.join(sorted(remaining))}")
    return decisions, artifacts


def safe_path(value: str) -> Path:
    parts = value.split("/")
    require(all(part and part not in {".", ".."} and part.casefold() != ".git" for part in parts)
            and "\\" not in value and "\0" not in value, f"invalid bundle path: {value!r}")
    return Path(value)


def local_link(value: str) -> str | None:
    url = urlsplit(value.strip("<>"))
    if not url.scheme and not url.netloc and url.path and not url.path.startswith("/"):
        return unquote(url.path)
    return None


def relative_links(body: str) -> dict[str, str]:
    return {match[1]: link for match in LINK.finditer(body) if (link := local_link(match[1])) is not None}


def skill_references(body: str, current: str) -> list[str]:
    return [skill for skill in DEPENDENCY_SKILLS if skill != current
            and re.search(rf"(?<![\w-]){skill}(?![\w-])", body, re.IGNORECASE)]


def dependencies(edition: str, name: str, content: str, source: dict) -> dict[str, SkillFile]:
    require(name in DEPENDENCY_SKILLS, f"unsupported sibling skill dependency: {name}")
    repo = Path(source["repository"])
    if edition == "perfect-pi":
        choices = [f"skills/{name}"]
        revision = source["revision"]
    else:
        choices = [f"skills/engineering/{name}", f"skills/{name}"]
        revision = source["target"]
    matches = [entries for path in choices if (entries := read_tree(repo, revision, path, optional=True))]
    require(len(matches) == 1 and "SKILL.md" in matches[0], f"missing pinned dependency {edition}/{name} ({content})")
    return {f"{edition}/{name}/{path}": entry for path, entry in matches[0].items()}


def resolve_bundle(sources: dict, artifacts: dict[str, SkillFile]) -> dict[str, SkillFile]:
    files = {}
    for path, entry in artifacts.items():
        _, edition, relative = path.split("/", 2)
        require(edition in EDITIONS, f"unknown candidate edition: {edition}")
        files[f"{edition}/{SKILL}/{relative}"] = entry
    require(f"perfect-pi/{SKILL}/SKILL.md" in files, "candidate has no Pi edition to verify")
    pending = [path for path in files if path.endswith(".md")]
    while pending:
        path = pending.pop()
        edition, name, _ = path.split("/", 2)
        body = files[path].content.decode()
        references = {}
        if path.endswith("/SKILL.md"):
            header = FRONTMATTER.match(body)
            require(header is not None and re.search(rf"^name:\s*{re.escape(name)}\s*$", header[1], re.MULTILINE)
                    and re.search(r"^description:\s*\S", header[1], re.MULTILINE),
                    f"invalid skill metadata: {path}")
            references = {f"{edition}/{skill}/SKILL.md": skill for skill in skill_references(body, name)}
        for reference, link in relative_links(body).items():
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), link))
            safe_path(target)
            require(target.startswith(f"{edition}/"), f"escaping skill reference {reference} in {path}")
            references[target] = target.split("/")[1]
        for resolved, skill in references.items():
            if resolved not in files and skill != name and skill in DEPENDENCY_SKILLS:
                added = dependencies(edition, skill, path, sources[edition])
                new_paths = added.keys() - files.keys()
                files.update(added)
                pending.extend(item for item in new_paths if item.endswith(".md"))
            require(resolved in files or any(item.startswith(f"{resolved}/") for item in files),
                    f"unresolved skill dependency {resolved} in {path}")
    return files


def installation_plan(artifacts: dict[str, SkillFile], bundle: dict[str, SkillFile],
                      resolution_error: str | None = None) -> dict:
    scripts = []
    dependencies = []
    pinned = {f"pinned/{path}": entry for path, entry in sorted(bundle.items())
              if path.split("/")[1] != SKILL}
    for path, entry in sorted({**artifacts, **pinned}.items()):
        name = Path(path)
        if entry.mode == "100755" or entry.content.startswith(b"#!") or name.suffix in {".sh", ".py", ".js", ".mjs"}:
            scripts.append(path)
        if name.name == "package.json":
            package = json.loads(entry.content, object_pairs_hook=unique_fields)
            require(isinstance(package, dict), f"invalid package manifest: {path}")
            for field in ("dependencies", "optionalDependencies", "peerDependencies", "devDependencies"):
                if field in package:
                    dependencies.append({"artifact": path, "kind": field, "declarations": package[field]})
            for script in package.get("scripts", {}):
                scripts.append(f"{path}#{script}")
        if name.name in {"pyproject.toml", "requirements.txt", "Cargo.toml"}:
            dependencies.append({"artifact": path, "kind": "dependency-manifest"})
        if name.suffix == ".md":
            text = entry.content.decode()
            for reference in sorted(relative_links(text)):
                dependencies.append({"artifact": path, "kind": "relative-reference", "reference": reference})
        if name.name == "SKILL.md":
            current = SKILL if path.startswith("artifacts/") else path.split("/")[2]
            for skill in skill_references(text, current):
                dependencies.append({"artifact": path, "kind": "skill-reference", "reference": skill})
    return {
        "sources": ["upstream", "perfect-pi"],
        "pinnedFiles": [{"path": path, **file_description(entry)} for path, entry in pinned.items()],
        "resolutionError": resolution_error,
        "dependencies": dependencies,
        "scripts": scripts,
        "compatibility": {"upstream": "Codex workspace skill to verify",
                          "perfect-pi": "Pi override to verify"},
        "risks": ["Review skill instructions, referenced resources and runtime requirements.",
                  "Review any packaged scripts and dependencies before approving execution."],
        "executionApprovalRequired": True,
    }


def candidate_digest(manifest: dict) -> str:
    contents = {key: value for key, value in manifest.items() if key != "candidateDigest"}
    return hashlib.sha256(json.dumps(contents, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def workbench_directory(root: Path) -> Path:
    path = root
    for name in (".scratch", "workbench"):
        path /= name
        require(not path.is_symlink(), f"redirected workbench directory: {path}")
        path.mkdir(mode=0o700, exist_ok=True)
    return path


def write_manifest(location: Path, manifest: dict) -> None:
    with (location / "manifest.json").open("x") as document:
        document.write(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")


def materialize(root: Path, sources: dict, editions: dict, customizations: list,
                choices: dict[str, str]) -> dict:
    decisions, artifacts = compare(sources, editions, choices)
    problems = [
        f"{edition} retains supporting files without SKILL.md. Retain SKILL.md or retire those files."
        for edition in editions
        if any(path.startswith(f"artifacts/{edition}/") for path in artifacts)
        and f"artifacts/{edition}/SKILL.md" not in artifacts
        and not any(row["resource"] == f"{edition}/SKILL.md" and row["decision"] == "conflict" for row in decisions)
    ]
    status = "NEEDS_REPAIR" if problems or any(row["decision"] == "conflict" for row in decisions) else "PENDING_REVIEW"
    bundle, resolution_error = {}, None
    if status == "PENDING_REVIEW":
        try:
            bundle = resolve_bundle(sources, artifacts)
        except RESOURCE_ERRORS as error:
            resolution_error = str(error)
    manifest = {
        "schemaVersion": 1,
        "skill": SKILL,
        "status": status,
        "sources": sources,
        "customizations": customizations,
        "decisions": decisions,
        "artifacts": [{"path": path, **file_description(entry)} for path, entry in artifacts.items()],
        "installationPlan": installation_plan(artifacts, bundle, resolution_error),
        "diagnostics": problems,
    }
    manifest["candidateDigest"] = candidate_digest(manifest)
    with tempfile.TemporaryDirectory(prefix=".building-", dir=workbench_directory(root)) as temporary:
        staging = Path(temporary)
        location = staging.with_name(staging.name.replace(".building-", "candidate-", 1))
        for path, entry in artifacts.items():
            destination = staging / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("xb") as document:
                document.write(entry.content)
            destination.chmod(FILE_MODES[entry.mode])
        write_manifest(staging, manifest)
        staging.rename(location)
    return {"skill": SKILL, "status": status, "workbenchDirectory": str(location),
            "candidateDigest": manifest["candidateDigest"]}


def main() -> int:
    parser = argparse.ArgumentParser(description="Preview a pinned update for a registered Lounge skill.")
    parser.add_argument("skill", choices=[SKILL])
    parser.add_argument("--upstream-repo", type=Path, required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--decisions", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        sources, editions, customizations = read_inputs(root, args.upstream_repo.resolve(), args.target)
        if not changed_upstream(editions):
            print(json.dumps({"skill": SKILL, "status": "NO_CHANGES", "sources": sources}))
            return 0
        choices = read_decisions(args.decisions)
        result = materialize(root, sources, editions, customizations, choices)
        print(json.dumps(result))
        return 0 if result["status"] == "PENDING_REVIEW" else 1
    except RESOURCE_ERRORS as error:
        failure = {
            "schemaVersion": 1,
            "skill": SKILL,
            "status": "INVESTIGATION_FAILED",
            "request": {"upstreamRepository": str(args.upstream_repo.absolute()), "target": args.target,
                        "decisions": None if args.decisions is None else str(args.decisions.absolute())},
            "diagnostics": [str(error)],
        }
        try:
            location = Path(tempfile.mkdtemp(prefix="investigation-", dir=workbench_directory(root)))
            write_manifest(location, failure)
            failure["workbenchDirectory"] = str(location)
        except (ValueError, OSError) as storage_error:
            failure["diagnostics"].append(str(storage_error))
        print(json.dumps(failure, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
