import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
import shlex

import pytest

from archivebench import progressive
from archivebench.archive import archive
from archivebench.calibration import apply_quality_floor
from archivebench.cli import main
from archivebench.core import sample_reference_with_sha
from archivebench.encoders import available_efforts, is_hardware_encoder, options
from archivebench.presets import resolve_settings
from archivebench.progressive import (
    _slots_for_floor,
    build_preset_pack,
    default_progressive_encoders,
    fast_source_fingerprint,
    hardware_matrix,
    predict_quality,
    refine_progressive,
    run_progressive,
    save_pack_to_library,
    suggest_scenes,
)


def _make_clip(
    path: Path, *, pix_fmt: str = "yuv420p", seconds: float = 2.0, size: str = "160x120"
) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size={size}:rate=12",
            "-t",
            str(seconds),
            "-c:v",
            "ffv1",
            "-level",
            "3",
            "-pix_fmt",
            pix_fmt,
            str(path),
        ],
        check=True,
    )
    return path


def test_effort_profiles_and_validation():
    assert options("libx265", 24, "yuv420p") == options("libx265", 24, "yuv420p", effort="balanced")
    assert "fast" in options("libx265", 24, "yuv420p", effort="fast")
    assert "slow" in options("libx265", 24, "yuv420p", effort="compact")
    assert "p4" in options("hevc_nvenc", 31, "yuv420p", effort="fast")
    assert "qres" in options("hevc_nvenc", 31, "yuv420p", effort="compact")
    assert available_efforts("libx265") == ["fast", "balanced", "compact"]
    assert available_efforts("hevc_videotoolbox") == ["balanced"]
    assert available_efforts("hevc_amf") == ["fast", "balanced"]
    assert is_hardware_encoder("hevc_nvenc") is True
    assert is_hardware_encoder("libx265") is False
    with pytest.raises(ValueError, match="effort"):
        options("libx265", 24, "yuv420p", effort="turbo")


def test_predict_quality_interpolation_extrapolation_and_inverted():
    # Bracketing linear interpolation
    assert predict_quality([(20, 97.0), (30, 87.0)], 92.0, 12, 40) == 25
    # Already within 0.5 VMAF -> no extra encode needed
    assert predict_quality([(20, 97.0), (25, 92.8)], 93.0, 12, 40) is None
    # Extrapolation capped to +/-10 step and clamped
    pred = predict_quality([(28, 86.0), (34, 80.0)], 99.0, 12, 40)
    assert pred is not None and 18 <= pred < 28
    # Inverted VideoToolbox direction (higher q:v -> higher VMAF)
    assert predict_quality([(50, 85.0), (70, 95.0)], 90.0, 20, 95, inverted=True) == 60
    # Insufficient points
    assert predict_quality([(24, 92.0)], 95.0, 12, 40) is None
    # Duplicate avoidance inside gap
    assert predict_quality([(24, 95.0), (26, 91.0)], 93.0, 12, 40) == 25


