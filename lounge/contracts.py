from __future__ import annotations

from datetime import date
from pathlib import Path, PurePosixPath
import re
from unicodedata import normalize

from .files import relative
from .result import LoungeError


HARNESSES = {"pi": "pi", "codex": "codex", "claude": "claude", "kimi": "kimi", "antigravity": "agy"}
HOME_TEMPLATES = {"AGENTS.md": None, "knowledge/README.md": None, "repos/README.md": None, "CLAUDE.md": "claude"}
THIRD_PARTY_NOTICES = "docs/third-party.md"
MACOS_APP = "Lounge.app"
MACOS_DESKTOP = f"{MACOS_APP}/Contents/MacOS/Lounge"
MACOS_NODE = "runtime/bin/node"
NODE_VERSION = "22.19.0"
NODE_SOURCE_SHA256 = "0272acfce50ce9ad060288321b1092719a7f19966f81419835410c59c09daa46"
CHAR_PIN = "runtime/assets/cuckoo/char-revision.txt"
NPM_LOCK = "runtime/package-lock.json"
PI_PROVIDER_MANIFEST = "runtime/node_modules/@earendil-works/pi-ai/dist/providers/data/.manifest.json"
PRODUCT_GENERATORS = {
    "launcher": {"owner": "launcher", "path": "lounge"},
    "adapters": {
        harness: {"owner": "launcher", "path": f"lounge-{harness}", "executable": executable}
        for harness, executable in HARNESSES.items()
    },
    "homeTemplates": HOME_TEMPLATES,
}


def record(value: object, fields: str, label: str, *, code: int = 4, schema_versions: tuple[int, ...] = (1,)) -> dict:
    if not isinstance(value, dict) or set(value) != set(fields.split()) | {"schemaVersion"}:
        raise LoungeError(code, f"Invalid {label} fields")
    if type(value["schemaVersion"]) is not int or value["schemaVersion"] not in schema_versions:
        raise LoungeError(code, f"Unsupported {label} schemaVersion")
    return value


def sha256(value: object, *, code: int = 4) -> str:
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise LoungeError(code, "Expected a complete lowercase SHA-256 digest")
    return value


def identifier(value: str, *, code: int = 2) -> str:
    if not isinstance(value, str) or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", value):
        raise LoungeError(code, f"Invalid identity {value!r}")
    return value


