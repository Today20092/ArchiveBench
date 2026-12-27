import json
import shlex
from pathlib import Path
from typing import Any

import pytest

from archivebench.acceptance import inspect_acceptance, record_acceptance
from archivebench.archive import cleanup
from archivebench.cli import main
from archivebench.hashes import file_hash
from archivebench.problems import FILE, add_report, correct_report, list_reports, retract_report

from test_acceptance import completed_job


def archive(tmp_path, names=("clip.mp4.mkv",)):
    """A hand-written archive: reports read only the manifest and the output's presence."""
    root = tmp_path / "archive"
    root.mkdir()
    records = []
    for name in names:
        (root / name).write_bytes(name.encode())
        records.append(
            {
                "source": str(tmp_path / "originals" / name.removesuffix(".mkv")),
                "output": str(root / name),
                "source_hash": file_hash(root / name),
                "output_hash": file_hash(root / name),
                "status": "original_deleted",
            }
        )
    manifest = {
        "version": 1,
        "output_root": str(root),
        "settings": {"encoder": "libx264", "quality": 30},
        "records": records,
    }
    (root / "archive-manifest.json").write_text(json.dumps(manifest))
    return root


def test_report_survives_a_move_and_missing_original_and_keeps_history(tmp_path):
    root = archive(tmp_path)
    moved = tmp_path / "moved"
    root.rename(moved)
    first = add_report(moved, "clip.mp4.mkv", time=1.5, reason="banding", look="warm grade")
    assert first["source_hash"] and first["settings"]["quality"] == 30
    assert first["output_hash"] == file_hash(moved / "clip.mp4.mkv")
    assert first["history"][-1]["attribution"] == "unknown"
    add_report(moved, str(moved / "clip.mp4.mkv"), time=1.5, reason="banding")
    assert list_reports(moved)["clips"] == {"problem": 1, "positive": 0, "tie": 0}

    correct_report(moved, 1, attribution="already-in-source")
    retract_report(moved, 2, note="Seen on the wrong display")
    listed = list_reports(moved)
    one, two = listed["reports"]
    assert [e["attribution"] for e in one["history"]] == ["unknown", "already-in-source"]
    assert one["history"][-1]["look"] == "warm grade"
    assert two["history"][-1]["retracted"] and two["history"][0]["reason"] == "banding"
    assert listed["clips"]["problem"] == 1
    retract_report(moved, 1)
    assert list_reports(moved)["clips"]["problem"] == 0
    for change in (correct_report, retract_report):
        with pytest.raises(ValueError, match="retracted"):
            change(moved, 1)


def test_positive_and_tie_are_separate_and_bad_input_writes_nothing(tmp_path):
    root = archive(tmp_path, ("a.mp4.mkv", "b.mp4.mkv"))
    assert list_reports(root)["reports"] == []
    for call in (list_reports, lambda path: retract_report(path, 1)):
        with pytest.raises(ValueError, match="folder"):
            call(tmp_path / "typo")
    assert not (tmp_path / "typo").exists()
    rejected: tuple[dict[str, Any], ...] = (
        {},
        {"time": 1},
        {"reason": "banding"},
        {"time": -1, "reason": "banding"},
        {"time": float("nan"), "reason": "banding"},
        {"time": 1, "reason": "ugly"},
        {"time": 1, "reason": "audio", "attribution": "the editor"},
        {"kind": "positive", "reason": "audio"},
        {"kind": "vote"},
    )
    for bad in rejected:
        with pytest.raises(ValueError):
            add_report(root, "a.mp4.mkv", **bad)
    with pytest.raises(ValueError, match="archived clip"):
        add_report(root, "c.mp4.mkv", kind="positive")
    assert not (root / FILE).exists()
    add_report(root, "a.mp4.mkv", kind="positive")
    add_report(root, "b.mp4.mkv", kind="tie")
    assert list_reports(root)["clips"] == {"problem": 0, "positive": 1, "tie": 1}


