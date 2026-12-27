"""Recorded numbers only: nothing here times this computer."""

import json

import pytest

from archivebench import archive as archive_module
from archivebench import jobs, timing
from archivebench.archive import MANIFEST, archive
from archivebench.core import probe, run, save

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
    text = timing.prediction_text({"encode": found})
    assert "median" in text and "from 3 runs" in text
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
        timing.measured("encode", context, 10, lambda *a, **k: None, []),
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
        {
            "source": name,
            "output": name + ".mkv",
            "timing": timing.predict(timing.history(), context, 100),
        }
        for name in ("a", "b", "done")
    ]
    digest = "a" * 64
    record = {"source": "done", "status": "verified", "source_hash": digest, "output_hash": digest}
    save(tmp_path / MANIFEST, {"records": [record]})
    total = timing.project(rows, tmp_path)
    assert (total["status"], total["files"]) == ("predicted", 2)
    assert (total["low_seconds"], total["high_seconds"]) == (220, 660)
    assert total["runs"] == 3 and "median" in timing.project_text(total)
    rows[0]["timing"] = timing.predict([], None, 100)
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


def two_clip_job(tmp_path, **extra):
    source = tmp_path / "originals"
    source.mkdir()
    for name in ("one.mkv", "two.mkv"):
        run(
            ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i"]
            + ["testsrc2=size=64x64:rate=10", "-t", "1", "-c:v", "ffv1", str(source / name)]
        )
    preset = {
        "version": 2,
        "type": "archive-settings",
        "encoder": "libx264",
        "quality": 30,
        "pixel_format": "source",
    }
    job = {**jobs.create_job(source, tmp_path / "archive", preset), **extra}
    path = tmp_path / "job.json"
    save(path, job)
    return path


def quiet(*args, **options):
    pass


def test_new_measurements_change_predictions_but_nothing_that_was_approved(tmp_path):
    path = two_clip_job(tmp_path)
    before = jobs.run_job(path, accept_uncertain_suitability=True, log=quiet)
    saved = path.read_bytes()
    context = timing.context(
        before["files"][0]["footage"],
        before["files"][0]["settings"],
        before["hardware"],
        tmp_path / "originals" / "one.mkv",
        tmp_path / "archive",
    )
    for row in before["files"]:
        assert row["timing"]["encode"]["status"] == "unknown"
    assert context is not None
    # inspect_source adds the frame rate and codec that the saved footage facts leave out.
    video = archive_module.inspect_source(tmp_path / "originals" / "one.mkv", 0, 1, "ffprobe")
    context = timing.context(
        video,
        before["files"][0]["settings"],
        before["hardware"],
        tmp_path / "originals" / "one.mkv",
        tmp_path / "archive",
    )
    assert context is not None
    for seconds in (1, 2, 3):
        timing.observe("encode", seconds, 1, context)
        timing.observe("verification", seconds, 1, context)
    after = jobs.run_job(path, log=quiet)
    assert after["files"][0]["timing"]["encode"]["status"] == "predicted"
    assert after["timing"]["status"] == "predicted"
    assert after["suitability"] == before["suitability"]
    assert after["suitability"]["status"] == "accepted-uncertain"
    assert path.read_bytes() == saved

    def approved(plan):
        return [{k: v for k, v in row.items() if k != "timing"} for row in plan["files"]]

    assert approved(after) == approved(before)
    # The saved job still matches its manifest, and the cleanup preview does not move.
    jobs.run_job(path, execute=True, log=quiet)
    preview = archive_module.cleanup(tmp_path / "archive", False, False)["preview_id"]
    timing.observe("encode", 50, 1, context)
    jobs.run_job(path, execute=True, log=quiet)
    assert archive_module.cleanup(tmp_path / "archive", False, False)["preview_id"] == preview


def test_history_is_read_once_per_plan_and_per_archive_run(tmp_path, monkeypatch):
    path = two_clip_job(tmp_path)
    read, reads = timing.history, []
    monkeypatch.setattr(timing, "history", lambda: reads.append(1) or read())
    jobs.run_job(path, execute=True, accept_uncertain_suitability=True, log=quiet)
    assert len(reads) == 2  # One plan, one archive run.