def manifest(value: dict) -> dict:
    fields = "version sourceCommit platforms python files entrypoint verification migrationVersion"
    has_generation = isinstance(value, dict) and "generators" in value
    has_macos = isinstance(value, dict) and "macosRuntime" in value
    if has_macos:
        fields += " macosRuntime"
    value = record(value, fields + (" generators thirdPartyNotices" if has_generation else ""), "Product Manifest")
    if not isinstance(value["version"], str) or not re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.-]+)?", value["version"],
    ):
        raise LoungeError(4, "Invalid Product version")
    commit = value["sourceCommit"]
    if commit is not None and (not isinstance(commit, str) or not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", commit)):
        raise LoungeError(4, "Invalid Product source commit")
    if commit is None and not value["version"].endswith("-dev"):
        raise LoungeError(4, "A fixed Product version requires a source commit")
    if has_generation and (value["generators"] != PRODUCT_GENERATORS or value["thirdPartyNotices"] != THIRD_PARTY_NOTICES):
        raise LoungeError(4, "Invalid Product generators or third-party notices")
    if (value["platforms"] != ["darwin"] or value["python"] != ">=3.11"
            or type(value["migrationVersion"]) is not int or value["migrationVersion"] != 1
            or value["entrypoint"] != "bin/lounge"
            or value["verification"] != ["doctor", "version"] or not isinstance(value["files"], list)):
        raise LoungeError(4, "Unsupported Product runtime, entrypoint, or verification")
    seen = set()
    file_keys = {"product-manifest.json"}
    parent_keys = set()
    for entry in value["files"]:
        if not isinstance(entry, dict) or set(entry) != {"path", "kind", "sha256", "mode", "license"}:
            raise LoungeError(4, "Invalid Product file")
        if not isinstance(entry["path"], str):
            raise LoungeError(4, "Invalid Product file path")
        path = relative(entry["path"])
        if any(part.startswith(".") for part in Path(path).parts) and not (has_macos and path == PI_PROVIDER_MANIFEST):
            raise LoungeError(4, f"Private path is not a Product file: {path}")
        path_key = normalize("NFC", path).casefold()
        if path_key in file_keys:
            raise LoungeError(4, f"Duplicate Product file {path}")
        file_keys.add(path_key)
        parent_keys.update(parent.as_posix() for parent in PurePosixPath(path_key).parents)
        seen.add(path)
        if (entry["kind"] not in ("product", "home-template")
                or type(entry["mode"]) is not int or entry["mode"] not in (0o644, 0o755)
                or not isinstance(entry["license"], str) or not entry["license"]):
            raise LoungeError(4, f"Invalid ownership, file mode, or license for {path}")
        if (entry["kind"] == "home-template") != path.startswith("templates/"):
            raise LoungeError(4, f"Incorrect template ownership for {path}")
        if entry["kind"] == "home-template" and path.removeprefix("templates/") not in HOME_TEMPLATES:
            raise LoungeError(4, f"Unknown Home template {path}")
        if path == value["entrypoint"] and entry["mode"] != 0o755:
            raise LoungeError(4, "Product entrypoint must be executable")
        sha256(entry["sha256"])
    if file_keys & parent_keys:
        raise LoungeError(4, "Product file conflicts with a directory")
    if has_generation and THIRD_PARTY_NOTICES not in seen:
        raise LoungeError(4, "Product Manifest is missing its third-party notices")
    if "bin/lounge" not in seen or "lounge/cli.py" not in seen:
        raise LoungeError(4, "Product Manifest is missing its entrypoint or CLI implementation")
    if has_macos:
        macos_manifest(value["macosRuntime"], {entry["path"]: entry for entry in value["files"]})
    return value


def macos_manifest(runtime: object, files: dict) -> None:
    fields = {"architecture", "nodeVersion", "nodeLibrary", "nodeSourceSha256", "charRevision", "npmLockSha256", "signing"}
    if (not isinstance(runtime, dict) or set(runtime) != fields
            or not all(isinstance(value, str) for value in runtime.values())
            or runtime["architecture"] not in ("arm64", "x86_64")
            or runtime["nodeVersion"] != NODE_VERSION or runtime["nodeSourceSha256"] != NODE_SOURCE_SHA256
            or runtime["signing"] not in ("adhoc", "identity")
            or not re.fullmatch(rf"(?:{re.escape(MACOS_APP)}/Contents/Frameworks|runtime/lib)/libnode\.\d+\.dylib",
                                runtime["nodeLibrary"])
            or not re.fullmatch("[a-f0-9]{40}", runtime["charRevision"])):
        raise LoungeError(4, "Invalid macOS Product runtime")
    app_contents = f"{MACOS_APP}/Contents"
    required = {
        MACOS_NODE, runtime["nodeLibrary"], "runtime/Node-LICENSE.txt", CHAR_PIN, NPM_LOCK, PI_PROVIDER_MANIFEST,
        "runtime/assets/cuckoo/Char-LICENSE.txt",
        "runtime/node_modules/@earendil-works/pi-codemode/dist/runtime/worker.js",
        "runtime/node_modules/quickjs-wasi/quickjs.wasm",
    }
    executables = [MACOS_NODE]
    if macos_has_desktop(runtime):
        required.update({
            MACOS_DESKTOP, f"{app_contents}/Info.plist", f"{app_contents}/_CodeSignature/CodeResources",
            f"{app_contents}/Resources/Char-LICENSE.txt", f"{app_contents}/Resources/Char-revision.txt",
        })
        executables.append(MACOS_DESKTOP)
    elif any(name.startswith(f"{MACOS_APP}/") for name in files):
        raise LoungeError(4, "Terminal-only macOS Product includes an unexpected desktop bundle")
    if (not required <= files.keys()
            or not {"runtime/assets/cuckoo/cuckoo-idle.rgba.gz", "runtime/assets/cuckoo/char-icon-idle.rgba.gz",
                    "runtime/assets/cuckoo/cream-square-idle.rgba.gz"} & files.keys()
            or any(files[name]["mode"] != 0o755 for name in executables)
            or files[NPM_LOCK]["sha256"] != sha256(runtime["npmLockSha256"])):
        raise LoungeError(4, "Incomplete macOS Product runtime inventory")


def macos_has_desktop(runtime: dict) -> bool:
    return runtime["nodeLibrary"].startswith(f"{MACOS_APP}/")


def install_receipt(value: dict) -> dict:
    value = record(
        value, "version manifestDigest home product launcher launcherState files migrationVersion adapters verification "
        "previousProduct backups",
        "Install Receipt",
    )
    sha256(value["manifestDigest"])
    for field in ("home", "product", "launcher"):
        if not isinstance(value[field], str) or not Path(value[field]).is_absolute():
            raise LoungeError(4, f"Invalid installation {field}")
    if not isinstance(value["files"], dict) or not isinstance(value["adapters"], dict) or not isinstance(value["backups"], list):
        raise LoungeError(4, "Invalid Install Receipt files or adapters")
    for path, state in value["files"].items():
        relative(path)
        file_state(state)
    file_state(value["launcherState"])
    for harness, adapter in value["adapters"].items():
        if (harness not in HARNESSES or not isinstance(adapter, dict)
                or set(adapter) != {"state", "executable", "launcher", "launcherState"}):
            raise LoungeError(4, "Invalid installed Harness adapter")
        if adapter["state"] == "installed":
            for field in ("executable", "launcher"):
                if not isinstance(adapter[field], str) or not Path(adapter[field]).is_absolute():
                    raise LoungeError(4, f"Invalid Harness adapter {field}")
            file_state(adapter["launcherState"])
        elif adapter["state"] != "missing" or any(
            adapter[field] is not None for field in ("executable", "launcher", "launcherState")
        ):
            raise LoungeError(4, "Invalid missing Harness adapter")
    return value


def file_state(value: object) -> None:
    if (not isinstance(value, dict) or set(value) != {"sha256", "mode"}
            or type(value["mode"]) is not int or not 0 <= value["mode"] <= 0o7777):
        raise LoungeError(4, "Invalid file state")
    sha256(value["sha256"])


def support_record(value: dict) -> dict:
    value = record(
        value, "harness frontend runtime model operation strategy evidence limits verifiedAt enforcement", "Support Record",
    )
    if value["frontend"] not in ("cli", "desktop") or value["strategy"] not in (
        "native", "adapter", "new-session", "independent-session", "unsupported", "unverified",
    ):
        raise LoungeError(4, "Invalid Support Record frontend or strategy")
    if not all(isinstance(value[key], str) and value[key] for key in ("harness", "runtime", "model", "operation")):
        raise LoungeError(4, "Invalid Support Record identity")
    for field in ("evidence", "limits"):
        if not isinstance(value[field], list) or not all(isinstance(item, str) for item in value[field]):
            raise LoungeError(4, f"Invalid Support Record {field}")
    if value["strategy"] in {"native", "adapter", "new-session", "independent-session"}:
        verified_at = value["verifiedAt"]
        if not value["evidence"] or not isinstance(verified_at, str):
            raise LoungeError(4, "Claimed support requires dated evidence")
        try:
            date.fromisoformat(verified_at)
        except ValueError as error:
            raise LoungeError(4, "Claimed support requires an ISO verification date") from error
    enforcement = value["enforcement"]
    if (not isinstance(enforcement, dict) or set(enforcement) != {"state", "runtime", "guidance"}
            or enforcement["state"] not in ("enforced", "advisory", "unknown")
            or any(not isinstance(enforcement[field], list) or
                   not all(isinstance(ref, str) and ref for ref in enforcement[field])
                   for field in ("runtime", "guidance"))):
        raise LoungeError(4, "Invalid Support Record enforcement evidence")
    if enforcement["state"] == "enforced" and not enforcement["runtime"]:
        raise LoungeError(4, "Enforced support requires a native or mechanical runtime observation")
    return value


def environment_receipt(value: dict) -> dict:
    value = record(
        value, "taskId harness frontend runtime model preset project permissions resources customizations "
        "capabilities deviceRequirements degradations verification recovery evidence", "effective environment receipt",
    )
    identifier(value["taskId"], code=4)
    if value["frontend"] not in ("cli", "desktop", "unknown"):
        raise LoungeError(4, "Invalid effective environment frontend")
    if not isinstance(value["evidence"], dict) or set(value["evidence"]) != {"declared", "native", "mechanical"}:
        raise LoungeError(4, "Effective environment must distinguish declared, native, and mechanical evidence")
    return value


PERFORMANCE_UNITS = {
    "skillSummaries": "count", "skillSummaryBytes": "bytes", "duplicateSkills": "count",
    "tools": "count", "toolSchemaBytes": "bytes", "inputTokens": "tokens",
    "coldStart": "ms", "warmStart": "ms", "activation": "ms", "recovery": "ms",
    "extraProcesses": "count", "processTime": "ms", "taskQuality": "ratio",
    "operationSteps": "count",
}


def performance_record(value: dict) -> dict:
    value = record(value, "harness frontend runtime model scenario metrics", "performance record")
    if not isinstance(value["metrics"], dict) or set(value["metrics"]) != set(PERFORMANCE_UNITS):
        raise LoungeError(4, "Performance record must state each metric, including unknowns")
    for name, observation in value["metrics"].items():
        if not isinstance(observation, dict) or set(observation) != {"kind", "unit", "value", "evidence"}:
            raise LoungeError(4, f"Invalid performance observation {name}")
        number = observation["value"]
        kind = observation["kind"]
        if observation["unit"] != PERFORMANCE_UNITS[name] or kind not in ("measured", "estimated", "unknown"):
            raise LoungeError(4, f"Invalid performance unit or evidence kind for {name}")
        if (kind == "unknown" and number is not None) or (
            kind != "unknown" and (type(number) not in (int, float) or not 0 <= number < float("inf")
                                   or not observation["evidence"])
        ):
            raise LoungeError(4, f"Performance value and evidence disagree for {name}")
    return value
