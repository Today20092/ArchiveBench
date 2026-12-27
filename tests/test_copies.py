import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from archivebench import cli, copies
from archivebench.copies import copies_text, find_copies, job_copies
from archivebench.core import digest, fingerprint
from archivebench.hashes import file_hash
from archivebench.progressive import fast_source_fingerprint


def write(root: Path, name: str, data: bytes) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def record(source: Path, output: Path, status: str = "verified", make=file_hash) -> dict:
    return {
        "source": str(source),
        "output": str(output),
        "status": status,
        "source_hash": make(source),
        "output_hash": "" if status == "not_worth_encoding" else make(output),
        "source_bytes": source.stat().st_size,
        "output_bytes": output.stat().st_size,
    }


def manifest(root: Path, *records: dict) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "archive-manifest.json").write_text(json.dumps({"version": 1, "records": records}))


def row(report: dict, name: str) -> dict:
    return next(item for item in report["files"] if item["path"] == name)


def identical(report: dict) -> list[list[str]]:
    return [group["paths"] for group in report["identical"]]


def test_identical_needs_equal_content_not_names(tmp_path):
    # Renamed copy (also two client folders), same name with other content, unknown media.
    write(tmp_path, "client-a/C0001.mp4", b"take one")
    write(tmp_path, "client-b/renamed.mp4", b"take one")
    write(tmp_path, "card2/C0001.mp4", b"take two")
    write(tmp_path, "lonely.mp4", b"a different length")
    report = find_copies(tmp_path)
    assert identical(report) == [["client-a/C0001.mp4", "client-b/renamed.mp4"]]
    assert len(report["files"]) == 4 and report["status"] == "complete"
    assert {item["lineage"] for item in report["files"]} == {"unknown"}
    assert row(report, "lonely.mp4")["hash"] is None  # no other file has its size
    assert row(report, "card2/C0001.mp4")["hash"].startswith("blake3:")
    assert report["warnings"] == []
    text = copies_text(report).lower()
    assert "near-duplicate" in text and "lineage unknown" in text
    assert not any(word in text for word in ("delete", "remove", "redundant"))


def test_hard_links_are_counted_once(tmp_path):
    first = write(tmp_path, "a.mp4", b"12345678")
    os.link(first, tmp_path / "b.mp4")
    report = find_copies(tmp_path)
    assert report["logical_bytes"] == 16 and report["disk_bytes"] == 8
    assert row(report, "b.mp4")["same_data_as"] == "a.mp4"
    assert identical(report) == []  # one file with two names, not two copies


@pytest.mark.parametrize("make", [file_hash, digest], ids=["blake3", "old-sha256"])
def test_record_links_renamed_copy_to_renamed_source(tmp_path, make):
    original = write(tmp_path, "originals/C0001.mov", b"the original footage")
    copy = write(tmp_path, "out/C0001.mov.archive.mkv", b"smaller")
    manifest(tmp_path / "out", record(original, copy, make=make))
    original.rename(tmp_path / "originals" / "moved.mov")
    copy.rename(tmp_path / "out" / "delivery.mkv")
    report = find_copies(tmp_path)
    assert row(report, "out/delivery.mkv")["lineage"] == "compressed_copy"
    assert row(report, "originals/moved.mov")["copies"] == ["out/delivery.mkv"]
    [warning] = report["warnings"]
    assert warning["path"] == "out/delivery.mkv"
    assert warning["better_source"] == ["originals/moved.mov"]
    assert "already a compressed copy" in copies_text(report)


def test_modified_derivative_has_unknown_lineage(tmp_path):
    original = write(tmp_path, "originals/C0001.mov", b"the original footage")
    copy = write(tmp_path, "out/C0001.mov.archive.mkv", b"smaller")
    manifest(tmp_path / "out", record(original, copy))
    copy.write_bytes(b"changed")  # same size and name
    report = find_copies(tmp_path)
    assert row(report, "out/C0001.mov.archive.mkv")["lineage"] == "unknown"
    assert report["warnings"] == []


