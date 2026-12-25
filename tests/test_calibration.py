from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from archivebench.calibration import (
    apply_quality_floor,
    clear_eye_profile,
    load_eye_profile,
    prepare_eye_calibration,
    submit_eye_calibration,
)
from archivebench.cli import main
from archivebench.progressive import run_progressive


def _make_clip(path: Path, seconds: float = 2.0) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x120:rate=12",
            "-t",
            str(seconds),
            "-c:v",
            "ffv1",
            "-level",
            "3",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
    )
    return path


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_blind_eye_calibration_flow_and_profile(tmp_path, monkeypatch, capsys):
    clip = _make_clip(tmp_path / "src.mkv", seconds=2.0)
    run_dir = tmp_path / "run"
    cache_dir = tmp_path / "cache"
    profile_path = tmp_path / "eye-profile.json"
    monkeypatch.setenv("ARCHIVEBENCH_PROFILE_PATH", str(profile_path))

    run_progressive(
        {
            "version": 1,
            "strategy": "progressive",
            "depth": "scout",
            "budget_minutes": 3.0,
            "variants": [
                {
                    "id": "match-source",
                    "label": "Match source",
                    "pixel_format": "source",
                    "resolution": "original",
                }
            ],
            "encoders": ["libx264"],
            "samples": [{"path": str(clip), "label": "src.mkv", "start": 0.0, "seconds": 1.0}],
        },
        run_dir,
        cache_dir=cache_dir,
    )

    prep = prepare_eye_calibration(run_dir, seed=42)
    assert len(prep["items"]) == 2
    # Strict blind contract: zero metrics or encoder hints leaked.
    blind_json = json.dumps(prep).lower()
    for forbidden in ("vmaf", "libx264", "quality", "encoder", "bytes", "saving"):
        assert forbidden not in blind_json

    for item in prep["items"]:
        for side in ("original", "candidate"):
            for kind in ("full", "crop", "push"):
                asset = run_dir / item[side][kind]
                assert asset.is_file() and asset.stat().st_size > 100

    # Mixed verdict: inspect key only to assign one too_soft and one acceptable cleanly.
    key = json.loads((run_dir / "calibration" / prep["session_id"] / "key.json").read_text())
    ordered = sorted(key["items"], key=lambda x: x["vmaf"])
    verdicts = {ordered[0]["token"]: "too_soft", ordered[-1]["token"]: "acceptable"}
    res = submit_eye_calibration(run_dir, prep["session_id"], verdicts, save_profile=True)
    assert res["personal_vmaf_floor"] >= 75.0
    profile = load_eye_profile()
    assert profile is not None
    assert profile["personal_vmaf_floor"] == res["personal_vmaf_floor"]
    assert res["preset_pack"]["quality_floor"] == res["personal_vmaf_floor"]

    # All-acceptable case anchors at lowest shown sample.
    all_ok = {it["token"]: "acceptable" for it in ordered}
    res_ok = submit_eye_calibration(run_dir, prep["session_id"], all_ok, save_profile=False)
    assert res_ok["personal_vmaf_floor"] <= round(ordered[0]["vmaf"] * 2) / 2

    # All-too_soft case recommends higher quality.
    all_bad = {it["token"]: "too_soft" for it in ordered}
    res_bad = submit_eye_calibration(run_dir, prep["session_id"], all_bad, save_profile=False)
    assert res_bad["personal_vmaf_floor"] >= min(98.5, ordered[-1]["vmaf"])
    assert "higher quality" in res_bad["note"].lower()

    # Manual floor apply + reset.
    manual = apply_quality_floor(run_dir, 89.5, save_profile=True)
    assert manual["quality_floor"] == 89.5
    assert manual["preset_pack"]["quality_floor"] == 89.5
    reset = apply_quality_floor(run_dir, None)
    assert reset["quality_floor"] is None

    # CLI pack --quality-floor & calibrate profile/clear.
    monkeypatch.setattr(
        sys,
        "argv",
        ["archivebench", "--json", "pack", str(run_dir / "results.json"), "--quality-floor", "90"],
    )
    main()
    cli_pack = json.loads(capsys.readouterr().out)
    assert cli_pack["quality_floor"] == 90.0
    assert cli_pack["pareto_analysis"]["knee"] is not None

    monkeypatch.setattr(sys, "argv", ["archivebench", "--json", "calibrate", "profile", "--clear"])
    main()
    cleared = json.loads(capsys.readouterr().out)
    assert cleared["cleared"] is True
    assert clear_eye_profile() is False
