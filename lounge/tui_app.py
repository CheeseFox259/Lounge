from __future__ import annotations

import curses
import json
import subprocess
import textwrap

from .result import LoungeError, Result


MODULES = ("Door", "Noticeboard", "Wardrobe", "Toolbox", "Workbench", "Bookshelf", "System")


def clip(text: str, width: int) -> str:
    import unicodedata
    result = []
    cells = 0
    for character in text:
        if character in "\n\r":
            break
        size = 0 if unicodedata.combining(character) else 2 if unicodedata.east_asian_width(character) in {"W", "F"} else 1
        if cells + size > width:
            break
        result.append(character)
        cells += size
    return "".join(result)


def put(screen, row: int, column: int, text: str, width: int, attr: int = 0) -> None:
    if row < 0 or column < 0 or width <= 0:
        return
    try:
        screen.addstr(row, column, clip(text, width), attr)
    except curses.error:
        pass


def read_key(screen):
    key = screen.get_wch()
    if not isinstance(key, str):
        return key
    special = {"\n": 10, "\r": 13, "\t": 9, "\x1b": 27, "\x7f": 127, "\b": 8}
    if key in special:
        return special[key]
    return ord(key) if ord(key) < 256 else key


def run_tui(layout, module=None, task=None, project=None, read_only=False, approval=None,
            context_project=None) -> Result:
    from .tui_client import quick_starts
    from .tui_data import task_list
    tasks = task_list(layout).facts["tasks"]
    selected = [name.lower() for name in MODULES].index(module) if module else 0
    cursor = 0
    quick = quick_starts(layout)
    if task:
        matches = [index for index, item in enumerate(tasks) if item["task"] == task]
        if not matches:
            raise LoungeError(3, f"Unknown approved task scope: {task}")
        selected, cursor = 0, len(quick) + matches[0]
    if project or context_project:
        from .projects import find, indexes, projects
        catalog = indexes(layout.home)
        project_id = find(catalog, project).id if project else context_project
        selected = 1
        cursor = next((index for index, item in enumerate(projects(catalog)) if item.id == project_id), 0)
    if approval is not None:
        from .tui_data import home_approval
        operation = home_approval(layout, approval)
    import tempfile
    state = {
        "layout": layout, "selected": selected, "cursor": cursor, "tasks": tasks,
        "quick": quick, "pages": {}, "notice": None, "help": False, "read_only": read_only,
        "overlay": None, "operations": [], "operation_cursor": 0, "current_operation": None, "scroll": 0,
        "temporary": tempfile.TemporaryDirectory(prefix="lounge-tui-"),
    }
    if approval is not None:
        state.update(overlay="approval", current_operation=operation, operations=[operation])
    while True:
        try:
            action = curses.wrapper(lambda screen: screen_loop(screen, state))
        except KeyboardInterrupt:
            state["temporary"].cleanup()
            return Result()
        if action is None:
            state["temporary"].cleanup()
            return Result({"tui": state["exit_notice"]} if state.get("exit_notice") else {})
        if action["kind"] == "editor":
            from .tui_client import invoke
            completed = subprocess.run(action["argv"], cwd=layout.home)
            if completed.returncode:
                state["notice"] = f"Editor exited {completed.returncode}; no Home change applied"
            else:
                argv = ["bookshelf", "update", action["entry"]["id"], "--from", action["candidate"]]
                result = invoke(layout, argv)
                state["action_entry"] = action["entry"]
                state["action_return"] = "catalog"
                present_action_result(state, result, argv, "Update shared note")
            continue
        if action["kind"] == "native":
            try:
                if action.get("capture"):
                    import tempfile
                    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
                        completed = subprocess.run(action["argv"], cwd=action["cwd"], stdout=output, stderr=errors)
                        output.seek(0)
                        errors.seek(0)
                        stdout = output.read(262144).decode(errors="replace")
                        stderr = errors.read(65536).decode(errors="replace")
                    try:
                        rendered = json.dumps(json.loads(stdout), ensure_ascii=False, indent=2)
                    except ValueError:
                        rendered = stdout
                    state["result_text"] = rendered + (f"\nSTDERR\n{stderr}" if stderr else "")
                    state["overlay"] = "result"
                    state["scroll"] = 0
                else:
                    completed = subprocess.run(action["argv"], cwd=action["cwd"])
                state["notice"] = f"{action['title']} exited {completed.returncode}"
            except KeyboardInterrupt:
                state["notice"] = f"{action['title']} interrupted; native exit state unknown"
            state["tasks"] = task_list(layout).facts["tasks"]
            state["pages"].clear()


def visible_entries(state) -> list[dict]:
    entries = state["pages"].get(state["selected"], [])
    query = state["search"]["text"] if state.get("search") else state.get("filter", "")
    if not query:
        return entries
    folded = query.casefold()
    return [entry for entry in entries if folded in f"{entry['id']} {entry['title']} {entry['subtitle']}".casefold()]