def test_records_elsewhere_chain_and_two_edit_references(tmp_path):
    folder, records = tmp_path / "footage", tmp_path / "records"
    camera = write(tmp_path / "card", "C0001.mov", b"camera original bytes")
    one = write(folder, "edit-a.mov", b"first reference")
    two = write(folder, "edit-b.mov", b"second reference!!")
    small = write(folder, "small.mov", b"tiny")
    manifest(records / "one", record(camera, one))
    manifest(records / "two", record(camera, two))
    manifest(records / "three", record(one, small))
    report = find_copies(folder, [records / name for name in ("one", "two", "three")])
    found = {item["path"]: item["better_source"] for item in report["warnings"]}
    # The camera file is outside the folder but still holds the recorded content.
    assert found["edit-a.mov"] == found["edit-b.mov"] == [str(camera)]
    assert found["small.mov"] == [str(camera)]  # not the intermediate copy
    camera.unlink()
    report = find_copies(folder, [records / name for name in ("one", "two", "three")])
    found = {item["path"]: item for item in report["warnings"]}
    assert found["edit-b.mov"]["better_source"] == []
    assert "C0001.mov" in found["edit-b.mov"]["message"]
    assert found["small.mov"]["better_source"] == ["edit-a.mov"]  # the best one still here


def test_recovery_inventory_is_a_record(tmp_path):
    folder = tmp_path / "footage"
    write(folder, "C0001.mov", b"the original footage")
    write(folder, "C0001.mov.archive.mkv", b"smaller")
    inventory = {
        "type": "archive-recovery",
        "version": 2,
        "files": [
            {
                "source": "C0001.mov",
                "output": "C0001.mov.archive.mkv",
                "status": "original_deleted",
                "source_hash": file_hash(folder / "C0001.mov"),
                "hash": file_hash(folder / "C0001.mov.archive.mkv"),
            }
        ],
    }
    bundle = tmp_path / "bundle"
    sealed = {**inventory, "binding": fingerprint(inventory)}
    write(bundle, "inventory.json", json.dumps(sealed).encode())
    report = find_copies(folder, [bundle])
    assert report["warnings"][0]["better_source"] == ["C0001.mov"]


def test_negligible_saving_is_reported_not_proposed(tmp_path):
    original = write(tmp_path, "C0001.mov", b"barely compresses")
    attempt = write(tmp_path / "gone", "x.mkv", b"barely compresse")
    manifest(tmp_path / "out", record(original, attempt, "not_worth_encoding"))
    shutil.rmtree(tmp_path / "gone")
    report = find_copies(tmp_path, [])
    assert "saved too little" in row(report, "C0001.mov")["note"]


def test_damaged_record_is_a_problem_in_the_folder_and_an_error_when_named(tmp_path):
    write(tmp_path, "out/archive-manifest.json", b"not json")
    report = find_copies(tmp_path)
    assert report["status"] == "incomplete"
    assert report["problems"][0]["path"] == "out/archive-manifest.json"
    with pytest.raises(ValueError):
        find_copies(tmp_path, [tmp_path / "out"])
    with pytest.raises(ValueError, match="No archive-manifest.json"):
        find_copies(tmp_path, [tmp_path])


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_related_looking_clips_are_not_identical(tmp_path):
    def ffmpeg(*args):
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, cwd=tmp_path)

    picture = ["-f", "lavfi", "-i", "testsrc2=size=64x36:rate=10:duration=1"]
    for name, tone in (("low.mkv", 300), ("high.mkv", 900)):
        sound = ["-f", "lavfi", "-i", f"sine=frequency={tone}:duration=1"]
        ffmpeg(*picture, *sound, "-c:v", "ffv1", "-c:a", "pcm_s16le", name)
    ffmpeg("-i", "low.mkv", "-t", "0.5", "-c", "copy", "extract.mkv")
    ffmpeg("-i", "low.mkv", "-vf", "transpose=1,scale=18:32", "-c:v", "ffv1", "proxy.mkv")
    ffmpeg("-f", "lavfi", "-i", "color=size=64x36:rate=10:duration=1", "-c:v", "ffv1", "still.mkv")
    report = find_copies(tmp_path)
    assert identical(report) == []  # repeated frames inside still.mkv are not duplicate files
    assert {item["lineage"] for item in report["files"]} == {"unknown"}
    assert len(report["files"]) == 5