def test_fast_source_fingerprint_is_content_based_and_mtime_independent(tmp_path):
    a = tmp_path / "a.bin"
    b = tmp_path / "b.bin"
    payload = os.urandom(3 * 1024 * 1024 + 123)
    a.write_bytes(payload)
    b.write_bytes(payload)
    os.utime(b, (1000, 1000))
    assert fast_source_fingerprint(a) == fast_source_fingerprint(b)
    # Modify middle chunk
    mutated = bytearray(payload)
    mutated[len(mutated) // 2] ^= 0xFF
    b.write_bytes(bytes(mutated))
    assert fast_source_fingerprint(a) != fast_source_fingerprint(b)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_hardware_matrix_surfaces_opt_in_420_lane_for_422_clip(tmp_path):
    clip = _make_clip(tmp_path / "cam422.mkv", pix_fmt="yuv422p10le", seconds=1.0)
    matrix = hardware_matrix([clip], probe=False)
    assert matrix["has_422"] is True
    lanes = {lane["id"]: lane for lane in matrix["lanes"]}
    assert "match-source" in lanes
    assert lanes["420-10-original"]["recommended_opt_in"] is True
    assert "never converts silently" in lanes["420-10-original"]["note"].lower()
    assert any(c["encoder"] == "libx264" for c in matrix["cells"])


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_suggest_scenes_returns_non_overlapping_thumbnails(tmp_path):
    clip = _make_clip(tmp_path / "long.mkv", seconds=6.0)
    scenes = suggest_scenes([clip], count=3, sample_seconds=1.0)
    assert len(scenes) == 3
    for scene in scenes:
        assert scene["selection_method"] == "images"
        assert scene["untested_sources"] == scene["untested_groups"] == 0
        assert scene["thumbnail"].startswith("data:image/jpeg;base64,")
        assert 0.0 <= scene["start"] <= 5.5
    starts = sorted(s["start"] for s in scenes)
    assert all(b - a >= 0.9 for a, b in zip(starts, starts[1:]))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_progressive_scout_upgrade_refine_and_pack_library(tmp_path, monkeypatch, capsys):
    clip = _make_clip(tmp_path / "source.mkv", pix_fmt="yuv420p", seconds=6.0)
    run_dir = tmp_path / "run"
    cache_dir = tmp_path / "cache"
    library_dir = tmp_path / "library"
    events: list[dict] = []

    base_cfg = {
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
        "samples": [{"path": str(clip), "label": "source.mkv", "start": 0.0, "seconds": 1.0}],
    }
    scout = run_progressive(base_cfg, run_dir, on_event=events.append, cache_dir=cache_dir)
    assert scout["status"] == "completed"
    assert len(scout["trials"]) == 2
    assert all(t["ssim"] is None for t in scout["trials"])
    assert (run_dir / "report.html").is_file()
    assert scout["preset_pack"]["slots"]
    assert any(e["type"] == "done" for e in events)

    # An identical, verified reference can hit the cross-run cache. The scorer
    # and sampling cadence must survive as well as the actual measurement.
    other = tmp_path / "replay"
    shutil.copytree(run_dir / "sample-1", other / "sample-1")
    replay = run_progressive(base_cfg, other, cache_dir=cache_dir)
    for before, after in zip(scout["trials"], replay["trials"], strict=True):
        assert after["cache_hit"] == "cache"
        for field in ("quality", "vmaf", "scoring_backend", "subsample"):
            assert before[field] == after[field]

    # Upgrade to quick in the same directory: anchors reused from cache/run!
    quick = run_progressive({**base_cfg, "depth": "quick"}, run_dir, cache_dir=cache_dir)
    assert quick["status"] == "completed"
    assert "scout" in quick["depth_history"] and "quick" in quick["depth_history"]
    assert len(quick["trials"]) >= 2

    # Refine one explicit quality point with compact effort.
    refined = refine_progressive(
        run_dir,
        variant_id="match-source",
        encoder="libx264",
        effort="compact",
        quality=22,
        cache_dir=cache_dir,
    )
    assert len(refined["added"]) == 1
    assert refined["added"][0]["effort"] == "compact"
    assert refined["added"][0]["quality"] == 22

    # Build & save 4-slot Preset Pack; verify every preset passes resolve_settings & archive dry-run.
    pack = build_preset_pack(json.loads((run_dir / "results.json").read_text()))
    saved = save_pack_to_library(pack, library_dir)
    assert len(saved) == 4
    for item in saved:
        doc = json.loads(Path(item["path"]).read_text())
        resolve_settings(doc)
        assert doc["evidence"]["visual_status"] == "unreviewed"
    archive(tmp_path, tmp_path / "out-dry", Path(saved[0]["path"]), False)
    capsys.readouterr()

    # CLI matrix, scenes & pack --json smoke tests.
    monkeypatch.setattr(sys, "argv", ["archivebench", "--json", "matrix", str(clip)])
    main()
    matrix_out = json.loads(capsys.readouterr().out)
    assert matrix_out["clips"][0]["name"] == "source.mkv"
    assert "warnings" in matrix_out and "next" in matrix_out and "filtered_out" in matrix_out

    monkeypatch.setattr(
        sys, "argv", ["archivebench", "--json", "scenes", str(clip), "--count", "2"]
    )
    main()
    scenes_out = json.loads(capsys.readouterr().out)
    assert scenes_out["thumbnails_omitted"] is True
    assert all("thumbnail" not in s for s in scenes_out["scenes"])
    assert scenes_out["next"]

    monkeypatch.setattr(
        sys, "argv", ["archivebench", "--json", "pack", str(run_dir / "results.json")]
    )
    main()
    pack_out = json.loads(capsys.readouterr().out)
    assert len(pack_out["slots"]) == 4
    assert pack_out["next"]


def test_default_progressive_encoders_skips_slow_research_codecs():
    hw = {
        "configured": [
            "hevc_nvenc",
            "av1_nvenc",
            "libx265",
            "libsvtav1",
            "libx264",
            "libaom-av1",
            "librav1e",
            "libvpx-vp9",
        ],
        "devices": [{"name": "NVIDIA GeForce RTX 3070 Ti", "vendor": "NVIDIA"}],
        "inventory_errors": [],
    }
    clips = [{"pix_fmt": "yuv420p10le"}]
    lanes = [{"id": "match-source", "pixel_format": "source"}]
    picked = default_progressive_encoders(hw, clips, lanes)
    assert "libaom-av1" not in picked
    assert "librav1e" not in picked
    assert "libvpx-vp9" not in picked
    assert "hevc_nvenc" in picked
    assert len(picked) <= 4


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        (
            ["hevc_nvenc", "av1_nvenc", "h264_nvenc", "hevc_qsv"],
            ["hevc_nvenc", "libx265", "libsvtav1", "libx264"],
        ),
        # Nothing on the GPU can encode it: only the CPU encoders are left.
        (["av1_nvenc", "h264_nvenc", "hevc_qsv"], ["libx265", "libsvtav1", "libx264"]),
    ],
)
def test_hardware_matrix_defaults_to_encoders_that_support_match_source(
    tmp_path, monkeypatch, configured, expected
):
    hardware = {
        "platform": "test",
        "cpu": "AMD Ryzen",
        "logical_cpus": 16,
        "libvmaf": True,
        "configured": [*configured, "libx264", "libsvtav1", "libx265"],
        "devices": [{"name": "NVIDIA GeForce RTX 3070 Ti", "vendor": "NVIDIA"}],
        "inventory_errors": [],
    }
    monkeypatch.setattr("archivebench.progressive.inventory", lambda *_: hardware)
    clip = _make_clip(tmp_path / "cam420.mkv", pix_fmt="yuv420p10le", seconds=1.0)
    assert hardware_matrix([clip])["default_encoders"] == expected


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_progressive_upgrade_preserves_existing_sample_starts(tmp_path, monkeypatch, capsys):
    clip = _make_clip(tmp_path / "source.mkv", pix_fmt="yuv420p", seconds=3.0)
    run_dir = tmp_path / "upgrade-run"
    cache_dir = tmp_path / "upgrade-cache"
    monkeypatch.setenv("ARCHIVEBENCH_CACHE_DIR", str(cache_dir))

    base_cfg = {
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
        "samples": [{"path": str(clip), "label": "source.mkv", "start": 0.0, "seconds": 0.8}],
    }
    scout = run_progressive(base_cfg, run_dir, cache_dir=cache_dir)
    assert scout["status"] == "completed"
    scout_ids = {t["id"] for t in scout["trials"]}
    scout_vmafs = {t["id"]: t["vmaf"] for t in scout["trials"]}

    # Upgrade to quick in the same folder with a conflicting sample start (0.4 instead of 0.0).
    quick_cfg = {
        **base_cfg,
        "depth": "quick",
        "samples": [{"path": str(clip), "label": "changed", "start": 0.4, "seconds": 0.8}],
    }
    quick = run_progressive(quick_cfg, run_dir, cache_dir=cache_dir)
    assert quick["status"] == "completed"
    assert quick["config"]["samples"][0]["start"] == 0.0
    assert quick["config"]["samples"][0]["label"] == "source.mkv"
    for trial in quick["trials"]:
        if trial["id"] in scout_ids:
            assert trial["vmaf"] == scout_vmafs[trial["id"]]
        assert trial["vmaf"] > 65.0

    # CLI bench --json should reuse existing samples and expose numeric session_seconds.
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "archivebench",
            "--json",
            "bench",
            str(clip),
            "--output",
            str(run_dir),
            "--depth",
            "quick",
            "--encoder",
            "libx264",
            "--sample-seconds",
            "0.8",
        ],
    )
    main()
    bench_out = json.loads(capsys.readouterr().out)
    assert isinstance(bench_out["session_seconds"], (int, float))
    assert bench_out["session_seconds"] >= 0.0
    saved_results = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    assert saved_results["config"]["samples"][0]["start"] == 0.0


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_progressive_fast_scoring_promotes_finalists_with_real_vmaf(tmp_path):
    from archivebench.scoring import detect_scoring_backends

    if not detect_scoring_backends("ffmpeg")["xpsnr"]:
        pytest.skip("FFmpeg build lacks xpsnr filter")
    clip = _make_clip(tmp_path / "fast.mkv", pix_fmt="yuv420p", seconds=3.0)
    run_dir = tmp_path / "fast-run"
    cache_dir = tmp_path / "fast-cache"
    config = {
        "version": 1,
        "strategy": "progressive",
        "depth": "scout",
        "scoring": "fast",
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
        "samples": [{"path": str(clip), "label": "fast.mkv", "start": 0.0, "seconds": 0.8}],
    }
    res = run_progressive(config, run_dir, cache_dir=cache_dir)
    assert res["status"] == "completed"
    assert res["preset_pack"]["slots"]
    assert all(s["vmaf"] is not None for s in res["preset_pack"]["slots"])
    assert any(t.get("scoring_backend") == "xpsnr" for t in res["trials"])
    assert any(t.get("vmaf") is not None for t in res["trials"])

    # Unpromoted trials keep vmaf=None; refining and upgrading must cope and keep the floor.
    refine_progressive(
        run_dir,
        variant_id="match-source",
        encoder="libx264",
        target_vmaf=93.0,
        cache_dir=cache_dir,
    )
    apply_quality_floor(run_dir, 85)
    second = {**config["samples"][0], "start": 1.5}
    deeper = run_progressive(
        {**config, "depth": "standard", "samples": [*config["samples"], second]},
        run_dir,
        cache_dir=cache_dir,
    )
    assert deeper["status"] == "completed"
    assert deeper["preset_pack"]["quality_floor"] == 85
    assert deeper["preset_pack"]["slots"]
    assert any(t["sample"] == "sample-2" and t["vmaf"] is not None for t in deeper["trials"])


def test_quality_priority_never_targets_less_than_balanced():
    for floor in (75, 93, 98.5, 99):
        targets = {slot["id"]: slot["target_vmaf"] for slot in _slots_for_floor(floor)}
        assert targets["max_quality"] >= targets["balanced"] >= targets["smallest"]
        assert targets["smallest"] == floor


@pytest.fixture
def measured():
    key = {"variant": "legacy", "encoder": "libx264", "quality": 20}
    return {
        "config": {"strategy": "progressive", "samples": [{}], "validation_samples": [{}]},
        "samples": [
            {"id": "sample-1", "seconds": 5},
            {"id": "validation-1", "stage": "validation", "seconds": 5},
        ],
        "validation_required": 1,
        "validation_shortlist": [{**key, "targets": [93], "evidence_status": "validated"}],
        "trials": [
            {**key, "sample": "sample-1", "bytes": 100, "encode_seconds": 2, "vmaf": 95},
            {**key, "sample": "validation-1", "stage": "validation", "vmaf": 93.5},
        ],
    }


@pytest.mark.parametrize("floor,expected", [(60, 75), (100.5, 99)])
def test_pack_and_storage_curve_use_the_same_clamped_floor(measured, floor, expected):
    pack = build_preset_pack(measured, quality_floor=floor)
    assert pack["quality_floor"] == pack["slots"][1]["target_vmaf"] == expected
    assert f"floor {expected} VMAF" in pack["pareto_analysis"]["summary"]


def test_pack_rejects_nonfinite_floor(measured):
    with pytest.raises(ValueError, match="finite"):
        build_preset_pack(measured, quality_floor=float("nan"))


