"""An archive run interrupted at each step accepts only the file that it verified."""

import json
import sys
from pathlib import Path

import pytest

from archivebench import archive as archiving
from archivebench import progress
from archivebench.acceptance import inspect_acceptance, record_acceptance
from archivebench.archive import archive, cleanup
from archivebench.core import run
from archivebench.hashes import file_hash
from archivebench.jobs import run_job

from test_acceptance import completed_job
from test_agent_cli import make_archive
from test_hashes import edit, sha256


class Killed(BaseException):
    """Like a killed process: nothing in the runner handles it."""


def records(output):
    return json.loads((output / "archive-manifest.json").read_text(encoding="utf-8"))["records"]


def stop_at_save(monkeypatch, wanted, after):
    """End the run just before or after the save where `wanted(first record)` first holds."""
    save = archiving.save
    dead = False

    def saving(path, value):
        nonlocal dead
        if dead:
            raise Killed  # A killed run cannot save its status either.
        hit = path.name == archiving.MANIFEST and value["records"] and wanted(value["records"][0])
        if not hit or after:
            save(path, value)
        if hit:
            dead = True
            raise Killed

    monkeypatch.setattr(archiving, "save", saving)


def stop_at_move(monkeypatch, after):
    move = Path.replace

    def moving(path, target):
        if ".partial." not in path.name:
            return move(path, target)
        if after:
            move(path, target)
        raise Killed

    monkeypatch.setattr(Path, "replace", moving)


def hashed(record):
    return record["status"] == "pending" and record["output_hash"] != ""


STEPS = {
    # Step: how it ends, whether the file is in place, and whether its encode is still usable.
    "before the hash is saved": (lambda m: stop_at_save(m, hashed, after=False), False, False),
    "after the hash is saved": (lambda m: stop_at_save(m, hashed, after=True), False, True),
    "before the move": (lambda m: stop_at_move(m, after=False), False, True),
    "after the move": (lambda m: stop_at_move(m, after=True), True, True),
    "before the final save": (
        lambda m: stop_at_save(m, lambda r: r["status"] == "verified", after=False),
        *(True, True),
    ),
}


@pytest.fixture
def encodes(monkeypatch):
    made = []
    encode = progress.encode_progress

    def counted(args, *rest, **options):
        made.append(Path(args[-1]).name.split(".")[0])
        return encode(args, *rest, **options)

    monkeypatch.setattr(progress, "encode_progress", counted)
    return made


def interrupt(tmp_path, step, monkeypatch):
    source, output, settings = make_archive(tmp_path)
    with monkeypatch.context() as patch, pytest.raises(Killed):
        STEPS[step][0](patch)
        archive(source, output, settings, True)
    [record] = records(output)
    assert record["status"] == "pending"
    file = output / "one.mkv.archive.mkv"
    assert file.exists() == STEPS[step][1]
    return source, output, settings, file


@pytest.mark.parametrize("step", STEPS)
def test_a_restart_uses_a_finished_encode(tmp_path, monkeypatch, encodes, step):
    source, output, settings, file = interrupt(tmp_path, step, monkeypatch)
    recorded = records(output)[0]["output_hash"]
    archive(source, output, settings, True)

    assert encodes == (["one", "two"] if STEPS[step][2] else ["one", "one", "two"])
    after = records(output)
    assert [record["status"] for record in after] == ["verified"] * 2
    assert after[0]["output_hash"] == file_hash(file) and recorded in ("", file_hash(file))
    assert not list(output.glob("*.partial.*"))
    assert len(cleanup(output, False, False)["files"]) == 2


def other_video(path):
    """Another picture with every technical property of the clips that make_archive() writes."""
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i"]
        + ["testsrc2=size=64x64:rate=10,negate", "-t", "1", "-c:v", "libx264", "-crf", "30"]
        + ["-pix_fmt", "yuv420p", str(path)]
    )


