import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from archivebench import cli
from archivebench.copies import copies_text, find_copies
from archivebench.core import digest, fingerprint
from archivebench.hashes import file_hash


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
