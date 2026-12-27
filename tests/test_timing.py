"""Recorded numbers only: nothing here times this computer."""

import pytest

from archivebench import timing
from archivebench.archive import MANIFEST, archive
from archivebench.core import run, save

HARDWARE = {
    "platform": "Windows-11",
    "cpu": "Test CPU",
    "logical_cpus": 8,
    "devices": [{"name": "Test GPU", "driver": "1.0"}],
    "tools": {"ffmpeg": {"version": "ffmpeg version 8.1", "sha256": "a" * 64}},
}
VIDEO = {"codec_name": "h264", "width": 1920, "height": 1080, "pix_fmt": "yuv420p", "fps": "30/1"}


def facts(tmp_path, hardware=HARDWARE, settings={"encoder": "libx265"}):
    return timing.context(VIDEO, settings, hardware, tmp_path / "clip.mp4", tmp_path / "out")


def runs(context, *seconds, stage="encode"):
    return [{"stage": stage, "seconds": s, "source_seconds": 10, **context} for s in seconds]


def test_range_from_repeated_runs_and_unknown_when_too_few(tmp_path):
    context = facts(tmp_path)
    assert timing.estimate(runs(context, 20, 30), "encode", context, 100)["status"] == "unknown"
    found = timing.estimate(runs(context, 20, 40, 30), "encode", context, 100)
    assert (found["low_seconds"], found["median_seconds"], found["high_seconds"]) == (200, 300, 400)
    assert found["runs"] == 3
    other_stage = runs(context, 1, 1, 1, stage="scoring")
    assert timing.estimate(other_stage, "encode", context, 100)["status"] == "unknown"
    assert timing.estimate(runs(context, 1, 1, 1), "encode", None, 100)["status"] == "unknown"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (
            {"tools": {"ffmpeg": {"version": "ffmpeg version 8.2", "sha256": "b" * 64}}},
            "tool build changed",
        ),
        ({"devices": [{"name": "Test GPU", "driver": "2.0"}]}, "driver changed"),
        ({"cpu": "Other CPU"}, "different machine"),
    ],
)
def test_older_runs_are_set_aside_with_one_reason_per_changed_part(tmp_path, change, reason):
    old = runs(facts(tmp_path), 20, 30, 40)
    now = facts(tmp_path, {**HARDWARE, **change})
    found = timing.estimate(old, "encode", now, 100)
    assert found == {"status": "unknown", "runs": 0, "set_aside": {reason: 3}}


def test_changed_encoder_or_storage_is_set_aside(tmp_path):
    context = facts(tmp_path)
    old = runs(context, 20, 30, 40)
    other = facts(tmp_path, settings={"encoder": "hevc_nvenc"})
    assert timing.estimate(old, "encode", other, 100)["set_aside"] == {
        "encoder or settings changed": 3
    }
    moved = {**context, "source_storage": {"class": "network", "volume": "another"}}
    assert timing.estimate(old, "encode", moved, 100)["set_aside"] == {"source storage changed": 3}


def test_only_finished_work_is_recorded_and_damaged_lines_are_skipped(tmp_path):
    context = facts(tmp_path)
    with (
        pytest.raises(KeyboardInterrupt),
        timing.measured("encode", context, 10, lambda *a, **k: None),
    ):
        raise KeyboardInterrupt
    assert timing.history() == []
    timing.observe("encode", 5, 10, context)
    with timing.history_path().open("a", encoding="utf-8") as stream:
        stream.write("{broken\n")
    assert [row["seconds"] for row in timing.history()] == [5]
    assert str(tmp_path.name) not in timing.history_path().read_text(encoding="utf-8")


def test_project_eta_needs_every_pending_file_and_skips_finished_ones(tmp_path):
    context = facts(tmp_path)
    for seconds in (10, 20, 30):
        timing.observe("encode", seconds, 10, context)
        timing.observe("verification", seconds / 10, 10, context)
    rows = [
        {"source": name, "output": name + ".mkv", "timing": timing.predict(context, 100)}
        for name in ("a", "b", "done")
    ]
    digest = "a" * 64
    record = {"source": "done", "status": "verified", "source_hash": digest, "output_hash": digest}
    save(tmp_path / MANIFEST, {"records": [record]})
    total = timing.project(rows, tmp_path)
    assert (total["status"], total["files"]) == ("predicted", 2)
    assert (total["low_seconds"], total["high_seconds"]) == (220, 660)
    rows[0]["timing"] = timing.predict(None, 100)
    unknown = timing.project(rows, tmp_path)
    assert (unknown["status"], unknown["unknown_files"]) == ("unknown", 1)
    assert "unknown" in timing.project_text(unknown)


def test_archive_records_fresh_work_once_and_nothing_for_a_skipped_file(tmp_path):
    source, output = tmp_path / "originals", tmp_path / "archive"
    source.mkdir()
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i"]
        + ["testsrc2=size=64x64:rate=10", "-t", "1", "-c:v", "ffv1", str(source / "one.mkv")]
    )
    settings = tmp_path / "settings.json"
    save(
        settings,
        {
            "version": 2,
            "type": "archive-settings",
            "encoder": "libx264",
            "quality": 30,
            "pixel_format": "source",
        },
    )
    lines: list[str] = []
    for _ in range(2):
        archive(source, output, settings, True, log=lambda *a, **k: lines.append(str(a[0])))
    assert [row["stage"] for row in timing.history()] == ["encode", "verification"]
    assert sum(line.startswith("Predicted: encode unknown") for line in lines) == 1
    assert sum(line.startswith("Measured ") for line in lines) == 2
