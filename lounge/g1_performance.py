"""G1 comparison policy and reference measurements for the supported target scope."""
from statistics import median

from .contracts import PERFORMANCE_UNITS, performance_record
from .g1_baseline import CLI_VERSION_TIMINGS, KIMI_PDF, PI_PDF, PI_PRESETS
from .g1_support import selected_targets
from .result import Result

EVIDENCE = "docs/v1.0-g1-evidence.md"
POLICY_LIMITS = {
    "defaultLowFrequencySkillSummaryCountDelta": 0,
    "defaultLowFrequencySkillSummaryBytesDelta": 0,
    "defaultLowFrequencyToolSchemaBytesDelta": 0,
    "duplicateSkillNames": 0,
    "ordinaryStartupUpstreamChecks": 0,
    "ordinaryStartupFullHistoryScans": 0,
    "addedPersistentProcesses": 0,
    "unexpectedTransientResidues": 0,
}

PI_PROFILE_LIMITS = {
    "dailySkillSummaries": 3,
    "dailySkillSummaryBytes": 750,
    "dailyToolProjectionBytes": 5000,
    "warmStartMedianDeltaMs": 50,
    "firstStartDeltaMs": 100,
}

PDF_FIXTURE_LIMITS = {
    "pi": {"enabledToolCountDelta": 1, "enabledToolProjectionBytesDelta": 250,
           "enabledExtractionProcesses": 1, "restoredToolProjectionBytesDelta": 0,
           "enabledFullTurnMedianMs": 650, "restoredFullTurnMedianMs": 400},
    "kimi": {"enabledToolCountDelta": 0, "enabledToolProjectionBytesDelta": 0,
             "enabledExtractionProcesses": 1, "restoredToolProjectionBytesDelta": 0,
             "enabledFullTurnMedianMs": 4000, "restoredFullTurnMedianMs": 3500},
}

PI_PROFILE_SCENARIOS = {
    "nativeClean": "clean-native-fixture", "minimalCoding": "minimal-coding-fixture",
    "dailyDraft": "daily-draft", "reviewerProjection": "reviewer-projection-fixture",
}

REAL_CLI_SCENARIOS = ("author-native", "daily-coding", "daily-with-pdf", "daily-with-docx",
                      "daily-with-xlsx", "daily-restored", "reviewer")


def comparison(name, frontend, version, scenario, *, model="unknown", observed=None, estimated=None):
    metrics = {metric: {"kind": "unknown", "unit": unit, "value": None, "evidence": None}
               for metric, unit in PERFORMANCE_UNITS.items()}
    for kind, values in (("measured", observed), ("estimated", estimated)):
        for metric, value in (values or {}).items():
            metrics[metric] = {"kind": kind, "unit": PERFORMANCE_UNITS[metric], "value": value, "evidence": EVIDENCE}
    return performance_record({
        "schemaVersion": 1, "harness": name, "frontend": frontend, "runtime": version, "model": model,
        "scenario": scenario, "metrics": metrics,
    })


def pi_fixtures(version):
    records = []
    for name, scenario in PI_PROFILE_SCENARIOS.items():
        profile = PI_PRESETS[name]
        first, *repeat = profile["firstFixtureRequestMs"]
        records.append(comparison("pi", "cli", version, scenario, model="lounge-fixture/offline", observed={
            "skillSummaries": profile["visibleSkills"], "skillSummaryBytes": profile["skillDescriptionBytes"],
            "duplicateSkills": profile["duplicateSkills"], "tools": len(profile["tools"]), "toolSchemaBytes": profile["toolProjectionBytes"],
            "coldStart": first, "warmStart": median(repeat), "taskQuality": 1,
        }))
    for name, row in PI_PDF.items():
        observed = {"skillSummaries": 0, "skillSummaryBytes": 0, "duplicateSkills": 0,
                    "tools": row["tools"], "toolSchemaBytes": row["toolProjectionBytes"],
                    "extraProcesses": row["popplerProcesses"], "processTime": median(row["fullTurnMs"])}
        if name == "enabled":
            observed["taskQuality"] = 1
        records.append(comparison("pi", "cli", version, f"pdf-{name}-fixture", model="lounge-fixture/offline",
                                  observed=observed, estimated={"operationSteps": 3} if name == "enabled" else None))
    return records


def kimi_fixtures(version):
    records = []
    for index, profile in enumerate(("default", "enabled", "restored")):
        observed = {"skillSummaries": KIMI_PDF["visibleSkills"], "tools": KIMI_PDF["tools"],
                    "toolSchemaBytes": KIMI_PDF["toolSchemaBytes"],
                    "processTime": median(sample[index] for sample in KIMI_PDF["fullTurnMs"])}
        if profile == "enabled":
            observed["taskQuality"] = 1
        records.append(comparison("kimi", "cli", version, f"pdf-{profile}-fixture", model="lounge-offline",
                                  observed=observed, estimated={"operationSteps": 2} if profile == "enabled" else None))
    return records


def launch_performance(harness=None, frontend=None):
    records, launch_probes, scoped_limits, readiness = [], [], [], []
    fixtures = {}
    for (name, interface), version in selected_targets(harness, frontend).items():
        if interface == "cli":
            launch_probes.append({"harness": name, "frontend": interface, "runtime": version,
                                  "probe": "--version", "samplesMs": CLI_VERSION_TIMINGS[name]})
        scenarios = REAL_CLI_SCENARIOS if interface == "cli" else ("native-desktop", "daily-coding", "desktop-recovery")
        if name == "pi":
            scenarios += ("minimal-coding", "frontend", "backend", "project-manager", "researcher")
            records.extend(pi_fixtures(version))
            fixtures["pi"] = {"presets": PI_PRESETS, "pdf": PI_PDF}
            scoped_limits.append({"harness": name, "frontend": interface, "runtime": version,
                                  "model": "lounge-fixture/offline", "scenario": "preset-fixtures",
                                  "limits": PI_PROFILE_LIMITS})
        if name == "codex" and interface == "cli":
            scenarios += ("frontend", "frontend-restored", "backend", "backend-restored")
        if name == "claude" and interface == "cli":
            scenarios += ("researcher", "researcher-restored")
        if name == "kimi":
            records.extend(kimi_fixtures(version))
            fixtures["kimi"] = {"pdf": KIMI_PDF}
        if interface == "cli" and name in PDF_FIXTURE_LIMITS:
            scoped_limits.append({"harness": name, "frontend": interface, "runtime": version,
                                  "model": "lounge-fixture/offline" if name == "pi" else "lounge-offline",
                                  "scenario": "focused-pdf-fixtures", "limits": PDF_FIXTURE_LIMITS[name]})
        records.extend(comparison(name, interface, version, scenario) for scenario in scenarios)
        readiness.append({"harness": name, "frontend": interface, "runtime": version,
                          "state": "partial" if interface == "cli" and name in {"pi", "kimi"} else "unverified",
                          "missing": ["Real same-model tasks", "Product cold/warm starts", "Provider input tokens",
                                      "Observed high-frequency user steps", "Provider cost"]})
    return Result({"records": records, "policyLimits": POLICY_LIMITS, "scopedLimits": scoped_limits,
                   "launchProbes": launch_probes, "readiness": readiness, "fixtureDetails": fixtures,
                   "providerCosts": {"kind": "unknown", "value": None}},
                  ("realTaskBudgets", "providerCosts"))
