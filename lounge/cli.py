from __future__ import annotations

import argparse
from dataclasses import asdict
from pathlib import Path
import sys

from .layout import Layout
from . import access, capabilities, handoff, home_setup, inventory, knowledge, preset_sessions, presets, product, project_launch, projects, recovery, settings, status, task_runtime
from .contracts import performance_record, support_record
from .files import read_document
from .g1_performance import launch_performance
from .g1_support import support_targets
from .result import LoungeError, Result


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def error(self, message):
        raise LoungeError(2, message)


MODULES = {
    "bookshelf": "Bookshelf  Shared knowledge",
    "project": "Noticeboard  Project registration and device grants",
    "maintain": "Workbench  Resource inventory and maintenance",
    "capability": "Toolbox  Discover and acquire capabilities",
    "preset": "Wardrobe  Preset definitions, selection, and recovery",
    "door": "Door  Status, native entry, handoff, and product lifecycle",
}


def change_flags(parser):
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--apply", metavar="PLAN_DIGEST", help="apply the exact previously reviewed plan")
    group.add_argument("--dry-run", action="store_true", help="preview without writing any state")


def operations(commands, specs, global_flags):
    for name, description, identity, changes in specs:
        parser = commands.add_parser(name, parents=[global_flags], help=description, description=description)
        if identity:
            parser.add_argument(identity, nargs="?" if name in {"search", "default"} else None)
        if changes:
            change_flags(parser)
        yield name, parser


def _add_workspace_flags(parser, *, prefix: str = "", default_suppress: bool = False):
    extra = {"default": argparse.SUPPRESS} if default_suppress else {}
    parser.add_argument("--project", dest=f"{prefix}project", help="open a registered project environment without starting a task", **extra)
    parser.add_argument("--conversation", "--resume", dest=f"{prefix}conversation", nargs="?", const="",
                        help="open or resume a Lounge conversation ID", **extra)
    parser.add_argument("--approval", dest=f"{prefix}approval", metavar="DIGEST", help="review an exact saved Home Change Plan", **extra)
    parser.add_argument("--read-only", dest=f"{prefix}read_only", action="store_true",
                        help="open ephemeral in-memory read-only Q&A mode without writes", **extra)
    parser.add_argument("--ignore-size", dest=f"{prefix}ignore_size", action="store_true",
                        help="bypass minimum terminal dimension checks", **extra)


def _run_workspace_tui(args, *, task=None, project=None, conversation=None, approval=None,
                       read_only: bool = False, ignore_size: bool = False, project_approvals=None):
    if project_approvals and (task or project):
        raise LoungeError(2, "项目审批使用独立的项目定位参数")
    layout = Layout.discover(getattr(args, "home", None), getattr(args, "source", False))
    if conversation is not None:
        if task or approval or project_approvals:
            raise LoungeError(2, "Conversation mode accepts a Lounge task ID or --project")
        return task_runtime.connect(
            layout, conversation or None, project, as_json=getattr(args, "json", False),
            read_only=read_only, ignore_size=ignore_size,
        )
    if getattr(args, "json", False):
        raise LoungeError(2, "tui is interactive and does not accept --json; use lounge status --json instead")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise LoungeError(3, "The TUI requires an interactive terminal. Use lounge help for the deterministic CLI.")
    settings.check_terminal_size(layout, ignore_size=ignore_size)
    from .tui_data import workspace_target
    target = workspace_target(layout, project_approvals or project, task, approval)
    return task_runtime.connect(
        layout, None, None, read_only=read_only or bool(target.get("historical")),
        workspace=target, ignore_size=ignore_size,
    )


