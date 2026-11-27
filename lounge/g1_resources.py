"""Public declarations pinned for the G1 inventory, without importing Native State."""
from pathlib import Path
import os
import plistlib

from .layout import NATIVE_LOCATIONS

PERFECT_PI = "2b8f450d5fa1470e6715e1528b0cab0663bf4be1"
MATT_OVERRIDE_BASE = "mattpocock/skills@f3fc5632f401156837ee3872f14fe33ccf1024ea:skills/engineering"
PI_WARDROBE = "db7b6e3fce60b34860300670a1b51547a5fa400a"
CHAR = "871a8580929b15874a2a44408f541e39a15b60a0"


def external_resource(identity, kind, owner, repository, commit, path, scope, recovery, *,
                      revision=None, baseline=None, dependencies=(), presets=(), license="MIT",
                      classification="external-reference"):
    return {
        "id": identity, "kind": kind, "owner": owner,
        "source": f"https://github.com/{repository}/blob/{commit}/{path}",
        "sourceRevision": commit, "revision": revision or commit, "derivedFrom": baseline,
        "location": None, "scope": scope, "visibility": "unknown", "installedRevision": "unknown",
        "dependencies": list(dependencies), "targetPresets": list(presets), "classification": classification,
        "verification": "fixed-external-source", "recovery": recovery, "license": license,
        "redistribution": "reference-only",
    }


def perfect_pi(identity, kind, path, *, scope=None, **fields):
    return external_resource(
        f"perfect-pi/{identity}", kind, "Perfect Pi", "CheeseFox259/perfect-pi", PERFECT_PI, path,
        scope or {"harness": "pi", "frontend": "cli"},
        "Review and restore through Perfect Pi's pinned source and native maintenance workflow.", **fields,
    )


def char_hook(harness, path, *, frontend="cli", revision=None):
    identity = f"char/{harness}-{frontend}-hook" if harness == "antigravity" else f"char/{harness}-hook"
    return external_resource(
        identity, "hook", "Char", "CheeseFox259/Char", CHAR, path,
        {"harness": harness, "frontend": frontend},
        "Restore or remove using the existing Char integration owner and fixed package.", revision=revision,
    )


def owner_resources(*, live):
    rows = [
        perfect_pi("implement", "skill", "skills/implement/SKILL.md",
                   baseline=f"{MATT_OVERRIDE_BASE}/implement/SKILL.md", presets=("agent-lounge/daily-coding",)),
        perfect_pi("tdd", "skill", "skills/tdd/SKILL.md",
                   baseline=f"{MATT_OVERRIDE_BASE}/tdd/SKILL.md", presets=("agent-lounge/daily-coding",)),
        perfect_pi("code-review", "skill", "skills/code-review/SKILL.md",
                   baseline=f"{MATT_OVERRIDE_BASE}/code-review/SKILL.md", presets=("agent-lounge/daily-coding", "agent-lounge/reviewer")),
        perfect_pi("tools", "extension", "global/extensions/tools.ts"),
        perfect_pi("model-habits", "extension", "global/extensions/model-habits.ts"),
        perfect_pi("minimax-m3.1-flash-preview", "customization", "habits/minimax-m3.1-flash-preview.md",
                   scope={"harness": "pi", "model": "minimax-m3.1-flash-preview"},
                   dependencies=("perfect-pi/model-habits",)),
        perfect_pi("codebase-memory-mcp", "mcp", "manifest.json",
                   revision="0.11.0", baseline="npm:codebase-memory-mcp@0.11.0", license="MIT"),
        perfect_pi("context-mode-mcp", "mcp", "manifest.json",
                   revision="1.0.169", baseline="npm:context-mode@1.0.169", license="Elastic-2.0"),
        perfect_pi("context-mode-extension", "extension", "docs/managed-mcp.md",
                   revision="1.0.169", baseline="npm:context-mode@1.0.169", license="Elastic-2.0",
                   classification="inactive"),
        external_resource(
            "pi-wardrobe/manager", "extension", "Pi Wardrobe", "CheeseFox259/pi-wardrobe", PI_WARDROBE,
            "packages/wardrobe/extensions/wardrobe.mjs", {"harness": "pi", "frontend": "cli"},
            "Restore the fixed native Wardrobe revision and retain the original session binding.", revision="0.1.0",
            presets=("agent-lounge/minimal-coding", "agent-lounge/daily-coding", "agent-lounge/reviewer",
                     "agent-lounge/frontend", "agent-lounge/backend", "agent-lounge/project-manager",
                     "agent-lounge/researcher"),
        ),
        char_hook("codex", "integrations/codex/install.py"),
        char_hook("claude", "integrations/claude/install.py"),
        char_hook("kimi", "integrations/kimi/install.py"),
        char_hook("antigravity", "integrations/antigravity/packages/antigravity-cli.charintegration/hook.py",
                  revision="0.1.0"),
        char_hook("antigravity", "integrations/antigravity/packages/antigravity-desktop.charintegration/hook.py",
                  frontend="desktop", revision="0.1.0"),
        external_resource(
            "char/pi-observer", "extension", "Char", "CheeseFox259/Char", CHAR,
            "integrations/pi/observer.mjs", {"harness": "pi", "frontend": "cli"},
            "Restore the existing Char package through its owner.",
        ),
    ]
    if live:
        probes = {
            "perfect-pi/implement": "skills/implement/SKILL.md",
            "perfect-pi/tdd": "skills/tdd/SKILL.md",
            "perfect-pi/code-review": "skills/code-review/SKILL.md",
            "perfect-pi/tools": "extensions/tools.ts",
            "perfect-pi/model-habits": "extensions/model-habits.ts",
            "perfect-pi/minimax-m3.1-flash-preview": "habits/minimax-m3.1-flash-preview.md",
        }
        pi_root = Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / NATIVE_LOCATIONS["PI_CODING_AGENT_DIR"])
        for item in rows:
            if relative := probes.get(item["id"]):
                item["location"] = str(pi_root.expanduser() / relative)
                item["nativeArtifactPresent"] = Path(item["location"]).is_file()
    return rows


