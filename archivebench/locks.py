"""Folder locks that recover from a crash.

`core.locked` writes only a process ID, and `core.py` is part of saved run identities, so the
owner record and the recovery live here.
"""

import ctypes
import json
import os
import platform
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from . import core

OWNER = ".lock-owner"


def process_alive(pid: int, started_before: float) -> bool:
    """Whether `pid` still runs and already ran at `started_before`; when unsure, say it does."""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True
        return True
    # os.kill(pid, 0) sends Ctrl+C on Windows, so ask the kernel instead.
    kernel = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    synchronize, query = 0x00100000, 0x1000
    handle = kernel.OpenProcess(synchronize | query, False, pid)
    if not handle:
        no_such_process = 87
        return getattr(ctypes, "get_last_error")() != no_such_process
    handle = ctypes.c_void_p(handle)
    try:
        if kernel.WaitForSingleObject(handle, 0) == 0:
            return False
        times = [ctypes.c_uint64() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
            return True
        # Windows reuses process IDs; one created well after the lock is another
        # program. The margin covers a corrected clock.
        created = times[0].value / 1e7 - 11644473600
        return created <= started_before + 600
    finally:
        kernel.CloseHandle(handle)


def lock_owner(root: Path) -> tuple[int | None, bool | None]:
    """The lock's process ID and whether it runs; None when another computer may hold it."""
    lock = root / ".lock"
    try:
        pid = int(lock.read_text(encoding="utf-8"))
        written = lock.stat().st_mtime
    except OSError, ValueError:
        return None, None
    try:
        owner = json.loads((root / OWNER).read_text(encoding="utf-8"))
        here = owner == {"pid": pid, "host": platform.node()}
    except OSError, ValueError:
        here = False
    return pid, process_alive(pid, written) if here else None


def benchmark_blocker(root: Path, status: str | None = None) -> str | None:
    """Explain why a checkpoint is read-only. Only a writer may recover a dead lock."""
    if (root / ".lock").exists() and lock_owner(root)[1] is not False:
        return "Wait for the benchmark to finish, then reload the results."
    if status == "running":
        return (
            "The benchmark stopped before it finished. Resume it with the same settings "
            "in the same output folder, then reload the results."
        )
    return None


def release_stale_lock(root: Path) -> None:
    """Remove a lock only when this computer wrote it and that process is gone."""
    if lock_owner(root)[1] is not False:
        return
    # One recoverer at a time, or a second could delete the lock the first one just took.
    # On Windows the guard disappears with its process.
    guard = root / ".lock-recovery"
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_TEMPORARY", 0)
    try:
        handle = os.open(guard, flags)
    except FileExistsError, PermissionError:
        return
    try:
        pid, running = lock_owner(root)
        if running is False:
            (root / ".lock").unlink()
            print(f"Recovered {root}: process {pid} stopped without unlocking.", file=sys.stderr)
    finally:
        os.close(handle)
        guard.unlink(missing_ok=True)


@contextmanager
def recoverable(root: Path) -> Generator[None]:
    """Clear a crashed run's lock and record this owner, around code that takes `core.locked`."""
    release_stale_lock(root)
    owner = root / OWNER
    mine = json.dumps({"pid": os.getpid(), "host": platform.node()})
    writes = not (root / ".lock").exists()
    if writes:
        core.save(owner, json.loads(mine))
    try:
        yield
    finally:
        try:
            if writes and json.loads(owner.read_text(encoding="utf-8")) == json.loads(mine):
                owner.unlink()
        except OSError, ValueError:
            pass


@contextmanager
def locked(root: Path) -> Generator[None]:
    """Hold the folder as its single writer; raises FileExistsError while another run holds it."""
    with recoverable(root), core.locked(root):
        yield
