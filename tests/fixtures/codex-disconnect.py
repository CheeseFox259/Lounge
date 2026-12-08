"""Scripted Codex App Server wire fixture that exits without a turn outcome."""
import json
import os
from pathlib import Path
import sys
import time


FIXTURE_VERSION = os.environ.get("LOUNGE_FIXTURE_CODEX_VERSION", "0.999.0-fixture")

if sys.argv[1:] == ["--version"]:
    print(f"codex-cli {FIXTURE_VERSION}")
    raise SystemExit(0)

if sys.argv[1:3] == ["app-server", "--help"]:
    print("Usage: codex app-server [OPTIONS]\n  --listen <URI>\n  -c, --config <key=value>\n  --enable <FEATURE>\n  --disable <FEATURE>")
    raise SystemExit(0)

if sys.argv[1:3] == ["features", "list"]:
    print("apps  stable  true\nplugins  stable  true\nhooks  stable  true\nmulti_agent  deprecated  true\nmulti_agent_v2  stable  true\ndefault_mode_request_user_input  under development  false")
    raise SystemExit(0)

native = Path(os.environ["CODEX_HOME"])
(native / "starts").open("a").write("app-server\n")
cwd = str(Path.cwd())
mode = os.environ.get("LOUNGE_CODEX_TEST_MODE")
thread = {"threadId": "test-thread", "turnId": "test-turn"}


def approval(request_id, item_id, **params):
    send({"id": request_id, "method": "item/commandExecution/requestApproval",
          "params": {**thread, "itemId": item_id, "command": "printf hello", "cwd": cwd, **params}})


def notification(method, **params):
    send({"method": method, "params": {**thread, **params}})


def wait_flag(name):
    for _ in range(350):
        if (native / name).exists():
            return
        time.sleep(0.04)


def send(message):
    print(json.dumps(message), flush=True)


for line in sys.stdin:
    request = json.loads(line)
    if "method" not in request:
        with (native / "replies").open("a") as replies:
            replies.write(json.dumps(request) + "\n")
        request_id = request["id"]
        if request_id == 7:
            notification("item/completed", item={"id": "command", "type": "commandExecution", "status": "declined"})
            wait_flag("resolve-command")
            notification("serverRequest/resolved", requestId=request_id)
        elif request_id == "7":
            notification("serverRequest/resolved", requestId=request_id)
            wait_flag("disconnect")
            break
        continue
    method, params = request["method"], request.get("params")
    if method == "initialized":
        continue
    if method == "initialize":
        result = {"codexHome": str(native), "platformOs": "macos", "userAgent": f"Codex Desktop/{FIXTURE_VERSION} fixture"}
    elif method == "config/read":
        result = {"config": {}}
    elif method == "thread/start":
        result = {
            "cwd": cwd, "runtimeWorkspaceRoots": [cwd], "approvalPolicy": params["approvalPolicy"], "approvalsReviewer": "user",
            "model": "fixture", "modelProvider": "offline",
            "activePermissionProfile": {"id": params["permissions"], "extends": None},
            "sandbox": {"type": "workspaceWrite", "networkAccess": False, "writableRoots": [],
                       "excludeTmpdirEnvVar": True, "excludeSlashTmp": True},
            "thread": {"id": "test-thread", "sessionId": "test-session", "cwd": cwd, "cliVersion": FIXTURE_VERSION,
                       "ephemeral": False, "parentThreadId": None, "modelProvider": "offline",
                       "environments": [{"environmentId": "local", "cwd": cwd, "runtimeWorkspaceRoots": [cwd]}]},
        }
    elif method == "turn/start":
        result = {"turn": {"id": "test-turn", "status": "inProgress"}}
        if mode == "requests":
            approval(7, "command", availableDecisions=["accept", "decline", "cancel"])
            send({"id": "7", "method": "item/tool/requestUserInput", "params": {**thread, "itemId": "question",
                  "questions": [{"id": "color", "header": "Color", "question": "Which color?", "isSecret": True,
                                 "options": []}]}})
            send({"id": 8, "method": "item/fileChange/requestApproval",
                  "params": {**thread, "itemId": "file-change", "reason": "Review the output file"}})
            notification("item/fileChange/patchUpdated", itemId="file-change", changes=[{"path": "result.txt"}])
            approval(9, "foreign", turnId="other-turn")
        elif mode == "pending":
            approval(8, "expired-command")
    else:
        send({"id": request["id"], "error": {"code": -32601, "message": "Unknown fixture method"}})
        continue
    send({"id": request["id"], "result": result})
    if method == "turn/start" and not mode:
        break
