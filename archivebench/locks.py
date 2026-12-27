"""Folder locks that recover from a crash.

`core.locked` writes only a process ID, and `core.py` is part of saved run identities, so the
owner record and the recovery live here.
"""

import ctypes
import errno
import json
import os
import platform
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import core

OWNER = ".lock-owner"
RECOVERY = ".lock-recovery"
take_lock = core.locked
# What a drive or folder answers when it can never be held. Linux itself reports a full lock
# table as ENOMEM; ENOLCK comes from a network drive without a lock service.
UNSUPPORTED = {
    errno.EACCES,
    errno.EBADF,
    errno.EINVAL,
    errno.ENOLCK,
    errno.ENOSYS,
    errno.EOPNOTSUPP,
}
# The kernel gives the first process ID namespace, the one outside every container, this fixed name.
HOST_PID_NAMESPACE = "pid:[4026531836]"


def linux_stat(pid: int) -> list[bytes]:
    """`/proc/PID/stat` from its third field on; the program name before it may hold anything."""
    return Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()


def linux_facts() -> dict[str, Any] | None:
    """What later proves that this process is gone; None when `/proc` does not describe it."""
    try:
        # A container can show another process ID namespace's /proc, with other programs' facts.
        if os.readlink("/proc/self") != str(os.getpid()):
            return None
        facts = {
            "boot": Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip(),
            "pid_namespace": os.readlink("/proc/self/ns/pid"),
            # Clock ticks since boot, so setting the clock changes nothing.
            "started": int(linux_stat(os.getpid())[19]),
        }
    except OSError, ValueError, IndexError:
        return None
    try:
        machine = Path("/etc/machine-id").read_text(encoding="utf-8").strip()
    except OSError, ValueError:
        machine = ""
    # The folder may be shared, and the machine ID itself is meant to stay private.
    return {**facts, "machine": machine and core.fingerprint(["archivebench-lock", machine])}


def owner_record() -> dict[str, Any]:
    record: dict[str, Any] = {"pid": os.getpid(), "host": platform.node()}
    if sys.platform == "linux":
        record["linux"] = linux_facts()
    return record


def linux_owner_alive(pid: int, owner: Any) -> bool | None:
    """Whether the recorded process runs; None unless this system can prove it."""
    here = owner_record()
    try:
        then, now = owner["linux"], here["linux"]
        if (owner["pid"], owner["host"]) != (pid, here["host"]):
            return None
        # Another container has its own process IDs; this one cannot look them up.
        if then["pid_namespace"] != now["pid_namespace"]:
            return None
        if then["boot"] == now["boot"]:
            return process_alive(pid, 0, then["started"])
        # A restart ends every process, but only if this is the same machine: another one can
        # share the name and folder. Containers often share a machine ID too, so the main process
        # ID namespace must have written the lock. Cloned machines sharing both still look alike.
        same_machine = now["machine"] and then["machine"] == now["machine"]
        return False if same_machine and now["pid_namespace"] == HOST_PID_NAMESPACE else None
    except KeyError, TypeError:
        return None


def process_alive(pid: int, started_before: float, linux_started: int | None = None) -> bool:
    """Whether `pid` still runs and is the same process; when unsure, say it does.

    Windows compares its start with `started_before`, Linux with the exact `linux_started`.
    """
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass  # Another user's process; its start time is still readable.
        if linux_started is None:
            return True
        try:
            stat = linux_stat(pid)
            # Killed, and only waiting for its parent to collect it: no thread is left.
            finished = stat[0] == b"Z" and stat[17] == b"1"
            return int(stat[19]) == linux_started and not finished
        except OSError, ValueError, IndexError:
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
    """The lock's process ID and whether it runs; None when nothing here can prove either."""
    lock = root / ".lock"
    try:
        pid = int(lock.read_text(encoding="utf-8"))
        written = lock.stat().st_mtime
    except OSError, ValueError:
        return None, None
    try:
        owner = json.loads((root / OWNER).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return pid, None
    if sys.platform == "linux":
        return pid, linux_owner_alive(pid, owner)
    here = owner == {"pid": pid, "host": platform.node()}
    return pid, process_alive(pid, written) if here else None


def benchmark_blocker(root: Path, status: str | None = None) -> str | None:
    """Explain why a checkpoint is read-only. Only a writer may recover a dead lock."""
    lock = root / ".lock"
    if lock.exists() and (running := lock_owner(root)[1]) is not False:
        wait = "Wait for the benchmark to finish, then reload the results."
        if running is None and sys.platform == "linux":
            wait += (
                " This system cannot tell whether it still runs. If no computer or container "
                f"uses this folder, delete {lock}."
            )
        return wait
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
    guard = root / RECOVERY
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


def hold_folder(root: Path) -> int | None:
    """Keep other runs on this Linux machine out of the folder until the handle closes.

    The kernel drops the hold with its process. It need not reach other computers on a network
    drive: only the machine that wrote `.lock` can prove its owner gone. NFS and SMB pass on locks
    on files, with limits on how they are opened, but leave a folder's to this kernel.
    None when the drive does not support this.
    """
    assert sys.platform == "linux"
    import fcntl

    handle = None
    try:
        handle = os.open(root, os.O_RDONLY)
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError as error:
        if handle is not None:
            os.close(handle)
        if isinstance(error, BlockingIOError):
            raise FileExistsError(17, "A run is using this folder", str(root / ".lock")) from None
        if error.errno in UNSUPPORTED:
            return None
        raise


def clear_dead_lock(root: Path, held: bool) -> None:
    pid, running = lock_owner(root)
    lock = root / ".lock"
    # The record goes first, or it could describe the next lock, even another computer's.
    # Without the hold the lock must stay, and without its record it reads as uncertain.
    if running is False or not lock.exists():
        (root / OWNER).unlink(missing_ok=True)
    if running is False and held:
        lock.unlink()
        print(f"Recovered {root}: process {pid} stopped without unlocking.", file=sys.stderr)


@contextmanager
def linux_locked(root: Path) -> Generator[None]:
    root.mkdir(parents=True, exist_ok=True)
    owner = root / OWNER
    handle = hold_folder(root)
    try:
        clear_dead_lock(root, held=handle is not None)
        with take_lock(root):
            try:
                if handle is not None:
                    core.save(owner, owner_record())
                    (root / RECOVERY).unlink(missing_ok=True)  # Left by an older version.
                yield
            finally:
                owner.unlink(missing_ok=True)
    finally:
        if handle is not None:
            os.close(handle)


@contextmanager
def recoverable(root: Path) -> Generator[None]:
    """Make a crashed run's lock recoverable around code that takes `core.locked` itself."""
    if sys.platform == "linux":
        # shortcut: swaps a module attribute, so only the single-threaded CLI may use this; when
        # core.py and fixed.py may change, let them call `locked` here.
        setattr(core, "locked", locked)
        try:
            yield
        finally:
            setattr(core, "locked", take_lock)
        return
    release_stale_lock(root)
    owner = root / OWNER
    mine = owner_record()
    writes = not (root / ".lock").exists()
    if writes:
        core.save(owner, mine)
    try:
        yield
    finally:
        try:
            if writes and json.loads(owner.read_text(encoding="utf-8")) == mine:
                owner.unlink()
        except OSError, ValueError:
            pass


@contextmanager
def locked(root: Path) -> Generator[None]:
    """Hold the folder as its single writer; raises FileExistsError while another run holds it."""
    if sys.platform == "linux":
        with linux_locked(root):
            yield
    else:
        with recoverable(root), take_lock(root):
            yield
