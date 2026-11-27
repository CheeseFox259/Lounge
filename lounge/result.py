from __future__ import annotations

from dataclasses import dataclass, field
import json
import sys


STATUSES = ("ok", "failed", "usage-error", "blocked", "conflict", "partial")


class LoungeError(Exception):
    def __init__(self, code: int, message: str, *, actions: tuple[str, ...] = ()):
        super().__init__(message)
        self.code = code
        self.actions = actions


@dataclass
class Result:
    facts: dict = field(default_factory=dict)
    unknowns: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = ()
    next_actions: tuple[str, ...] = ()
    code: int = 0

    def emit(self, as_json: bool) -> int:
        if as_json:
            print(json.dumps({
                "schemaVersion": 1,
                "status": STATUSES[self.code],
                "facts": self.facts,
                "unknowns": self.unknowns,
                "diagnostics": self.diagnostics,
                "nextActions": self.next_actions,
            }, ensure_ascii=False))
            return self.code
        for key, value in self.facts.items():
            if isinstance(value, str):
                print(f"{key}  {value}")
            else:
                print(f"{key}  {json.dumps(value, ensure_ascii=False, indent=2)}")
        for value in self.unknowns:
            print(f"Unknown  {value}")
        for value in self.next_actions:
            print(f"Next  {value}")
        for diagnostic in self.diagnostics:
            print(diagnostic, file=sys.stderr)
        return self.code
