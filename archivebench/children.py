"""Start programs that end with ArchiveBench, however ArchiveBench itself ends.

A left-over FFmpeg keeps writing its output, so a restart could verify a file that still changes.
Windows ends the programs with a job object, Linux with a parent-death signal; macOS has neither.
"""

import ctypes
import os
import signal
import subprocess
import sys
from functools import cache
from types import SimpleNamespace
from typing import Any

from . import budget

if sys.platform == "win32":

    @cache
    def job() -> tuple[Any, int | None]:
        """kernel32, and a job whose programs Windows ends when its only handle closes."""
        from ctypes import wintypes

        class Limits(ctypes.Structure):
            """JOBOBJECT_EXTENDED_LIMIT_INFORMATION"""

            _fields_ = [
                ("times", ctypes.c_int64 * 2),
                ("flags", wintypes.DWORD),
                ("working_set", ctypes.c_size_t * 2),
                ("active_processes", wintypes.DWORD),
                ("affinity", ctypes.c_size_t),
                ("classes", wintypes.DWORD * 2),
                ("io_counters", ctypes.c_uint64 * 6),
                ("memory", ctypes.c_size_t * 4),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [
            *(wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        ]
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kill_on_close, extended_limits = 0x2000, 9
        limits = Limits(flags=kill_on_close)
        handle = kernel.CreateJobObjectW(None, None)
        if handle and not kernel.SetInformationJobObject(
            handle, extended_limits, ctypes.byref(limits), ctypes.sizeof(limits)
        ):
            handle = None
        return kernel, handle

    def start(args: list[str], **options: Any) -> subprocess.Popen:
        """`subprocess.Popen` for a program that must not outlive this process."""
        # Suspended until it is in the job: a launcher (Chocolatey, Scoop) would otherwise start
        # the real FFmpeg outside it. Popen drops the thread handle, so resume the whole process.
        suspended = 0x4
        process = subprocess.Popen(args, creationflags=suspended, **options)
        try:
            handle = ctypes.c_void_p(int(getattr(process, "_handle")))
            kernel, own = job()
            # shortcut: a Windows that refuses the job runs the program without it; archive()
            # then still refuses to encode over a file that a left-over FFmpeg holds.
            if own:
                kernel.AssignProcessToJobObject(own, handle)
            if ctypes.WinDLL("ntdll").NtResumeProcess(handle) < 0:
                raise OSError(f"Windows did not let {args[0]} start")
        except BaseException:
            process.kill()
            process.wait()
            raise
        return process

elif sys.platform == "linux":
    _prctl = ctypes.CDLL(None).prctl

    def start(args: list[str], **options: Any) -> subprocess.Popen:
        """`subprocess.Popen` for a program that must not outlive this process.

        Linux ends it with the thread that starts it, so that thread must also wait for it.
        """
        parent = os.getpid()

        def end_with_parent() -> None:
            # Runs between fork and exec, where another thread's lock may stay taken: only plain
            # system calls here.
            set_parent_death_signal = 1
            _prctl(set_parent_death_signal, int(signal.SIGKILL), 0, 0, 0)
            if os.getppid() != parent:
                os._exit(1)

        return subprocess.Popen(args, preexec_fn=end_with_parent, **options)

else:

    def start(args: list[str], **options: Any) -> subprocess.Popen:
        return subprocess.Popen(args, **options)


def run(args: list[str], *, timeout: float, capture_output: bool, **options: Any):
    """`subprocess.run` through `start`, for the options that budget.capture() uses."""
    pipe = subprocess.PIPE if capture_output else None
    with start(args, stdout=pipe, stderr=pipe, **options) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except BaseException:
            process.kill()
            if os.name == "nt":
                process.communicate()  # Its reader threads must end before the pipes close.
            raise
    return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)


# Saved run identities include a hash of budget.py, so it cannot call this module itself.
setattr(budget, "subprocess", SimpleNamespace(**{**vars(subprocess), "Popen": start, "run": run}))
