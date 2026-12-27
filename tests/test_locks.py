import errno
import json
import os
import platform
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from archivebench import cli, core, locks
from archivebench.locks import OWNER, locked, process_alive

HOLD_AND_CRASH = """
import os, sys
from pathlib import Path
from archivebench.locks import locked
with locked(Path(sys.argv[1])):
    os._exit(1)
"""


DIE_WHILE_RECOVERING = """
import os, sys
from pathlib import Path
from archivebench.locks import locked
Path.unlink = lambda *_, **__: os._exit(9)
with locked(Path(sys.argv[1])):
    pass
"""

COMPETE = """
import sys
from pathlib import Path
from archivebench.locks import locked
print("ready", flush=True)
sys.stdin.readline()
try:
    with locked(Path(sys.argv[1])):
        print("won", flush=True)
        sys.stdin.readline()
except FileExistsError if sys.platform == "linux" else OSError:
    print("lost", flush=True)
"""

linux = pytest.mark.skipif(sys.platform != "linux", reason="Uses the facts Linux records")


def crash(folder):
    subprocess.run([sys.executable, "-c", HOLD_AND_CRASH, str(folder)], check=False)
    assert (folder / ".lock").exists()


def test_a_crashed_run_is_recovered_without_a_cleanup_step(tmp_path, capsys):
    crash(tmp_path)
    with locked(tmp_path):
        assert (tmp_path / ".lock").exists()
    assert "stopped without unlocking" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_a_running_owner_keeps_its_lock(tmp_path):
    with locked(tmp_path):
        with pytest.raises(FileExistsError):
            with locked(tmp_path):
                pass
        # The refused attempt leaves the holder's owner record alone.
        assert (tmp_path / OWNER).exists() and (tmp_path / ".lock").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows denies replace during a read")
@pytest.mark.parametrize("release", [True, False])
def test_checkpoint_reader_during_atomic_save(tmp_path, monkeypatch, release):
    path = tmp_path / "results.json"
    core.save(path, {"n": 1})
    waits = []
    with path.open("rb") as reader:

        def finish_read(delay):
            waits.append(delay)
            assert json.loads(path.read_bytes())["n"] == 1
            if release:
                assert json.load(reader)["n"] == 1
                reader.close()

        monkeypatch.setattr(core, "time", SimpleNamespace(sleep=finish_read))
        if release:
            core.save(path, {"n": 2})
        else:
            with pytest.raises(PermissionError):
                core.save(path, {"n": 2})
    assert 0 < sum(waits) <= 0.1
    assert json.loads(path.read_bytes())["n"] == (2 if release else 1)


@pytest.mark.parametrize("owner", [None, "another-computer"])
def test_a_lock_this_computer_cannot_judge_is_kept(tmp_path, owner):
    crash(tmp_path)
    record = tmp_path / OWNER
    if owner is None:
        record.unlink()
    else:
        assert json.loads(record.read_text())["host"] == platform.node()
        record.write_text(json.dumps({**json.loads(record.read_text()), "host": owner}))
    with pytest.raises(FileExistsError):
        with locked(tmp_path):
            pass
    assert (tmp_path / ".lock").exists()


@pytest.fixture
def child():
    process = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    yield process
    if process.poll() is None:
        process.communicate(b"\n")


def rewrite(folder, pid=None, **facts):
    """Change the crashed run's process ID, or the facts only Linux records."""
    record = folder / OWNER
    owner = json.loads(record.read_text())
    if pid:
        (folder / ".lock").write_text(str(pid))
        owner["pid"] = pid
    if facts:
        owner["linux"].update(facts)
    record.write_text(json.dumps(owner))


def test_a_stopped_process_is_not_alive(child):
    assert process_alive(child.pid, time.time())
    child.communicate(b"\n")
    assert not process_alive(child.pid, time.time())


@pytest.mark.skipif(sys.platform not in ("linux", "win32"), reason="Needs a process start time")
def test_a_reused_process_id_does_not_block_recovery(tmp_path, request):
    crash(tmp_path)
    # The other program can only start after the crash; a fixture argument would start it before.
    rewrite(tmp_path, pid=request.getfixturevalue("child").pid)
    # Windows compares the start time with the lock's age, Linux with the recorded start.
    yesterday = time.time() - 86400
    os.utime(tmp_path / ".lock", (yesterday, yesterday))
    with locked(tmp_path):
        assert (tmp_path / ".lock").read_text() == str(os.getpid())


@pytest.mark.skipif(sys.platform not in ("linux", "win32"), reason="Not fixed on macOS")
def test_a_recovery_that_was_killed_does_not_block_the_next(tmp_path):
    crash(tmp_path)
    killed = subprocess.run([sys.executable, "-c", DIE_WHILE_RECOVERING, str(tmp_path)])
    assert killed.returncode == 9 and (tmp_path / ".lock").exists()
    with locked(tmp_path):
        pass
    assert list(tmp_path.iterdir()) == []