def build_parser():
    flags = Parser(add_help=False, argument_default=argparse.SUPPRESS, allow_abbrev=False)
    flags.add_argument("--home", type=Path, help="select the user's Lounge Home")
    flags.add_argument("--json", action="store_true", help="emit one structured result")
    flags.add_argument("--non-interactive", action="store_true", help="require an explicit prompt for native launch and close its standard input")
    flags.add_argument("--verbose", action="store_true", help="include additional diagnostics")
    flags.add_argument("--source", action="store_true", help="use the source checkout without selecting installed state")

    root = Parser(prog="lounge", description="Agent Lounge unified workspace and Home manager.", parents=[flags],
                  allow_abbrev=False)
    _add_workspace_flags(root, prefix="root_", default_suppress=True)
    commands = root.add_subparsers(dest="command", metavar="COMMAND")
    module_parsers = {}
    for module, description in MODULES.items():
        module_parsers[module] = commands.add_parser(
            module, parents=[flags], help=description, description=description, allow_abbrev=False,
        )
    aliases = {description.split()[0].lower(): name for name, description in MODULES.items()}

    help_command = commands.add_parser("help", parents=[flags], help="show command or module help")
    help_command.add_argument("module", nargs="?")
    commands.add_parser("version", parents=[flags], help="show the product version")
    tui = commands.add_parser("tui", parents=[flags], help="open the interactive terminal interface")
    tui.add_argument("--task", help="open an approved task scope")
    _add_workspace_flags(tui)
    tui.add_argument("--project-approvals", help=argparse.SUPPRESS)
    state = commands.add_parser("status", parents=[flags], help="inspect installed, recorded, or live state")
    state.add_argument("--task", metavar="ID", help="look up one task record")
    state.add_argument("--capability", metavar="ID", help="inspect one optional Capability")
    state.add_argument("--harness", choices=status.HARNESSES, help="filter a Capability acquisition")
    state.add_argument("--effective", action="store_true", help="show effective environment evidence")
    state.add_argument("--live", action="store_true", help="explicitly probe installed Harness versions")
    state.add_argument("--operations", action="store_true", help="list saved Change Plans and operation states")
    commands.add_parser("doctor", parents=[flags], help="diagnose local installation and incomplete changes")
    task_runtime.add_commands(commands, flags)

    lifecycle = [
        ("install", "Install or adopt an existing Home", None, True),
        ("upgrade", "Upgrade from a fixed Product Manifest", None, True),
        ("repair", "Recover an interrupted operation", None, True),
        ("uninstall", "Remove Product-owned entries", None, True),
    ]
    for name, parser in operations(commands, lifecycle, flags):
        if name in ("install", "upgrade"):
            parser.add_argument("--from", dest="bundle", type=Path, help="fixed Product bundle directory")
        if name == "install":
            parser.add_argument("--bin-dir", type=Path, help="user-selected executable directory")
            parser.add_argument("--harness", action="append", choices=status.HARNESSES, help="opt into an adapter")
        if name == "repair":
            parser.add_argument("--operation", metavar="DIGEST", help="identify the interrupted operation")
            parser.add_argument("--rollback", action="store_true", help="restore steps written by the operation")

    project = module_parsers["project"].add_subparsers(dest="action", metavar="ACTION")
    for name, parser in operations(project, [
        ("list", "List registered projects", None, False),
        ("show", "Resolve a registered project", "project", False),
        ("access", "Explain device grants and task scopes", "project", False),
        ("add", "Register a project without changing access", "project", True),
        ("update", "Update a project's navigation and guidance", "project", True),
        ("remove", "Remove a project registration", "project", True),
        ("grant", "Grant a project to a Harness on this device", "project", True),
        ("revoke", "Revoke a project's device grant", "project", True),
        ("permissions", "Explain the effective project, task, and role boundary", "project", False),
    ], flags):
        if name == "show":
            parser.add_argument("--by-id", action="store_true", help="resolve only the registered project ID")
        if name in ("add", "update"):
            parser.add_argument("--path", type=Path)
            parser.add_argument("--category")
            parser.add_argument("--name")
            parser.add_argument("--lifecycle", choices=("active", "maintenance", "paused", "archived"))
            parser.add_argument("--guidance")
        if name in ("grant", "revoke", "permissions"):
            parser.add_argument("--harness", choices=status.HARNESSES, required=True)
        if name == "grant":
            parser.add_argument("--operation", action="append", choices=sorted(access.TASK_SCOPE_OPERATIONS))
        if name == "permissions":
            parser.add_argument("--task", required=True)
            parser.add_argument("--role", required=True, help="built-in role or complete custom Preset identity")

    specs = {
        "bookshelf": [
            ("list", "Find shared knowledge", None), ("show", "Read shared knowledge", "id"),
            ("add", "Add a shared Markdown note", "id"), ("update", "Update a shared Markdown note", "id"),
            ("remove", "Remove a shared Markdown note", "id"),
        ],
        "capability": [
            ("search", "Find optional capabilities", "query"), ("show", "Inspect a capability", "id"),
            ("add", "Register a capability definition", "definition"), ("validate", "Validate a definition", "definition"),
            ("install", "Prepare a capability", "id"), ("use", "Acquire a capability", "id"),
            ("invoke", "Run an approved document handoff", "id"),
            ("release", "Release a capability", "id"), ("update", "Update a capability from a fixed source", "id"),
            ("repair", "Prepare a previously verified capability revision again", "id"),
            ("remove", "Remove a capability registration", "id"),
        ],
        "preset": [
            ("list", "List reference and user Presets", None), ("show", "Inspect a Preset", "id"),
            ("create", "Create a Preset draft", "id"), ("edit", "Edit a draft", "id"),
            ("draft", "Recover the saved Preset draft", "id"),
            ("review", "Review a Preset definition", "id"), ("save", "Save a reviewed revision", "id"),
            ("install", "Prepare a Preset without selecting it", "id"),
            ("use", "Select a Preset", "id"), ("release", "Release a task Preset", "task"),
            ("default", "Inspect or change the startup default", "id"),
            ("restore", "Restore a recorded task environment", "task"), ("export", "Export a portable Preset", "id"),
            ("import", "Import an inactive portable Preset", "bundle"), ("update", "Update a Preset", "id"),
            ("repair", "Diagnose and repair a Preset", "id"), ("rollback", "Select an earlier Preset revision", "id"),
            ("remove", "Remove an unreferenced Preset revision", "id"),
        ],
        "maintain": [
            ("inventory", "Inventory managed resources", None), ("show", "Inspect a resource", "id"),
            ("inspect", "Explain scoped Customizations for a resource", "id"),
            ("check", "Check a resource without changing it", "id"), ("preview", "Review an upstream candidate", "id"),
            ("verify", "Verify an exact candidate", "id"), ("install", "Install a candidate without activating it", "id"),
            ("repair", "Restore an installed resource", "id"), ("rollback", "Roll back an approved resource revision", "id"),
            ("health", "Check an installed Workbench revision", "id"),
            ("use", "Explicitly exercise an installed revision in a native session", "id"),
            ("remove", "Remove an unreferenced installed revision", "id"),
            ("contrast", "Check a fixed native model customization", "id"),
            ("support", "List the G1 Support Record targets", None),
            ("performance", "Inspect G1 baseline and performance limits", None),
            ("support-record", "Validate a Support Record", "file"),
            ("performance-record", "Validate a performance record", "file"),
        ],
        "door": [
            ("list", "List approved task scopes and recorded environments", None),
            ("scope", "Preview an approved task scope", "task"),
            ("launch", "Open a native task", "harness"), ("restore", "Restore a task", "task"),
            ("review", "Run an independent scoped Reviewer", "harness"),
            ("desktop", "Check the scope and resources for a native Desktop task", "task"),
            ("handoff", "Prepare an explicit handoff", "task"),
        ],
    }
    read_only = {"list", "show", "inspect", "search", "validate", "review", "draft", "inventory", "check", "preview",
                 "launch", "invoke", "health", "desktop", "support", "performance", "support-record", "performance-record"}
    for module, entries in specs.items():
        subcommands = module_parsers[module].add_subparsers(dest="action", metavar="ACTION")
        for name, parser in operations(subcommands, [
            (name, description, identity, name not in read_only) for name, description, identity in entries
        ], flags):
            if module == "bookshelf" and name in {"add", "update"}:
                parser.add_argument("--from", dest="draft", required=True, type=Path, help="Markdown draft to review")
            if module == "capability" and name in ("use", "release", "invoke"):
                parser.add_argument("--harness", choices=status.HARNESSES, required=True)
                parser.add_argument("--task", required=True, help="approved task scope identity")
                if name == "invoke":
                    parser.add_argument("--operation", choices=("read", "write"), required=True)
                    parser.add_argument("--approval", required=True, help="exact approved handoff from capability use")
                    parser.add_argument("--text", action="append", default=[], help="paragraph text for an approved write")
                    parser.add_argument("--sheet", help="exact worksheet name for an approved XLSX read")
                    parser.add_argument("--range", dest="cells", help="A1 cell or range for an approved XLSX read")
                    parser.add_argument("--sum", dest="sum_cells", action="store_true", help="sum numeric literals in the XLSX range")
                if name == "use":
                    parser.add_argument("--allow-script", action="store_true", help="review an executable handoff")
                    parser.add_argument("--input", action="append", default=[], metavar="PROJECT_PATH",
                                        help="bind an existing project-relative input to this acquisition")
                    parser.add_argument("--output", action="append", default=[], metavar="PROJECT_PATH",
                                        help="bind a new project-relative output to an approved write route")
            if module == "capability" and name == "update":
                parser.add_argument("--from", dest="definition", type=Path, required=True)
            if module == "preset":
                if name in {"show", "create", "review", "install", "use", "default", "export", "repair", "rollback", "remove"}:
                    parser.add_argument("--revision", help="select an exact definition digest")
                elif name in {"edit", "save", "update"}:
                    parser.set_defaults(revision=None)
                if name in {"use", "release", "restore", "default", "install", "repair"}:
                    parser.add_argument("--harness", choices=status.HARNESSES)
                if name in {"create", "edit", "update"}:
                    parser.add_argument("--from", dest="definition",
                                        help="a definition file, or for create: blank, current, or a Preset identity")
                if name == "create":
                    parser.add_argument("--name", help="the new Preset display name")
                    parser.add_argument("--task", help="existing task for --from current")
                if name == "use":
                    parser.add_argument("--task", required=True, help="select a Preset for an approved task scope")
                    parser.add_argument("--allow-fallback", action="store_true", help="review a native alternative")
                    parser.add_argument("--native-edit", action="store_true",
                                        help="review a new Antigravity CLI project with native editing")
                    parser.add_argument("--allow-degraded", action="store_true", help="accept unavailable optional resources")
                    parser.add_argument("--capability", action="append", default=[], help="include a task's Toolbox acquisition")
                    parser.add_argument("--group", action="append", default=[], help="include an installed Workbench revision digest")
                    parser.add_argument("--native-revision", help="select an exact verified Pi Wardrobe revision")
                if name == "export":
                    parser.add_argument("--output", type=Path, required=True)
                    parser.add_argument("--catalog", type=Path, help="public resource catalog for referenced Customizations")
            if module == "maintain" and name == "preview":
                parser.add_argument("--ref", help="fixed upstream commit")
                parser.add_argument("--also", action="append", default=[], metavar="ID", help="include another resource or group")
                parser.add_argument("--upstream-repo", type=Path, help="local Matt Git object source")
                parser.add_argument("--perfect-pi-repo", type=Path, help="local Perfect Pi Git object source")
                parser.add_argument("--perfect-pi-ref", help="review a specific historical Perfect Pi commit")
                parser.add_argument("--decisions", type=Path, help="JSON resource decisions")
                parser.add_argument("--dry-run", action="store_true", help="review without storing a candidate")
            if module == "maintain" and name in ("install", "repair"):
                parser.add_argument("--owner", action="append", choices=("perfect-pi", "upstream"),
                                    help="select an owner projection for this approval")
            if module == "maintain" and name == "use":
                parser.add_argument("--harness", required=True, choices=("pi", "kimi"))
            if module == "maintain" and name == "contrast":
                parser.add_argument("--perfect-pi-repo", type=Path, help="local Perfect Pi Git object source")
            if module == "maintain" and name == "inspect":
                parser.add_argument("--harness", required=True, choices=("pi", "codex"))
                parser.add_argument("--project", help="project selector")
                parser.add_argument("--task", help="task selector")
                parser.add_argument("--model-preference", help="display the preference separately from the reported native model")
                parser.add_argument("--native-report", type=Path, help="JSON with observed model and writable roots")
                parser.add_argument("--customizations", type=Path, help="JSON array of additional scoped changes")
                parser.add_argument("--perfect-pi-repo", type=Path, help="local Perfect Pi Git object source")
            if module == "maintain" and name == "inventory":
                parser.add_argument("--live", action="store_true", help="probe CLI versions and Antigravity desktop bundle metadata")
            if module == "maintain" and name in {"support", "performance"}:
                parser.add_argument("--harness", choices=status.HARNESSES)
                parser.add_argument("--frontend", choices=("cli", "desktop"))
            if module == "door" and name == "handoff":
                parser.add_argument("--from", dest="notes", type=Path, required=True, help="reviewed JSON task summary")
                parser.add_argument("--from-frontend", choices=("cli", "desktop"), default="cli")
                parser.add_argument("--to", choices=status.HARNESSES, required=True, help="receiving Harness")
                parser.add_argument("--to-frontend", choices=("cli", "desktop"), default="cli")
            if module == "door" and name == "restore":
                parser.add_argument("--harness", choices=status.HARNESSES, help="confirm the recorded Harness")
            if module == "door" and name == "desktop":
                parser.add_argument("--capability", action="append", default=[], help="check an explicitly acquired Capability")
            if module == "door" and name in {"scope", "launch", "review"}:
                parser.add_argument("--project", required=name in {"scope", "review"}, help="registered project identity")
                if name == "scope":
                    parser.add_argument("--harness", choices=status.HARNESSES, required=True)
                    parser.add_argument("--role", required=True, help="built-in role or complete custom Preset identity")
                    parser.add_argument("--operation", action="append", required=True,
                                        choices=sorted(access.TASK_SCOPE_OPERATIONS))
                elif name != "review":
                    parser.add_argument("--preset", help="selected Preset identity")
                if name == "review":
                    parser.add_argument("--task", required=True, help="approved Reviewer task scope identity")
                    parser.add_argument("--preset", default="agent-lounge/reviewer", help="read-only Reviewer Preset identity")
                    parser.add_argument("--revision", help="select an exact Reviewer definition digest")
                    parser.add_argument("--fallback", choices=("codex", "claude", "pi", "kimi"),
                                        help="explicit independent Reviewer alternative for Antigravity")
                    parser.add_argument("--base", required=True, help="base commit or ref")
                    parser.add_argument("--file", required=True, action="append", help="explicit project-relative code file")
                    parser.add_argument("--guidance", default=[], action="append", help="additional project-relative guidance")
                    parser.add_argument("--goal", required=True, help="review objective")
                    parser.add_argument("--model", help="select a native model")
                    parser.add_argument("--provider-config", type=Path, help="Pi provider declaration")
                    parser.add_argument("--authorized", action="store_true", help="authorize this independent one-turn review")
                if name == "launch":
                    parser.add_argument("--task", help="approved task scope identity")
                    parser.add_argument("--prompt", help="run one prompt through the native CLI")
                    parser.add_argument("--model", help="exact model ID from lounge task model-catalog")
                    mode = parser.add_mutually_exclusive_group()
                    mode.add_argument("--clean-session", action="store_true",
                                      help="run a Codex prompt without user configuration or session persistence")
                    mode.add_argument("--plan-session", action="store_true",
                                      help="start Antigravity in sandboxed plan mode from the registered directory")
    return root, module_parsers, aliases