def test_changed_or_missing_copy_is_said_and_interrupted_write_keeps_reports(tmp_path, monkeypatch):
    root = archive(tmp_path)
    add_report(root, "clip.mp4.mkv", kind="positive")
    saved = (root / FILE).read_bytes()

    def interrupted(self, target):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupted)
        with pytest.raises(KeyboardInterrupt):
            add_report(root, "clip.mp4.mkv", kind="tie")
    assert (root / FILE).read_bytes() == saved

    (root / "clip.mp4.mkv").write_bytes(b"damaged")
    report = add_report(root, "clip.mp4.mkv", time=0, reason="corrupted-media")
    assert report["copy_at_report"] == "changed"
    (root / "clip.mp4.mkv").unlink()
    report = add_report(root, "clip.mp4.mkv", time=0, reason="playback")
    assert report["copy_at_report"] == "missing"

    (root / FILE).write_text("{")
    with pytest.raises(ValueError):
        add_report(root, "clip.mp4.mkv", kind="tie")
    assert (root / FILE).read_text() == "{"


def test_cli_adds_lists_corrects_and_retracts(tmp_path, monkeypatch, capsys):
    root = archive(tmp_path)

    def cli(line):
        argv = ["archivebench", "--json", "problem", *shlex.split(line), "--output", str(root)]
        monkeypatch.setattr("sys.argv", argv)
        main()
        return json.loads(capsys.readouterr().out)

    cli("add --clip clip.mp4.mkv --time 2 --reason lost-texture --player VLC")
    cli("correct --id 1 --attribution added-by-compression")
    cli("retract --id 1 --note mistake")
    report = cli("list")["reports"][0]
    assert [e["player"] for e in report["history"]] == ["VLC"] * 3


@pytest.mark.parametrize("accepted", [False, True])
def test_reports_change_neither_acceptance_nor_cleanup(tmp_path, accepted):
    source, output = completed_job(tmp_path)
    if accepted:
        record_acceptance(output, "quality-tradeoff", "accept", "User", note="Accept tradeoff")
    manifest = (output / "archive-manifest.json").read_bytes()

    def state():
        preview = cleanup(output, False, False) if accepted else None
        return inspect_acceptance(output), preview

    before = state()
    add_report(
        output,
        "clip.mkv.archive.mkv",
        time=0,
        reason="blocking",
        attribution="added-by-compression",
    )
    assert state() == before
    assert (output / "archive-manifest.json").read_bytes() == manifest
    if accepted:
        cleanup(output, True, True)
    assert (source / "clip.mkv").exists() != accepted


def test_recovery_folder_keeps_reports_by_hash_without_typed_text(tmp_path):
    from archivebench.jobs import create_job
    from archivebench.recovery import export_inventory

    source, root = tmp_path / "originals", tmp_path / "archive"
    source.mkdir()
    root.mkdir()
    settings = {"version": 2, "type": "archive-settings", "encoder": "libx264", "quality": 30}
    settings |= {"pixel_format": "source", "resolution": "original"}
    (tmp_path / "preset.json").write_text(json.dumps(settings))
    output = root / "a.mov.archive.mkv"
    output.write_bytes(b"encoded")
    record = {"source": str(source / "a.mov"), "output": str(output), "settings": settings}
    record |= {"status": "verified", "output_hash": file_hash(output), "source_hash": "a" * 64}
    manifest = {
        "version": 1,
        "source_root": str(source),
        "output_root": str(root),
        "job": create_job(source, root, tmp_path / "preset.json"),
        "records": [record],
        "settings": settings,
        "selected_sources": [record["source"]],
    }
    (root / "archive-manifest.json").write_text(json.dumps(manifest))
    export_inventory(root, tmp_path / "without", "Shoot")
    assert not (tmp_path / "without" / FILE).exists()

    add_report(root, "a.mov.archive.mkv", time=1, reason="banding", note="PRIVATE note")
    moved = tmp_path / "moved"
    root.rename(moved)
    export_inventory(moved, tmp_path / "bundle", "Shoot")
    assert "PRIVATE" not in (tmp_path / "bundle" / FILE).read_text()
    [kept] = list_reports(tmp_path / "bundle")["reports"]
    assert (kept["clip"], kept["output_hash"]) == ("a.mov.archive.mkv", record["output_hash"])
    assert kept["history"][-1]["reason"] == "banding"

    (moved / FILE).write_text("{")
    with pytest.raises(ValueError):
        export_inventory(moved, tmp_path / "damaged", "Shoot")
    assert not (tmp_path / "damaged").exists()
