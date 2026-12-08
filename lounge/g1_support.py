"""Pinned launch targets and acceptance work for the G1 Support Records."""
from .contracts import support_record
from .result import Result

PLATFORM = {
    "system": "macOS", "macosTarget": "27.0.1", "architecture": "arm64",
    "pythonMinimum": "3.11", "pythonMeasured": "3.13.5",
    "nodeMinimumForSharedPdfAndWardrobe": "22.19", "nodeMeasured": "26.5.0",
    "popplerMeasured": "26.06.0",
    "modelPolicy": "Use the actual identity reported by each native task; unknown never selects a model Customization.",
}

# Historical G1 comparison benchmark baseline versions (diagnostics/reference only; NEVER runtime admission gates).
TARGETS = {
    ("pi", "cli"): "1.6.0",
    ("codex", "cli"): "0.172.0",
    ("claude", "cli"): "2.1.332",
    ("kimi", "cli"): "2.7.2",
    ("antigravity", "cli"): "1.5.18",
    ("antigravity", "desktop"): "2.35.2",
}

CLI_WORK = {
    "door/daily-task": "E01: find a registered project, check scope, complete a scoped development change and recover.",
    "preset/daily-coding": "E08: exercise the requirement, implementation, project checks and scoped review loop.",
    "preset/reviewer": "E08/E09: report a seeded finding and reject writes via every available path.",
    "capability/pdf-text": "E05: confirm default hiding, extract known PDF text, reject escape paths and restore.",
    "capability/docx": "E06: read and update a DOCX, reopen the result, reject escape paths or overwrite, and restore.",
    "capability/xlsx": "E07: analyze workbook values and calculations, reject escape paths, and restore.",
}

PI_WORK = {
    "preset/minimal-coding": "E08: make a scoped change, run the project check and record the result.",
    "preset/frontend": "E08/E09: implement and inspect a UI interaction within an independent worktree.",
    "preset/backend": "E08: implement a service or data change and verify its public interface.",
    "preset/project-manager": "E08: turn a real requirement into a specification and dependency-ordered tickets.",
    "preset/researcher": "E08: answer a real research question with citations, source traceability and the academic set.",
    "wardrobe/native-lifecycle": "E10: use native Wardrobe to share inertly and recover the exact historical binding.",
    "capability/external": "E20: register and invoke a real external Capability, then recover, maintain and remove it.",
    "preset/custom": "E21: author and use a custom role, then recover and share its environment.",
}

DESKTOP_WORK = {
    "door/desktop-task": "E11: start a named task in a trusted worktree, inspect the diff and retain native desktop tools.",
    "preset/daily-coding": "E11: select Daily Coding or an explicit equivalent and inspect the effective resources.",
    "capability/pdf-text": "E11: obtain at least one on-demand document Capability in the actual desktop task.",
    "door/desktop-recovery": "E11: recover or explicitly hand off the scoped task and preserve the original and Char.",
}

MECHANICAL = {
    ("pi", "cli", "preset/minimal-coding"): ("tools/measure-g1.py",),
    ("pi", "cli", "preset/daily-coding"): ("tools/measure-g1.py",),
    ("pi", "cli", "preset/reviewer"): ("tests/test_reviewer.py",),
    ("codex", "cli", "preset/frontend"): ("tests/test_frontend_preset.py",),
    ("pi", "cli", "capability/pdf-text"): ("tests/test_pi_pdf_capability.py",),
    ("kimi", "cli", "capability/pdf-text"): ("tests/test_kimi_pdf_capability.py",),
    ("claude", "cli", "preset/researcher"): ("tests/test_researcher_preset.py",),
}


def selected_targets(harness=None, frontend=None):
    return {(name, interface): version for (name, interface), version in TARGETS.items()
            if (harness is None or name == harness) and (frontend is None or interface == frontend)}


def support_targets(harness=None, frontend=None):
    records = []
    for (name, interface), version in selected_targets(harness, frontend).items():
        tasks = DESKTOP_WORK if interface == "desktop" else CLI_WORK
        if name == "pi":
            tasks = {**tasks, **PI_WORK}
        if name == "codex":
            tasks = {**tasks, **{key: PI_WORK[key] for key in ("preset/frontend", "preset/backend")}}
        if name == "claude":
            tasks = {**tasks, "preset/researcher": PI_WORK["preset/researcher"]}
        for operation, task in tasks.items():
            evidence = list(MECHANICAL.get((name, interface, operation), ()))
            limits = [task, "Real task, exact model and runtime enforcement await release verification."]
            if evidence:
                limits.append("The linked isolated fixture supplies mechanical evidence.")
            records.append(support_record({
                "schemaVersion": 1, "harness": name, "frontend": interface, "runtime": version,
                "model": "unknown", "operation": operation, "strategy": "unverified",
                "verifiedAt": None, "evidence": evidence, "limits": limits,
                "enforcement": {"state": "unknown", "runtime": [], "guidance": []},
            }))
    return Result({"platform": PLATFORM, "records": records}, ("realTaskSupport", "actualModels"))
