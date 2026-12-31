"""Atomic text replacement; callers retain directory and permission policy."""

from __future__ import annotations

import fcntl
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path


def atomic_write_text(
    destination: Path,
    payload: str,
    *,
    mode: int | None = None,
    sync_directory: bool = False,
) -> None:
    """Replace a file in an existing directory, cleaning up unsuccessful writes.

    With no explicit mode, keep mkstemp's private permissions. Callers that
    preserve an existing file's mode must resolve and pass it themselves.
    """
    descriptor, temporary_name = tempfile.mkstemp(
        dir=destination.parent,
        prefix=f".{destination.name}.",
        suffix=".tmp",
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            os.chmod(temporary, mode)
        os.replace(temporary, destination)
        if sync_directory:
            fsync_directory(destination.parent)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def fsync_directory(directory: Path) -> None:
    """Best-effort directory sync on platforms/filesystems that support it."""
    if not hasattr(os, "O_DIRECTORY"):
        return
    try:
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError:
        # Replacement is still atomic when directory syncing is unsupported.
        pass


@contextmanager
def exclusive_file_lock(lock_path: Path):
    """Lock a stable sibling file across atomic replacements of the protected file."""
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    try:
        if os.fstat(descriptor).st_size == 0:
            os.write(descriptor, b"\0")
        os.lseek(descriptor, 0, os.SEEK_SET)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        locked = True
        yield
    finally:
        if locked:
            os.lseek(descriptor, 0, os.SEEK_SET)
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)
