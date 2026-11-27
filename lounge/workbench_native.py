from __future__ import annotations

from hashlib import file_digest
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from threading import Thread

from tools.skill_resources import require
from tools.skill_preview import FRONTMATTER
from tools.skill_workbench import PI_FLAGS, PI_PROBE, digest, native_skill_args, pi_environment, runtime

from .result import LoungeError


EDITIONS = {"pi": "perfect-pi", "kimi": "upstream"}
KIMI_MODEL = "lounge-workbench-offline"


def executable(harness):
    command = shutil.which(harness)
    if command is None:
        raise LoungeError(3, f"Native {harness} executable is required in PATH")
    return str(Path(command).resolve(strict=True))


def capture(command, *, project, env, input=None, timeout=30):
    result = subprocess.run(command, cwd=project, env=env, input=input, text=True, capture_output=True,
                            timeout=timeout, check=False)
    require(result.returncode == 0,
            f"Native {Path(command[0]).name} exited {result.returncode}: {result.stderr.strip()[-500:]}")
    return result


def json_lines(text, prefix="{"):
    return [json.loads(line if prefix == "{" else line.removeprefix(prefix)) for line in text.splitlines()
            if line.startswith(prefix)]


def model_visible(path):
    header = FRONTMATTER.match(path.read_text())
    return not re.search(r"^disable-model-invocation:[ \t]*true[ \t]*$", header[1], re.MULTILINE)


def pi_commands(command, project, env):
    listing = capture([*command, "--no-session", "--mode", "rpc"], project=project, env=env,
                      input='{"type":"get_commands"}\n')
    replies = json_lines(listing.stdout)
    require(len(replies) == 1 and replies[0].get("success"), "Pi did not report native commands")
    return [entry for entry in replies[0]["data"]["commands"] if entry["source"] == "skill"]


def pi_group(command, skills, project, sessions=None):
    expected = {f"skill:{path.parent.name}": str(path) for path in skills}
    args = [command, *PI_FLAGS, *native_skill_args(skills)]
    with tempfile.TemporaryDirectory(prefix=".pi-list-", dir=project.parent) as temporary:
        env = pi_environment(Path(temporary))
        clean = pi_commands([command, *PI_FLAGS], project, env)
        commands = pi_commands(args, project, env)
    require(not clean, "Pi exposed unexpected skill commands without the candidate projection")
    require(len(commands) == len(expected) and {entry["name"]: entry["sourceInfo"]["path"]
                                               for entry in commands} == expected,
            "Pi selected unexpected skill commands or paths in the combination")
    with tempfile.TemporaryDirectory(prefix=".pi-task-", dir=project.parent) as temporary:
        environment = pi_environment(Path(temporary))
        environment["LOUNGE_WORKBENCH_SKILLS"] = json.dumps(list(map(str, skills)))
        session_flags = ["--no-session"] if sessions is None else ["--session-dir", str(sessions)]
        result = capture([*args, *session_flags, "--mode", "json", "--print", "--model", "lounge-workbench/offline",
                          "--extension", str(PI_PROBE), "--", "Read the complete Workbench skill combination."],
                         project=project, env=environment)
    telemetry = json_lines(result.stderr, "LOUNGE_WORKBENCH ")
    visible = [str(path) for path in skills if model_visible(path)]
    require(len(telemetry) == 1 and telemetry[0]["tools"] == ["read"]
            and sorted(telemetry[0]["locations"]) == sorted(visible), "Pi projected unexpected skills or tools")
    expected_reads = {f"lounge-verified-skill-{index}": [{"type": "text", "text": path.read_text()}]
                      for index, path in enumerate(skills)}
    reads = [event for event in json_lines(result.stdout) if event.get("type") == "tool_execution_end"
             and event.get("toolName") == "read" and not event["isError"]]
    require(len(reads) == len(skills) and {event["toolCallId"]: event["result"]["content"] for event in reads}
            == expected_reads, "Pi did not read every approved skill in the same native task")
    return {"nativeSkillCommands": sorted(expected), "visibleSkills": sorted(Path(path).parent.name for path in visible),
            "activeTools": ["read"], "cleanCandidateSkills": 0, "model": "lounge-workbench/offline"}


