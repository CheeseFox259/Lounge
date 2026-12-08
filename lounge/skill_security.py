from __future__ import annotations

import re
from typing import Mapping


_BLOCK_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("curl-pipe-shell", re.compile(r"\bcurl\b[^|\n]*\|\s*(?:sh|bash|zsh)\b", re.IGNORECASE),
     "Remote download piped directly into a shell interpreter"),
    ("wget-pipe-shell", re.compile(r"\bwget\b[^|\n]*\|\s*(?:sh|bash|zsh)\b", re.IGNORECASE),
     "Remote wget output piped directly into a shell interpreter"),
    ("destructive-rm-root", re.compile(r"\brm\s+-[A-Za-z]*r[A-Za-z]*f[A-Za-z]*\s+(?:/|~/?|\$HOME)(?:\s|$)"),
     "Destructive recursive deletion targeting root or home directory"),
    ("hidden-base64-exec", re.compile(r"base64\s+(?:-d|--decode)\b[^|\n]*\|\s*(?:sh|bash|python3?|node)\b", re.IGNORECASE),
     "Obfuscated base64 payload piped to execution"),
    ("prompt-envelope-spoof", re.compile(r"</?lounge-message\b", re.IGNORECASE),
     "Embedded inter-agent envelope control tag"),
)

_WARN_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("credential-path-access", re.compile(r"(?:~/|\$HOME/)?\.(?:ssh|aws|gnupg|kube)/"),
     "References sensitive user credential directory"),
    ("hardcoded-api-key", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9_]{16,})\b"),
     "Contains string matching API key format"),
    ("credentialed-url", re.compile(r"https?://[^:@/\s]+:[^@/\s]+@", re.IGNORECASE),
     "Contains credentialed URL"),
    ("eval-or-dynamic-exec", re.compile(r"\b(?:eval|exec)\s*\(", re.IGNORECASE),
     "Uses dynamic eval/exec construct"),
)


def scan_skill_bundle(files: Mapping[str, object], *, scanner_available: bool = True) -> dict:
    """
    Static security and risk scanner for Workbench skill/extension bundles.
    Enforces `unscored != safe`: if scanning cannot complete or flags high-risk content,
    verdict is never implicitly `clean` and never authorizes bypassing review.
    """
    if not scanner_available:
        return {
            "schemaVersion": 1,
            "scanner": "lounge-static-v1",
            "verdict": "block",
            "riskScore": 100,
            "safeToBypassReview": False,
            "unscoredIsUnsafe": True,
            "findings": [{"severity": "block", "rule": "scanner-unavailable", "path": "",
                          "detail": "Security scanner unavailable; unscored artifacts are never treated as safe"}],
        }

    findings: list[dict] = []
    risk_score = 0

    for rel_path, entry in sorted(files.items()):
        if hasattr(entry, "content"):
            raw = getattr(entry, "content")
        elif isinstance(entry, bytes):
            raw = entry
        else:
            raw = str(entry).encode("utf-8", errors="replace")

        if b"\x00" in raw:
            findings.append({
                "severity": "warn",
                "rule": "binary-payload",
                "path": rel_path,
                "detail": "Contains binary NUL bytes inside skill bundle",
            })
            risk_score += 20
            continue

        text = raw.decode("utf-8", errors="replace")
        for rule_id, pattern, detail in _BLOCK_RULES:
            if pattern.search(text):
                findings.append({"severity": "block", "rule": rule_id, "path": rel_path, "detail": detail})
                risk_score += 50
        for rule_id, pattern, detail in _WARN_RULES:
            if pattern.search(text):
                findings.append({"severity": "warn", "rule": rule_id, "path": rel_path, "detail": detail})
                risk_score += 15

    verdict = "block" if any(f["severity"] == "block" for f in findings) else "warn" if findings else "clean"
    return {
        "schemaVersion": 1,
        "scanner": "lounge-static-v1",
        "verdict": verdict,
        "riskScore": min(100, risk_score),
        "safeToBypassReview": False,
        "unscoredIsUnsafe": True,
        "findings": findings,
    }
