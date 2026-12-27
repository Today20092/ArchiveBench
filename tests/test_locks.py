import json
import platform
import subprocess
import sys

import pytest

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
