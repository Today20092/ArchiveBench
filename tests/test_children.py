"""FFmpeg ends with ArchiveBench, also when ArchiveBench is killed."""

import subprocess
import sys
import time

import pytest

from archivebench import archive as archiving
from archivebench import budget

from test_agent_cli import make_archive
from test_hashes import edit

contained = pytest.mark.skipif(
    sys.platform not in ("linux", "win32"), reason="macOS has no equivalent"
)
# Slowed to real time, so it is still writing when ArchiveBench is killed, and ends by itself.
SLOW = "['ffmpeg', '-v', 'error', '-nostdin', '-y', '-re', '-f', 'lavfi', '-i', 'testsrc2=size=64x64:rate=25', '-t', '15', '-c:v', 'mpeg2video', '-flush_packets', '1', '-f', 'mpegts', sys.argv[1]]"
STARTS = {
    "progress": f"encode_progress({SLOW}, 15)",
    "capture": f"budget.capture({SLOW}, 60)",
    "deadline": f"budget.deadline.set(time.monotonic() + 60); budget.capture({SLOW}, 60)",
    # The Web UI starts FFmpeg from a thread, and Linux ties a child to the thread that made it.
    "thread": f"Thread(target=encode_progress, args=({SLOW}, 15)).start()",
}
ARCHIVE = """
import sys
from pathlib import Path
from archivebench import archive
command = archive.encode_command
def slow(*args, **options):
    built = command(*args, **options)
    at = built.index("-i")
    return [*built[:at], "-readrate", "0.05", *built[at:-1], "-flush_packets", "1", built[-1]]
archive.encode_command = slow
archive.archive(*(Path(value) for value in sys.argv[1:4]), True)
"""


def size(path):
    return path.stat().st_size if path.exists() else 0


def kill_while_writing(script, output, *args):
    process = subprocess.Popen([sys.executable, "-c", script, *map(str, args)])
    try:
        until = time.monotonic() + 30
        while not size(output) and time.monotonic() < until:
            assert process.poll() is None
            time.sleep(0.05)
        assert size(output)
    finally:
        process.kill()
        process.wait()


@contained
@pytest.mark.parametrize("start", STARTS)
def test_no_ffmpeg_outlives_a_killed_archivebench(tmp_path, start):
    output = tmp_path / "out.ts"
    script = (
        "import sys, time; from threading import Thread; from archivebench import budget; "
        f"from archivebench.progress import encode_progress; {STARTS[start]}"
    )
    kill_while_writing(script, output, output)
    time.sleep(1)
    before = size(output)
    time.sleep(1.5)
    assert size(output) == before
    output.unlink()  # Windows refuses this while a program still has the file open.


def test_a_timeout_and_a_missing_program_still_raise(tmp_path):
    with pytest.raises(subprocess.TimeoutExpired):
        budget.capture([sys.executable, "-c", "import time; time.sleep(20)"], 0.5)
    with pytest.raises(FileNotFoundError):
        budget.capture([str(tmp_path / "missing")], 5)
    done = budget.capture([sys.executable, "-c", "print(1); raise SystemExit(3)"], 20, tmp_path)
    assert (done.returncode, done.stdout, done.stderr) == (3, "1\n", "")


@contained
def test_a_restart_after_a_kill_encodes_the_file_again(tmp_path):
    source, output, settings = make_archive(tmp_path)
    partial = output / "one.mkv.archive.mkv.partial.mkv"
    kill_while_writing(ARCHIVE, partial, source, output, settings)
    archiving.archive(source, output, settings, True)
    assert [r["status"] for r in edit(output, lambda records: None)["records"]] == ["verified"] * 2
    assert not partial.exists()
