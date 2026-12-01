from __future__ import annotations


FIELDS = {
    "harness": ["harness", "Harness", "codex"],
    "task": ["task", "Task ID", ""],
    "revision": ["revision", "Exact revision (optional)", ""],
}


def action(identity, title, *, fields=(), read=False):
    return {"id": identity, "title": title, "fields": [list(field) for field in fields], "read": read}


def global_actions(module: int) -> list[dict]:
    if module == 1:
        return [action("project-add", "Register project", fields=(["id", "Project ID", ""], ["path", "Project path", ""],
                       ["category", "Category", "applications"], ["guidance", "Guidance", ""]))]
    if module == 2:
        return [
            action("preset-create", "Create Preset draft", fields=(["id", "namespace/name", ""],
                   ["name", "Display name", ""], ["source", "From blank/current/Preset", "blank"])),
            action("preset-import", "Import inactive Preset", fields=(["bundle", "Bundle path", ""],)),
        ]
    if module == 3:
        return [action("capability-add", "Register Capability", fields=(["definition", "Definition JSON", ""],))]
    if module == 5:
        return [action("bookshelf-add", "Add shared note", fields=(["id", "Note path", ""], ["draft", "Draft path", ""]))]
    if module == 6:
        return [
            action("doctor", "Run doctor", read=True),
            action("live", "Probe live Harness and dependency versions", read=True),
            action("install", "Install or adopt Product", fields=(["bundle", "Bundle directory", ""],
                   ["bin_dir", "Executable directory", ""], ["harness", "Harness (optional)", ""])),
            action("upgrade", "Upgrade Product", fields=(["bundle", "Bundle directory", ""],)),
            action("uninstall", "Uninstall Product-owned entries"),
        ]
    return []


def object_actions(module: int, entry: dict) -> list[dict]:
    if module == 1:
        detail = entry["detail"]
        return [
            action("project-update", "Update registration", fields=(["path", "Path", detail["path"]],
                   ["name", "Display name", detail["name"]], ["category", "Category", detail["category"]],
                   ["lifecycle", "Lifecycle", detail["lifecycle"] or "active"],
                   ["guidance", "Guidance", detail["guidance"] or ""])),
            action("project-grant", "Grant device operations", fields=(FIELDS["harness"],
                   ["operations", "Operations", "read,write,shell"])),
            action("project-revoke", "Revoke device grant", fields=(FIELDS["harness"],)),
            action("project-remove", "Remove registration (never source)"),
        ]
    if module == 2:
        if entry["detail"].get("draft"):
            return [action("preset-save", "Save reviewed draft")]
        return [
            action("preset-install", "Prepare without activating", fields=(FIELDS["harness"], FIELDS["revision"])),
            action("preset-use", "Select for approved task", fields=(FIELDS["task"], FIELDS["harness"],
                   ["fallback", "Allow fallback (yes/no)", "no"])),
            action("preset-default", "Set future Harness default", fields=(FIELDS["harness"], FIELDS["revision"])),
            action("preset-export", "Export portable Preset", fields=(["output", "New output path", ""], FIELDS["revision"])),
            action("preset-rollback", "Select earlier Home revision", fields=(["revision", "Exact revision", ""],)),
            action("preset-repair", "Repair exact prepared revision", fields=(FIELDS["harness"],
                   ["revision", "Exact revision", ""])),
            action("preset-remove", "Remove unreferenced revision", fields=(["revision", "Exact revision", ""],)),
        ]
    if module == 3:
        return [
            action("capability-install", "Prepare fixed Capability"),
            action("capability-use", "Acquire for task", fields=(FIELDS["task"], FIELDS["harness"],
                   ["input", "Project-relative input", ""], ["output", "New project-relative output", ""],
                   ["allow_script", "Allow script (yes/no)", "no"])),
            action("capability-invoke", "Invoke approved document handoff", fields=(FIELDS["task"], FIELDS["harness"],
                   ["operation", "Operation (read/write)", "read"], ["approval", "Approved invocation guard", ""],
                   ["text", "DOCX paragraph (optional)", ""], ["sheet", "XLSX sheet (optional)", ""],
                   ["range", "XLSX range (optional)", ""], ["sum", "Sum numeric cells (yes/no)", "no"])),
            action("capability-release", "Release task acquisition", fields=(FIELDS["task"], FIELDS["harness"])),
            action("capability-update", "Update from fixed definition", fields=(["definition", "Definition JSON", ""],)),
            action("capability-repair", "Prepare registered revision again"),
            action("capability-remove", "Remove registration"),
        ]
    if module == 4:
        return [
            action("maintain-check", "Check fixed resource without changes", read=True),
            action("maintain-preview", "Preview upstream candidate", fields=(["upstream_repo", "Local upstream Git", ""],
                   ["ref", "Full target commit", ""], ["decisions", "Decisions JSON (optional)", ""])),
            action("maintain-verify", "Verify exact candidate", fields=(["candidate", "Candidate directory", ""],)),
            action("maintain-install", "Install verified candidate inactive", fields=(["candidate", "Candidate directory", ""],
                   ["owners", "Owners", "perfect-pi,upstream"])),
            action("maintain-health", "Check installed revision", fields=(["revision", "Revision digest", ""],), read=True),
            action("maintain-use", "Exercise installed revision", fields=(["revision", "Revision digest", ""], FIELDS["harness"])),
            action("maintain-repair", "Repair installed owner projection", fields=(["revision", "Revision digest", ""],
                   ["owners", "Owners (optional)", ""])),
            action("maintain-rollback", "Roll back Workbench default", fields=(["revision", "Revision digest", ""],)),
            action("maintain-remove", "Remove unreferenced revision", fields=(["revision", "Revision digest", ""],)),
        ]
    if module == 5:
        return [action("bookshelf-update", "Update from candidate draft", fields=(["draft", "Draft path", ""],)),
                action("bookshelf-remove", "Remove shared note")]
    return []