def test_report_scores_only_predictions_saved_before_finished_work(tmp_path):
    context = facts(tmp_path)
    observed = [timing.observe("encode", seconds, 10, context) for seconds in (10, 20, 30)]
    for _ in range(3):
        with timing.measured("encode", context, 10, quiet, observed[:3]):
            saved = timing.history(timing.predictions_path())
        assert saved[-1]["median_seconds"] == 20  # Already saved while the work runs.
    with pytest.raises(KeyboardInterrupt), timing.measured("encode", context, 10, quiet, observed):
        raise KeyboardInterrupt
    found = timing.accuracy(timing.history(), timing.history(timing.predictions_path()))
    # The work here takes no time, so it is far outside the range.
    assert (found["encode"]["predictions"], found["encode"]["without_actual"]) == (3, 1)
    assert found["encode"]["inside_range"] == 0 and found["encode"]["typical_error"] > 1
    assert found["verification"]["status"] == "cannot decide"
    assert "cannot decide" in timing.report_text(timing.report([]))


def test_saved_runs_give_stage_times_that_never_mix_conditions(tmp_path):
    def saved(name, tool, **trial):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "one.mkv").touch()
        row: dict = {"sample": "s", "encoder": "libx265", "effort": "balanced", "quality": 28}
        row |= {"output": str(folder / "one.mkv"), "encode_seconds": 4.0, "scoring_seconds": 2.0}
        result = {
            "config": {},
            "environment": {"hardware_identity": "m" * 64},
            "tools": {"ffmpeg": {"version": "8.1", "sha256": tool * 64}},
            "samples": [{"id": "s", "seconds": 5, "video": VIDEO}],
            "trials": [row | trial, row | {"cache_hit": "cache"}],
        }
        save(folder / "results.json", result)
        return folder

    runs = [saved("a", "a"), saved("b", "a", encode_seconds=8.0), saved("c", "b")]
    found = timing.benchmark_stages(runs)
    encodes = [g for g in found["groups"] if g["stage"] == "encode"]
    assert [(g["runs"], g["median_seconds"]) for g in encodes] == [(2, 6.0), (1, 4.0)]
    assert [g["runs"] for g in found["groups"] if g["stage"] == "scoring"] == [2, 1]
    assert "libx265" in timing.report_text(timing.report(runs))
    assert timing.benchmark_stages([saved("d", "a", sample="gone")])["groups"] == []
    with pytest.raises(ValueError, match="readable saved run"):
        timing.benchmark_stages([tmp_path / "missing"])


def test_timing_file_from_before_opens_unchanged(tmp_path):
    context = facts(tmp_path)
    old = runs(context, 20, 30, 40)
    text = "".join(json.dumps(row) + "\n" for row in old)
    timing.history_path().write_text(text, encoding="utf-8")
    assert timing.history() == old
    assert timing.report([])["predictions"]["encode"]["predictions"] == 0
    assert timing.history_path().read_text(encoding="utf-8") == text


def test_unreadable_duration_or_drive_does_not_stop_the_batch(tmp_path, monkeypatch):
    path = two_clip_job(tmp_path, continue_on_error=True)

    def damaged(source, ffprobe="ffprobe"):
        info = probe(source, ffprobe)
        if source.name == "one.mkv":
            info["format"]["duration"] = "N/A"
        return info

    def no_drive(path):
        raise OSError("drive query failed")

    monkeypatch.setattr(jobs, "probe", damaged)
    monkeypatch.setattr(timing, "storage", no_drive)
    plan = jobs.run_job(path, execute=True, accept_uncertain_suitability=True, log=quiet)
    assert [row["action"] for row in plan["files"]] == ["keep-original", "encode"]
    records = json.loads((tmp_path / "archive" / MANIFEST).read_text(encoding="utf-8"))["records"]
    assert [r["status"] == "keep_original" for r in records] == [True, False]
    assert records[1]["status"] in ("verified", "not_worth_encoding")
    assert timing.history() == []
    assert (tmp_path / "originals" / "one.mkv").is_file()
    for info in ({}, {"format": {}}, {"format": {"duration": "N/A"}}):
        assert timing.clip_seconds(info) == 0