@linux
def test_a_recovery_file_left_by_an_older_version_is_cleared(tmp_path):
    crash(tmp_path)
    (tmp_path / ".lock-recovery").touch()
    with locked(tmp_path):
        pass
    assert list(tmp_path.iterdir()) == []


def test_runs_recovering_together_end_with_one_owner(tmp_path):
    for attempt in range(3):
        folder = tmp_path / str(attempt)
        folder.mkdir()
        crash(folder)
        command = [sys.executable, "-c", COMPETE, str(folder)]
        runs = [
            subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            for _ in range(4)
        ]
        pipes = [(run.stdin, run.stdout) for run in runs]
        assert all(out and out.readline() == "ready\n" for _, out in pipes)
        for stdin, _ in pipes:
            assert stdin
            stdin.write("go\n")
            stdin.flush()
        said = [out.readline().strip() for _, out in pipes if out]
        assert set(said) <= {"won", "lost"} and said.count("won") <= 1
        if sys.platform == "linux":
            winner = runs[said.index("won")].pid
            assert locks.lock_owner(folder) == (winner, True)
        for run in runs:
            run.communicate("done\n")


@linux
def test_only_one_process_recovers_at_a_time(tmp_path):
    assert sys.platform == "linux"  # For the type checker.
    import fcntl

    crash(tmp_path)
    other = os.open(tmp_path, os.O_RDONLY)
    fcntl.flock(other, fcntl.LOCK_EX)
    with pytest.raises(FileExistsError) as refused:
        with locked(tmp_path):
            pass
    assert refused.value.filename == str(tmp_path / ".lock") and (tmp_path / ".lock").exists()
    os.close(other)
    with locked(tmp_path):
        assert (tmp_path / ".lock").read_text() == str(os.getpid())


def test_a_new_output_folder_gets_an_owner_record(tmp_path):
    # `archivebench benchmark` may name a folder that does not exist yet.
    with locks.recoverable(tmp_path / "new" / "run"), core.locked(tmp_path / "new" / "run"):
        assert locks.lock_owner(tmp_path / "new" / "run") == (os.getpid(), True)


@linux
def test_a_nested_call_keeps_the_owner_record(tmp_path):
    # `archivebench benchmark` wraps a progressive run, which locks the same folder again.
    with locks.recoverable(tmp_path):
        with locked(tmp_path):
            assert locks.lock_owner(tmp_path) == (os.getpid(), True)
        assert not (tmp_path / ".lock").exists()
    assert list(tmp_path.iterdir()) == []


@linux
@pytest.mark.parametrize("code", ["EOPNOTSUPP", "ENOLCK"])
@pytest.mark.parametrize("refused_before", [False, True])
def test_a_drive_that_refuses_folder_locks_keeps_the_lock(
    tmp_path, monkeypatch, code, refused_before
):
    import fcntl

    refuse = "import errno, fcntl\ndef no(*_): raise OSError(errno.EOPNOTSUPP, '')\n"
    script = refuse + "fcntl.flock = no\n" + HOLD_AND_CRASH if refused_before else HOLD_AND_CRASH
    subprocess.run([sys.executable, "-c", script, str(tmp_path)], check=False)
    monkeypatch.setattr(fcntl, "flock", failing(code))
    with pytest.raises(FileExistsError) as refused:
        with locked(tmp_path):
            pass
    assert (tmp_path / ".lock").exists()
    error = cli.failure(refused.value, ["benchmark"])
    assert error["running"] is None and "delete it only after checking" in error["hint"]
    assert f"delete {tmp_path / '.lock'}" in (locks.benchmark_blocker(tmp_path) or "")


def failing(code):
    def fail(*_):
        raise OSError(getattr(errno, code), code)

    return fail


@linux
@pytest.mark.parametrize("code", ["ENOMEM", "EIO"])
def test_a_failing_drive_is_not_taken_for_an_unsupported_one(tmp_path, monkeypatch, code):
    import fcntl

    crash(tmp_path)
    monkeypatch.setattr(fcntl, "flock", failing(code))
    with pytest.raises(OSError, match=code):
        with locked(tmp_path):
            pass
    assert locks.lock_owner(tmp_path)[1] is False


@linux
@pytest.mark.parametrize("take", ["locked(root)", "recoverable(root), core.locked(root)"])
def test_a_run_that_died_before_its_lock_never_describes_another_lock(tmp_path, take):
    script = f"""
import os, sys
from pathlib import Path
from archivebench import core
from archivebench.locks import locked, recoverable
real = Path.open
Path.open = lambda path, *a, **k: os._exit(9) if "x" in a else real(path, *a, **k)
root = Path(sys.argv[1])
with {take}:
    pass
"""
    died = subprocess.Popen([sys.executable, "-c", script, str(tmp_path)])
    assert died.wait() == 9
    # Another machine's run has the same process ID and is alive.
    (tmp_path / ".lock").write_text(str(died.pid))
    assert locks.lock_owner(tmp_path) == (died.pid, None)
    with pytest.raises(FileExistsError):
        with locked(tmp_path):
            pass
    assert (tmp_path / ".lock").exists()


