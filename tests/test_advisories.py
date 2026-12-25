from __future__ import annotations

from pathlib import Path

from archivebench.advisories import (
    collect_advisories,
    color_and_vfr_advisories,
    editor_advisories,
    storage_advisories,
    stream_policy_advisories,
    thermal_power_advisories,
)


def test_editor_advisories_resolve_10bit_av1_and_mkv():
    clips = [{"name": "P1055576.MP4", "pix_fmt": "yuv420p10le", "codec": "hevc"}]
    items = editor_advisories(clips, encoders=["hevc_nvenc", "libsvtav1"], container="mkv")
    ids = {i["id"] for i in items}
    assert "resolve-free-10bit" in ids
    assert "av1-nle-decode" in ids
    assert "mkv-nle-compat" in ids


def test_color_and_vfr_advisories():
    clips = [
        {
            "name": "clip_vlog.mov",
            "path": "/shoots/clip_vlog.mov",
            "color_transfer": "bt709",
            "fps": "2997/100",
            "r_frame_rate": "60/1",
        }
    ]
    ids = {i["id"] for i in color_and_vfr_advisories(clips)}
    assert "hdr-log-preview" in ids
    assert "vfr-sync-risk" in ids


def test_stream_policy_advisories_reminder_and_drop_warnings():
    clips = [{"has_timecode": True, "has_data_stream": True, "audio_streams": 2}]
    reminder = stream_policy_advisories(clips)
    assert [i["id"] for i in reminder] == ["preserve-streams-reminder"]

    dropped = stream_policy_advisories(
        clips,
        policies={"timecode_mode": "drop", "data_mode": "drop", "audio_mode": "aac"},
    )
    ids = {i["id"] for i in dropped}
    assert ids == {"dropping-timecode", "dropping-camera-data", "multi-audio-reencode"}


def test_storage_advisories_hdd_and_low_space(tmp_path, monkeypatch):
    monkeypatch.setattr("archivebench.advisories._drive_media_type", lambda _p: "HDD")
    items = storage_advisories(tmp_path, estimated_output_bytes=10**18)
    ids = {i["id"] for i in items}
    assert "hdd-scratch-drive" in ids
    assert "low-disk-space" in ids


def test_thermal_power_advisories_battery_laptop_and_throttle(monkeypatch):
    monkeypatch.setattr(
        "archivebench.advisories._power_status",
        lambda: {"is_laptop": True, "on_battery": True},
    )
    items = thermal_power_advisories(
        telemetry={"throttled": True, "throttle_reasons": ["thermal"]},
        estimated_seconds=1800,
    )
    ids = {i["id"] for i in items}
    assert "on-battery-power" in ids
    assert "telemetry-throttled" in ids

    monkeypatch.setattr(
        "archivebench.advisories._power_status",
        lambda: {"is_laptop": True, "on_battery": False},
    )
    plugged = thermal_power_advisories(estimated_seconds=1800)
    assert [i["id"] for i in plugged] == ["laptop-heat-soak"]


def test_collect_advisories_deduplicates(tmp_path, monkeypatch):
    monkeypatch.setattr("archivebench.advisories._drive_media_type", lambda _p: "SSD")
    monkeypatch.setattr(
        "archivebench.advisories._power_status",
        lambda: {"is_laptop": False, "on_battery": False},
    )
    items = collect_advisories(
        clips=[
            {"name": "a.mp4", "pix_fmt": "yuv420p10le", "codec": "hevc", "has_timecode": True},
            {"name": "b.mp4", "pix_fmt": "yuv420p10le", "codec": "hevc", "has_timecode": True},
        ],
        encoders=["hevc_nvenc"],
        output_dir=Path(tmp_path),
    )
    ids = [i["id"] for i in items]
    assert len(ids) == len(set(ids))
    assert "resolve-free-10bit" in ids