@pytest.mark.parametrize("goal", ["check", "fastest", "smallest"])
def test_failed_goal_cannot_be_relaxed_or_saved(measured, goal, tmp_path, monkeypatch, capsys):
    from archivebench.workspace import record_benchmark

    measured["config"].update(goal=goal, quality_floor=95)
    measured["discovery"] = {
        "winner": {**measured["validation_shortlist"][0], "effort": "balanced"}
    }
    measured["status"] = "completed"
    measured["preset_pack"] = {"quality_floor": 93}
    assert progressive.saved_floor(measured) == 95
    path = tmp_path / "results.json"
    path.write_text(json.dumps(measured))
    before = path.read_bytes()
    monkeypatch.setenv("ARCHIVEBENCH_PROFILE_PATH", str(tmp_path / "profile.json"))
    args = ["archivebench", "--json", "pack", str(path), "--quality-floor", "93"]
    monkeypatch.setattr(sys, "argv", args)
    main()
    pack = json.loads(capsys.readouterr().out)
    assert pack["quality_floor"] == 95
    assert not pack["next"]
    assert not any(s["met_tier"] for s in pack["slots"])
    library = tmp_path / "library"
    monkeypatch.setattr(sys, "argv", [*args, "--save", str(library)])
    with pytest.raises(SystemExit):
        main()
    assert not list(library.glob("*.json"))
    recorded = record_benchmark(tmp_path / "workspace", path)
    assert not recorded["saved_presets"]
    assert "fresh checks" in recorded["check"]
    with pytest.raises(ValueError, match="single.goal"):
        apply_quality_floor(tmp_path, 93, save_profile=True)
    assert path.read_bytes() == before and not (tmp_path / "profile.json").exists()


def test_goal_can_use_stricter_floor_and_save_only_when_qualified(measured, tmp_path):
    measured["config"].update(goal="fastest", quality_floor=93)
    measured["discovery"] = {
        "winner": {**measured["validation_shortlist"][0], "effort": "balanced"}
    }
    qualified = build_preset_pack(measured, quality_floor=93.5)
    saved = save_pack_to_library(qualified, tmp_path)
    assert len(saved) == 1
    assert resolve_settings(json.loads(Path(saved[0]["path"]).read_text()))["validated"]
    stricter = build_preset_pack(measured, quality_floor=94)
    with pytest.raises(ValueError, match="fresh checks"):
        save_pack_to_library(stricter, tmp_path, overwrite=True)
    assert resolve_settings(json.loads(Path(saved[0]["path"]).read_text()))["validated"]


def test_recheck_saved_floor(measured, tmp_path, monkeypatch, capsys):
    pack = build_preset_pack(measured, quality_floor=93)
    balanced = pack["slots"][1]
    assert balanced["met_tier"]
    evidence = balanced["preset"]["evidence"]
    assert evidence["validation_target"] == 93
    assert evidence["validation_vmaf"] == 93.5
    assert evidence["validation_coverage"] == evidence["validation_expected"] == 1
    assert evidence["coverage"] == evidence["expected"] == 1
    measured["preset_pack"] = {**pack, "quality_floor": 95}
    path = tmp_path / "results.json"
    path.write_text(json.dumps(measured))
    monkeypatch.setattr(sys, "argv", ["archivebench", "--json", "pack", str(path)])
    main()
    rebuilt = json.loads(capsys.readouterr().out)
    assert rebuilt["quality_floor"] == 95
    for slot in rebuilt["slots"]:
        assert not slot["met_tier"]
        assert not resolve_settings(slot["preset"])["validated"]
        assert slot["evidence_status"] == "failed"


@pytest.mark.parametrize(
    "change",
    [
        "duplicate",
        "wrong",
        "missing",
        "effort",
        "nan",
        "timeout",
        "terminal",
        "partial",
        "duplicate_tuning",
    ],
)
def test_invalid_evidence(measured, change):
    tuning, fresh = measured["trials"]
    if change == "duplicate":
        measured["trials"].append(fresh)
    elif change == "wrong":
        fresh["sample"] = "sample-1"
    elif change == "missing":
        measured["config"]["validation_samples"].append({})
    elif change == "effort":
        fresh["effort"] = "compact"
    elif change == "nan":
        fresh["vmaf"] = float("nan")
    elif change == "partial":
        measured["config"]["samples"].append({})
    elif change == "duplicate_tuning":
        measured["trials"].append(tuning)
    else:
        measured["skipped"] = [{**fresh, "terminal": change == "terminal"}]
    pack = build_preset_pack(measured)
    slot = pack["slots"][1]
    assert not slot["met_tier"]
    assert slot["evidence_status"] == ("failed" if change == "terminal" else "incomplete")
    if change in ("partial", "duplicate_tuning"):
        assert not pack["pareto_analysis"]["frontier"]


def test_prefer_passing_candidate(measured):
    tuning, fresh = measured["trials"]
    measured["trials"].extend(
        [{**tuning, "quality": 19, "bytes": 150}, {**fresh, "quality": 19, "vmaf": 96}]
    )
    measured["validation_shortlist"].append({**measured["validation_shortlist"][0], "quality": 19})
    slots = build_preset_pack(measured, quality_floor=95)["slots"]
    assert len(slots) == 4
    assert all(s["quality"] == 19 and s["met_tier"] for s in slots if s["id"] != "max_quality")


