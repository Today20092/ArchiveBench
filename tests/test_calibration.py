from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from archivebench import core
from archivebench.calibration import (
    _slider_stops,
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


def test_slider_uses_the_hardest_scene_and_useful_settings_only(tmp_path):
    output = tmp_path / "encoded.mkv"
    output.write_bytes(b"x")
    # quality -> (bytes, VMAF): 24 is bigger and worse than 26, and 1 is bigger than the original.
    settings = {
        40: (100, 80), 38: (110, 82), 34: (200, 88), 30: (300, 91), 26: (500, 94),
        24: (600, 93), 20: (900, 96), 1: (5000, 99),
    }  # fmt: skip
    result = {
        "samples": [{"id": i, "seconds": 1.0, "original_bps": 16000} for i in ("easy", "hard")],
        "trials": [
            {
                "sample": sample, "variant": "match-source", "encoder": "libx264",
                "quality": quality, "bytes": size, "encode_seconds": 1.0,
                "vmaf": vmaf + bonus, "output": str(output),
            }
            for quality, (size, vmaf) in settings.items()
            for sample, bonus in (("easy", 0.5), ("hard", 0.0))
        ],
    }  # fmt: skip
    sample, rows = _slider_stops(result)
    qualities = [row["quality"] for row in rows]
    assert sample["id"] == "hard"
    assert len(rows) == 5
    assert (qualities[0], qualities[-1]) == (40, 20)
    assert not {24, 1} & set(qualities)
    # Both the blind comparison and the slider use only matched scoring.
    for trial in result["trials"]:
        trial["subsample"] = 1 if trial["quality"] in (40, 30, 20) else 4
        trial["scoring_backend"] = "libvmaf_cuda" if trial["quality"] == 30 else "libvmaf"
    assert [row["quality"] for row in _slider_stops(result)[1]] == [40, 20]
    for trial in result["trials"]:
        if trial["sample"] == "easy":
            trial["subsample"] = 2
    with pytest.raises(ValueError, match="scoring"):
        _slider_stops(result)
    output.unlink()
    with pytest.raises(ValueError, match="intact files"):
        _slider_stops(result)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_quality_slider_flow_and_profile(tmp_path, monkeypatch, capsys):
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

    prep = prepare_eye_calibration(run_dir)
    *tested, original = prep["stops"]
    assert original["id"] == "original" and tested
    # Left to right, every stop is bigger and better.
    sizes = [stop["bytes_per_second"] for stop in tested]
    assert sizes == sorted(sizes)
    assert [s["vmaf"] for s in tested] == sorted(s["vmaf"] for s in tested)
    for view in prep["views"].values():
        video = core.primary(core.probe(run_dir / view["path"]))
        assert video["width"] == view["width"] * prep["columns"]
        assert video["height"] == view["height"] * prep["rows"]
        assert video["pix_fmt"] == "yuv420p"

    # Opening the slider again reuses the clips.
    clip_path = run_dir / prep["views"]["normal"]["path"]
    made = clip_path.stat().st_mtime_ns
    assert prepare_eye_calibration(run_dir) == prep
    assert clip_path.stat().st_mtime_ns == made

    library = tmp_path / "presets"
    session = prep["session_id"]
    for bad in (("original", "keep"), ("s99", "keep"), ("s1", "other")):
        with pytest.raises(ValueError):
            submit_eye_calibration(run_dir, session, *bad, library)
    with pytest.raises(ValueError, match="session"):
        submit_eye_calibration(run_dir, "../../../abc", "s1", "keep", library)
    assert not library.exists() and load_eye_profile() is None

    chosen = tested[0]
    res = submit_eye_calibration(run_dir, session, chosen["id"], "client", library)
    preset = json.loads(Path(res["saved"]["path"]).read_text(encoding="utf-8"))
    assert preset["name"].startswith("Client work")
    assert preset["settings"]["quality"] == chosen["quality"]
    assert preset["evidence"]["visual_status"] == "unreviewed"
    # The floor never lands above the setting the person just accepted.
    assert res["personal_vmaf_floor"] <= max(75.0, chosen["vmaf"])
    assert res["preset_pack"]["quality_floor"] == res["personal_vmaf_floor"]
    profile = load_eye_profile()
    assert profile is not None
    assert profile["personal_vmaf_floor"] == res["personal_vmaf_floor"]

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
    # Scout measures only two anchors, too few to establish a bend.
    assert cli_pack["pareto_analysis"]["knee"] is None
    assert all(p["vmaf"] >= 90 for p in cli_pack["pareto_analysis"]["frontier"])

    monkeypatch.setattr(sys, "argv", ["archivebench", "--json", "calibrate", "profile", "--clear"])
    main()
    cleared = json.loads(capsys.readouterr().out)
    assert cleared["cleared"] is True
    assert clear_eye_profile() is False
