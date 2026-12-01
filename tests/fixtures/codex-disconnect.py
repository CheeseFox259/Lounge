"""Scripted Codex App Server wire fixture that exits without a turn outcome."""
import json
import os
from pathlib import Path
import sys


if sys.argv[1:] == ["--version"]:
    print("codex-cli 0.172.0")
    raise SystemExit(0)

native = Path(os.environ["CODEX_HOME"])
(native / "starts").open("a").write("app-server\n")
cwd = str(Path.cwd())


def send(message):
    print(json.dumps(message), flush=True)


for line in sys.stdin:
    request = json.loads(line)
    method, params = request["method"], request.get("params")
    if method == "initialized":
        continue
    if method == "initialize":
        result = {"codexHome": str(native), "platformOs": "macos", "userAgent": "Codex Desktop/0.172.0 fixture"}
    elif method == "config/read":
        result = {"config": {}}
    elif method == "thread/start":
        result = {
            "cwd": cwd, "runtimeWorkspaceRoots": [cwd], "approvalPolicy": "never", "approvalsReviewer": "user",
            "model": "fixture", "modelProvider": "offline",
            "activePermissionProfile": {"id": params["permissions"], "extends": None},
            "sandbox": {"type": "workspaceWrite", "networkAccess": False, "writableRoots": [],
                       "excludeTmpdirEnvVar": True, "excludeSlashTmp": True},
            "thread": {"id": "test-thread", "sessionId": "test-session", "cwd": cwd, "cliVersion": "0.172.0",
                       "ephemeral": False, "parentThreadId": None, "modelProvider": "offline",
                       "environments": [{"environmentId": "local", "cwd": cwd, "runtimeWorkspaceRoots": [cwd]}]},
        }
    elif method == "turn/start":
        result = {"turn": {"id": "test-turn", "status": "inProgress"}}
    else:
        send({"id": request["id"], "error": {"code": -32601, "message": "Unknown fixture method"}})
        continue
    send({"id": request["id"], "result": result})
    if method == "turn/start":
        break