@pytest.fixture
def synthetic_thorough(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.write_bytes(b"fixture")
    config = {
        "samples": [{"path": str(source), "seconds": 5, "start": 0}],
        "depth": "thorough",
        "encoders": ["libx264"],
        "pixel_format": "source",
        "efforts": ["balanced"],
        "predict_targets": [],
    }
    for name in (
        "inventory",
        "availability",
        "detect_scoring_backends",
        "output_video",
        "collect_advisories",
    ):
        monkeypatch.setattr(progressive, name, lambda *a, **kw: {})
    for name in ("machine", "preview"):
        monkeypatch.setattr(progressive.core, name, lambda *a: "fixture")
    tool = {"sha256": "fixture", "identity_of": "program"}
    tools = {"ffmpeg": tool, "ffprobe": tool}
    monkeypatch.setattr(progressive.programs, "toolchain", lambda *a: tools)
    monkeypatch.setattr(
        progressive.core, "sample_reference_with_sha", lambda *a: ("fixture", "sha")
    )
    monkeypatch.setattr(progressive.core, "probe", lambda *a: {"format": {"duration": 30}})
    monkeypatch.setattr(
        progressive.core, "inspect_source", lambda *a: {"duration": 30, "frames": 120, "fps": "24"}
    )
    monkeypatch.setattr("archivebench.report.write_report", lambda *a: None)
    return config


@pytest.fixture
def cached_run(monkeypatch, synthetic_thorough, tmp_path):
    """Exercise real trial lookup, hashing, rescoring and checkpoints without media."""
    from contextlib import nullcontext
    from types import SimpleNamespace
    from typing import Any

    inputs: dict[str, Any] = {"fresh": 98, "encodes": [], "scores": [], "anchors": [20, 30]}
    target = dict(width=320, height=240, pix_fmt="yuv420p")
    monkeypatch.setattr(progressive, "output_video", lambda *a: target)
    monkeypatch.setattr(progressive, "anchor_qualities", lambda enc, count: inputs["anchors"])
    monkeypatch.setattr(
        progressive, "TelemetrySampler", lambda **kw: nullcontext(SimpleNamespace(summary={}))
    )
    monkeypatch.setattr(progressive.core, "validate_output", lambda *a: None)
    monkeypatch.setattr(progressive.core, "encode_args", lambda *a, **kw: a[4])
    monkeypatch.setattr(
        progressive.core, "sample_reference_with_sha", lambda path, *a: (path, path.name)
    )

    def encode(path, timeout):
        inputs["encodes"].append(path.parent.name)
        path.write_bytes(b"fixture")

    def score(ffmpeg, encoded, ref, video, pix_fmt, directory, step, *a, **kw):
        inputs["scores"].append((ref.name, encoded.parent.name, step))
        vmaf = 97 if encoded.parent.name.endswith("q20") else 70
        if ref.name.startswith("validation"):
            vmaf = inputs["fresh"]
        return dict(
            scoring_backend="libvmaf",
            vmaf=vmaf,
            vmaf_p5=vmaf,
            ssim=0.99 if kw["include_ssim"] else None,
        )

    def run(depth, *, folder="a", both=False, **kwargs):
        encoders = ["libx264", "libx265"] if both else synthetic_thorough["encoders"]
        return run_progressive(
            {**synthetic_thorough, "encoders": encoders, "depth": depth},
            tmp_path / folder,
            cache_dir=tmp_path / "cache",
            **kwargs,
        )

    monkeypatch.setattr(progressive.core, "run", encode)
    monkeypatch.setattr(progressive.core, "score", score)
    return run, inputs


def test_rec709_legacy_resume_keeps_scores_readable_and_requires_new_folder(cached_run, tmp_path):
    run, inputs = cached_run
    first = run("quick")
    path = tmp_path / "a/results.json"
    first.pop("rec709_policy", None)
    first["samples"][0]["video"].update(
        color_primaries="bt709", color_space="bt709", color_transfer="bt709"
    )
    progressive.core.save(path, first)
    before = path.read_bytes()
    inputs["encodes"].clear()
    with pytest.raises(ValueError, match="new output folder"):
        run("quick")
    assert path.read_bytes() == before
    assert not inputs["encodes"]


def test_rec709_cache_distinguishes_signal_policy_even_for_identical_reference_bytes(
    cached_run, monkeypatch
):
    run, inputs = cached_run
    run("quick")
    inputs["encodes"].clear()
    tags = dict(color_primaries="bt709", color_space="bt709", color_transfer="bt709")
    original = progressive.core.inspect_source
    output = progressive.output_video
    monkeypatch.setattr(progressive.core, "inspect_source", lambda *a: {**original(*a), **tags})
    monkeypatch.setattr(progressive, "output_video", lambda *a: {**output(*a), **tags})
    run("quick", folder="b")
    assert inputs["encodes"]
    inputs["encodes"].clear()
    run("quick", folder="b")
    run("quick", folder="c")
    assert not inputs["encodes"]


@pytest.mark.parametrize("change", ["finished", "missing", "unchanged"])
def test_resume_rechecks_displayed_checkpoint_under_writer_lock(cached_run, tmp_path, change):
    run, inputs = cached_run
    first = run("quick")
    path = tmp_path / "a/results.json"
    first["status"] = "interrupted"
    checkpoint = progressive.core.fingerprint(first)
    if change == "unchanged":
        progressive.core.save(path, first)
        assert run("quick", expected_checkpoint=checkpoint)["status"] == "completed"
        return
    if change == "missing":
        path.unlink()
    before = path.read_bytes() if path.is_file() else None
    inputs["encodes"].clear()
    with pytest.raises(ValueError, match="checkpoint changed"):
        run("quick", expected_checkpoint=checkpoint)
    assert not inputs["encodes"]
    assert (path.read_bytes() if path.is_file() else None) == before


@pytest.mark.parametrize("same_folder", [False, True])
@pytest.mark.parametrize(
    "first, second", [("standard", "quick"), ("thorough", "standard"), ("quick", "standard")]
)
def test_cache_keeps_all_encoders_comparable(cached_run, first, second, same_folder):
    run, inputs = cached_run
    run(first)
    inputs["encodes"].clear()
    inputs["scores"].clear()
    result = run(second, folder="a" if same_folder else "b", both=True)
    cadence = progressive.DEPTHS[second]["subsample"]
    if same_folder:
        cadence = min(cadence, progressive.DEPTHS[first]["subsample"])
    assert result["config"]["subsample"] == cadence
    assert {t["subsample"] for t in result["trials"] if t["stage"] == "tuning"} == {cadence}
    assert "Excluded" not in result["pareto_analysis"]["summary"]
    assert all(name.startswith("libx265") for name in inputs["encodes"])
    assert {s[-1] for s in inputs["scores"]} == {cadence}
    # Another folder can now reuse both exact scores without invoking the scorer.
    inputs["scores"].clear()
    if not same_folder:
        run(second, folder="c", both=True)
        assert inputs["scores"] == []


@pytest.mark.parametrize("fresh, status", [(98, "validated"), (70, "failed")])
@pytest.mark.parametrize("restart", ["quick", "stop", "before validation"])
def test_restart_retains_passed_and_failed_fresh_checks(
    cached_run, tmp_path, fresh, status, restart
):
    run, inputs = cached_run
    inputs["fresh"] = fresh
    # Use one checked setting. A faster untested fallback is legitimately provisional.
    inputs["anchors"] = [20]
    first = run("thorough")
    initial = []
    stopped = restart == "stop"

    def observe(event):
        nonlocal stopped
        if event.get("stage") == "initialization":
            initial.append(json.loads((tmp_path / "a/results.json").read_text()))
        if restart == "before validation" and event.get("stage") == "validation":
            stopped = True

    second = run(
        "quick" if restart == "quick" else "thorough",
        stop_requested=lambda: stopped,
        on_event=observe,
    )
    assert len(initial) == 1
    for saved in [first, *initial, second]:
        assert saved["config"]["validation_samples"] == first["config"]["validation_samples"]
        assert saved["validation_shortlist"] == first["validation_shortlist"]
        assert [t for t in saved["trials"] if t["stage"] == "validation"]
        assert {s["evidence_status"] for s in build_preset_pack(saved)["slots"]} == {status}
    assert second["status"] == ("completed" if restart == "quick" else "interrupted")


def test_a_run_saved_before_the_end_gap_keeps_its_fresh_section(cached_run, monkeypatch):
    run, _ = cached_run
    with monkeypatch.context() as before:
        before.setattr(progressive.sampling, "END_GAP_SECONDS", 0)
        old = run("thorough")["config"]["validation_samples"]
    assert run("thorough")["config"]["validation_samples"] == old


def test_tuning_cannot_reuse_a_fresh_section(cached_run, synthetic_thorough, tmp_path):
    run, _ = cached_run
    first = run("thorough")
    checkpoint = tmp_path / "a/results.json"
    before = checkpoint.read_bytes()
    synthetic_thorough["samples"].extend(first["config"]["validation_samples"])
    with pytest.raises(ValueError, match="new output folder"):
        run("quick")
    assert checkpoint.read_bytes() == before


@pytest.mark.parametrize("fresh", [70, 98])
def test_fresh_results_cannot_select_the_next_candidate(cached_run, monkeypatch, fresh):
    run, inputs = cached_run
    inputs.update(anchors=[20], fresh=fresh)
    original = progressive._measure_trial

    def fixed_timing(**args):
        trial = original(**args)
        q = trial["quality"]
        if args["stage"] == "tuning":
            trial.update(encode_seconds=q, bytes=100 * q, vmaf=97)
        return trial

    monkeypatch.setattr(progressive, "_measure_trial", fixed_timing)
    first = run("thorough")
    # A new but inferior tuning point must not get a second chance on the holdout.
    inputs["anchors"] = [20, 30]
    same = run("thorough")
    assert same["validation_shortlist"] == first["validation_shortlist"]
    assert [t["quality"] for t in same["trials"] if t["stage"] == "validation"] == [20]
    # A better tuning point can replace the choice. Preserve the old evidence.
    inputs["anchors"] = [18, 20]
    changed = run("thorough")
    current, previous = changed["validation_shortlist"]
    assert current["quality"] == 18 and previous["quality"] == 20
    assert previous["superseded"] and previous["evidence_status"] != "validated"
    assert {t["quality"] for t in changed["trials"] if t["stage"] == "validation"} == {18, 20}


def test_mismatched_fresh_reference_blocks_reuse_until_rechecked(cached_run, tmp_path):
    run, _ = cached_run
    first = run("thorough")
    marker = tmp_path / "a/validation-1/section.json"
    marker.with_name("reference.mkv").write_bytes(b"test")
    saved = marker.read_bytes()
    marker.write_text("{}")
    suspect = run("thorough")
    assert not any(s["met_tier"] for s in suspect["preset_pack"]["slots"])
    assert "incomplete" in suspect["validation_status"]
    marker.write_bytes(saved)
    rechecked = run("thorough")
    assert rechecked["validation_shortlist"] == first["validation_shortlist"]
    assert not rechecked["skipped"]


@pytest.fixture
def ranked_run(cached_run, synthetic_thorough, monkeypatch):
    """A better x265 must not prevent a requested x264 from finishing its tests."""
    run, inputs = cached_run
    original = progressive._measure_trial
    synthetic_thorough["predict_targets"] = [93]
    monkeypatch.setattr(progressive, "predict_quality", lambda *a, **kw: 26)
    scheduled = []

    def ranked(**args):
        trial = original(**args)
        scheduled.append((trial["encoder"], trial["quality"], trial["sample"]))
        q = trial["quality"]
        better = trial["encoder"] == "libx265"
        trial.update(
            encode_seconds=1 if better else 2,
            bytes={20: 200, 26: 100, 30: 75}[q] * (1 if better else 10),
            vmaf={20: 97, 26: 94, 30: 80}[q] + int(better),
        )
        return trial

    monkeypatch.setattr(progressive, "_measure_trial", ranked)
    return run, inputs, scheduled


@pytest.mark.parametrize("depth", ["standard", "thorough"])
def test_resume_with_fewer_encoders_finishes_selected_scenes(ranked_run, synthetic_thorough, depth):
    run, _, scheduled = ranked_run
    samples = synthetic_thorough["samples"]
    samples.append({**samples[0], "start": 10})
    stopped = False

    def observe(event):
        nonlocal stopped
        if event.get("stage") == "multi_scene":
            stopped = True

    first = run(depth, both=True, on_event=observe, stop_requested=lambda: stopped)
    assert first["status"] == "interrupted"
    scheduled.clear()
    resumed = run(depth)
    assert {e for e, _, _ in scheduled} == {"libx264"}
    assert ("libx264", 26, "sample-2") in scheduled
    assert all(slot["coverage"] == 2 for slot in resumed["preset_pack"]["slots"])
    assert any(t["encoder"] == "libx265" for t in resumed["trials"])


@pytest.mark.parametrize("depth", ["standard", "thorough"])
def test_resume_with_fewer_efforts_finishes_requested_checks(
    cached_run, synthetic_thorough, depth, monkeypatch
):
    run, inputs = cached_run
    inputs["anchors"] = [20]
    samples = synthetic_thorough["samples"]
    samples.append({**samples[0], "start": 10})
    synthetic_thorough["efforts"] = ["fast", "balanced"]
    original = progressive._measure_trial
    stopped = False

    def measure(**kwargs):
        trial = original(**kwargs)
        fast = trial["effort"] == "fast"
        trial.update(encode_seconds=1 if fast else 2, bytes=100 if fast else 200, vmaf=97)
        return trial

    def observe(event):
        nonlocal stopped
        if event.get("stage") == "multi_scene":
            stopped = True

    monkeypatch.setattr(progressive, "_measure_trial", measure)
    first = run(depth, on_event=observe, stop_requested=lambda: stopped)
    assert {t["effort"] for t in first["trials"]} == {"fast", "balanced"}
    synthetic_thorough["efforts"] = ["balanced"]
    resumed = run(depth)
    later = [t for t in resumed["trials"] if t["sample"] != "sample-1"]
    assert {t["effort"] for t in later} == {"balanced"}
    assert all(s["effort"] == "balanced" for s in resumed["preset_pack"]["slots"])
    assert any(t["effort"] == "fast" for t in resumed["trials"])
    if depth == "thorough":
        assert any(t["sample"] == "validation-1" for t in later)
        assert resumed["preset_pack"]["slots"][1]["evidence_status"] == "validated"


@pytest.mark.parametrize("depth", ["standard", "thorough"])
def test_upgrade_with_fewer_encoders_rescores_active_finalist(ranked_run, monkeypatch, depth):
    run, _, scheduled = ranked_run
    run("quick", both=True)
    scheduled.clear()
    monkeypatch.setattr(progressive, "predict_quality", lambda *a, **kw: None)
    result = run(depth)
    assert {e for e, _, _ in scheduled} == {"libx264"}
    assert ("libx264", 26, "sample-1") in scheduled
    balanced = result["preset_pack"]["slots"][1]
    assert (balanced["encoder"], balanced["quality"]) == ("libx264", 26)
    if depth == "thorough":
        assert balanced["evidence_status"] == "validated"


@pytest.mark.parametrize("restart", ["scout", "quick", "standard", "budget", "stop", "timeout"])
def test_partial_upgrade_retains_matched_scores_at_any_depth(ranked_run, monkeypatch, restart):
    from types import SimpleNamespace

    run, inputs, _ = ranked_run
    run("quick")
    after_pass = restart in ("stop", "timeout")
    inputs["anchors"] = [20, 30] if after_pass else [30, 20]
    elapsed = 0
    start = progressive.time.monotonic()
    monkeypatch.setattr(progressive, "time", SimpleNamespace(monotonic=lambda: start + elapsed))
    stopped = False
    reference = progressive.core.sample_reference_with_sha

    def prepare(path, *args):
        if path.name == "validation-1" and restart == "timeout":
            raise subprocess.TimeoutExpired("validation", 0)
        return reference(path, *args)

    monkeypatch.setattr(progressive.core, "sample_reference_with_sha", prepare)

    def observe(event):
        nonlocal elapsed, stopped
        if event["type"] == "trial":
            # Past the tuning allowance but still inside the fresh-check reserve.
            elapsed = 2000
            stopped = not after_pass and restart != "budget"
        if event.get("stage") == "validation" and restart == "stop":
            stopped = True

    partial = run("thorough", on_event=observe, stop_requested=lambda: stopped)
    if restart in ("budget", "timeout"):
        assert partial["status"] == "budget_exhausted"
        assert not partial["validation_shortlist"]
    else:
        assert partial["status"] == "interrupted"
        if restart != "stop":
            partial = run(restart, stop_requested=lambda: True)
    assert not partial["config"].get("validation_samples")
    assert "Upgrade incomplete" in partial["pareto_analysis"]["summary"]
    balanced = partial["preset_pack"]["slots"][1]
    assert balanced["quality"] == 26 and not balanced["met_tier"]


@pytest.mark.parametrize("first_mode, second_mode", [("auto", "vmaf"), ("vmaf", "auto")])
def test_dropped_encoder_does_not_choose_the_scoring_group(
    cached_run, synthetic_thorough, monkeypatch, tmp_path, first_mode, second_mode
):
    from archivebench.optimization import analyze

    run, inputs = cached_run
    score = progressive.core.score

    def simulate(*args, **kwargs):
        result = score(*args, **kwargs)
        if kwargs["scoring_backend"] == "auto":
            result["scoring_backend"] = "libvmaf_cuda"
        return result

    monkeypatch.setattr(
        progressive,
        "detect_scoring_backends",
        lambda ffmpeg: {"libvmaf_cuda": True, "cuda_hwaccel": True},
    )
    monkeypatch.setattr(progressive.core, "score", simulate)
    monkeypatch.setattr(progressive, "predict_quality", lambda *args, **kwargs: 25)
    synthetic_thorough.update(scoring=first_mode, predict_targets=[93])
    run("quick")
    synthetic_thorough.update(scoring=second_mode, encoders=["libx265"], predict_targets=[])
    result = run("quick")
    assert len(result["trials"]) == 5
    assert len(inputs["encodes"]) == 5
    assert result["preset_pack"]["slots"][1]["encoder"] == "libx265"
    notes = analyze(result)["scoring_notes"]
    backend = "libvmaf_cuda" if second_mode == "auto" else "libvmaf"
    assert f"backend {backend}." in next(iter(notes.values()))
    monkeypatch.setattr(progressive.core, "reference_sha", lambda *_: "sample-1")
    for quality in (22, 20):
        refined = refine_progressive(
            tmp_path / "a",
            variant_id=result["config"]["variants"][0]["id"],
            encoder="libx265",
            quality=quality,
            cache_dir=tmp_path / "cache",
        )
        assert refined["added"][0]["scoring_backend"] == backend
        assert refined["preset_pack"]["slots"][1]["encoder"] == "libx265"


@pytest.mark.parametrize("expired", [False, True])
def test_preparation_timeout_retains_checkpoint_for_resume(
    cached_run, monkeypatch, tmp_path, expired
):
    from types import SimpleNamespace

    run, _ = cached_run
    start = progressive.time.monotonic()
    elapsed = 0
    original = progressive.core.sample_reference_with_sha

    def timeout(*args):
        nonlocal elapsed
        elapsed = 3600 if expired else 0
        raise subprocess.TimeoutExpired("preparation", 0)

    monkeypatch.setattr(progressive, "time", SimpleNamespace(monotonic=lambda: start + elapsed))
    monkeypatch.setattr(progressive.core, "sample_reference_with_sha", timeout)
    with pytest.raises(subprocess.TimeoutExpired):
        run("quick")
    root = tmp_path / "a"
    saved = json.loads((root / "results.json").read_bytes())
    status = "budget_exhausted" if expired else "failed"
    assert saved["status"] == json.loads((root / "progress.json").read_bytes())["status"] == status
    monkeypatch.setattr(progressive.core, "sample_reference_with_sha", original)
    resumed = run("quick", expected_checkpoint=progressive.core.fingerprint(saved))
    assert resumed["status"] == "completed"


@pytest.mark.parametrize("source", ["cpu cache", "cuda fallback"])
def test_auto_uses_one_scorer_across_encoders(cached_run, synthetic_thorough, monkeypatch, source):
    run, inputs = cached_run
    monkeypatch.setattr(
        progressive,
        "detect_scoring_backends",
        lambda ffmpeg: {"libvmaf_cuda": True, "cuda_hwaccel": True},
    )
    score = progressive.core.score

    def simulate(*args, **kwargs):
        result = score(*args, **kwargs)
        if kwargs["scoring_backend"] == "auto" and (
            source == "cpu cache" or len(inputs["scores"]) == 1
        ):
            result["scoring_backend"] = "libvmaf_cuda"
        return result

    monkeypatch.setattr(progressive.core, "score", simulate)
    if source == "cpu cache":
        synthetic_thorough["scoring"] = "vmaf"
        run("quick")
        synthetic_thorough["scoring"] = "auto"
    mixed = run("quick", folder="b", both=True)
    assert len(mixed["trials"]) == 4
    assert len(inputs["encodes"]) == 4
    assert len({t["scoring_backend"] for t in mixed["trials"]}) == 1
    assert "Excluded" not in mixed["pareto_analysis"]["summary"]


def test_incomplete_cached_score_can_be_rebuilt(cached_run, tmp_path):
    run, _ = cached_run
    run("quick")
    for path in (tmp_path / "cache").glob("*/*.json"):
        item = json.loads(path.read_text())
        del item["vmaf"]
        path.write_text(json.dumps(item))
    result = run("quick", folder="b")
    assert sorted(t["vmaf"] for t in result["trials"]) == [70, 97]


def test_an_unproven_launcher_shares_no_scores_between_runs(cached_run, monkeypatch):
    run, inputs = cached_run
    proven = {"sha256": "fixture", "identity_of": "program"}
    tools = {"ffmpeg": {"sha256": "shim", "identity_of": "launcher"}, "ffprobe": proven}
    monkeypatch.setattr(progressive.programs, "toolchain", lambda *a: tools)
    run("quick")
    first = list(inputs["encodes"])
    run("quick")
    assert inputs["encodes"] == first  # One run still reuses its own work.
    result = run("quick", folder="b")
    assert inputs["encodes"] == first * 2
    assert {t["cache_hit"] for t in result["trials"]} == {"miss"}


@pytest.mark.parametrize("changed", ["source", "tools", "machine"])
def test_refinement_checks_run_identity_before_adding_trials(
    cached_run, synthetic_thorough, monkeypatch, tmp_path, changed
):
    run, inputs = cached_run
    run("quick")
    folder = tmp_path / "a"
    snapshot = (folder / "results.json").read_bytes()
    monkeypatch.setattr(progressive.core, "reference_sha", lambda *_: "sample-1")
    if changed == "source":
        Path(synthetic_thorough["samples"][0]["path"]).write_bytes(b"changed")
    else:
        owner = (
            (progressive.programs, "toolchain")
            if changed == "tools"
            else (progressive.core, "machine")
        )
        monkeypatch.setattr(*owner, lambda *a: "changed")
    inputs["encodes"].clear()
    with pytest.raises(ValueError, match="new output folder"):
        refine_progressive(
            folder, variant_id="legacy", encoder="libx264", quality=24, cache_dir=tmp_path / "cache"
        )
    assert not inputs["encodes"]
    assert (folder / "results.json").read_bytes() == snapshot


@pytest.mark.parametrize(
    "error", [KeyboardInterrupt, RuntimeError, KeyError, TypeError, ZeroDivisionError]
)
def test_interrupted_run_preserves_last_checkpoint_and_identity(
    tmp_path, synthetic_thorough, error
):
    folder = tmp_path / "interrupted"
    path = folder / "results.json"

    def stop(event):
        if event.get("stage") == "preparation":
            raise error("Stopped during preparation")

    with pytest.raises(error, match="Stopped during preparation"):
        run_progressive(synthetic_thorough, folder, on_event=stop)
    status = "interrupted" if error is KeyboardInterrupt else "failed"
    checkpoint = path.read_bytes()
    assert json.loads(checkpoint)["status"] == status
    assert json.loads((folder / "progress.json").read_bytes())["status"] == status
    Path(synthetic_thorough["samples"][0]["path"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="Source footage changed"):
        run_progressive(synthetic_thorough, folder)
    assert path.read_bytes() == checkpoint


def test_upgrade_keeps_prior_formats_without_scheduling_unrequested_lanes(
    tmp_path, synthetic_thorough, monkeypatch
):
    from archivebench.formats import VARIANT_PRESETS, output_video

    match, converted, unsupported = VARIANT_PRESETS[:3]
    cfg = synthetic_thorough
    output = tmp_path / "mixed"
    video = dict(duration=30, frames=120, fps="24", width=320, height=240, pix_fmt="yuv420p")
    monkeypatch.setattr(progressive.core, "inspect_source", lambda *a: video)
    monkeypatch.setattr(progressive, "output_video", output_video)
    monkeypatch.setattr(
        progressive,
        "availability",
        lambda *a, **kw: {
            "checks": [dict(variant=unsupported["id"], encoder="libx264", status="unsupported")]
        },
    )
    calls = []

    def measure(result, sample_id, variant, target, encoder, quality, subsample, **kw):
        calls.append(variant["id"])
        trial = dict(
            variant=variant["id"],
            sample=sample_id,
            stage=kw["stage"],
            encoder=encoder,
            quality=quality,
            resolution=variant["resolution"],
            pixel_format=target["pix_fmt"],
            width=320,
            height=240,
            subsample=subsample,
            vmaf=95,
            bytes=100,
            encode_seconds=2,
        )
        result["trials"] = [
            t
            for t in result["trials"]
            if (t["variant"], t["sample"], t["quality"]) != (variant["id"], sample_id, quality)
        ]
        result["trials"].append(trial)
        return trial

    monkeypatch.setattr(progressive, "_measure_trial", measure)
    run_progressive({**cfg, "depth": "scout", "variants": [converted, unsupported]}, output)
    assert set(calls) == {converted["id"]}
    calls.clear()
    result = run_progressive({**cfg, "depth": "quick", "variants": [match]}, output)
    assert set(calls) == {match["id"]}
    assert result["config"]["active_variant_ids"] == [match["id"]]
    assert {v["id"] for v in result["config"]["variants"]} == {v["id"] for v in VARIANT_PRESETS[:3]}
    assert set(result["preset_pack"]["variants"]) == {converted["id"], match["id"]}
    assert any(s.get("variant") == unsupported["id"] for s in result["skipped"])
    assert result["pareto_analysis"]["reason"] == "Mixed formats."
    before = (output / "results.json").read_bytes()
    for change in ({"pixel_format": "source"}, {"resolution": "1080p"}):
        with pytest.raises(ValueError, match="new output folder"):
            run_progressive(
                {**cfg, "depth": "quick", "variants": [{**converted, **change}]}, output
            )
    assert (output / "results.json").read_bytes() == before
    calls.clear()
    result = run_progressive({**cfg, "variants": [match]}, output)
    assert set(calls) == {match["id"]}
    assert {c["variant"] for c in result["validation_shortlist"]} == {match["id"]}
    assert all(not slot["met_tier"] for slot in result["preset_pack"]["variants"][converted["id"]])


def test_cli_next_depth_preserves_lanes_and_explicit_choices(tmp_path, monkeypatch, capsys):
    clip = tmp_path / "source with spaces.mp4"
    clip.touch()
    output = tmp_path / "output folder"
    monkeypatch.setattr(
        progressive,
        "suggest_scenes",
        lambda *a, **kw: [dict(path=str(clip), label="sample", start=0, seconds=2)],
    )
    plans = []
    monkeypatch.setattr(
        progressive, "run_progressive", lambda config, out: plans.append(config) or {}
    )
    args = [
        "archivebench",
        "--json",
        "bench",
        str(clip),
        "--output",
        str(output),
        "--depth=scout",
        "--lane",
        "420-10-original",
        "--lane=420-8-1080p",
        "--encoder",
        "libx264",
        "--encoder",
        "libx265",
        "--effort",
        "balanced",
        "--scoring",
        "vmaf",
        "--scenes",
        "2",
        "--sample-seconds",
        "2",
        "--budget",
        "5",
    ]
    monkeypatch.setattr(sys, "argv", args)
    main()
    next_args = shlex.split(json.loads(capsys.readouterr().out)["next"][-1])
    assert next_args[next_args.index("--output") + 1] == str(output.resolve())
    assert str(clip) in next_args
    assert next_args[next_args.index("--scenes") + 1] == "2"
    assert float(next_args[next_args.index("--sample-seconds") + 1]) == 2
    monkeypatch.setattr(sys, "argv", next_args)
    main()
    assert plans[1] == {**plans[0], "depth": "quick"}


def test_thorough_resume_rechecks_each_target(tmp_path, monkeypatch, synthetic_thorough):
    config = synthetic_thorough
    attempts = []
    reads = []
    digest = progressive.core.digest

    def track_read(path):
        if path.name == "reference.mkv":
            reads.append(path.parent.name)
        return digest(path)

    def prepare(directory, source, start, video, ffmpeg, timeout):
        fmt = dict(index=0, width=32, height=32, pix_fmt="yuv420p")
        return sample_reference_with_sha(
            directory, source, start, {**video, **fmt}, ffmpeg, timeout
        )

    def encode_reference(args, _timeout):
        assert Path(args[-1]).name == "reference.partial.mkv"
        Path(args[-1]).write_bytes(b"fixture")

    monkeypatch.setattr(progressive.core, "run", encode_reference)
    monkeypatch.setattr("archivebench.scoring.x264_lossless_pix_fmts", lambda _: set())
    monkeypatch.setattr(progressive.core, "digest", track_read)
    monkeypatch.setattr(progressive.core, "sample_reference_with_sha", prepare)

    def measure(result, stage, sample_id, variant, encoder, quality, **kw):
        if stage == "validation":
            attempts.append(quality)
            if len(attempts) > 1:
                raise subprocess.TimeoutExpired("score", 1)
        trial = {
            "variant": variant["id"],
            "encoder": encoder,
            "quality": quality,
            "stage": stage,
            "sample": sample_id,
            "vmaf": 97 if stage == "tuning" else 93.5,
            "bytes": quality,
            "encode_seconds": quality,
        }
        if trial not in result["trials"]:
            result["trials"].append(trial)
        return trial

    monkeypatch.setattr(progressive, "_measure_trial", measure)
    output = tmp_path / "output"
    first = run_progressive(config, output, cache_dir=tmp_path)
    assert len(attempts) == 1
    assert first["validation_shortlist"][0]["target_statuses"] == {
        "96.0": "failed",
        "93.0": "validated",
        "90.0": "validated",
        "88.0": "validated",
    }
    resumed = run_progressive(config, output, cache_dir=tmp_path)
    assert len(attempts) == 2
    assert resumed["validation_shortlist"][0]["evidence_status"] == "incomplete"
    assert not any(s["met_tier"] for s in resumed["preset_pack"]["slots"])
    assert reads == ["sample-1", "validation-1"] * 2
    attempts.clear()
    recovered = run_progressive(config, output, cache_dir=tmp_path)
    assert recovered["validation_shortlist"] == first["validation_shortlist"]
    assert not any(f.get("stage") == "validation" for f in recovered["skipped"])
    assert reads == ["sample-1", "validation-1"] * 3
    reference = output / "sample-1" / "reference.mkv"
    reference.write_bytes(b"changed")
    with pytest.raises(ValueError, match="Cached reference"):
        run_progressive(config, output, cache_dir=tmp_path)


@pytest.mark.parametrize(
    "fresh, verdict", [(95, "validated"), (92, "failed"), (None, "incomplete")]
)
def test_single_goal_cli_freezes_and_checks_coverage(
    tmp_path, synthetic_thorough, monkeypatch, capsys, fresh, verdict
):
    from archivebench.presets import starter_paths

    cfg = synthetic_thorough
    clip = cfg["samples"][0]["path"]
    output = tmp_path / "decision"
    preset = starter_paths()[0]
    starting_q = json.loads(preset.read_text())["settings"]["quality"]
    calls = []

    def measure(result, stage, sample_id, variant, encoder, quality, **kw):
        calls.append((stage, quality))
        if stage == "validation" and fresh is None:
            raise subprocess.TimeoutExpired("score", 1)
        trial = {
            "variant": variant["id"],
            "sample": sample_id,
            "stage": stage,
            "quality": quality,
            "encoder": encoder,
            "effort": kw["effort"],
            "subsample": kw["subsample"],
            "bytes": 100 - quality,
            "encode_seconds": 1,
            "vmaf": fresh if stage == "validation" else 92 if quality == starting_q else 95,
        }
        if trial not in result["trials"]:
            result["trials"].append(trial)
        return trial

    monkeypatch.setattr(progressive, "_measure_trial", measure)
    monkeypatch.setattr(
        progressive,
        "suggest_scenes",
        lambda *a, **kw: [{**cfg["samples"][0], "label": "Scene one"}],
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "archivebench",
            "--json",
            "bench",
            clip,
            "--preset",
            str(preset),
            "--floor",
            "93.5",
            "--budget",
            "2",
            "--output",
            str(output),
            "--scenes",
            "1",
        ],
    )
    main()
    summary = json.loads(capsys.readouterr().out)
    assert calls == [
        ("tuning", starting_q),
        ("tuning", starting_q - 1),
        ("validation", starting_q - 1),
    ]
    decision = summary["discovery"]
    assert decision["preset_misses"] == ["sample-1"] and decision["proposed_change"]
    assert decision["alternative"]["bytes_delta"] == -1
    assert decision["frozen"] and decision["status"] == verdict
    assert bool(summary["next"]) == (verdict == "validated")
    (slot,) = summary["preset_pack"]["slots"]
    assert slot["target_vmaf"] == 93.5 and slot["evidence_status"] == verdict
    timing = summary["session_timing"]
    assert (
        timing["first_score_seconds"]
        <= timing["first_provisional_seconds"]
        <= timing["pack_seconds"]
    )
    assert (timing["qualified_seconds"] is not None) == (verdict == "validated")
    assert "report" in timing["phase_seconds"]
    assert 0 < timing["validation_reserve_seconds"] < 120
    stored = json.loads((output / "results.json").read_text())
    with pytest.raises(ValueError, match="changed search"):
        run_progressive({**stored["config"], "quality_floor": 90}, output)
    main()
    again = json.loads(capsys.readouterr().out)
    assert again["discovery"]["status"] == verdict
    assert all(q == starting_q - 1 for _, q in calls[2:])
    assert calls[-1] == ("validation", starting_q - 1)


@pytest.mark.parametrize(
    "change", [{"subsample": 4}, {"resolution": "720p"}, {"pixel_format": "yuv420p"}]
)
def test_sparse_or_wrong_output_never_qualifies(measured, change):
    measured["config"]["variants"] = [
        {"id": "legacy", "label": "Original", "pixel_format": "source", "resolution": "original"}
    ]
    for sample in measured["samples"]:
        sample["video"] = {"pix_fmt": "yuv422p10le", "width": 1920, "height": 1080}
    for trial in measured["trials"]:
        trial.update(pixel_format="yuv422p10le", width=1920, height=1080)
    assert build_preset_pack(measured)["slots"][1]["met_tier"]
    measured["trials"][1].update(change)
    assert not any(s["met_tier"] for s in build_preset_pack(measured)["slots"])


def test_goal_requires_fresh_room_before_any_trial(synthetic_thorough, tmp_path, monkeypatch):
    from archivebench.discovery import configure

    cfg = synthetic_thorough
    cfg["samples"][0]["seconds"] = 11
    configure(cfg, goal="smallest", floor=93)
    monkeypatch.setattr(
        progressive, "_measure_trial", lambda **kw: pytest.fail("Unexpected encode")
    )
    with pytest.raises(ValueError, match="shorter tuning"):
        run_progressive(cfg, tmp_path / "too-short")


def test_bayesian_cli_seeds_from_tuning_only_and_freezes_before_validation(
    tmp_path, synthetic_thorough, monkeypatch, capsys
):
    from archivebench import evidence
    from archivebench.formats import output_video
    from archivebench.report import public_result

    monkeypatch.setenv("ARCHIVEBENCH_PROFILE_PATH", str(tmp_path / "test-profile" / "eye.json"))
    cfg = synthetic_thorough
    source = cfg["samples"][0]
    video = dict(
        codec_name="h264",
        width=320,
        height=240,
        pix_fmt="yuv420p",
        fps="24",
        frames=120,
        duration=30,
        tags={"model": "Test camera"},
    )
    monkeypatch.setattr(progressive, "output_video", output_video)
    monkeypatch.setattr(progressive.core, "inspect_source", lambda *a: video)
    monkeypatch.setattr(
        progressive, "suggest_scenes", lambda *a, **kw: [{**source, "label": "Sample"}]
    )
    previous = tmp_path / "private-prior"
    previous.mkdir()
    trial = dict(
        sample="sample-1",
        stage="tuning",
        encoder="libx264",
        effort="balanced",
        variant="prior",
        subsample=1,
        bytes=1000,
        encode_seconds=1,
        pixel_format="yuv420p",
        width=320,
        height=240,
    )
    prior: dict = dict(
        strategy="progressive",
        environment="fixture",
        tools=dict.fromkeys(("ffmpeg", "ffprobe"), {"sha256": "fixture"}),
        skipped=[],
        config=dict(
            samples=[{"path": "secret-source"}],
            variants=[{"id": "prior", "pixel_format": "source"}],
        ),
        samples=[{"id": "sample-1", "video": video, "seconds": 5}],
        trials=[
            {**trial, "quality": 20, "vmaf": 97},
            {**trial, "quality": 28, "vmaf": 89},
            {**trial, "quality": 21, "vmaf": 99, "stage": "validation", "bytes": 1},
            {**trial, "quality": 22, "vmaf": 99, "subsample": 4, "bytes": 1},
        ],
        discovery={"winner": {"quality": 21, "status": "validated"}},
    )
    old = previous / "results.json"
    old.write_text(json.dumps(prior))
    calls = []

    def measure(result, stage, sample_id, variant, encoder, quality, **kw):
        calls.append((stage, quality))
        if stage == "validation":
            assert result["discovery"]["frozen"]
            assert quality == result["discovery"]["winner"]["quality"]
        current = {
            **trial,
            "variant": variant["id"],
            "stage": stage,
            "sample": sample_id,
            "quality": quality,
            "vmaf": 92.999 if stage == "validation" else 96,
        }
        if current not in result["trials"]:
            result["trials"].append(current)
        return current

    monkeypatch.setattr(progressive, "_measure_trial", measure)
    output = tmp_path / "new"
    args = [
        "bench",
        source["path"],
        "--goal",
        "fastest",
        "--search",
        "bayesian",
        "--encoder",
        "libx264",
        "--effort",
        "balanced",
        "--min-improvement-pct",
        "10",
        "--prior-run",
        str(previous),
        "--output",
        str(output),
        "--scenes",
        "1",
    ]
    monkeypatch.setattr(sys, "argv", ["archivebench", "--json", *args])
    main()
    summary = json.loads(capsys.readouterr().out)
    discovery = summary["discovery"]
    assert calls[0] == ("tuning", 24)  # New floor crosses the prior tuning curve here.
    assert discovery["attempts"][0]["reason"] == "prior tuning"
    assert discovery["attempts"][2]["prediction"]["feasibility"] > 0
    assert discovery["status"] == "failed" and discovery["frozen"] and not summary["next"]
    assert summary["session_timing"]["validation_reserve_seconds"] > 0
    stored = json.loads((output / "results.json").read_text())
    public = json.dumps(public_result(stored))
    assert "private-prior" not in public and "secret-source" not in public
    assert set(stored["config"]["prior_seed"]) == {"encoder", "effort", "quality", "scope"}
    # An explicit history import keeps the actual failed check. A model prediction
    # must never appear as an additional measurement or a quality approval.
    assert not evidence.index_path().exists()
    evidence.import_evidence("Synthetic", [output])
    [document] = evidence.list_documents("Synthetic")["documents"]
    record = evidence.inspect_document("Synthetic", document["document"])
    observed = record["observations"]
    assert len(observed) == len(stored["trials"])
    assert {item["kind"] for item in observed} == {"measured"}
    [checked] = [o["facts"] for o in observed if o["facts"]["stage"] == "validation"]
    assert next(v["value"] for v in checked["values"] if v["name"] == "vmaf") == 92.999
    assert "private-prior" not in json.dumps(record)
    calls.clear()
    monkeypatch.setattr(sys, "argv", ["archivebench", *args])
    main()
    text = capsys.readouterr().out
    assert "Bayesian search" in text and "below minimum improvement" in text and "%/s" in text
    assert calls == [("tuning", 24), ("validation", 24)]
    original = stored["config"]
    for change in (
        {"min_improvement_pct": 5},
        {"max_gib_hour": 1},
        {"prior_seed": None},
        {"search": None, "min_improvement_pct": None, "prior_seed": None},
    ):
        with pytest.raises(ValueError, match="changed search"):
            run_progressive({**original, **change}, output)
    for i, change in enumerate(
        [
            {"tools": {"ffmpeg": {"sha256": "changed"}}},
            {"environment": "changed"},
            {"config": {**prior["config"], "purpose": "edit"}},
            {
                "config": {
                    **prior["config"],
                    "variants": [{"id": "prior", "pixel_format": "yuv420p"}],
                }
            },
            {"samples": [{"id": "sample-1", "video": {**video, "fps": "30"}, "seconds": 5}]},
        ]
    ):
        old.write_text(json.dumps({**prior, **change}))
        suggestion = progressive.prior_suggestion(old, original)
        with pytest.raises(ValueError, match="Incompatible --prior-run"):
            run_progressive({**original, "prior_seed": suggestion}, tmp_path / f"mismatch-{i}")
    old.write_text(json.dumps({**prior, "trials": prior["trials"][2:]}))
    with pytest.raises(ValueError, match="No complete"):
        progressive.prior_suggestion(old, original)


@pytest.mark.parametrize(
    "upgrade", ["one scene", "two scenes", "stop and resume", "stop thorough and resume"]
)
def test_standard_keeps_a_quick_prediction_near_the_target(
    synthetic_thorough, tmp_path, monkeypatch, upgrade
):
    cfg = synthetic_thorough
    cfg.update(depth="quick", encoders=["libx265"], predict_targets=[93])
    calls = []

    def measure(result, stage, sample_id, variant, encoder, quality, subsample, **kw):
        calls.append((quality, sample_id, subsample))
        scores = {20: 96.47, 26: 93.24, 30: 89}
        trials = result["trials"]
        trials[:] = [t for t in trials if (t["sample"], t["quality"]) != (sample_id, quality)]
        trial = {
            "variant": variant["id"],
            "sample": sample_id,
            "stage": stage,
            "quality": quality,
            "encoder": encoder,
            "subsample": subsample,
            "scoring_backend": "libvmaf",
            "vmaf": scores[quality],
            "bytes": {20: 200, 26: 100, 30: 75}[quality],
            "encode_seconds": 1,
        }
        trials.append(trial)
        return trial

    monkeypatch.setattr(progressive, "_measure_trial", measure)
    monkeypatch.setattr(progressive, "predict_quality", lambda *a, **kw: 26)
    output = tmp_path / "upgrade"
    quick = run_progressive(cfg, output)
    assert quick["preset_pack"]["slots"][1]["quality"] == 26
    assert (26, "sample-1", 4) in calls
    # The old score is close enough for the predictor to decline another guess.
    monkeypatch.setattr(progressive, "predict_quality", lambda *a, **kw: None)
    thorough = upgrade == "stop thorough and resume"
    step = 1 if thorough else 2
    standard = {**cfg, "depth": "thorough" if thorough else "standard"}
    if upgrade == "two scenes":
        standard["samples"] = [*cfg["samples"], {**cfg["samples"][0], "start": 10}]
    if upgrade.startswith("stop"):
        partial = run_progressive(
            standard, output, stop_requested=lambda: any(s == step for _, _, s in calls)
        )
        assert partial["status"] == "interrupted"
        balanced = partial["preset_pack"]["slots"][1]
        assert balanced["quality"] == 26 and balanced["evidence_status"] != "validated"
        assert "every 4 frames" in partial["pareto_analysis"]["summary"]
    finished = run_progressive(standard, output)
    assert finished["status"] == "completed"
    assert calls.count((26, "sample-1", step)) == 1
    if upgrade == "two scenes":
        assert calls.count((26, "sample-2", 2)) == 1
    balanced = finished["preset_pack"]["slots"][1]
    assert balanced["quality"] == 26 and balanced["coverage"] == len(standard["samples"])
    frequency = "every frame" if thorough else "every 2 frames"
    assert frequency in finished["pareto_analysis"]["summary"]
    if thorough:
        assert balanced["evidence_status"] == "validated"


def test_thorough_rescores_previous_prediction_before_fresh_check(
    synthetic_thorough, tmp_path, monkeypatch
):
    cfg = synthetic_thorough
    cfg.update(depth="standard", predict_targets=[93])
    calls = []

    def measure(result, stage, sample_id, variant, encoder, quality, subsample, **kw):
        calls.append((stage, quality, subsample))
        trials = result["trials"]
        trials[:] = [t for t in trials if (t["sample"], t["quality"]) != (sample_id, quality)]
        trial = {
            "variant": variant["id"],
            "sample": sample_id,
            "stage": stage,
            "quality": quality,
            "encoder": encoder,
            "subsample": subsample,
            "vmaf": 93.2 if quality == 27 else 89,
            "bytes": 100 - quality,
            "encode_seconds": 1,
        }
        trials.append(trial)
        return trial

    monkeypatch.setattr(progressive, "_measure_trial", measure)
    monkeypatch.setattr(progressive, "predict_quality", lambda *a, **kw: 27)
    output = tmp_path / "upgrade"
    run_progressive(cfg, output)
    assert ("tuning", 27, 2) in calls
    monkeypatch.setattr(progressive, "predict_quality", lambda *a, **kw: None)
    result = run_progressive({**cfg, "depth": "thorough"}, output)
    assert calls.index(("tuning", 27, 1)) < calls.index(("validation", 27, 1))
    assert result["preset_pack"]["slots"][1]["evidence_status"] == "validated"
