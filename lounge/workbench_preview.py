from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import posixpath
import re

from tools.skill_preview import (FRONTMATTER, SkillFile, confirm_commit, file_evidence, git_read, propose,
                                 read_tree, relative_links, safe_path, skill_references, upstream_tree)
from tools.skill_resources import RESOURCE_ERRORS, UPSTREAM, require
from tools.skill_workbench import inventory, tree

from .files import checked_path, json_object, read_document
from .inventory import resource_inventory
from .result import LoungeError


SELECTOR = "agent-lounge/perfect-pi-workflow"
ACTIONS = {"adopt", "adapt", "keep-local", "defer", "retire"}
RUNTIME_MANIFESTS = {"package.json", "pyproject.toml", "requirements.txt", "Cargo.toml"}
SKILL_COMMAND = re.compile(r"/skill:([a-z0-9][a-z0-9-]*)")


def tree_digest(files):
    digest = hashlib.sha256()
    for path, entry in sorted(files.items()):
        digest.update(path.encode())
        digest.update(entry.content)
    return digest.hexdigest()


@dataclass(frozen=True)
class Sources:
    upstream: Path
    perfect_pi: Path
    target: str
    perfect_revision: str

    def dependency(self, edition, name, revision):
        if edition == "upstream":
            return upstream_tree(self.upstream, revision, name)
        path = f"skills/{name}"
        return path, read_tree(self.perfect_pi, revision, path, optional=True)


def resource_inputs(layout, source, resource):
    identity = resource["id"]
    owner, name = identity.split("/", 1)
    if identity == SELECTOR:
        document = read_document(layout.product / "skills/resources/implement.json")
        changes = [item for item in document["customizations"] if item["id"] == "perfect-pi-workflow"]
        require(len(changes) == 1, "the Pi implementation selector is missing or ambiguous")
        return {"baseline": changes[0]["baseline"], "localRevision": resource["revision"],
                "localPath": "skills/resources/implement.json", "target": source.target}, {}, {}, {}, changes[0]

    if owner == "matt":
        baseline = resource["revision"]
        confirm_commit(source.upstream, baseline)
        baseline_path, old = upstream_tree(source.upstream, baseline, name)
        require(tree_digest(old) == resource["treeDigest"], f"baseline content differs from inventory for {identity}")
        local_path, local, local_revision = baseline_path, old, baseline
        vendored = checked_path(layout.product, f"skills/upstream/matt/{name}")
        if vendored.exists() or vendored.is_symlink():
            local = tree(vendored)
            local_path = str(vendored.relative_to(layout.product))
            if local != old:
                local_revision = "working-product-copy"
    else:
        local_revision = source.perfect_revision
        confirm_commit(source.perfect_pi, local_revision)
        components = json_object(git_read(source.perfect_pi, "cat-file", "blob", f"{local_revision}:components.json"))
        component = components["skills"][name]
        baseline = component["baseRef"]
        require(component["type"] == "override" and component["upstream"] == UPSTREAM
                and (local_revision != resource["sourceRevision"] or resource["derivedFrom"] ==
                     f"{UPSTREAM}@{baseline}:{component['upstreamRelPath']}"),
                f"pinned Perfect Pi component differs from the inventory for {identity}")
        confirm_commit(source.upstream, baseline)
        baseline_path, old = upstream_tree(source.upstream, baseline, name)
        local_path = f"skills/{name}"
        require(component["localPath"] == f"{local_path}/SKILL.md", f"unexpected Perfect Pi path for {identity}")
        local = read_tree(source.perfect_pi, local_revision, local_path)
    require("SKILL.md" in old and "SKILL.md" in local, f"fixed baseline or local skill is missing for {identity}")
    target_path, new = upstream_tree(source.upstream, source.target, name)
    require(not new or "SKILL.md" in new, f"target has supporting files without a skill for {identity}")
    return {"baseline": baseline, "baselinePath": baseline_path, "localRevision": local_revision,
            "localPath": local_path, "target": source.target, "targetPath": target_path}, old, local, new, None


def selected_inventory(layout, requests):
    facts = resource_inventory(layout).facts
    resources = {item["id"]: item for item in facts["resources"]}
    group_ids = {item["id"]: item["resources"] for item in facts["compatibilityGroups"]}
    groups = [{"id": identity, "resources": group_ids[identity]} for identity in requests if identity in group_ids]
    members = sorted({member for identity in requests for member in group_ids.get(identity, [identity])})
    for identity in members:
        resource = resources.get(identity, {})
        if identity != SELECTOR and (resource.get("kind") != "skill"
                                     or not identity.startswith(("matt/", "perfect-pi/"))):
            raise LoungeError(3, f"No pinned skill maintenance source for {identity}")
    return groups, [resources[identity] for identity in members]