def fixture_tools():
    observations = (
        ("pi", "1.6.0", ("read", "bash", "edit", "write", "grep", "find", "ls"), "tools/measure-g1.py"),
        ("kimi", "2.7.2", ("Read", "Bash"), "tests/test_kimi_pdf_capability.py"),
    )
    return [
        {
            "id": f"{harness}/native-{name.lower()}", "kind": "tool", "owner": f"{harness} Harness",
            "source": f"{harness} {version} built-in {name} tool", "revision": version, "derivedFrom": None,
            "location": None, "scope": {"harness": harness, "frontend": "cli"}, "visibility": "unknown",
            "dependencies": [], "classification": "harness-specific", "verification": "fixed-fixture-observation",
            "evidence": [evidence],
            "recovery": "Restart the native Harness with the original tool selection.",
            "license": "review-required", "redistribution": "reference-only",
        }
        for harness, version, names, evidence in observations
        for name in names
    ]


def antigravity_desktop():
    observation = {"harness": "antigravity", "frontend": "desktop"}
    candidates = (Path("/Applications/Antigravity.app"), Path.home() / "Applications/Antigravity.app")
    for app in candidates:
        try:
            with (app / "Contents/Info.plist").open("rb") as metadata:
                info = plistlib.load(metadata)
        except FileNotFoundError:
            continue
        except (OSError, ValueError, plistlib.InvalidFileException):
            return {**observation, "state": "unknown"}
        if isinstance(info, dict) and isinstance(info.get("CFBundleShortVersionString"), str):
            return {**observation, "state": "observed", "version": info["CFBundleShortVersionString"],
                    "evidence": "application-bundle-metadata"}
        return {**observation, "state": "unknown"}
    return {**observation, "state": "missing"}


def device_dependencies():
    rows = (
        ("node", "Node.js", "26.5.0", "https://github.com/nodejs/node/tree/v26.5.0", "MIT and bundled notices"),
        ("pdftotext", "Poppler", "26.06.0", "https://poppler.freedesktop.org/poppler-26.06.0.tar.xz",
         "GPL-2.0-only OR GPL-3.0-only (Homebrew formula)"),
    )
    return [
        {"id": f"command:{command}", "kind": "tool", "owner": owner, "source": source,
         "revision": version, "derivedFrom": None, "location": None, "scope": "device",
         "visibility": "unknown", "dependencies": [], "classification": "external-reference",
         "verification": "fixed-fixture-observation", "evidence": ["docs/v1.0-g1-evidence.md"],
         "recovery": "Restore through the existing device package manager and verify the selected command.",
         "license": license, "redistribution": "reference-only"}
        for command, owner, version, source, license in rows
    ]