@pytest.mark.parametrize("step", [step for step in STEPS if STEPS[step][1]])
def test_a_swapped_output_is_refused_and_kept(tmp_path, monkeypatch, encodes, step):
    source, output, settings, file = interrupt(tmp_path, step, monkeypatch)
    original = file_hash(source / "one.mkv")
    other_video(file)
    swapped, before = file_hash(file), records(output)
    for _ in range(2):
        with pytest.raises(ValueError, match="not the file that was verified.*were kept"):
            archive(source, output, settings, True)
        assert file_hash(file) == swapped and records(output) == before
    assert file_hash(source / "one.mkv") == original and encodes == ["one"]
    assert cleanup(output, False, False)["files"] == []

    file.rename(tmp_path / "elsewhere.mkv")  # What the message asks for.
    archive(source, output, settings, True)
    assert encodes == ["one", "one", "two"] and len(cleanup(output, False, False)["files"]) == 2


def test_a_swapped_partial_file_is_encoded_again(tmp_path, monkeypatch, encodes):
    source, output, settings, file = interrupt(tmp_path, "before the move", monkeypatch)
    partial = output / "one.mkv.archive.mkv.partial.mkv"
    other_video(partial)
    swapped = file_hash(partial)
    archive(source, output, settings, True)
    assert encodes == ["one", "one", "two"] and file_hash(file) != swapped


@pytest.mark.parametrize("old", ["without a hash", "with SHA-256", "with SHA-256, swapped"])
def test_unfinished_records_of_older_versions(tmp_path, encodes, old):
    source, output, settings = make_archive(tmp_path)
    archive(source, output, settings, True)
    file = output / "one.mkv.archive.mkv"
    edit(
        output,
        lambda rows: rows[0].update(
            status="pending", output_hash="" if old == "without a hash" else sha256(file)
        ),
    )
    if old == "with SHA-256":
        archive(source, output, settings, True)
        assert records(output)[0]["output_hash"] == sha256(file) and encodes == ["one", "two"]
        assert records(output)[0]["status"] == "verified"
        return
    if old != "without a hash":
        other_video(file)
    before, content = records(output), file_hash(file)
    match = "no hash was recorded" if old == "without a hash" else "not the file that was verified"
    with pytest.raises(ValueError, match=match):
        archive(source, output, settings, True)
    assert records(output) == before and file_hash(file) == content


def test_quality_tradeoff_acceptance_cannot_approve_a_swapped_output(tmp_path):
    source, output = completed_job(tmp_path)
    edit(output, lambda rows: rows[0].update(status="pending"))
    file = output / "clip.mkv.archive.mkv"
    other_video(file)
    with pytest.raises(ValueError, match="not the file that was verified"):
        run_job(tmp_path / "job.json", True, accept_uncertain_suitability=True)
    with pytest.raises(ValueError):
        record_acceptance(output, "quality-tradeoff", "accept", "test", note="Synthetic")
    assert inspect_acceptance(output)["eligible"] == []
    assert cleanup(output, False, False)["files"] == [] and (source / "clip.mkv").exists()


def test_a_source_changed_during_the_encode_leaves_no_accepted_output(tmp_path, monkeypatch):
    source, output, settings = make_archive(tmp_path)
    clip = source / "one.mkv"
    good = clip.read_bytes()
    verify = archiving.verify_archive

    def change_source(*args):
        verify(*args)
        clip.write_bytes(good + b"x")

    with monkeypatch.context() as patch:
        patch.setattr(archiving, "verify_archive", change_source)
        with pytest.raises(ValueError, match="Source changed during encoding"):
            archive(source, output, settings, True)
    assert records(output)[0]["output_hash"] == ""
    assert not (output / "one.mkv.archive.mkv").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Other systems detach the open file instead")
def test_a_partial_file_in_use_is_not_encoded_over(tmp_path, encodes):
    source, output, settings = make_archive(tmp_path)
    output.mkdir()
    partial = output / "one.mkv.archive.mkv.partial.mkv"
    with partial.open("wb"):
        with pytest.raises(OSError, match="Another program still uses"):
            archive(source, output, settings, True)
    assert encodes == []
    archive(source, output, settings, True)
    assert encodes == ["one", "two"]
