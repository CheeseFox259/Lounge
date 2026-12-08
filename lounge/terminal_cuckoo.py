from __future__ import annotations

import gzip
import os
from pathlib import Path
import re
import time


_CODEX_NOTICE = re.compile(rb"\x1b\]9;(Approval requested(?::| by )|Codex wants to edit |Question: |Plan mode prompt: )[^\x07\x1b]*[\x07]")


def codex_notices(stream):
    pending = b""
    while chunk := stream.read1(4096):
        data = pending + chunk
        end = 0
        for match in _CODEX_NOTICE.finditer(data):
            end = match.end()
            yield "question" if match[1].startswith((b"Question", b"Plan mode")) else "approval"
        pending = data[end:][-2048:]


def tmux_badge(_runtime: Path, count: int, _reduced_motion: bool) -> str:
    label = f"Cuckoo {count} · Ctrl+]"
    if os.environ.get("TERM") == "dumb" or "NO_COLOR" in os.environ:
        return label
    return f"🔔 {label}" if count > 0 else label
