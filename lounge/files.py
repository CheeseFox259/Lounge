from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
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