@linux
def test_no_old_record_is_left_beside_a_new_lock(tmp_path, monkeypatch):
    crash(tmp_path)
    (tmp_path / ".lock").unlink()  # By hand, as the message says.
    take = core.Path.open

    def open_lock(path, *args, **kwargs):
        if path.name == ".lock" and "x" in args:
            assert not (tmp_path / OWNER).exists()
        return take(path, *args, **kwargs)

    monkeypatch.setattr(core.Path, "open", open_lock)
    with locked(tmp_path):
        assert locks.lock_owner(tmp_path) == (os.getpid(), True)


@linux
def test_recovery_removes_the_dead_record_before_the_lock(tmp_path, monkeypatch):
    crash(tmp_path)
    removed = []
    unlink = core.Path.unlink

    def note(path, **kwargs):
        removed.append(path.name) if path.exists() else None
        unlink(path, **kwargs)

    monkeypatch.setattr(core.Path, "unlink", note)
    with locked(tmp_path):
        assert removed == [OWNER, ".lock"]


@linux
def test_a_second_thread_cannot_enter_during_a_recovery(tmp_path, monkeypatch):
    crash(tmp_path)
    clearing, tried = threading.Event(), threading.Event()
    clear = locks.clear_dead_lock

    def slow_clear(root, **held):
        clear(root, **held)
        clearing.set()
        assert tried.wait(10)

    monkeypatch.setattr(locks, "clear_dead_lock", slow_clear)

    def recover():
        with locked(tmp_path):
            return locks.lock_owner(tmp_path)

    with ThreadPoolExecutor() as pool:
        first = pool.submit(recover)
        assert clearing.wait(10)
        try:
            with pytest.raises(FileExistsError) as refused:
                with locked(tmp_path):
                    pass
        finally:
            tried.set()
        assert refused.value.filename == str(tmp_path / ".lock")
        assert first.result(10) == (os.getpid(), True)
    assert list(tmp_path.iterdir()) == []


@linux
def test_a_clock_change_does_not_release_a_running_owner(tmp_path):
    with locked(tmp_path):
        for moved in (-1e8, 1e8):
            written = time.time() + moved
            os.utime(tmp_path / ".lock", (written, written))
            assert locks.lock_owner(tmp_path) == (os.getpid(), True)


@linux
def test_a_killed_run_its_parent_never_collected_is_recovered(tmp_path):
    assert sys.platform == "linux"  # For the type checker.
    # Common in containers, whose first process often collects nothing.
    run = subprocess.Popen([sys.executable, "-c", HOLD_AND_CRASH, str(tmp_path)])
    os.waitid(os.P_PID, run.pid, os.WEXITED | os.WNOWAIT)
    try:
        assert locks.lock_owner(tmp_path) == (run.pid, False)
    finally:
        run.wait()


@linux
@pytest.mark.parametrize(
    "changed, container, running",
    [
        ({"boot": "earlier"}, False, False),
        ({"boot": "earlier"}, True, None),
        ({"boot": "earlier", "machine": "another"}, False, None),
        ({"pid_namespace": "pid:[1]"}, False, None),
    ],
    ids=["reboot", "container-after-reboot", "same-name-machine", "another-container"],
)
def test_a_missing_process_proves_nothing_elsewhere(
    tmp_path, monkeypatch, changed, container, running
):
    crash(tmp_path)
    here = os.readlink("/proc/self/ns/pid")
    monkeypatch.setattr(locks, "HOST_PID_NAMESPACE", "pid:[2]" if container else here)
    rewrite(tmp_path, **changed)
    assert locks.lock_owner(tmp_path)[1] is running


@linux
def test_a_lock_without_linux_facts_is_kept(tmp_path, monkeypatch, capsys):
    """An older version, or Windows sharing its name with WSL, wrote only these two."""
    crash(tmp_path)
    record = tmp_path / OWNER
    owner = json.loads(record.read_text())
    record.write_text(json.dumps({"pid": owner["pid"], "host": owner["host"]}))
    with pytest.raises(FileExistsError):
        with locked(tmp_path):
            pass
    assert "delete" in (locks.benchmark_blocker(tmp_path) or "")
    monkeypatch.setattr(cli, "benchmark", lambda _, output: core.locked(output).__enter__())
    monkeypatch.setattr(sys, "argv", ["archivebench", "benchmark", "c", "--output", str(tmp_path)])
    with pytest.raises(SystemExit):
        cli.main()
    assert "delete it only after checking" in capsys.readouterr().err
