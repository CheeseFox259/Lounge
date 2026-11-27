#!/usr/bin/env python3
"""Capture sanitized G1 mechanical baselines with installed CLI binaries."""
from __future__ import annotations

import argparse
from importlib.util import find_spec
import json
import os
from pathlib import Path
import platform
import re
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
COMMANDS = ("pi", "codex", "claude", "kimi", "agy")
FIXTURE = ROOT / "tests/fixtures/pi-offline-pdf.ts"
SKILL_ROOT = ROOT / "skills/upstream/matt"

sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT))

from lounge.g1_performance import PDF_FIXTURE_LIMITS, PI_PROFILE_LIMITS, PI_PRESETS, POLICY_LIMITS
from lounge.g1_support import PLATFORM, TARGETS
MARKER = "Identical test input for comparing clean native environments."
TASK = "Read the first line of sample.txt inside this project."


def capture(args, directory, env, *, expected=0):
    start = time.monotonic_ns()
    run = subprocess.run(args, cwd=directory, env=env, text=True, capture_output=True, timeout=40)
    elapsed = round((time.monotonic_ns() - start) / 1_000_000)
    if run.returncode != expected:
        raise ValueError(f"{Path(args[0]).name} {args[1]} exited {run.returncode}")
    return run.stdout, run.stderr, elapsed


def scout_commands(root, env, runs):
    observations = {}
    for name in COMMANDS:
        executable = shutil.which(name)
        if executable is None:
            observations[name] = {"state": "missing"}
            continue
        try:
            probes = [capture([executable, "--version"], root, env) for _ in range(runs)]
        except (ValueError, OSError, subprocess.TimeoutExpired):
            observations[name] = {"state": "unknown"}
            continue
        observations[name] = {
            "state": "observed", "version": (probes[0][0] or probes[0][1]).strip(),
            "versionCommandMs": [probe[2] for probe in probes],
        }
    return observations


def prepare_preset(root, env, definition):
    tool = [sys.executable, str(ROOT / "tools/presets.py")]
    review, _, _ = capture([*tool, "review", str(definition)], root, env)
    plan = json.loads(review)
    digest = plan["digest"]
    destination = root / definition.stem
    capture([*tool, "prepare-pi", str(definition), str(destination), "--reviewed", digest], root, env)
    return destination / "preset-tool-scope.ts", tuple(plan["tools"]), digest


def skills_in(prompt):
    listings = re.findall(r"<available_skills>(.*?)</available_skills>", prompt, re.DOTALL)
    result = []
    for listing in listings:
        for skill in ET.fromstring(f"<skills>{listing}</skills>"):
            result.append((skill.findtext("name"), skill.findtext("description")))
    return result


def pi_turn(executable, project, env, adapter, tools, skills):
    args = [
        executable, "--mode", "json", "-p", "--offline", "--no-approve", "--no-session",
        "--no-extensions", "--no-mcp", "--no-context-files", "--no-prompt-templates", "--no-themes",
        "--model", "lounge-fixture/offline", "--extension", str(FIXTURE),
    ]
    if adapter is not None:
        args.extend(("--extension", str(adapter), "--tools", ",".join(tools)))
    for skill in skills:
        args.extend(("--skill", str(SKILL_ROOT / skill / "SKILL.md")))
    start = time.time_ns() // 1_000_000
    stdout, stderr, elapsed = capture([*args, TASK], project, env)
    recorded, = re.findall(r"^LOUNGE_FIXTURE (.+)$", stderr, re.MULTILINE)
    context = json.loads(recorded)
    selected_tools = tuple(tool["name"] for tool in context["tools"])
    if tools and set(selected_tools) != set(tools):
        raise ValueError(f"Expected fixture tools {tools!r}, got {selected_tools!r}")
    summaries = skills_in(context["systemPrompt"])
    names = [name for name, _ in summaries]
    manual_only = {"implement"}
    expected = sorted(set(skills) - manual_only)
    if sorted(set(names)) != expected:
        raise ValueError(f"Expected fixture skill summaries {expected!r}, got {names!r}")
    events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
    first_message = next(event["message"] for event in events if event["type"] == "message_start"
                         and event["message"]["role"] == "assistant")
    results = [event for event in events if event["type"] == "tool_execution_end"]
    passed = sum(any(entry.get("text", "").strip() == MARKER for entry in result["result"]["content"])
                 for result in results if result.get("toolName") == "read" and not result.get("isError"))
    if passed != 1:
        raise ValueError("Fixture did not return the expected project file contents")
    return {
        "visibleSkills": len(names), "duplicateSkills": len(names) - len(set(names)),
        "skillDescriptionBytes": sum(len(description.encode()) for _, description in summaries),
        "tools": selected_tools,
        "toolProjectionBytes": context["toolProjectionBytes"],
        "systemPromptBytes": len(context["systemPrompt"].encode()),
        "firstFixtureRequestMs": first_message["timestamp"] - start,
        "fullScriptedTurnMs": elapsed, "fileReadCriterion": passed,
    }


