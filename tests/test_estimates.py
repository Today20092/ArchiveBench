import asyncio
import json
import math
import shutil
import subprocess

import pytest

from archivebench.estimates import clip_duration, clip_duration_sync, duration_label, measured_rate


def test_measured_rate_rejects_non_measured_or_invalid_values():
    assert measured_rate({}) is None
    assert (
        measured_rate(
            {"evidence": {"estimates": {"basis": "unknown", "encode_seconds_per_second": 2}}}
        )
        is None
    )
    assert (
        measured_rate(
            {"evidence": {"estimates": {"basis": "measured", "encode_seconds_per_second": True}}}
        )
        is None
    )
    assert (
        measured_rate(
            {"evidence": {"estimates": {"basis": "measured", "encode_seconds_per_second": 0}}}
        )
        is None
    )
    assert (
        measured_rate(
            {
                "evidence": {
                    "estimates": {"basis": "measured", "encode_seconds_per_second": math.nan}
                }
            }
        )
        is None
    )
    assert (
        measured_rate(
            {"evidence": {"estimates": {"basis": "measured", "encode_seconds_per_second": 1.5}}}
        )
        == 1.5
    )


def test_duration_label_formats_seconds_minutes_hours():
    assert duration_label(5.1) == "6s"
    assert duration_label(65) == "1m 05s"
    assert duration_label(3665) == "1h 01m"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_clip_duration_probes_sync_and_async(tmp_path):
    clip = tmp_path / "sample.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=size=64x64:rate=10",
            "-t",
            "1.5",
            "-c:v",
            "ffv1",
            str(clip),
        ],
        check=True,
    )
    sync_dur = clip_duration_sync(clip)
    async_dur = asyncio.run(clip_duration(clip))
    assert sync_dur is not None and 1.2 <= sync_dur <= 1.8
    assert async_dur is not None and 1.2 <= async_dur <= 1.8
    assert clip_duration_sync(tmp_path / "missing.mkv") is None
    assert json.dumps({"ok": True})