def test_command_changes_nothing(tmp_path, capsys, monkeypatch):
    write(tmp_path, "a.mp4", b"same")
    write(tmp_path, "b.mp4", b"same")
    before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in tmp_path.iterdir()}
    monkeypatch.setattr("sys.argv", ["archivebench", "--json", "copies", str(tmp_path)])
    cli.main()
    result = json.loads(capsys.readouterr().out)
    assert result["identical"][0]["paths"] == ["a.mp4", "b.mp4"]
    assert before == {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in tmp_path.iterdir()}


def both_records(tmp_path, folder: Path):
    """camera -> first (recorded as SHA-256) -> second (recorded as BLAKE3)."""
    camera = write(tmp_path / "card", "C0001.mov", b"camera original bytes")
    first = write(tmp_path / "first", "C0001.mov.archive.mkv", b"first smaller copy")
    second = write(folder, "again.mkv", b"second copy")
    manifest(tmp_path / "records" / "one", record(camera, first, make=digest))
    manifest(tmp_path / "records" / "two", record(first, second))
    return camera, first, [tmp_path / "records" / name for name in ("one", "two")]


def test_a_file_read_with_both_hashes_joins_records_of_different_algorithms(tmp_path):
    folder = tmp_path / "footage"
    folder.mkdir()
    camera, first, records = both_records(tmp_path, folder)
    [warning] = find_copies(folder, records)["warnings"]
    assert warning["better_source"] == [str(camera)]  # not the first compressed copy
    assert "unproven" not in warning
    # The same when the middle file is in the folder itself, under another name.
    first.rename(folder / "middle.mkv")
    found = {w["path"]: w["better_source"] for w in find_copies(folder, records)["warnings"]}
    assert found == {"again.mkv": [str(camera)], "middle.mkv": [str(camera)]}


@pytest.mark.parametrize("change", ["gone", "other content"])
def test_records_of_different_algorithms_stay_apart_without_that_file(tmp_path, change):
    folder = tmp_path / "footage"
    folder.mkdir()
    camera, first, records = both_records(tmp_path, folder)
    if change == "gone":
        first.unlink()
    else:
        first.write_bytes(b"FIRST smaller copy")  # same name and size
    report = find_copies(folder, records)
    [warning] = report["warnings"]
    assert warning["better_source"] == []
    assert warning["unproven"] == [{"record": str(records[0]), "source": str(camera)}]
    assert "not proven" in warning["message"] and "not proven" in copies_text(report)


def job_for(root: Path, output: Path, *names: str) -> dict:
    return {"source_root": str(root), "output_root": str(output), "selected_files": list(names)}


@pytest.fixture
def reads(monkeypatch):
    """Every file that is hashed as a whole."""
    made = []
    hashing = copies.file_hash

    def counted(path, *rest, **options):
        made.append(path.name)
        return hashing(path, *rest, **options)

    monkeypatch.setattr(copies, "file_hash", counted)
    return made


def test_job_without_records_or_duplicates_hashes_nothing(tmp_path, reads):
    write(tmp_path / "p", "a.mov", b"take one")
    write(tmp_path / "p", "b.mov", b"take two")  # equal size
    write(tmp_path / "p", "c.mov", b"")
    write(tmp_path / "p", "d.mov", b"")
    assert (
        job_copies(job_for(tmp_path / "p", tmp_path / "o", *"a.mov b.mov c.mov d.mov".split()))
        == {}
    )
    assert reads == []


