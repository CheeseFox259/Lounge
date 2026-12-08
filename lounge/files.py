from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import difflib
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import tempfile

from .result import LoungeError


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def payload(document: dict) -> bytes:
    return json.dumps(document, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def unique_object(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON property {key!r}")
        result[key] = value
    return result


def json_object(content: bytes) -> dict:
    value = json.loads(content, object_pairs_hook=unique_object)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def relative(value: str) -> str:
    path = PurePosixPath(value)
    if not path.parts or path.is_absolute() or ".." in path.parts or path.as_posix() != value:
        raise LoungeError(4, f"Invalid relative path {value!r}")
    if any(character in value for character in ("\\", "\x00", "\r", "\n")):
        raise LoungeError(4, f"Invalid relative path {value!r}")
    return value


def checked_path(root: Path, name: str) -> Path:
    path = root / relative(name)
    if path.resolve() != path:
        raise LoungeError(4, f"Symbolic link in managed path {path}")
    return path


def directory_identity(path: Path) -> dict | None:
    if not path.is_absolute() or path.resolve() != path:
        raise LoungeError(4, f"Project directory is not a canonical path: {path}")
    try:
        metadata = path.stat(follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(metadata.st_mode):
        return None
    return {"device": metadata.st_dev, "inode": metadata.st_ino}


def private_directory(path: Path, *, create: bool = False) -> None:
    if path.resolve() != path:
        raise LoungeError(4, "Local State cannot traverse a symbolic link")
    if create:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        metadata = path.stat()
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
        raise LoungeError(3, "Local State must be a private directory owned by the current user")


@dataclass(frozen=True)
class File:
    content: bytes
    mode: int = 0o644

    def state(self) -> dict:
        return {"sha256": digest(self.content), "mode": self.mode}


@contextmanager
def regular_file(path: Path):
    if path.resolve() != path:
        raise LoungeError(4, f"Symbolic link in managed path {path}")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        yield None
        return
    with os.fdopen(descriptor, "rb") as stream:
        mode = os.fstat(stream.fileno()).st_mode
        if not stat.S_ISREG(mode):
            raise LoungeError(4, f"Expected a regular file at {path}")
        yield stream, stat.S_IMODE(mode)


def inspect_file(path: Path) -> File | None:
    with regular_file(path) as opened:
        if opened is None:
            return None
        stream, mode = opened
        return File(stream.read(), mode)


def digest_file(path: Path) -> dict | None:
    with regular_file(path) as opened:
        if opened is None:
            return None
        stream, mode = opened
        return {"sha256": hashlib.file_digest(stream, "sha256").hexdigest(), "mode": mode}


def sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_file(path: Path, file: File | None) -> None:
    if path.resolve() != path:
        raise LoungeError(4, f"Symbolic link in managed path {path}")
    if file is None:
        path.unlink()
        sync_directory(path.parent)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".lounge-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(file.content)
            os.fchmod(stream.fileno(), file.mode)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        sync_directory(path.parent)
    finally:
        Path(name).unlink(missing_ok=True)


def write_file_exclusive(path: Path, file: File) -> None:
    """Create a brand-new regular file exclusively with O_CREAT|O_EXCL|O_NOFOLLOW."""
    if path.resolve() != path:
        raise LoungeError(4, f"Symbolic link in managed path {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags, file.mode)
    except FileExistsError as error:
        raise LoungeError(4, f"Exclusive target already exists: {path}") from error
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(file.content)
        os.fchmod(stream.fileno(), file.mode)
        stream.flush()
        os.fsync(stream.fileno())
    sync_directory(path.parent)


def merge_or_conflict(base: File | None, ours: File | None, theirs: File | None) -> tuple[str, File | None]:
    """Deterministic 3-way merge that fails closed on overlapping concurrent edits."""
    if ours == theirs:
        return "clean", ours
    if base == ours:
        return "theirs", theirs
    if base == theirs:
        return "ours", ours
    if base is None or ours is None or theirs is None:
        return "conflict", None
    if any(b"\x00" in entry.content for entry in (base, ours, theirs)):
        return "conflict", None
    mode = theirs.mode if ours.mode == base.mode else ours.mode if theirs.mode == base.mode else None
    if mode is None:
        return "conflict", None
    try:
        base_lines = base.content.decode("utf-8").splitlines(keepends=True)
        our_lines = ours.content.decode("utf-8").splitlines(keepends=True)
        their_lines = theirs.content.decode("utf-8").splitlines(keepends=True)
    except UnicodeDecodeError:
        return "conflict", None

    our_ops = [op for op in difflib.SequenceMatcher(None, base_lines, our_lines).get_opcodes() if op[0] != "equal"]
    their_ops = [op for op in difflib.SequenceMatcher(None, base_lines, their_lines).get_opcodes() if op[0] != "equal"]
    # Fail closed if both branches touch any overlapping base range.
    for _, a1, a2, _, _ in our_ops:
        for _, b1, b2, _, _ in their_ops:
            if max(a1, b1) < min(a2, b2) or (a1 == a2 == b1 == b2):
                return "conflict", None

    merged: list[str] = []
    pos = 0
    events = sorted(
        [(a1, a2, our_lines[j1:j2]) for _, a1, a2, j1, j2 in our_ops]
        + [(b1, b2, their_lines[j1:j2]) for _, b1, b2, j1, j2 in their_ops],
        key=lambda item: (item[0], item[1]),
    )
    for start, end, replacement in events:
        if start < pos:
            return "conflict", None
        merged.extend(base_lines[pos:start])
        merged.extend(replacement)
        pos = end
    merged.extend(base_lines[pos:])
    return "merged", File("".join(merged).encode("utf-8"), mode)


def read_document(path: Path) -> dict | None:
    file = inspect_file(path)
    if file is None:
        return None
    try:
        return json_object(file.content)
    except (ValueError, UnicodeError) as error:
        raise LoungeError(4, f"Invalid JSON at {path}: {error}") from error


def write_document(path: Path, document: dict) -> None:
    write_file(path, File(payload(document), 0o600))