def decision_value(value):
    if isinstance(value, str):
        require(value in ACTIONS, f"unknown resource decision: {value}")
        return value, {}
    require(isinstance(value, dict) and set(value) == {"decision", "files"} and value["decision"] == "adapt"
            and isinstance(value["files"], dict), "adapt requires an exact files object")
    files = value["files"]
    for path, content in files.items():
        safe_path(path)
        require(content is None or isinstance(content, str), f"adapted content must be text or null: {path}")
    return "adapt", files


def review_skill(resource, pins, inputs, choice):
    old, local, new = inputs
    selected, overrides = (None, {}) if choice is None else decision_value(choice)
    files = {}
    evidence = []
    conflicts = []
    if selected == "adopt":
        require(bool(new), f"no target skill to adopt for {resource['id']}")
    for path in sorted(old.keys() | local.keys() | new.keys() | overrides.keys()):
        baseline, current, target = (edition.get(path) for edition in inputs)
        action, entry = propose(baseline, current, target)
        if selected in {"keep-local", "defer"}:
            entry = current
        elif selected == "adopt":
            entry = target
        elif selected == "retire":
            entry = None
        elif path in overrides:
            text = overrides[path]
            mode = (current or target or baseline or SkillFile("100644", b"")).mode
            entry = None if text is None else SkillFile(mode, text.encode())
        elif action == "conflict":
            conflicts.append(path)
        if entry is not None:
            files[path] = entry
        evidence.append({"path": path, "decision": selected or action,
                         "inputs": {"old": file_evidence(baseline), "local": file_evidence(current),
                                    "new": file_evidence(target)}, "result": file_evidence(entry)})
    if not conflicts and files and "SKILL.md" not in files:
        conflicts.append("SKILL.md is required for the retained supporting files")
    if conflicts:
        decision = "conflict"
    elif selected:
        decision = selected
    elif old == new and files == local:
        decision = "unchanged"
    elif not files:
        decision = "retire"
    elif files == new:
        decision = "adopt"
    else:
        decision = "adapt"
    effective = None if decision in {"conflict", "retire"} else pins["baseline"] if decision in {
        "unchanged", "defer", "keep-local",
    } else pins["target"]
    return {**resource, **pins, "decision": decision, "conflicts": conflicts,
            "effectiveBaseline": effective, "files": evidence}, files, old != new or files != local


def resolve_dependencies(source, files, selected, member_pins):
    prepared = dict(files)
    pinned = {}
    references = []
    pending = sorted(path for path in prepared if path.endswith(".md"))
    while pending:
        path = pending.pop()
        edition, name, _ = path.split("/", 2)
        current = f"{edition}/{name}/"
        dependency_revision = source.perfect_revision if edition == "perfect-pi" else (
            pinned[current]["revision"] if current in pinned else member_pins[current]["revision"]
        )
        text = prepared[path].content.decode()
        targets = set()
        if path.endswith("/SKILL.md"):
            header = FRONTMATTER.match(text)
            require(header and re.search(rf"^name:\s*{re.escape(name)}\s*$", header[1], re.MULTILINE)
                    and re.search(r"^description:\s*\S", header[1], re.MULTILINE), f"invalid skill metadata: {path}")
            needed = (set(skill_references(text, name)) | set(SKILL_COMMAND.findall(text))) - {name}
            targets.update(f"{edition}/{skill}/SKILL.md" for skill in needed)
        for link in relative_links(text).values():
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), link))
            safe_path(target)
            require(target.startswith(f"{edition}/") and len(target.split("/")) >= 2,
                    f"escaping skill reference {link} in {path}")
            targets.add(target)
        for target in sorted(targets):
            _, dependency, *_ = target.split("/")
            prefix = f"{edition}/{dependency}/"
            if (edition, dependency) not in selected and dependency != name and (
                prefix not in pinned or pinned[prefix]["revision"] != dependency_revision
            ):
                origin, entries = source.dependency(edition, dependency, dependency_revision)
                require("SKILL.md" in entries, f"missing pinned dependency {target} in {path}")
                added = {prefix + relative: entry for relative, entry in entries.items()}
                if prefix in pinned:
                    require(pinned[prefix]["files"] == inventory(added),
                            f"competing revisions for the pinned dependency {dependency} in {path}")
                else:
                    prepared.update(added)
                    pending.extend(item for item in added if item.endswith(".md"))
                    owner = "matt" if edition == "upstream" else edition
                    pinned[prefix] = {"id": f"{owner}/{dependency}", "path": origin,
                                      "revision": dependency_revision, "files": inventory(added)}
            if (edition, dependency) in selected:
                require(member_pins[prefix]["revision"] is not None,
                        f"required group member {dependency} was retired in {path}")
            require(target in prepared or any(item.startswith(f"{target}/") for item in prepared),
                    f"unresolved combined dependency {target} in {path}")
            references.append({"artifact": path, "target": target,
                               "sourceRevision": pinned.get(prefix, member_pins.get(prefix, {})).get("revision")})
    return (prepared, [pinned[key] for key in sorted(pinned)],
            sorted(references, key=lambda item: (item["artifact"], item["target"])))