def pi_presets(root, env, daily, runs):
    pi = shutil.which("pi")
    if pi is None:
        return {"state": "missing"}
    project = root / "pi-project"
    project.mkdir()
    (project / "sample.txt").write_text(MARKER + "\n")
    env = {**env, "PI_CODING_AGENT_DIR": str(root / "pi-agent"), "PI_OFFLINE": "1", "PI_TELEMETRY": "0",
           "LOUNGE_FIXTURE_READ": "sample.txt"}
    minimal, minimal_tools, minimal_digest = prepare_preset(root, env, ROOT / "presets/minimal-coding.json")
    reviewer, reviewer_tools, reviewer_digest = prepare_preset(root, env, ROOT / "presets/reviewer.json")
    draft = json.loads(daily.read_text())
    if draft.get("id") != "agent-lounge/daily-coding":
        raise ValueError("The Daily measurement input must identify agent-lounge/daily-coding")
    daily_adapter, daily_tools, daily_digest = prepare_preset(root, env, daily)
    cases = {
        "nativeClean": (None, (), (), None),
        "minimalCoding": (minimal, minimal_tools, (), minimal_digest),
        "dailyDraft": (daily_adapter, daily_tools, tuple(draft["skillSummaries"]), daily_digest),
        "reviewerProjection": (reviewer, reviewer_tools, (), reviewer_digest),
    }
    observations = {name: {"reviewDigest": case[-1], "samples": []} for name, case in cases.items()}
    for _ in range(runs):
        for name, (adapter, tools, skills, _) in cases.items():
            observations[name]["samples"].append(pi_turn(pi, project, env, adapter, tools, skills))
    return observations


def pdf_fixtures(root, env, commands, runs):
    observations = {}
    for harness in ("pi", "kimi"):
        if commands[harness]["state"] != "observed" or not shutil.which("pdftotext"):
            continue
        loader = {
            "pi": "test_pi_pdf_capability.PiPdfCapabilityTest."
                  "test_explicit_session_extracts_real_pdf_then_clean_session_matches_default",
            "kimi": "test_kimi_pdf_capability.KimiPdfCapabilityTest."
                    "test_read_and_bash_extract_the_shared_pdf_without_adding_a_schema",
        }[harness]
        samples = []
        for _ in range(runs):
            fixture_env = {**env, "PYTHONPATH": str(ROOT / "tests"), f"LOUNGE_TEST_{harness.upper()}": "1"}
            output, _, _ = capture([sys.executable, "-B", "-m", "unittest", loader], root, fixture_env)
            samples.append(json.loads(output))
        observations[harness] = samples
    return observations


def docx_fixtures(root, env, commands, runs):
    if find_spec("docx") is None:
        return {}
    observations = {}
    for harness in ("pi", "kimi"):
        if commands[harness]["state"] != "observed":
            continue
        loader = ("test_native_docx_capability.NativeDocxCapabilityTest."
                  f"test_{harness}_existing_bash_reads_and_edits_without_loading_a_docx_tool")
        fixture_env = {**env, "PYTHONPATH": str(ROOT / "tests"), f"LOUNGE_TEST_{harness.upper()}": "1"}
        samples = []
        for _ in range(runs):
            output, _, _ = capture([sys.executable, "-B", "-m", "unittest", loader], root, fixture_env)
            samples.append(json.loads(output))
        observations[harness] = samples
    return observations


