"""An archive run interrupted at each step accepts only the file that it verified."""

import json
import sys
from contextlib import contextmanager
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
    publish = archiving.publish

    def moving(temporary, output):
        if after:
            publish(temporary, output)
        raise Killed

    monkeypatch.setattr(archiving, "publish", moving)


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
def test_a_partial_file_in_use_is_not_encoded_over(tmp_path, monkeypatch, encodes):
    source, output, settings = make_archive(tmp_path)
    interrupt_encode(monkeypatch, source, output, settings)
    with (output / PARTIAL).open("wb"):
        with pytest.raises(OSError, match="Another program still uses"):
            archive(source, output, settings, True)
    assert encodes == []
    archive(source, output, settings, True)
    assert encodes == ["one", "two"]


PARTIAL = "one.mkv.archive.mkv.partial.mkv"


def interrupt_encode(monkeypatch, source, output, settings):
    """End the first run at its encode, before it writes anything."""

    def stop(*args, **options):
        raise Killed

    with monkeypatch.context() as patch, pytest.raises(Killed):
        patch.setattr(progress, "encode_progress", stop)
        archive(source, output, settings, True)


def appear_during(monkeypatch, name, make, module=archiving):
    """Run `make` once, just after `module.name` first ran."""
    real, waiting = getattr(module, name), [make]

    def running(*args, **options):
        result = real(*args, **options)
        while waiting:
            waiting.pop()()
        return result

    monkeypatch.setattr(module, name, running)


@pytest.mark.parametrize("minimum", [0.1, 0.99], ids=["worth keeping", "saves too little"])
def test_an_output_that_appears_during_probing_is_refused(tmp_path, monkeypatch, encodes, minimum):
    source, output, settings = make_archive(tmp_path, minimum)
    file = output / "one.mkv.archive.mkv"
    appear_during(monkeypatch, "inspect_source", lambda: other_video(file))
    with pytest.raises(ValueError, match="Refusing the existing output"):
        archive(source, output, settings, True)
    assert file.exists() and encodes == []
    assert records(output)[0]["status"] == "pending"