def arguments(identity: str, entry: dict, value: dict) -> list[str]:
    identity = identity.replace("_", "-")
    if identity == "project-add":
        argv = ["project", "add", value["id"], "--path", value["path"]]
        for field, option in (("category", "--category"), ("guidance", "--guidance")):
            if value.get(field):
                argv.extend([option, value[field]])
        return argv
    if identity == "project-update":
        argv = ["project", "update", entry["id"], "--path", value["path"], "--name", value["name"],
                "--category", value["category"], "--lifecycle", value["lifecycle"]]
        if value.get("guidance"):
            argv.extend(["--guidance", value["guidance"]])
        return argv
    if identity == "project-grant" or identity == "door-scope":
        argv = ["project", "grant", entry["id"], "--harness", value["harness"]]
        for operation in value["operations"].split(","):
            argv.extend(["--operation", operation.strip()])
        return argv
    if identity == "project-revoke":
        return ["project", "revoke", entry["id"], "--harness", value["harness"]]
    if identity == "project-remove":
        return ["project", "remove", entry["id"]]
    if identity == "preset-create":
        return ["preset", "create", value["id"], "--name", value["name"], "--from", value["source"]]
    if identity == "preset-import":
        return ["preset", "import", value["bundle"]]
    if identity == "preset-save":
        return ["preset", "save", entry["id"]]
    if identity.startswith("preset-"):
        operation = identity.removeprefix("preset-")
        argv = ["preset", operation, entry["id"]]
        if operation in {"install", "default", "repair"}:
            argv.extend(["--harness", value["harness"]])
        if operation == "use":
            argv.extend(["--harness", value["harness"], "--task", value["task"]])
            if value.get("fallback") == "yes":
                argv.append("--allow-fallback")
        if value.get("revision"):
            argv.extend(["--revision", value["revision"]])
        if operation == "export":
            argv.extend(["--output", value["output"]])
        return argv
    if identity == "capability-add":
        return ["capability", "add", value["definition"]]
    if identity.startswith("capability-"):
        operation = identity.removeprefix("capability-")
        argv = ["capability", operation, entry["id"]]
        if operation in {"use", "release", "invoke"}:
            argv.extend(["--harness", value["harness"], "--task", value["task"]])
        if operation == "use":
            for field, option in (("input", "--input"), ("output", "--output")):
                if value.get(field):
                    argv.extend([option, value[field]])
            if value.get("allow_script") == "yes":
                argv.append("--allow-script")
        if operation == "invoke":
            argv.extend(["--operation", value["operation"], "--approval", value["approval"]])
            if value.get("text"):
                argv.extend(["--text", value["text"]])
            if value.get("sheet"):
                argv.extend(["--sheet", value["sheet"], "--range", value["range"]])
            if value.get("sum") == "yes":
                argv.append("--sum")
        if operation == "update":
            argv.extend(["--from", value["definition"]])
        return argv
    if identity == "maintain-check":
        return ["maintain", "check", entry["id"]]
    if identity.startswith("maintain-"):
        operation = identity.removeprefix("maintain-")
        target = value.get("candidate") or value.get("revision") or entry["id"]
        argv = ["maintain", operation, target]
        if operation == "preview":
            argv.extend(["--upstream-repo", value["upstream_repo"], "--ref", value["ref"]])
            if value.get("decisions"):
                argv.extend(["--decisions", value["decisions"]])
        for owner in value.get("owners", "").split(","):
            if owner.strip():
                argv.extend(["--owner", owner.strip()])
        if operation == "use":
            argv.extend(["--harness", value["harness"]])
        return argv
    if identity == "bookshelf-add":
        return ["bookshelf", "add", value["id"], "--from", value["draft"]]
    if identity == "bookshelf-update":
        return ["bookshelf", "update", entry["id"], "--from", value["draft"]]
    if identity == "bookshelf-remove":
        return ["bookshelf", "remove", entry["id"]]
    if identity == "doctor":
        return ["doctor"]
    if identity == "live":
        return ["maintain", "inventory", "--live"]
    if identity == "install":
        argv = ["install", "--from", value["bundle"], "--bin-dir", value["bin_dir"]]
        if value.get("harness"):
            argv.extend(["--harness", value["harness"]])
        return argv
    if identity == "upgrade":
        return ["upgrade", "--from", value["bundle"]]
    if identity == "uninstall":
        return ["uninstall"]
    raise ValueError(f"Unknown Lounge action {identity}")