def item_count(state) -> int:
    if state["selected"] == 0:
        return len(state["quick"]) + len(state["tasks"])
    return len(visible_entries(state))


def open_approvals(state) -> None:
    from .tui_data import operation_list
    state["operations"] = operation_list(state["layout"]).facts["operations"]
    state["operation_cursor"] = min(state["operation_cursor"], max(0, len(state["operations"]) - 1))
    state["overlay"] = "approvals"
    state["scroll"] = 0


def approval_key(state, key) -> bool:
    from .tui_client import apply_operation, invoke
    from .tui_data import task_list
    if key == ord("q"):
        return True
    if key == 27:
        if state["overlay"] == "approval":
            open_approvals(state)
        else:
            state["overlay"] = None
        return False
    operations = state["operations"]
    if state["overlay"] == "approvals":
        if key in (curses.KEY_UP, ord("k")):
            state["operation_cursor"] = max(0, state["operation_cursor"] - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            state["operation_cursor"] = min(max(0, len(operations) - 1), state["operation_cursor"] + 1)
        elif key in (curses.KEY_ENTER, 10, 13) and operations:
            state["current_operation"] = operations[state["operation_cursor"]]
            state["overlay"] = "approval"
            state["scroll"] = 0
        elif key == ord("A"):
            state["overlay"] = None
        return False
    if key in (curses.KEY_UP, ord("k")):
        state["scroll"] = max(0, state["scroll"] - 1)
    elif key in (curses.KEY_DOWN, ord("j")):
        state["scroll"] += 1
    elif key == ord("a"):
        if state["read_only"]:
            state["notice"] = "BLOCKED: read-only mode"
            return False
        operation = state["current_operation"]
        try:
            if operation.get("custom_argv"):
                result = invoke(state["layout"], [*operation["custom_argv"], "--apply", operation["digest"]])
            else:
                result = apply_operation(state["layout"], operation)
        except LoungeError as error:
            state["notice"] = f"BLOCKED: {error}"
            return False
        state["notice"] = "; ".join(result.diagnostics) if result.diagnostics else f"{operation['command']} completed"
        if result.code:
            state["notice"] = f"{result.code}: {state['notice']}"
        if operation.get("custom_argv"):
            operation["state"] = "completed" if result.code == 0 else "failed"
        else:
            open_approvals(state)
            digest = operation["digest"]
            state["current_operation"] = next(item for item in state["operations"] if item["digest"] == digest)
            state["overlay"] = "approval"
        state["pages"].clear()
        state["tasks"] = task_list(state["layout"]).facts["tasks"]
        intent = operation["plan"].get("intent", {})
        command = intent.get("command") if isinstance(intent, dict) else None
        if result.code == 0 and command in {"upgrade", "uninstall"}:
            state["exit_notice"] = f"Product {command} completed; restart Agent Lounge."
            return True
        if result.code == 0 and state.get("approval_return") in {"prepare", "task-detail", "catalog", "object"}:
            state["overlay"] = None
            state["current_operation"] = None
            state["approval_return"] = None
    return False


def screen_loop(screen, state) -> dict | None:
    from .tui_client import catalog
    curses.curs_set(0)
    screen.keypad(True)
    layout = state["layout"]
    while True:
        selected = state["selected"]
        if selected and selected not in state["pages"]:
            state["pages"][selected] = catalog(layout, selected)
        draw(screen, state)
        key = read_key(screen)
        if key == 3:
            return None
        if state.get("search"):
            search_key(state, key)
            continue
        if state.get("form"):
            form_key(state, key)
            continue
        if isinstance(key, str):
            continue
        if state["overlay"] == "result":
            if key == ord("q"):
                return None
            if key == 27:
                state["overlay"] = None
                state["force_redraw"] = True
            elif key in (curses.KEY_UP, ord("k")):
                state["scroll"] = max(0, state["scroll"] - 1)
            elif key in (curses.KEY_DOWN, ord("j")):
                state["scroll"] += 1
            continue
        if state["overlay"] == "actions":
            if action_menu_key(state, key):
                return None
            continue
        if state["overlay"]:
            if approval_key(state, key):
                return None
            continue
        if state.get("object"):
            if object_key(state, key):
                return None
            continue
        if state.get("detail"):
            action = detail_key(state, key)
            if action and action.get("kind") == "quit":
                return None
            if action:
                return action
            continue
        if state.get("prepare"):
            action = prepare_key(state, key)
            if action and action.get("kind") == "quit":
                return None
            if action:
                return action
            continue
        if key == ord("/") and selected:
            state["search"] = {"text": ""}
            state["cursor"] = 0
            continue
        if selected == 5 and key == ord("E"):
            action = edit_knowledge_candidate(state)
            if action:
                return action
            continue
        hotkeys = {
            (1, ord("g")): "project-grant", (2, ord("i")): "preset-install",
            (3, ord("i")): "capability-install", (3, ord("g")): "capability-use",
            (3, ord("X")): "capability-release", (4, ord("p")): "maintain-preview",
            (5, ord("e")): "bookshelf-update", (6, ord("d")): "doctor", (6, ord("l")): "live",
        }
        if (selected, key) in hotkeys:
            open_action_identity(state, hotkeys[(selected, key)])
            continue
        if key in (ord("m"), 16):
            open_actions(state)
            continue
        if key == ord("n"):
            if state["read_only"]:
                state["notice"] = "BLOCKED: read-only mode"
            elif selected == 0:
                new_task_form(state)
            else:
                from .tui_actions import global_actions
                available = global_actions(selected)
                if available:
                    open_action(state, available[0])
            continue
        if key == ord("q"):
            return None
        if key == 27:
            state["help"] = False
            state["filter"] = ""
            continue
        if key == ord("A"):
            open_approvals(state)
            continue
        if ord("1") <= key <= ord("7"):
            state["selected"] = key - ord("1")
            state["cursor"] = 0
            state["object"] = None
            state["filter"] = ""
            continue
        if key in (curses.KEY_UP, ord("k")):
            state["cursor"] = max(0, state["cursor"] - 1)
            continue
        if key in (curses.KEY_DOWN, ord("j")):
            state["cursor"] = min(max(0, item_count(state) - 1), state["cursor"] + 1)
            continue
        if key == ord("r"):
            from .tui_data import task_list
            state["pages"].clear()
            state["tasks"] = task_list(layout).facts["tasks"]
            continue
        if key == ord("?"):
            state["help"] = not state["help"]
            continue
        if key in (curses.KEY_ENTER, 10, 13):
            if selected == 0:
                if state["cursor"] < len(state["quick"]):
                    if state["read_only"]:
                        state["notice"] = "BLOCKED: read-only mode"
                        continue
                    entry = state["quick"][state["cursor"]]
                    return {"kind": "native", **entry}
                task_index = state["cursor"] - len(state["quick"])
                if 0 <= task_index < len(state["tasks"]):
                    state["detail"] = state["tasks"][task_index]["task"]
                    state["scroll"] = 0
            else:
                entries = visible_entries(state)
                if entries:
                    state["object"] = entries[state["cursor"]]
                    state["scroll"] = 0


def draw(screen, state) -> None:
    screen.erase()
    if state.pop("force_redraw", False):
        screen.clearok(True)
    layout = state["layout"]
    selected = state["selected"]
    entries = visible_entries(state)
    height, width = screen.getmaxyx()
    status = f" – {state.get('health', 'UNCHECKED')}"
    prefix = " Agent Lounge  Home: "
    available = max(8, width - len(prefix) - len(status) - 2)
    home = str(layout.home)
    if len(home) > available:
        home = home[: max(3, available // 2 - 2)] + "…" + home[-max(3, available // 2 - 1):]
    put(screen, 0, 0, f"{prefix}{home}{status}", width - 1, curses.A_BOLD)
    put(screen, 1, 0, " " + "─" * max(0, width - 2), width - 1)
    if state["read_only"]:
        notice = f" | {state['notice']}" if state["notice"] else ""
        put(screen, 2, 0, f" READ-ONLY: execution disabled{notice}", width - 1, curses.A_BOLD)
    elif state["notice"]:
        put(screen, 2, 0, f" {state['notice']}", width - 1)
    navigation = 22 if width >= 80 else 0
    for index, name in enumerate(MODULES):
        marker = ">" if index == selected else " "
        if navigation:
            put(screen, 3 + index, 1, f"{marker} {index + 1} {name}", navigation - 2,
                curses.A_REVERSE if index == selected else 0)
    column = navigation + 1 if navigation else 0
    content_width = width - column - 1
    title = (f"Search / {state['search']['text']}" if state.get("search")
             else state["form"]["title"] if state.get("form") else "Native result" if state["overlay"] == "result"
             else "Actions / Command palette" if state["overlay"] == "actions" else "Approvals" if state["overlay"]
             else state["object"]["title"] if state.get("object") else f"Environment / {state['detail']}" if state.get("detail")
             else f"Prepare task / {state['prepare']['values']['task']}" if state.get("prepare") else MODULES[selected])
    put(screen, 3, column, f" {title}", content_width, curses.A_BOLD)
    if state.get("form"):
        draw_form(screen, state, column, content_width)
    elif state["overlay"] == "result":
        draw_result(screen, state, column, content_width)
    elif state["overlay"] == "actions":
        draw_actions(screen, state, column, content_width)
    elif state["overlay"]:
        draw_approval(screen, state, column, content_width)
    elif state.get("object"):
        draw_object(screen, state, column, content_width)
    elif state.get("detail"):
        draw_task_detail(screen, state, column, content_width)
    elif state.get("prepare"):
        draw_prepare(screen, state, column, content_width)
    elif state["help"]:
        lines = [" Keyboard help", " 1–7 switch modules", " j/k or arrows move", " Enter open or Quick start",
                 " A approvals", " r reload local state", " q quit", " ? close help"]
        for index, line in enumerate(lines[: height - 7]):
            put(screen, 5 + index, column, line, content_width)
    elif selected == 0:
        draw_door(screen, state, column, content_width)
    else:
        draw_catalog(screen, state, entries, column, content_width)
    footer = " j/k Scroll  Esc Back  q Quit" if state["overlay"] == "approval" else \
             " Enter Review  Esc Close  q Quit" if state["overlay"] == "approvals" else \
             " 1–7 Modules  Enter Open  A Approvals  ? Help  q Quit"
    if state["overlay"] == "approval" and state["current_operation"]["state"] == "awaiting" and not state["read_only"]:
        footer = f" a Apply exact plan{footer}"
    put(screen, height - 2, 0, f" {footer}", width - 1, curses.A_REVERSE)
    screen.refresh()


def draw_catalog(screen, state, entries, column, width) -> None:
    height, _ = screen.getmaxyx()
    if not entries:
        put(screen, 5, column, " No registered objects", width)
    cursor = state["cursor"]
    start = max(0, cursor - max(0, height - 10))
    for row, index in enumerate(range(start, min(len(entries), start + height - 8)), start=5):
        entry = entries[index]
        put(screen, row, column, f"{'> ' if index == cursor else '  '}{entry['title']}  {entry['subtitle']}", width,
            curses.A_REVERSE if index == cursor else 0)


def draw_door(screen, state, column, width) -> None:
    height, _ = screen.getmaxyx()
    quick, tasks, cursor = state["quick"], state["tasks"], state["cursor"]
    put(screen, 5, column, " Quick start / 快速启动", width, curses.A_BOLD)
    if not quick:
        put(screen, 7, column, " No configured native CLI found", width)
    for index, entry in enumerate(quick):
        selected = index == cursor
        put(screen, 7 + index, column, f"{'> ' if selected else '  '}{entry['title']}", width,
            curses.A_REVERSE if selected else 0)
    header = 9 + len(quick)
    if header >= height - 3:
        return
    put(screen, header, column, " Managed tasks / 受管任务", width, curses.A_BOLD)
    if not tasks:
        put(screen, header + 2, column, " No approved task scopes", width)
        return
    for index, task in enumerate(tasks[: max(0, height - header - 4)]):
        environment = task["environment"]
        status = "NO ENVIRONMENT" if environment is None else environment["recovery"].upper()
        selected = index + len(quick) == cursor
        put(screen, header + 2 + index, column,
            f"{'> ' if selected else '  '}{task['task']}  {task['harness']}  {task['role']}  {status}", width,
            curses.A_REVERSE if selected else 0)


def draw_approval(screen, state, column, width) -> None:
    height, _ = screen.getmaxyx()
    if state["overlay"] == "approvals":
        operations = state["operations"]
        if not operations:
            put(screen, 5, column, " No saved Change Plans", width)
        start = max(0, state["operation_cursor"] - max(0, height - 10))
        for row, index in enumerate(range(start, min(len(operations), start + height - 8)), start=5):
            item = operations[index]
            selected = index == state["operation_cursor"]
            put(screen, row, column,
                f"{'> ' if selected else '  '}{item['command']}  {item['state']}  {item['digest'][:12]}", width,
                curses.A_REVERSE if selected else 0)
        return
    operation = state["current_operation"]
    if "diff" not in operation:
        from .tui_data import home_plan_diff
        try:
            operation["diff"] = home_plan_diff(state["layout"], operation)
        except (LoungeError, OSError) as error:
            operation["diff"] = [f"Could not read saved changes: {error}"]
            operation["state"] = "unavailable"
    plan = operation["plan"]
    labels = {"project-directory": "Project identity", "file": "File", "absolute-file": "Absolute file",
              "dependency": "Dependency", "markdown-index": "Index"}
    lines = [f" Approval / {operation['command']}   {operation['state'].upper()}",
             f" Plan digest   {operation['digest']}",
             f" Intent        {json.dumps(plan['intent'], ensure_ascii=False)}",
             f" Expires       {plan.get('expiresAt', 'not applicable')}", " Preconditions"]
    for condition in plan.get("preconditions", []):
        label = labels.get(condition["kind"], condition["kind"])
        lines.append(f"   {label}  {condition.get('path', condition.get('name', ''))}")
        if "expected" in condition:
            lines.append(f"     Expected  {json.dumps(condition['expected'], ensure_ascii=False)}")
    lines.append(" Changes")
    for step in plan["steps"]:
        action = "CREATE" if step["before"] is None else "DELETE" if step["after"] is None else "UPDATE"
        lines.append(f"   {action}  {step['owner']}  {step['path']}")
    lines.extend([f" Permissions    {json.dumps(plan.get('permissions', []), ensure_ascii=False)}",
                  f" External       {json.dumps(plan.get('externalEffects', []), ensure_ascii=False)}",
                  f" Recovery       {json.dumps([step.get('rollback') for step in plan['steps']])}"])
    if operation["diff"]:
        lines.extend([" File diff", *operation["diff"]])
    wrapped = []
    for line in lines:
        wrapped.extend(textwrap.wrap(line, max(20, width - 2), replace_whitespace=False,
                                     drop_whitespace=False) or [""])
    visible = max(1, height - 8)
    start = min(state["scroll"], max(0, len(wrapped) - visible))
    for row, line in enumerate(wrapped[start:start + visible], start=5):
        put(screen, row, column, f" {line}", width)


def new_project_form(state) -> None:
    state["form"] = {
        "kind": "project-add", "title": "Register project", "cursor": 0, "error": None,
        "fields": [["id", "Project ID", ""], ["path", "Project path", ""],
                   ["category", "Category", "applications"], ["guidance", "Guidance entry", ""]],
    }


def new_task_form(state) -> None:
    state["form"] = {
        "kind": "task-new", "title": "New managed task", "cursor": 0, "error": None,
        "fields": [["project", "Project", ""], ["task", "Task ID", ""], ["goal", "Goal", ""],
                   ["harness", "Harness", "codex"], ["preset", "Preset", "daily-coding"],
                   ["operations", "Operations", "read,write,shell"], ["fallback", "Allow fallback (yes/no)", "no"],
                   ["mode", "Mode (interactive/single)", "interactive"]],
    }


def form_key(state, key) -> None:
    from .tui_client import form as build_form
    current = state["form"]
    fields = current["fields"]
    if key == 27:
        state["form"] = None
        return
    if key in (9, curses.KEY_DOWN):
        current["cursor"] = (current["cursor"] + 1) % len(fields)
        return
    if key in (curses.KEY_UP, curses.KEY_BTAB):
        current["cursor"] = (current["cursor"] - 1) % len(fields)
        return
    if key in (curses.KEY_BACKSPACE, 8, 127):
        current.setdefault("touched", set()).add(current["cursor"])
        field = fields[current["cursor"]]
        field[2] = field[2][:-1]
        return
    if key in (curses.KEY_ENTER, 10, 13):
        values = {field[0]: field[2] for field in fields}
        if current["kind"] == "handoff":
            from .tui_client import invoke
            argv = ["door", "handoff", state["detail"], "--from", values["summary"], "--to", values["to"],
                    "--from-frontend", values["from_frontend"], "--to-frontend", values["to_frontend"]]
            try:
                result = invoke(state["layout"], argv)
            except LoungeError as error:
                current["error"] = str(error)
                return
            state["form"] = None
            preview_detail_change(state, result)
            return
        if current["kind"] == "action":
            selected_action = current["action"]
            state["form"] = None
            execute_action(state, selected_action, values)
            return
        if current["kind"] == "task-new":
            if values["mode"] not in {"interactive", "single"} or (values["mode"] == "single" and not values["goal"].strip()):
                current["error"] = "Single mode requires a goal; mode must be interactive or single"
                return
            state["form"] = None
            state["prepare"] = {"values": values, "error": None}
            preview_prepare(state)
            return
        try:
            result = build_form(state["layout"], current["kind"], values)
        except LoungeError as error:
            current["error"] = str(error)
            return
        if result.code:
            current["error"] = "; ".join(result.diagnostics) or f"Failed with exit {result.code}"
            return
        plan = result.facts.get("plan")
        if not plan or not plan.get("approvable"):
            state["notice"] = "No changes required"
            state["form"] = None
            return
        state["form"] = None
        open_approvals(state)
        state["current_operation"] = next(item for item in state["operations"] if item["digest"] == plan["digest"])
        state["overlay"] = "approval"
        state["scroll"] = 0
        return
    if isinstance(key, str) and key.isprintable():
        text = key
    elif isinstance(key, int) and 32 <= key < 256:
        text = chr(key)
    else:
        return
    index = current["cursor"]
    if index not in current.setdefault("touched", set()) and fields[index][2]:
        fields[index][2] = ""
    current["touched"].add(index)
    fields[index][2] += text


def draw_form(screen, state, column, width) -> None:
    form = state["form"]
    for index, (_, label, value) in enumerate(form["fields"]):
        selected = index == form["cursor"]
        put(screen, 5 + index * 2, column, f"{'> ' if selected else '  '}{label}", 22,
            curses.A_REVERSE if selected else 0)
        put(screen, 5 + index * 2, column + 23, value + ("_" if selected else ""), max(10, width - 24))
    if form.get("error"):
        put(screen, 6 + len(form["fields"]) * 2, column, f" ERROR: {form['error']}", width)
    put(screen, 8 + len(form["fields"]) * 2, column, " Tab Next field  Enter Preview Change Plan  Esc Cancel", width)


def preview_prepare(state) -> None:
    from .tui_client import invoke, task_preparation
    try:
        preparation = task_preparation(state["layout"], state["prepare"]["values"])
        if preparation["ready"]:
            state["notice"] = "READY TO LAUNCH"
            return
        step = next(item for item in preparation["steps"] if item["state"] == "NEEDED")
        result = invoke(state["layout"], step["argv"])
    except LoungeError as error:
        state["prepare"]["error"] = str(error)
        return
    if result.code:
        state["prepare"]["error"] = "; ".join(result.diagnostics)
        return
    plan = result.facts.get("plan")
    if not plan or not plan.get("approvable"):
        state["prepare"]["error"] = "The required preparation produced no applicable Change Plan"
        return
    open_approvals(state)
    state["current_operation"] = next(item for item in state["operations"] if item["digest"] == plan["digest"])
    state["overlay"] = "approval"
    state["approval_return"] = "prepare"
    state["scroll"] = 0


def prepare_key(state, key) -> dict | None:
    from .tui_client import managed_launch, task_preparation
    if key == ord("q"):
        return {"kind": "quit"}
    if key == 27:
        state["prepare"] = None
        return None
    if key == ord("p"):
        preview_prepare(state)
        return None
    if key == ord("L"):
        if state["read_only"]:
            state["notice"] = "BLOCKED: read-only mode"
            return None
        preparation = task_preparation(state["layout"], state["prepare"]["values"])
        if not preparation["ready"]:
            state["prepare"]["error"] = "Launch is disabled until every preparation item exists"
            return None
        return managed_launch(state["layout"], state["prepare"]["values"])
    return None


def draw_prepare(screen, state, column, width) -> None:
    from .tui_client import task_preparation
    values = state["prepare"]["values"]
    put(screen, 5, column, f" {values['project']} · {values['harness']} · {values['preset']}", width, curses.A_BOLD)
    try:
        preparation = task_preparation(state["layout"], values)
        for index, step in enumerate(preparation["steps"]):
            put(screen, 7 + index, column, f" [{step['state']}] {step['label']}", width)
        if preparation["ready"]:
            put(screen, 8 + len(preparation["steps"]), column, " READY TO LAUNCH  (L)", width, curses.A_BOLD)
        else:
            put(screen, 8 + len(preparation["steps"]), column, " p Preview next required change", width)
    except LoungeError as error:
        state["prepare"]["error"] = str(error)
    if state["prepare"].get("error"):
        put(screen, 15, column, f" ERROR: {state['prepare']['error']}", width)


def draw_result(screen, state, column, width) -> None:
    height, _ = screen.getmaxyx()
    lines = []
    for line in state.get("result_text", "").splitlines():
        lines.extend(textwrap.wrap(line, max(20, width - 2), replace_whitespace=False,
                                   drop_whitespace=False) or [""])
    visible = max(1, height - 8)
    start = min(state["scroll"], max(0, len(lines) - visible))
    for row, line in enumerate(lines[start:start + visible], start=5):
        put(screen, row, column, f" {line}", width)
    put(screen, height - 2, 0, " Esc Close result  q Quit", width - 1, curses.A_REVERSE)


def preview_detail_change(state, result) -> None:
    if result.code:
        state["notice"] = "; ".join(result.diagnostics)
        return
    plan = result.facts.get("plan")
    if not plan or not plan.get("approvable"):
        state["notice"] = "No changes required"
        return
    open_approvals(state)
    state["current_operation"] = next(item for item in state["operations"] if item["digest"] == plan["digest"])
    state["overlay"] = "approval"
    state["approval_return"] = "task-detail"
    state["scroll"] = 0


def detail_key(state, key) -> dict | None:
    from .tui_client import existing_task_launch, invoke
    task = state["detail"]
    if key == ord("q"):
        return {"kind": "quit"}
    if key == 27:
        state["detail"] = None
        return None
    if key in (curses.KEY_UP, ord("k")):
        state["scroll"] = max(0, state["scroll"] - 1)
        return None
    if key in (curses.KEY_DOWN, ord("j")):
        state["scroll"] += 1
        return None
    if key == ord("H"):
        if state["read_only"]:
            state["notice"] = "BLOCKED: read-only mode"
            return None
        state["form"] = {
            "kind": "handoff", "title": "Explicit Handoff", "cursor": 0, "error": None,
            "fields": [["summary", "Reviewed summary JSON", ""], ["to", "Receiving Harness", "codex"],
                       ["from_frontend", "Source frontend", "cli"], ["to_frontend", "Target frontend", "cli"]],
        }
        return None
    if key == ord("D"):
        try:
            result = invoke(state["layout"], ["door", "desktop", task])
        except LoungeError as error:
            state["notice"] = f"BLOCKED: {error}"
            return None
        state["result_text"] = json.dumps(result.facts, ensure_ascii=False, indent=2)
        state["overlay"] = "result"
        state["scroll"] = 0
        return None
    if key in (ord("X"), ord("R")):
        if state["read_only"]:
            state["notice"] = "BLOCKED: read-only mode"
            return None
        action = "release" if key == ord("X") else "restore"
        try:
            result = invoke(state["layout"], ["preset", action, task])
        except LoungeError as error:
            state["notice"] = f"BLOCKED: {error}"
            return None
        preview_detail_change(state, result)
        return None
    if key == ord("L"):
        if state["read_only"]:
            state["notice"] = "BLOCKED: read-only mode"
            return None
        try:
            return existing_task_launch(state["layout"], task)
        except LoungeError as error:
            state["notice"] = f"BLOCKED: {error}"
    return None


def draw_task_detail(screen, state, column, width) -> None:
    from .preset_sessions import read_receipt
    task = state["detail"]
    scope = next((item for item in state["tasks"] if item["task"] == task), None)
    _, _, receipt = read_receipt(state["layout"], task, optional=True)
    status = "NO ENVIRONMENT" if receipt is None else receipt["recovery"]["state"].upper()
    put(screen, 5, column, f" {status}  {task}", width, curses.A_BOLD)
    if receipt is not None:
        permissions = receipt["permissions"]
        put(screen, 6, column,
            f" Effective: {','.join(permissions['operations'])}  Enforcement: {permissions['enforcement']}", width)
    document = json.dumps({"scope": scope, "environment": receipt}, ensure_ascii=False, indent=2)
    lines = []
    for line in document.splitlines():
        lines.extend(textwrap.wrap(line, max(20, width - 2), replace_whitespace=False,
                                   drop_whitespace=False) or [""])
    height, _ = screen.getmaxyx()
    visible = max(1, height - 10)
    start = min(state["scroll"], max(0, len(lines) - visible))
    for row, line in enumerate(lines[start:start + visible], start=7):
        put(screen, row, column, f" {line}", width)
    put(screen, height - 2, 0, " L Launch  X Release  R Restore  Esc Back  q Quit", width - 1, curses.A_REVERSE)


def current_entry(state):
    if state.get("object"):
        return state["object"]
    entries = visible_entries(state)
    if entries and 0 <= state["cursor"] < len(entries):
        return entries[state["cursor"]]
    return None


def open_actions(state) -> None:
    from .tui_actions import global_actions, object_actions
    entry = current_entry(state)
    actions = object_actions(state["selected"], entry) if entry else []
    actions += global_actions(state["selected"])
    state["actions"] = actions
    state["action_entry"] = entry
    state["action_cursor"] = 0
    state["action_return"] = "object" if state.get("object") else "catalog"
    state["overlay"] = "actions"


def open_action_identity(state, identity: str) -> None:
    from .tui_actions import global_actions, object_actions
    entry = current_entry(state)
    actions = global_actions(state["selected"]) + (object_actions(state["selected"], entry) if entry else [])
    selected_action = next((item for item in actions if item["id"] == identity), None)
    if selected_action is None:
        state["notice"] = f"Action is unavailable in this context: {identity}"
        return
    state["action_entry"] = entry
    state["action_return"] = "object" if state.get("object") else "catalog"
    open_action(state, selected_action)


def open_action(state, selected_action) -> None:
    if state["read_only"] and not selected_action["read"]:
        state["notice"] = "BLOCKED: read-only mode"
        return
    if selected_action["fields"]:
        state["form"] = {
            "kind": "action", "title": selected_action["title"], "action": selected_action,
            "cursor": 0, "error": None,
            "fields": [field.copy() for field in selected_action["fields"]],
        }
        state["overlay"] = None
        return
    state["overlay"] = None
    execute_action(state, selected_action, {})


def action_menu_key(state, key) -> bool:
    if key == ord("q"):
        return True
    if key == 27:
        state["overlay"] = None
        return False
    actions = state["actions"]
    if key in (curses.KEY_UP, ord("k")):
        state["action_cursor"] = max(0, state["action_cursor"] - 1)
    elif key in (curses.KEY_DOWN, ord("j")):
        state["action_cursor"] = min(max(0, len(actions) - 1), state["action_cursor"] + 1)
    elif key in (curses.KEY_ENTER, 10, 13) and actions:
        open_action(state, actions[state["action_cursor"]])
    return False


def execute_action(state, selected_action, values) -> None:
    from .tui_actions import arguments
    from .tui_client import invoke
    try:
        argv = arguments(selected_action["id"], state.get("action_entry") or {}, values)
        result = invoke(state["layout"], argv)
    except (LoungeError, ValueError, KeyError) as error:
        state["notice"] = f"BLOCKED: {error}"
        return
    if selected_action["id"] == "doctor":
        state["health"] = "CHECKED"
    present_action_result(state, result, argv, selected_action["title"])


def present_action_result(state, result, argv, title="Lounge action") -> None:
    plan = result.facts.get("plan")
    if plan and plan.get("approvable"):
        if "intent" in plan and "scope" in plan:
            open_approvals(state)
            operation = next(item for item in state["operations"] if item["digest"] == plan["digest"])
        else:
            operation = {
                "digest": plan["digest"], "command": " ".join(argv[:2]), "state": "awaiting",
                "custom_argv": argv,
                "plan": {
                    "intent": plan.get("intent", plan), "expiresAt": plan.get("expiresAt", "not applicable"),
                    "preconditions": plan.get("preconditions", []), "steps": plan.get("steps", []),
                    "permissions": plan.get("permissions", []), "externalEffects": plan.get("externalEffects", []),
                },
            }
        state["current_operation"] = operation
        state["overlay"] = "approval"
        state["approval_return"] = state.get("action_return", "catalog")
        state["scroll"] = 0
        return
    if plan:
        state["notice"] = "No changes required"
        state["overlay"] = None
        return
    state["result_text"] = json.dumps({"status": result.code, "facts": result.facts,
                                      "unknowns": result.unknowns, "diagnostics": result.diagnostics},
                                     ensure_ascii=False, indent=2)
    state["notice"] = "; ".join(result.diagnostics) if result.diagnostics else f"{title} completed"
    state["overlay"] = "result"
    state["scroll"] = 0
    state["pages"].clear()


def object_key(state, key) -> bool:
    if key == ord("q"):
        return True
    if key == 27:
        state["object"] = None
    elif key == ord("m"):
        open_actions(state)
    elif key in (curses.KEY_UP, ord("k")):
        state["scroll"] = max(0, state["scroll"] - 1)
    elif key in (curses.KEY_DOWN, ord("j")):
        state["scroll"] += 1
    return False


def draw_object(screen, state, column, width) -> None:
    entry = state["object"]
    detail = entry["detail"]
    if state["selected"] == 1:
        from .tui_data import project_access
        detail = {**detail, "access": project_access(state["layout"], entry["id"]).facts}
    elif state["selected"] == 5:
        detail = knowledge_detail(state, entry["id"])
    document = json.dumps(detail, ensure_ascii=False, indent=2)
    lines = []
    for line in document.splitlines():
        lines.extend(textwrap.wrap(line, max(20, width - 2), replace_whitespace=False,
                                   drop_whitespace=False) or [""])
    height, _ = screen.getmaxyx()
    visible = max(1, height - 9)
    start = min(state["scroll"], max(0, len(lines) - visible))
    for row, line in enumerate(lines[start:start + visible], start=5):
        put(screen, row, column, f" {line}", width)
    put(screen, height - 2, 0, " m Actions  Esc Back  q Quit", width - 1, curses.A_REVERSE)


def knowledge_detail(state, identity):
    from .knowledge import show_note
    return show_note(state["layout"], identity).facts


def draw_actions(screen, state, column, width) -> None:
    actions = state["actions"]
    if not actions:
        put(screen, 5, column, " No actions for this context", width)
        return
    height, _ = screen.getmaxyx()
    for index, selected_action in enumerate(actions[:height - 8]):
        selected = index == state["action_cursor"]
        access = "READ" if selected_action["read"] else "PLAN"
        put(screen, 5 + index, column, f"{'> ' if selected else '  '}{selected_action['title']}  [{access}]", width,
            curses.A_REVERSE if selected else 0)


def edit_knowledge_candidate(state):
    import os
    import shlex
    import tempfile
    if state["read_only"]:
        state["notice"] = "BLOCKED: read-only mode"
        return None
    entry = current_entry(state)
    if entry is None:
        state["notice"] = "Select a shared note first"
        return None
    content = knowledge_detail(state, entry["id"])["content"]
    with tempfile.NamedTemporaryFile("w", prefix="note-", suffix=".md", encoding="utf-8", delete=False,
                                     dir=state["temporary"].name) as draft:
        draft.write(content)
        candidate = draft.name
    editor = shlex.split(os.environ.get("EDITOR", "vi"))
    return {"kind": "editor", "argv": [*editor, candidate], "candidate": candidate, "entry": entry}


def search_key(state, key) -> None:
    search = state["search"]
    if key in (curses.KEY_ENTER, 10, 13):
        state["filter"] = search["text"]
        state["notice"] = f"Filter: {state['filter']}" if state["filter"] else "Filter cleared"
        state["search"] = None
        state["cursor"] = 0
        state["force_redraw"] = True
        return
    if key == 27:
        state["search"] = None
        return
    if key in (curses.KEY_BACKSPACE, 8, 127):
        search["text"] = search["text"][:-1]
        state["cursor"] = 0
        return
    if isinstance(key, str) and key.isprintable():
        search["text"] += key
        state["cursor"] = 0
    elif isinstance(key, int) and 32 <= key < 256:
        search["text"] += chr(key)
        state["cursor"] = 0