def test_an_output_that_appears_during_the_encode_is_not_replaced(tmp_path, monkeypatch, encodes):
    source, output, settings = make_archive(tmp_path)
    file = output / "one.mkv.archive.mkv"
    with monkeypatch.context() as patch:
        appear_during(patch, "verify_archive", lambda: file.write_bytes(b"somebody else's"))
        with pytest.raises(ValueError, match="appeared.*kept"):
            archive(source, output, settings, True)
    assert file.read_bytes() == b"somebody else's" and (output / PARTIAL).exists()
    file.unlink()
    archive(source, output, settings, True)  # The finished encode is still good.
    assert encodes == ["one", "two"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows renames without links")
@pytest.mark.parametrize("taken", [False, True])
def test_a_drive_without_links_still_publishes(tmp_path, monkeypatch, taken):
    def unsupported(*args, **options):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(archiving.os, "link", unsupported)
    partial, output = tmp_path / "partial", tmp_path / "output"
    partial.write_bytes(b"new")
    if taken:
        output.write_bytes(b"old")
        with pytest.raises(ValueError, match="appeared"):
            archiving.publish(partial, output)
        assert partial.read_bytes() == b"new" and output.read_bytes() == b"old"
    else:
        archiving.publish(partial, output)
        assert output.read_bytes() == b"new" and not partial.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows renames in one step")
def test_a_kill_between_link_and_unlink_leaves_no_partial_file(tmp_path, monkeypatch, encodes):
    source, output, settings = make_archive(tmp_path)

    link = archiving.os.link
    with monkeypatch.context() as patch, pytest.raises(Killed):

        def stop(*args):
            link(*args)
            raise Killed

        patch.setattr(archiving.os, "link", stop)
        archive(source, output, settings, True)
    assert (output / PARTIAL).samefile(output / "one.mkv.archive.mkv")
    archive(source, output, settings, True)
    assert encodes == ["one", "two"] and not list(output.glob("*.partial.*"))


@pytest.mark.parametrize("when", ["before the run", "during probing"])
def test_a_partial_file_of_unknown_origin_is_never_deleted(tmp_path, monkeypatch, encodes, when):
    source, output, settings = make_archive(tmp_path)
    partial = output / PARTIAL
    output.mkdir()

    def make():
        partial.write_bytes(b"mine")

    if when == "before the run":
        make()
    else:
        appear_during(monkeypatch, "inspect_source", make)
    for _ in range(2):  # The refusal itself must not make the file look like ours.
        with pytest.raises(ValueError, match="partial.mkv"):
            archive(source, output, settings, True)
        assert partial.read_bytes() == b"mine" and encodes == []


def test_a_result_that_saves_too_little_is_never_recorded_as_verified(tmp_path, monkeypatch):
    source, output, settings = make_archive(tmp_path, 0.99)
    save, statuses = archiving.save, set()

    def saving(path, value):
        statuses.update(record["status"] for record in value.get("records", []))
        save(path, value)

    monkeypatch.setattr(archiving, "save", saving)
    archive(source, output, settings, True)
    assert statuses == {"pending", "not_worth_encoding"}
    assert not list(output.glob("*.mkv"))


@pytest.mark.parametrize("deleted", [False, True], ids=["delete fails", "stopped after delete"])
def test_an_interrupted_discard_can_resume(tmp_path, monkeypatch, deleted):
    source, output, settings = make_archive(tmp_path, 0.99)
    unlink = Path.unlink

    def interrupted(path, *args, **options):
        if not path.name.startswith("one.mkv.archive.mkv") or not path.exists():
            return unlink(path, *args, **options)
        if deleted:
            unlink(path)
            raise KeyboardInterrupt
        raise PermissionError(13, "In use", str(path))

    with monkeypatch.context() as patch, pytest.raises((KeyboardInterrupt, PermissionError)):
        patch.setattr(Path, "unlink", interrupted)
        archive(source, output, settings, True)
    assert records(output)[0]["status"] == "pending"
    archive(source, output, settings, True)
    assert [record["status"] for record in records(output)] == ["not_worth_encoding"] * 2
    assert not list(output.glob("*.mkv"))


@pytest.mark.parametrize("deleted", [True, False], ids=["output gone", "output left"])
def test_an_older_interrupted_discard_resumes(tmp_path, encodes, deleted):
    source, output, settings = make_archive(tmp_path, 0.99)
    archive(source, output, settings, True)
    file = output / "one.mkv.archive.mkv"
    other_video(file)
    recorded = file_hash(file)
    edit(output, lambda rows: rows[0].update(status="verified", output_hash=recorded))
    if deleted:
        file.unlink()
    archive(source, output, settings, True)
    row = records(output)[0]
    assert (row["status"], row["output_hash"]) == ("not_worth_encoding", "")
    assert not file.exists() and encodes == ["one", "two"]


def test_a_verified_output_that_goes_missing_is_still_an_error(tmp_path):
    source, output, settings = make_archive(tmp_path)
    archive(source, output, settings, True)
    (output / "one.mkv.archive.mkv").unlink()
    with pytest.raises(ValueError, match="changed/missing"):
        archive(source, output, settings, True)


def test_the_manifest_is_read_under_the_lock(tmp_path, monkeypatch, encodes):
    source, output, settings = make_archive(tmp_path)
    lock = archiving.locked

    @contextmanager
    def after_another_run(root):
        monkeypatch.setattr(archiving, "locked", lock)
        archive(source, output, settings, True)  # It finished while this run waited to start.
        with lock(root):
            yield

    monkeypatch.setattr(archiving, "locked", after_another_run)
    archive(source, output, settings, True)
    assert encodes == ["one", "two"]
    assert [record["status"] for record in records(output)] == ["verified"] * 2
