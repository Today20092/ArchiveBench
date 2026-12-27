import json
import platform
import subprocess
import sys
from types import SimpleNamespace

import pytest

from archivebench import core
from archivebench.locks import OWNER, locked, process_alive

HOLD_AND_CRASH = """
import os, sys
from pathlib import Path
from archivebench.locks import locked
with locked(Path(sys.argv[1])):
    os._exit(1)
"""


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


def test_a_reused_process_id_is_not_the_owner():
    child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        import time

        assert process_alive(child.pid, time.time())
        if sys.platform == "win32":
            assert not process_alive(child.pid, time.time() - 86400)
    finally:
        child.communicate(b"\n")
    assert not process_alive(child.pid, time.time())
