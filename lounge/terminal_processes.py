from __future__ import annotations

import ctypes
import errno
import json
import os
from pathlib import Path
import signal
import subprocess
import time

from .result import LoungeError


class TerminalProcesses:
    def __init__(self, marker: Path, control: Path):
        self._check = ctypes.CDLL("/usr/lib/libsandbox.dylib", use_errno=True).sandbox_check
        self._check.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int)
        self._marker = marker
        self._control = control

    @property
    def policy(self) -> str:
        marker = json.dumps(str(self._marker), ensure_ascii=False)
        control = json.dumps(str(self._control), ensure_ascii=False)
        return f"(allow file-write-data (literal {marker})) (deny file-write-data (literal {control}))"

    def _permission(self, pid: int, path: Path) -> int:
        ctypes.set_errno(0)
        result = self._check(pid, b"file-write-data", 1, ctypes.c_char_p(os.fsencode(path)))
        if result < 0:
            error = ctypes.get_errno()
            if error == errno.ESRCH:
                return 1
            raise OSError(error, os.strerror(error))
        return result

    def contains(self, pid: int) -> bool:
        return self._permission(pid, self._marker) == 0 and self._permission(pid, self._control) == 1

    def _members(self) -> list[int]:
        rows = subprocess.run(["/bin/ps", "-U", str(os.getuid()), "-o", "pid=,stat="],
                              check=True, capture_output=True, text=True, timeout=2).stdout
        members = []
        for line in rows.splitlines():
            pid_text, status = line.split()
            pid = int(pid_text)
            if not status.startswith("Z") and self.contains(pid):
                members.append(pid)
        return members

    def stop(self) -> None:
        deadline = time.monotonic() + 3
        while members := self._members():
            if time.monotonic() >= deadline:
                raise LoungeError(4, "无法核对受管终端的 Shell 进程已退出。")
            for pid in members:
                if self.contains(pid):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        continue
            time.sleep(0.025)