@pytest.mark.parametrize("make", [file_hash, digest], ids=["blake3", "old-sha256"])
def test_job_warns_about_a_known_compressed_copy(tmp_path, make):
    project, archive = tmp_path / "p", tmp_path / "p" / "old archive"
    original = write(tmp_path / "card", "C0001.mov", b"the original footage")
    copy = write(archive, "C0001.mov.archive.mkv", b"smaller")
    manifest(archive, record(original, copy, make=make))
    shutil.copy(copy, project / "renamed.mkv")
    write(project, "other.mkv", b"SMALLER")  # same size, unknown past
    found = job_copies(job_for(project, tmp_path / "o", "renamed.mkv", "other.mkv"))
    [warning] = found["warnings"]
    assert warning["kind"] == "compressed_copy" and warning["paths"] == ["renamed.mkv"]
    assert warning["record"] == str(archive) and warning["original"] == str(original)
    assert str(archive) in warning["message"] and str(original) in warning["message"]
    # A record that is elsewhere counts only when it is named.
    archive.rename(tmp_path / "moved")
    job = job_for(project, tmp_path / "o", "renamed.mkv")
    assert job_copies(job) == {}
    assert job_copies(job, [tmp_path / "moved"])["warnings"][0]["paths"] == ["renamed.mkv"]


def test_job_names_the_first_original_and_an_unproven_link(tmp_path):
    camera, first, records = both_records(tmp_path, tmp_path / "p")
    job = job_for(tmp_path / "p", tmp_path / "o", "again.mkv")
    [warning] = job_copies(job, records)["warnings"]
    # Reading the first copy would prove more; a job warning does not read other files.
    assert warning["original"] == str(first)
    assert warning["unproven"] == [{"record": str(records[0]), "source": str(camera)}]
    manifest(records[0], record(camera, first))
    [warning] = job_copies(job, records)["warnings"]
    assert warning["original"] == str(camera) and "unproven" not in warning


def test_job_warns_about_identical_files_and_reuses_recorded_hashes(tmp_path, reads):
    project, output = tmp_path / "p", tmp_path / "o"
    one = write(project, "a/C0001.mov", b"take one")
    two = write(project, "b/other.mov", b"take one")
    job = job_for(project, output, "a/C0001.mov", "b/other.mov")
    [warning] = job_copies(job)["warnings"]
    assert warning["kind"] == "identical" and warning["paths"] == ["a/C0001.mov", "b/other.mov"]
    assert sorted(reads) == ["C0001.mov", "other.mov"]
    job["source_identities"] = {
        name: fast_source_fingerprint(project / name) for name in job["selected_files"]
    }
    output.mkdir()
    rows = [record(path, one, "keep_original") for path in (one, two)]
    document = {"version": 1, "source_root": str(project), "job": job, "records": rows}
    (output / "archive-manifest.json").write_text(json.dumps(document))
    reads.clear()
    assert job_copies(job)["warnings"] == [warning]
    assert reads == []
    # Changed files do not match their recorded identity, so they are read again.
    for path in (one, two):
        path.write_bytes(b"TAKE ONE")
    assert job_copies(job)["warnings"][0]["paths"] == warning["paths"]
    assert sorted(reads) == ["C0001.mov", "other.mov"]


def test_one_file_with_two_names_needs_no_hash(tmp_path, reads):
    first = write(tmp_path / "p", "a.mov", b"take one")
    os.link(first, tmp_path / "p" / "b.mov")
    [warning] = job_copies(job_for(tmp_path / "p", tmp_path / "o", "a.mov", "b.mov"))["warnings"]
    assert warning["paths"] == ["a.mov", "b.mov"] and reads == []