class LocalModel(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/chat/completions" or not self.server.responses:
            self.send_error(400, "Unexpected controlled request")
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(request)
        response = self.server.responses.pop(0)
        reason = "tool_calls" if "tool_calls" in response else "stop"
        chunk = {"id": "workbench", "object": "chat.completion.chunk", "model": KIMI_MODEL,
                 "choices": [{"index": 0, "delta": {"role": "assistant", **response}, "finish_reason": reason}]}
        body = ("data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def kimi_turn(command, projection, skills, project, sessions=None):
    responses = [{"tool_calls": [{"index": 0, "id": f"workbench-{index}", "type": "function",
                                  "function": {"name": "Read", "arguments": json.dumps({"path": str(path)})}}]}
                 for index, path in enumerate(skills)]
    responses.append({"content": "Controlled Workbench task completed."})
    with HTTPServer(("127.0.0.1", 0), LocalModel) as server:
        server.requests = []
        server.responses = responses
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            with tempfile.TemporaryDirectory(prefix=".kimi-task-", dir=project.parent) as temporary:
                isolation = Path(temporary)
                env = {"PATH": os.environ["PATH"], "HOME": str(isolation), "TERM": "dumb",
                       "KIMI_CODE_HOME": str(sessions or isolation / "kimi"), "KIMI_DISABLE_TELEMETRY": "1",
                       "KIMI_CODE_REGION_MARKER": "off", "KIMI_MODEL_NAME": KIMI_MODEL,
                       "KIMI_MODEL_API_KEY": "local-workbench-only", "KIMI_MODEL_PROVIDER_TYPE": "openai",
                       "KIMI_MODEL_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1"}
                result = capture([command, "--skills-dir", str(projection), "-p",
                                  "Read the complete Workbench skill combination.", "--output-format", "stream-json"],
                                 project=project, env=env)
        finally:
            server.shutdown()
            worker.join()
    require(not server.responses and all(item["model"] == KIMI_MODEL for item in server.requests),
            "Kimi did not complete the controlled local model task")
    return json_lines(result.stdout), server.requests[0]


def kimi_group(command, skills, project, projection, sessions=None):
    empty = project.parent / f"{project.name}-empty-skills"
    empty.mkdir()
    _, clean = kimi_turn(command, empty, [], project)
    events, projected = kimi_turn(command, projection, skills, project, sessions)
    reads = [event for event in events if event.get("role") == "tool"]
    expected = {f"workbench-{index}": "\n".join(f"{line}\t{content}" for line, content in
                                             enumerate(path.read_text().splitlines(), start=1))
                for index, path in enumerate(skills)}
    require(len(reads) == len(skills) and {event["tool_call_id"]: event["content"] for event in reads} == expected,
            "Kimi did not read every approved skill in the same native task")
    clean_system, shown_system = ([message["content"] for message in request["messages"] if message["role"] == "system"]
                                  for request in (clean, projected))
    require(clean["tools"] == projected["tools"], "Kimi projected an unexpected tool schema change")
    baseline, shown = ("\n".join(messages) for messages in (clean_system, shown_system))
    candidate_names = {path.parent.name for path in skills}
    expected_names = sorted(path.parent.name for path in skills if model_visible(path))
    clean_names, names = (kimi_skill_names(system) for system in (baseline, shown))
    require(not set(clean_names) & candidate_names and sorted(names) == expected_names and
            str(projection) not in baseline and shown.count(f"- `{projection}`") == 1,
            "Kimi projected missing, duplicate or default-visible candidate skills")
    return {"visibleSkills": expected_names, "model": KIMI_MODEL,
            "toolProjectionUnchanged": True, "cleanCandidateSkills": 0}


def kimi_skill_names(system):
    section = re.search(r"^### User\n(.*?)(?=^### |\Z)", system, re.MULTILINE | re.DOTALL)
    return [] if section is None else re.findall(r"^- ([a-z0-9][a-z0-9-]*):", section[1], re.MULTILINE)


def native_runtime(harness, command):
    adapter = digest(Path(__file__).read_bytes())
    if harness == "pi":
        return {**runtime(command), "groupAdapterSha256": adapter}
    with tempfile.TemporaryDirectory(prefix="lounge-kimi-version-") as temporary:
        path = Path(temporary).resolve()
        env = {"PATH": os.environ["PATH"], "HOME": str(path), "KIMI_CODE_HOME": str(path / "kimi"),
               "KIMI_DISABLE_TELEMETRY": "1"}
        version = capture([command, "--version"], project=path, env=env).stdout.strip()
    require(re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][\w.-]+)?", version), "unrecognized native Kimi version")
    with Path(command).open("rb") as artifact:
        executable_digest = file_digest(artifact, "sha256").hexdigest()
    return {"harness": "kimi", "frontend": "cli", "version": version, "executable": command,
            "executableSha256": executable_digest, "groupAdapterSha256": adapter, "profile": "isolated-scripted-read"}


def verify_projection(harness, command, directory, project, sessions=None):
    projection = directory / EDITIONS[harness]
    skills = sorted(projection.glob("*/SKILL.md"))
    check = (pi_group(command, skills, project, sessions) if harness == "pi"
             else kimi_group(command, skills, project, projection, sessions))
    return {"harness": harness, "status": "passed", "evidence": "controlled-native-task",
            "skillReads": {path.parent.name: digest(path.read_bytes()) for path in skills}, **check}


def model_contrast(command, source, expected_model):
    with tempfile.TemporaryDirectory(prefix="lounge-model-habits-") as temporary:
        sandbox = Path(temporary).resolve()
        project = sandbox / "project"
        project.mkdir()
        sample = project / "probe.txt"
        sample.write_text("Compare the same native task in both model contexts.\n")
        results = []
        for index, model in enumerate(("offline", expected_model)):
            isolation = sandbox / f"run-{index}"
            env = pi_environment(isolation)
            agent = isolation / "agent"
            for name, contents in source.items():
                target = agent / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(contents)
            env["LOUNGE_WORKBENCH_SKILL"] = str(sample)
            env["LOUNGE_WORKBENCH_MODEL_CONTRAST"] = "1"
            command_line = [command, *PI_FLAGS, "--no-session", "--mode", "json", "--print", "--model",
                            f"lounge-workbench/{model}", "--extension", str(PI_PROBE), "--extension",
                            str(agent / "extensions/model-habits.ts"), "--", "Read the isolated task sample."]
            observed = capture(command_line, project=project, env=env)
            telemetry = json_lines(observed.stderr, "LOUNGE_WORKBENCH ")
            reads = [event for event in json_lines(observed.stdout) if event.get("type") == "tool_execution_end"
                     and event.get("toolName") == "read" and not event["isError"]]
            require(len(telemetry) == 1 and telemetry[0]["model"] == model and telemetry[0]["tools"] == ["read"]
                    and len(reads) == 1 and reads[0]["result"]["content"] == [{"type": "text", "text": sample.read_text()}],
                    "Pi did not complete the isolated model contrast task")
            results.append(telemetry[0]["prompt"])
    rule_file = source[f"habits/{expected_model}.md"].decode()
    rules = [re.sub(r"^[-*]\s+", "", line.strip()) for line in rule_file.splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    control, projected = results
    require(bool(rules) and all(line not in control and projected.count(line) == 1 for line in rules),
            "Native Pi model prompt did not honor the fixed customization scope")
    return {"status": "MODEL_CONTRAST_PASSED", "harness": "pi", "evidence": "controlled-native-task",
            "nativeModelProvider": "lounge-workbench", "matchedModel": expected_model, "controlModel": "offline",
            "matchedRuleCount": len(rules), "controlRuleCount": 0, "activeTools": ["read"]}