def run(args, root, modules, aliases):
    if not args.command:
        root_opts = {
            key: getattr(args, f"root_{key}")
            for key in ("project", "conversation", "approval", "read_only", "ignore_size")
            if hasattr(args, f"root_{key}")
        }
        if not root_opts and (getattr(args, "json", False) or not sys.stdin.isatty() or not sys.stdout.isatty()):
            return Result({"help": root.format_help()}) if getattr(args, "json", False) else root.print_help()
        return _run_workspace_tui(
            args,
            project=root_opts.get("project"),
            conversation=root_opts.get("conversation"),
            approval=root_opts.get("approval"),
            read_only=bool(root_opts.get("read_only", False)),
            ignore_size=bool(root_opts.get("ignore_size", False)),
        )
    if args.command == "help":
        topic = args.module.lower() if args.module else "all"
        parser = modules.get(aliases.get(topic, topic))
        if topic != "all" and parser is None:
            raise LoungeError(2, f"unknown module {args.module!r}")
        parser = parser or root
        return Result({"help": parser.format_help()}) if getattr(args, "json", False) else parser.print_help()
    if args.command in modules and not args.action:
        parser = modules[args.command]
        return Result({"help": parser.format_help()}) if getattr(args, "json", False) else parser.print_help()
    if args.command == "version":
        return status.version()
    if args.command == "tui":
        return _run_workspace_tui(
            args,
            task=args.task,
            project=args.project,
            conversation=args.conversation,
            approval=args.approval,
            read_only=args.read_only,
            ignore_size=args.ignore_size,
            project_approvals=args.project_approvals,
        )
    layout = Layout.discover(getattr(args, "home", None), getattr(args, "source", False))
    if args.command == "task":
        return task_runtime.run(layout, args)
    if args.command == "status":
        result = status.status(layout, task=args.task, effective=args.effective, live=args.live)
        if args.capability:
            result.facts["capability"] = capabilities.observation(layout, args.capability, task=args.task, harness=args.harness)
            result.unknowns += ("capability.visibility", "capability.activation", "capability.invocation")
        if args.operations:
            from .tui_data import operation_list
            result.facts["operations"] = operation_list(layout).facts["operations"]
        return result
    if args.command == "doctor":
        return status.doctor(layout)
    if args.command == "install":
        return product.install(layout, args.bundle, args.bin_dir, args.harness,
                               dry_run=args.dry_run, approved=args.apply)
    if args.command == "upgrade":
        return product.upgrade(layout, args.bundle, dry_run=args.dry_run, approved=args.apply)
    if args.command == "uninstall":
        return product.uninstall(layout, dry_run=args.dry_run, approved=args.apply)
    if args.command == "repair":
        return recovery.repair(layout, args.operation, args.apply, revert=args.rollback, dry_run=args.dry_run)
    if args.command == "bookshelf":
        if args.action == "list":
            return knowledge.list_notes(layout)
        if args.action == "show":
            return knowledge.show_note(layout, args.id)
        return knowledge.edit_note(layout, args.action, args.id, getattr(args, "draft", None),
                                   approved=args.apply, dry_run=args.dry_run)
    if args.command == "project":
        if args.action == "list":
            return Result({"projects": [asdict(project) for project in projects.projects(projects.indexes(layout.home))]})
        if args.action == "show":
            project = projects.find(projects.indexes(layout.home), args.project, by_id=args.by_id)
            return Result({"project": projects.describe(project),
                           "managedProjectProjection": projects.projection_status(layout, project)},
                          ("independentNativeProjectDiscovery",))
        if args.action == "access":
            from .tui_data import project_access
            return project_access(layout, args.project)
        if args.action == "permissions":
            return access.evaluate(layout, args.project, args.harness, args.task, args.role)
        if args.action in ("grant", "revoke"):
            return access.change_grant(layout, args.action, args.project, args.harness,
                                       getattr(args, "operation", None), approved=args.apply, dry_run=args.dry_run)
        return projects.edit(layout, args.action, args.project, path=getattr(args, "path", None),
                             name=getattr(args, "name", None), category=getattr(args, "category", None),
                             lifecycle=getattr(args, "lifecycle", None), guidance=getattr(args, "guidance", None),
                             approved=args.apply, dry_run=args.dry_run)
    if args.command == "door" and args.action == "list":
        from .tui_data import task_list
        return task_list(layout)
    if args.command == "door" and args.action == "scope":
        return access.scope(layout, args.task, args.project, args.harness, args.role, args.operation,
                            approved=args.apply, dry_run=args.dry_run)
    if args.command == "door" and args.action == "review":
        from .reviewer import run_review
        return run_review(layout, args)
    if args.command == "door" and args.action == "handoff":
        return handoff.plan(layout, args.task, args.notes, args.from_frontend, args.to, args.to_frontend,
                            dry_run=args.dry_run, approved=args.apply)
    if args.command == "door" and args.action == "restore":
        return preset_sessions.task_selection(layout, args)
    if args.command == "door" and args.action == "desktop":
        return handoff.desktop_entry(layout, args.task, args.capability)
    if args.command == "door" and args.action == "launch":
        return project_launch.launch(layout, args.harness, args.project, args.task, args.preset, args.prompt,
                                     as_json=getattr(args, "json", False), clean_session=args.clean_session,
                                     plan_session=args.plan_session, non_interactive=getattr(args, "non_interactive", False),
                                     model=args.model)
    if args.command == "maintain" and args.action in {"support-record", "performance-record"}:
        path = Path(args.file).expanduser().resolve()
        document = read_document(path)
        if document is None:
            raise LoungeError(3, f"Evidence record missing: {path}")
        validator = support_record if args.action == "support-record" else performance_record
        return Result({"record": validator(document)})
    if args.command == "maintain" and args.action == "performance":
        return launch_performance(args.harness, args.frontend)
    if args.command == "maintain" and args.action == "support":
        return support_targets(args.harness, args.frontend)
    if args.command == "maintain" and args.action == "inventory":
        return inventory.resource_inventory(layout, live=args.live)
    if args.command == "maintain" and args.action == "inspect":
        return inventory.inspect_resource(layout, args)
    if args.command == "maintain" and args.action in {"show", "check"}:
        return inventory.check_resource(layout, args.id) if args.action == "check" else inventory.show_resource(layout, args.id)
    if args.command == "maintain":
        from .workbench_groups import run as maintain_resources
        return maintain_resources(layout, args)
    if args.command == "preset":
        return presets.run(layout, args)
    if args.command == "capability":
        if args.action in {"search", "show"}:
            show = args.action == "show"
            return capabilities.discover(layout, args.id if show else args.query, show=show)
        if args.action == "validate":
            return capabilities.validate(layout, args.definition)
        if args.action == "add":
            return capabilities.add(layout, args.definition, approved=args.apply, dry_run=args.dry_run)
        if args.action == "invoke":
            return capabilities.invoke_document(layout, args.id, args.task, args.harness, args.operation, args.approval,
                                                paragraphs=args.text, sheet=args.sheet, cells=args.cells, sum_cells=args.sum_cells)
        if args.action in {"use", "release"}:
            return capabilities.use_or_release(layout, args.action, args.id, args.task, args.harness,
                                               allow_script=getattr(args, "allow_script", False),
                                               inputs=getattr(args, "input", []), outputs=getattr(args, "output", []),
                                               approved=args.apply, dry_run=args.dry_run)
        return capabilities.installation(layout, args.action, args.id, getattr(args, "definition", None),
                                         dry_run=args.dry_run, approved=args.apply)
    operation = " ".join(filter(None, (args.command, getattr(args, "action", None))))
    raise LoungeError(3, f"{operation} is pending its implementation work package")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    as_json = "--json" in argv[: argv.index("--") if "--" in argv else len(argv)]
    root, modules, aliases = build_parser()
    try:
        args = root.parse_args(argv)
        result = run(args, root, modules, aliases)
        if result is not None and getattr(args, "verbose", False):
            result.facts["command"] = " ".join(filter(None, (args.command, getattr(args, "action", None))))
    except LoungeError as error:
        result = Result(diagnostics=(str(error),), next_actions=error.actions, code=error.code)
    except PermissionError as error:
        result = Result(diagnostics=(str(error),), code=3)
    except (ValueError, OSError) as error:
        result = Result(diagnostics=(str(error),), code=1)
    return result.emit(as_json) if result is not None else 0