def test_what_a_job_could_not_check_is_said_and_never_stops_it(tmp_path):
    project = tmp_path / "p"
    original = write(project, "C0001.mov", b"the original footage")
    row = record(original, original)
    del row["output_bytes"]
    manifest(project / "old", row)
    write(project / "broken", "archive-manifest.json", b"not json")
    found = job_copies(job_for(project, tmp_path / "o", "C0001.mov", "missing.mov"))
    assert found["warnings"] == []
    assert {
        item["record"] for item in found["unchecked"]
    } == {  # The missing file is for preflight.
        str(project / "old"),
        str(project / "broken"),
    }
    with pytest.raises(ValueError):  # Named by the person, so not ignored.
        job_copies(job_for(project, tmp_path / "o", "C0001.mov"), [project / "broken"])


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_part_or_rotated_copy_of_a_recorded_file_proves_nothing(tmp_path):
    def ffmpeg(*args):
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, cwd=tmp_path)

    (tmp_path / "p").mkdir()
    picture = ["-f", "lavfi", "-i", "testsrc2=size=64x36:rate=10:duration=1"]
    ffmpeg(*picture, "-c:v", "ffv1", "original.mkv")
    ffmpeg("-i", "original.mkv", "-c:v", "libx264", "copy.mkv")
    manifest(tmp_path / "records", record(tmp_path / "original.mkv", tmp_path / "copy.mkv"))
    shutil.copy(tmp_path / "copy.mkv", tmp_path / "p" / "whole.mkv")
    ffmpeg("-i", "copy.mkv", "-t", "0.5", "-c", "copy", "p/part.mkv")
    ffmpeg("-display_rotation", "90", "-i", "copy.mkv", "-c", "copy", "p/rotated.mkv")
    report = find_copies(tmp_path / "p", [tmp_path / "records"])
    assert [w["path"] for w in report["warnings"]] == ["whole.mkv"]
    assert {row(report, n)["lineage"] for n in ("part.mkv", "rotated.mkv")} == {"unknown"}
    assert "rotated" in copies_text(report) and "another hash" in copies_text(report)
    job = job_for(tmp_path / "p", tmp_path / "o", "part.mkv", "rotated.mkv", "whole.mkv")
    [warning] = job_copies(job, [tmp_path / "records"])["warnings"]
    assert warning["paths"] == ["whole.mkv"]


def test_job_create_and_inspect_warn_and_keep_the_job_as_it_was(tmp_path, capsys, monkeypatch):
    project, archive = tmp_path / "p", tmp_path / "archive"
    original = write(tmp_path / "card", "C0001.mov", b"the original footage")
    copy = write(archive, "C0001.mov.archive.mkv", b"smaller")
    manifest(archive, record(original, copy))
    project.mkdir()
    shutil.copy(copy, project / "renamed.mkv")
    preset = tmp_path / "preset.json"
    settings = {"version": 2, "type": "archive-settings", "encoder": "libx264", "quality": 30}
    preset.write_text(json.dumps(settings | {"pixel_format": "source", "resolution": "original"}))

    def call(*args):
        monkeypatch.setattr("sys.argv", ["archivebench", "--json", "job", *map(str, args)])
        cli.main()
        return json.loads(capsys.readouterr().out)

    create = ["--source", project, "--output", tmp_path / "o", "--preset", preset]
    known = ["--records", archive]
    assert call("create", tmp_path / "plain.json", *create)["warnings"] == []
    made = call("create", tmp_path / "job.json", *create, *known)
    assert str(archive) in made["warnings"][0] and str(original) in made["warnings"][0]
    assert (tmp_path / "job.json").read_bytes() == (tmp_path / "plain.json").read_bytes()
    report = call("inspect", tmp_path / "job.json", *known)
    assert report["summary"]["copies"]["warnings"][0]["original"] == str(original)
    assert "already-compressed-copy" in {item["id"] for item in report["advisories"]}
    assert "copies" not in call("inspect", tmp_path / "job.json")["summary"]