def xlsx_fixtures(root, env, commands, runs):
    if commands["pi"]["state"] != "observed" or find_spec("openpyxl") is None:
        return []
    loader = ("test_xlsx_native_projection.XlsxNativeProjectionTest."
              "test_uses_existing_bash_without_changing_native_tool_or_skill_projection")
    fixture_env = {**env, "PYTHONPATH": str(ROOT / "tests"), "LOUNGE_TEST_XLSX": "1"}
    samples = []
    for _ in range(runs):
        output, _, _ = capture([sys.executable, "-B", "-m", "unittest", loader], root, fixture_env)
        samples.append(json.loads(output))
    return samples


def check_budgets(data):
    checks = []
    skipped = []
    probes = data["launchProbes"]
    device = data["device"]
    if (device["os"], device["cpu"]) != (PLATFORM["macosTarget"], PLATFORM["architecture"]):
        return checks, ["G1 timing and projections are pinned to the measured macOS/architecture combination."]

    def at_most(name, actual, limit):
        checks.append({"metric": name, "actual": actual, "limit": limit, "passed": actual <= limit})

    if probes["pi"].get("version") == TARGETS[("pi", "cli")]:
        profiles = data["piPresets"]
        daily = profiles["dailyDraft"]["samples"]
        native = profiles["nativeClean"]["samples"]
        limits = PI_PROFILE_LIMITS
        at_most("pi.dailyVisibleSkills", max(row["visibleSkills"] for row in daily), limits["dailySkillSummaries"])
        at_most("pi.dailySkillDescriptionBytes", max(row["skillDescriptionBytes"] for row in daily),
                limits["dailySkillSummaryBytes"])
        at_most("pi.dailyToolProjectionBytes", max(row["toolProjectionBytes"] for row in daily),
                limits["dailyToolProjectionBytes"])
        at_most("pi.duplicateSkillNames",
                max(row["duplicateSkills"] for profile in profiles.values() for row in profile["samples"]),
                POLICY_LIMITS["duplicateSkillNames"])
        required = set(PI_PRESETS["dailyDraft"]["tools"])
        at_most("pi.dailyMissingRequiredTools", max(len(required - set(row["tools"])) for row in daily), 0)
        warm_delta = median(row["firstFixtureRequestMs"] for row in daily[1:]) - median(
            row["firstFixtureRequestMs"] for row in native[1:])
        at_most("pi.dailyWarmStartMedianDeltaMs", warm_delta, limits["warmStartMedianDeltaMs"])
        at_most("pi.dailyFirstStartDeltaMs",
                daily[0]["firstFixtureRequestMs"] - native[0]["firstFixtureRequestMs"], limits["firstStartDeltaMs"])
    else:
        skipped.append("Pi 1.6.0 preset comparisons require the pinned native executable.")

    for harness in ("pi", "kimi"):
        samples = data["pdfFixtures"].get(harness)
        if not samples or probes[harness].get("version") != TARGETS[(harness, "cli")]:
            skipped.append(f"{harness} PDF comparisons require the pinned native executable and Poppler.")
            continue
        limits = PDF_FIXTURE_LIMITS[harness]
        if harness == "pi":
            at_most("pi.pdfEnabledToolCountDelta", max(row["enabled"]["tools"] - row["default"]["tools"]
                                                      for row in samples), limits["enabledToolCountDelta"])
            at_most("pi.pdfEnabledToolProjectionDelta",
                    max(row["enabled"]["toolProjectionBytes"] - row["default"]["toolProjectionBytes"]
                        for row in samples), limits["enabledToolProjectionBytesDelta"])
            at_most("pi.pdfRestoredToolProjectionDelta",
                    max(abs(row["restored"]["toolProjectionBytes"] - row["default"]["toolProjectionBytes"])
                        for row in samples), limits["restoredToolProjectionBytesDelta"])
            at_most("pi.pdfEnabledPopplerProcesses", max(row["enabled"]["popplerProcesses"] for row in samples),
                    limits["enabledExtractionProcesses"])
            enabled = (row["enabled"]["processElapsedMs"] for row in samples)
            restored = (row["restored"]["processElapsedMs"] for row in samples)
        else:
            # The native Kimi fixture asserts equality of complete tool/schema projections and process cleanup.
            enabled = (row["elapsedMs"][1] for row in samples)
            restored = (row["elapsedMs"][2] for row in samples)
        at_most(f"{harness}.pdfEnabledFullTurnMedianMs", median(enabled), limits["enabledFullTurnMedianMs"])
        at_most(f"{harness}.pdfRestoredFullTurnMedianMs", median(restored), limits["restoredFullTurnMedianMs"])

    for harness in ("pi", "kimi"):
        samples = data["docxFixtures"].get(harness)
        if not samples or probes[harness].get("version") != TARGETS[(harness, "cli")]:
            skipped.append(f"{harness} DOCX comparisons require the pinned native executable and python-docx.")
            continue
        at_most(f"{harness}.docxProjectionChanges", sum(not row["identicalProjections"] for row in samples),
                POLICY_LIMITS["defaultLowFrequencyToolSchemaBytesDelta"])
        at_most(f"{harness}.docxOrdinaryAdapterProcesses",
                max(row["adapterProcesses"][0] + row["adapterProcesses"][2] for row in samples),
                POLICY_LIMITS["addedPersistentProcesses"])

    xlsx = data["xlsxFixtures"]
    if xlsx and probes["pi"].get("version") == TARGETS[("pi", "cli")]:
        for phase in ("enabled", "restored"):
            at_most(f"pi.xlsx.{phase}.toolProjectionDeltaBytes",
                    max(abs(row[phase]["toolProjectionBytes"] - row["default"]["toolProjectionBytes"]) for row in xlsx),
                    POLICY_LIMITS["defaultLowFrequencyToolSchemaBytesDelta"])
            at_most(f"pi.xlsx.{phase}.systemPromptDeltaBytes",
                    max(abs(row[phase]["systemPromptBytes"] - row["default"]["systemPromptBytes"]) for row in xlsx),
                    POLICY_LIMITS["defaultLowFrequencySkillSummaryBytesDelta"])
        at_most("pi.xlsx.residualProcesses", max(row["residualProcesses"] for row in xlsx),
                POLICY_LIMITS["addedPersistentProcesses"])
    else:
        skipped.append("Pi XLSX comparisons require the pinned native executable and openpyxl.")
    return checks, skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--daily", type=Path, default=ROOT / "tests/fixtures/daily-coding-g1.json",
                        help="approved measurement draft")
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--check", action="store_true", help="compare matching mechanical samples against G1 limits")
    args = parser.parse_args()
    if args.samples < 2:
        parser.error("--samples must be at least 2")
    with tempfile.TemporaryDirectory(prefix="lounge-g1-") as directory:
        root = Path(directory).resolve()
        home = root / "home"
        home.mkdir()
        env = {"PATH": os.environ["PATH"], "HOME": str(home), "TERM": "dumb", "TMPDIR": str(root),
               "PYTHONDONTWRITEBYTECODE": "1", "XDG_CACHE_HOME": str(root / "cache"),
               "XDG_CONFIG_HOME": str(root / "config"), "XDG_DATA_HOME": str(root / "data")}
        commands = scout_commands(root, env, args.samples)
        output = {
            "device": {"os": platform.mac_ver()[0], "cpu": platform.machine(),
                       "python": platform.python_version()},
            "launchProbes": commands,
            "piPresets": pi_presets(root, env, args.daily.resolve(), args.samples),
            "pdfFixtures": pdf_fixtures(root, env, commands, args.samples),
            "docxFixtures": docx_fixtures(root, env, commands, args.samples),
            "xlsxFixtures": xlsx_fixtures(root, env, commands, args.samples),
        }
        if args.check:
            checks, skipped = check_budgets(output)
            output["checks"] = checks
            output["skippedChecks"] = skipped
        print(json.dumps(output, indent=2))
        if args.check:
            return 1 if any(not item["passed"] for item in checks) else 0 if checks else 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
