from __future__ import annotations

import shutil
import subprocess

import pytest

from archivebench.core import inspect_source, sample_reference
from archivebench.scoring import (
    analyze_pareto_frontier,
    detect_scoring_backends,
    optimal_vmaf_threads,
    predict_quality_curve,
    score_xpsnr,
)


def test_optimal_vmaf_threads_caps_oversubscription():
    assert optimal_vmaf_threads(1) == 1
    assert optimal_vmaf_threads(4) == 4
    assert optimal_vmaf_threads(8) == 8
    assert optimal_vmaf_threads(16) == 8
    assert optimal_vmaf_threads(32) == 12
    assert optimal_vmaf_threads(64) == 12


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_detect_scoring_backends_reports_capabilities():
    info = detect_scoring_backends("ffmpeg")
    assert info["libvmaf"] is True
    assert isinstance(info["libvmaf_cuda"], bool)
    assert isinstance(info["xpsnr"], bool)
    assert isinstance(info["cuda_hwaccel"], bool)
    assert info["recommended_threads"] >= 1


def test_predict_quality_curve_linear_pchip_logit_and_inverted():
    # 2-point linear interpolation remains exact.
    assert predict_quality_curve([(20, 97.0), (30, 87.0)], 92.0, 12, 40) == 25
    # 3+ point monotonic PCHIP solves curved bracket cleanly without overshoot.
    pts = [(18, 97.2), (24, 94.0), (30, 86.5), (36, 76.0)]
    pred = predict_quality_curve(pts, 90.0, 12, 40)
    assert pred is not None and 24 < pred < 30
    # High-VMAF logit extrapolation stays bounded and moves toward lower CRF.
    extrap = predict_quality_curve([(24, 94.0), (28, 92.2)], 97.5, 12, 40)
    assert extrap is not None and 14 <= extrap < 24
    # Inverted VideoToolbox control scale increases quality with higher q.
    assert predict_quality_curve([(50, 85.0), (70, 95.0)], 90.0, 20, 95, inverted=True) == 60
    # Insufficient or duplicate close points return None.
    assert predict_quality_curve([(24, 92.0)], 95.0, 12, 40) is None
    assert predict_quality_curve([(20, 97.0), (25, 92.8)], 93.0, 12, 40) is None


def test_analyze_pareto_frontier_identifies_knee_and_marginals():
    rows = [
        {
            "variant": "m",
            "encoder": "a",
            "effort": "balanced",
            "quality": 38,
            "vmaf": 82.0,
            "bytes": 1000,
            "encode_seconds": 2.0,
        },
        {
            "variant": "m",
            "encoder": "a",
            "effort": "balanced",
            "quality": 32,
            "vmaf": 92.0,
            "bytes": 2000,
            "encode_seconds": 2.1,
        },
        {
            "variant": "m",
            "encoder": "a",
            "effort": "balanced",
            "quality": 26,
            "vmaf": 95.0,
            "bytes": 4000,
            "encode_seconds": 2.2,
        },
        {
            "variant": "m",
            "encoder": "a",
            "effort": "balanced",
            "quality": 20,
            "vmaf": 96.5,
            "bytes": 9000,
            "encode_seconds": 2.5,
        },
        # Dominated point (worse VMAF, larger bytes than q32).
        {
            "variant": "m",
            "encoder": "b",
            "effort": "balanced",
            "quality": 28,
            "vmaf": 90.0,
            "bytes": 2600,
            "encode_seconds": 3.0,
        },
    ]
    analysis = analyze_pareto_frontier(rows)
    assert len(analysis["frontier"]) == 4
    assert analysis["knee"]["quality"] == 32
    assert analysis["frontier"][1]["delta_vmaf"] == 10.0
    assert analysis["frontier"][1]["delta_size_pct"] == 100.0
    assert "Measured tuning storage bend" in analysis["summary"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_score_xpsnr_on_synthetic_clip(tmp_path):
    if not detect_scoring_backends("ffmpeg")["xpsnr"]:
        pytest.skip("FFmpeg build lacks xpsnr filter")
    src = tmp_path / "src.mkv"
    enc = tmp_path / "enc.mkv"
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
            "1.0",
            "-c:v",
            "ffv1",
            "-level",
            "3",
            "-pix_fmt",
            "yuv420p",
            str(src),
        ],
        check=True,
    )
    video = inspect_source(src, 0.0, 1.0, "ffprobe")
    ref = sample_reference(tmp_path / "ref", src, 0.0, video, "ffmpeg", 30)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(ref), "-c:v", "libx264", "-crf", "26", str(enc)],
        check=True,
    )
    res = score_xpsnr("ffmpeg", enc, ref, video, "yuv420p", tmp_path, 2, 30, "ffprobe")
    assert res["scoring_backend"] == "xpsnr"
    assert res["xpsnr_y"] > 20.0
    assert res["xpsnr_min"] > 15.0