def installation_plan(files, dependencies, references):
    scripts, declarations = [], []
    for path, entry in sorted(files.items()):
        file = Path(path)
        if entry.mode == "100755" or entry.content.startswith(b"#!") or file.suffix in {".sh", ".py", ".js", ".mjs", ".ts"}:
            scripts.append(path)
        if file.name == "package.json":
            document = json_object(entry.content)
            scripts.extend(f"{path}#{name}" for name in document.get("scripts", {}))
            declarations.append({"path": path, "requires": {field: document[field] for field in document if field in {
                "dependencies", "optionalDependencies", "peerDependencies", "devDependencies",
            }}})
        elif file.name in RUNTIME_MANIFESTS:
            declarations.append({"path": path, "sha256": entry.sha256})
    return {"pinnedDependencies": dependencies, "references": references, "scripts": scripts,
            "runtimeDependencyDeclarations": declarations,
            "permissions": {"controlledVerification": "native skill read in temporary state",
                            "installation": "owner-scoped inactive Local State writes", "scriptsExecuted": []}}


def preview_inputs(layout, requests, upstream, target, perfect_pi, perfect_revision, choices):
    groups, definitions = selected_inventory(layout, requests)
    confirm_commit(upstream, target)
    revisions = {item["sourceRevision"] for item in definitions if item["id"].startswith("perfect-pi/")}
    require(len(revisions) <= 1, "selected Perfect Pi resources do not share one fixed owner revision")
    declared_revision = next(iter(revisions), "")
    require(perfect_revision is None or declared_revision, "--perfect-pi-ref needs a Perfect Pi skill in the review")
    source = Sources(upstream, perfect_pi, target, perfect_revision or declared_revision)
    selected = set()
    member_pins = {}
    rows, files = [], {}
    changed = False
    customizations = []
    remaining = dict(choices)
    for resource in definitions:
        identity = resource["id"]
        choice = remaining.pop(identity, None)
        pins, old, local, new, selector = resource_inputs(layout, source, resource)
        if selector is not None:
            decision = "keep-local" if choice is None else choice
            require(decision in ("keep-local", "defer", "retire"), "the harness selector is locally owned")
            if decision != "retire":
                customizations.append(selector)
            changed |= decision == "retire"
            rows.append({**resource, **pins, "decision": decision, "conflicts": [], "files": [],
                         "effectiveBaseline": None if decision == "retire" else pins["baseline"],
                         "selector": selector})
            continue
        row, entries, updated = review_skill(resource, pins, (old, local, new), choice)
        owner, name = identity.split("/", 1)
        if owner == "perfect-pi" and pins["localRevision"] != resource["sourceRevision"]:
            historical = pins["localRevision"]
            row.update(inventorySourceRevision=resource["sourceRevision"], sourceRevision=historical, revision=historical,
                       source=resource["source"].replace(resource["sourceRevision"], historical, 1),
                       derivedFrom=f"{UPSTREAM}@{pins['baseline']}:{pins['baselinePath']}/SKILL.md")
        rows.append(row)
        changed |= updated
        edition = "upstream" if owner == "matt" else owner
        selected.add((edition, name))
        prefix = f"{edition}/{name}/"
        member_pins[prefix] = {"revision": row["effectiveBaseline"]}
        files.update({prefix + path: entry for path, entry in entries.items()})
    require(not remaining, f"decisions for resources outside the review: {', '.join(sorted(remaining))}")
    if any(row["conflicts"] for row in rows):
        state = "NEEDS_REPAIR"
    elif changed:
        state = "PENDING_REVIEW"
    else:
        state = "NO_CHANGES"
    diagnostics = [f"Resolve {row['id']}: {', '.join(row['conflicts'])}" for row in rows if row["conflicts"]]
    dependencies, references = [], []
    if state == "PENDING_REVIEW":
        try:
            files, dependencies, references = resolve_dependencies(source, files, selected, member_pins)
        except RESOURCE_ERRORS as error:
            state = "NEEDS_REPAIR"
            diagnostics.append(str(error))
    editions = {edition for edition, _ in selected}
    harnesses = [harness for edition, harness in (("perfect-pi", "pi"), ("upstream", "kimi")) if edition in editions]
    return {"schemaVersion": 1, "status": state, "groups": groups, "resources": rows,
            "target": target, "artifacts": inventory(files), "customizations": customizations,
            "harnesses": harnesses, "installationPlan": installation_plan(files, dependencies, references),
            "diagnostics": diagnostics}, files
