import json

import pytest

from archivebench import jobs
from archivebench.planning import file_estimates, project_plan


RATES = {"basis": "measured", "video_bytes_per_second": 100, "encode_seconds_per_second": 2}


def test_retention_uses_the_job_mapping_and_rates():
    info = {
        "format": {"duration": "2"},
        "streams": [
            {"codec_type": "audio", "channels": 2, "bit_rate": "8000"},
            {"codec_type": "audio", "channels": 1},
            {"codec_type": "subtitle", "bit_rate": "80", "duration": "1"},
            {"codec_type": "attachment", "extradata_size": 12},
            {"codec_type": "data", "bit_rate": "40"},
        ],
    }
    copy = file_estimates(info, {"drop_audio_tracks": [2], "data_mode": "preserve"}, RATES, 2400)
    assert copy["retained_bytes"] == 2032
    assert copy["output_bytes"] == 2232
    assert copy["likely_small_saving"]
    aac = file_estimates(
        info,
        {
            "audio_mode": "aac",
            "audio_kbps_per_channel": 64,
            "drop_audio_tracks": [1],
            "subtitles": "drop",
            "attachments": "drop",
            "data_mode": "drop",
        },
        RATES,
        20000,
    )
    assert aac["retained_bytes"] == 16000
    assert not aac["likely_small_saving"]
    missing = file_estimates(info, {}, RATES, 2400)
    assert missing["unknown_streams"] == ["audio"]
    assert missing["known_retained_bytes"] == 2022
    assert missing["retained_bytes"] is None and "output_bytes" not in missing


@pytest.mark.parametrize("invalid", [None, True, 0, -1, float("inf"), "100"])
def test_missing_rates_are_independent(invalid):
    info = {"format": {"duration": "2"}, "streams": []}
    only_time = file_estimates(info, {}, dict(RATES, video_bytes_per_second=invalid), 500)
    assert only_time["encode_seconds"] == 4
    assert "output_bytes" not in only_time and "verification_seconds" not in only_time
    only_size = file_estimates(info, {}, dict(RATES, encode_seconds_per_second=invalid), 500)
    assert only_size["output_bytes"] == 200 and "encode_seconds" not in only_size


def test_project_counts_assets_once_and_skips_non_project_trees(tmp_path, monkeypatch):
    source = tmp_path / "project"
    source.mkdir()
    output = source / "destination"
    for folder in (
        output,
        source / "Proxies",
        source / "old",
        source / ".cache",
        source / "Archived Footage",
    ):
        folder.mkdir()
        (folder / "extra.cube").write_bytes(b"ignore")
    (source / "old" / "archive-manifest.json").touch()
    for name in ("clip.mov", "clip.xmp", "edit.drp", "grade.CUBE", ".ignore.xml", "unused.mp4"):
        (source / name).write_bytes(b"test")
    (source / "linked.cube").hardlink_to(source / "grade.CUBE")
    (source / "linked.mov").hardlink_to(source / "clip.mov")
    preset = tmp_path / "settings.json"
    preset.write_text(
        json.dumps(
            {
                "version": 2,
                "type": "archive-settings",
                "encoder": "libx264",
                "quality": 30,
                "pixel_format": "source",
                "resolution": "original",
            }
        )
    )
    job = jobs.create_job(source, output, preset)
    job["selected_files"] = ["clip.mov"]
    probes = []

    def probe(path, ffprobe):
        probes.append(path)
        return {"streams": []}

    monkeypatch.setattr(jobs, "probe", probe)
    plan = jobs.inspect_job(job, hardware={})
    assert probes == [source / "clip.mov"]
    assert "sidecars" in plan["alternative_selection"]
    report = jobs.plan_report(job, plan, files=True)
    p = report["summary"]["project"]
    assert p["asset_files"] == 3 and p["asset_bytes"] == 12
    assert p["kept_original_bytes"] == p["source_bytes"] == p["unselected_video_bytes"] == 4
    assert p["projected_project_bytes"] == p["project_bytes"] == 20
    assert p["actual_reclaimed_bytes"] == p["potential_savings_bytes"] == p["scratch_bytes"] == 0
    assert "actually reclaimed 0 B" in jobs.summary_text(report["summary"])
    assert not list(output.glob("*.mov"))


def test_potential_is_separate_from_completed_cleanup(tmp_path):
    info = {"format": {"duration": "2"}, "streams": []}
    rates = dict(RATES, verification_seconds_per_second=0.5)
    for size in (500, 210):
        (tmp_path / f"{size}.mov").write_bytes(bytes(size))
    rows = [
        {
            "source": str(tmp_path / f"{size}.mov"),
            "action": "encode",
            "source_bytes": size,
            "estimates": file_estimates(info, {}, rates, size),
        }
        for size in (500, 210)
    ]
    plan = {
        "files": rows,
        "estimates": {"scratch_bytes": 710, "available_bytes": 1000},
        "completed_deletions": [{"source_bytes": 100, "output_bytes": 80}],
    }
    p = project_plan(tmp_path, tmp_path / "out", plan)
    assert p["potential_savings_bytes"] == 300 and p["actual_reclaimed_bytes"] == 20
    assert p["projected_project_bytes"] == 410 and p["likely_small_saving_files"] == 1
    assert p["encode_seconds"] == 8 and p["verification_seconds"] == 2
    rows[1]["estimates"] = file_estimates(info, {}, {}, 210)
    p = project_plan(tmp_path, tmp_path / "out", plan)
    assert p["potential_savings_bytes"] is p["projected_project_bytes"] is None
    assert p["verification_seconds"] is p["encode_seconds"] is None
    assert p["missing_video_rates"] == 1
    assert p["unknown_output_source_bytes"] == 210
    assert "verification unknown" in jobs.project_text(p)
