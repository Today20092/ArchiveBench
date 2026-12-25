"""Fast native quality-scoring backends, curve fitting, and Pareto knee analysis."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import statistics
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any

LOSSLESS_X264_PIX_FMTS = frozenset(
    {
        "yuv420p",
        "yuv420p10le",
        "yuv422p",
        "yuv422p10le",
        "yuv444p",
        "yuv444p10le",
    }
)

_BACKEND_CACHE: dict[tuple[str, int], dict[str, Any]] = {}
_X264_FMT_CACHE: dict[tuple[str, int], frozenset[str]] = {}


def _exe_cache_key(executable: str) -> tuple[str, int] | None:
    located = shutil.which(str(executable))
    if not located:
        return None
    resolved = Path(located).resolve()
    try:
        mtime = resolved.stat().st_mtime_ns
    except OSError:
        return None
    return (str(resolved), mtime)


def optimal_vmaf_threads(cpu_count: int | None = None) -> int:
    """Return a non-oversubscribed thread count for CPU libvmaf scoring."""
    cpus = cpu_count if cpu_count is not None else (os.cpu_count() or 1)
    if cpus <= 8:
        return max(1, cpus)
    return min(12, max(8, cpus // 2))


def detect_scoring_backends(ffmpeg: str = "ffmpeg") -> dict[str, Any]:
    """Detect available FFmpeg scoring filters and CUDA hardware decode without failing."""
    key = _exe_cache_key(ffmpeg)
    if key is not None and key in _BACKEND_CACHE:
        return dict(_BACKEND_CACHE[key])

    filters_out = ""
    hwaccels_out = ""
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-filters"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        filters_out = proc.stdout + "\n" + proc.stderr
    except OSError, subprocess.TimeoutExpired:
        filters_out = ""

    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-hwaccels"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        hwaccels_out = proc.stdout + "\n" + proc.stderr
    except OSError, subprocess.TimeoutExpired:
        hwaccels_out = ""

    info = {
        "libvmaf": bool(re.search(r"\blibvmaf\b", filters_out)),
        "libvmaf_cuda": bool(re.search(r"\blibvmaf_cuda\b", filters_out)),
        "xpsnr": bool(re.search(r"\bxpsnr\b", filters_out)),
        "cuda_hwaccel": bool(re.search(r"(?m)^\s*cuda\s*$", hwaccels_out)),
        "recommended_threads": optimal_vmaf_threads(),
    }
    if key is not None:
        _BACKEND_CACHE[key] = info
    return dict(info)


def x264_lossless_pix_fmts(ffmpeg: str = "ffmpeg") -> frozenset[str]:
    """Return pixel formats explicitly supported by this FFmpeg build's libx264 encoder."""
    key = _exe_cache_key(ffmpeg)
    if key is not None and key in _X264_FMT_CACHE:
        return _X264_FMT_CACHE[key]

    fmts: set[str] = set()
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-h", "encoder=libx264"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        text = proc.stdout + "\n" + proc.stderr
        match = re.search(r"Supported pixel formats:\s*(.+)", text)
        if match:
            fmts.update(
                token for token in match.group(1).split() if token in LOSSLESS_X264_PIX_FMTS
            )
    except OSError, subprocess.TimeoutExpired:
        pass

    result = frozenset(fmts)
    if key is not None:
        _X264_FMT_CACHE[key] = result
    return result


def _parse_xpsnr_metric(raw: str) -> float:
    return 99.99 if raw.lower() == "inf" else float(raw)


def score_xpsnr(
    ffmpeg: str,
    encoded: Path,
    reference: Path,
    video: dict[str, Any],
    pixel_format: str,
    directory: Path,
    subsample: int,
    timeout: float,
    ffprobe: str = "ffprobe",
) -> dict[str, Any]:
    """Compute Fraunhofer HHI XPSNR via native FFmpeg for fast pre-screening."""
    from .core import capture, primary, probe, scale_filter

    fps = Fraction(video["fps"])
    select = f"select='not(mod(n,{subsample}))'," if subsample > 1 else ""
    pts = (
        f"{select}settb=AVTB,setpts=N*{fps.denominator}/({fps.numerator}*TB),format={pixel_format}"
    )
    encoded_info = primary(probe(encoded, ffprobe))
    upscale = scale_filter(encoded_info, video)
    distorted = (upscale + "," if upscale else "") + pts
    metric_filter = f"[0:v]{distorted}[d];[1:v]{pts}[r];[d][r]xpsnr[x]"

    process = capture(
        [
            ffmpeg,
            "-v",
            "info",
            "-xerror",
            "-nostdin",
            "-i",
            str(encoded),
            "-i",
            str(reference),
            "-filter_complex",
            metric_filter,
            "-map",
            "[x]",
            "-f",
            "null",
            os.devnull,
        ],
        requested=timeout,
        cwd=directory,
    )
    (directory / "xpsnr.log").write_text(process.stderr, encoding="utf-8")
    if process.returncode:
        raise RuntimeError("XPSNR scoring failed: " + process.stderr[-2000:])

    match = re.search(
        r"XPSNR\s+y:\s*([0-9.]+|inf)\s+u:\s*([0-9.]+|inf)\s+v:\s*([0-9.]+|inf)"
        r"(?:\s*\(minimum:\s*([0-9.]+|inf)\))?",
        process.stderr,
        re.IGNORECASE,
    )
    if not match:
        raise RuntimeError("XPSNR summary line missing from FFmpeg output")
    y_val = _parse_xpsnr_metric(match.group(1))
    u_val = _parse_xpsnr_metric(match.group(2))
    v_val = _parse_xpsnr_metric(match.group(3))
    min_val = _parse_xpsnr_metric(match.group(4)) if match.group(4) else min(y_val, u_val, v_val)
    return {
        "xpsnr_y": round(y_val, 4),
        "xpsnr_u": round(u_val, 4),
        "xpsnr_v": round(v_val, 4),
        "xpsnr_min": round(min_val, 4),
        "scoring_backend": "xpsnr",
        "subsample": subsample,
    }


def score_vmaf_cuda(
    ffmpeg: str,
    encoded: Path,
    reference: Path,
    video: dict[str, Any],
    pixel_format: str,
    directory: Path,
    subsample: int,
    timeout: float,
    ffprobe: str = "ffprobe",
) -> dict[str, Any]:
    """Attempt GPU-accelerated libvmaf_cuda scoring; raises RuntimeError when unavailable."""
    from .core import capture, primary, probe, scale_filter

    fps = Fraction(video["fps"])
    pts = f"settb=AVTB,setpts=N*{fps.denominator}/({fps.numerator}*TB),format={pixel_format}"
    model = "vmaf_4k_v0.6.1" if video["width"] >= 3840 else "vmaf_v0.6.1"
    metric_path = directory / "vmaf.json"
    encoded_info = primary(probe(encoded, ffprobe))
    upscale = scale_filter(encoded_info, video)
    distorted = (upscale + "," if upscale else "") + pts + ",hwupload_cuda"
    ref_chain = pts + ",hwupload_cuda"
    vmaf_opts = f"libvmaf_cuda=model=version={model}:log_fmt=json:log_path=vmaf.json:n_subsample={subsample}"
    metric_filter = f"[0:v]{distorted}[d];[1:v]{ref_chain}[r];[d][r]{vmaf_opts}[v]"

    process = capture(
        [
            ffmpeg,
            "-v",
            "info",
            "-xerror",
            "-nostdin",
            "-hwaccel",
            "cuda",
            "-i",
            str(encoded),
            "-i",
            str(reference),
            "-filter_complex",
            metric_filter,
            "-map",
            "[v]",
            "-f",
            "null",
            os.devnull,
        ],
        requested=timeout,
        cwd=directory,
    )
    (directory / "scoring-cuda.log").write_text(process.stderr, encoding="utf-8")
    if process.returncode:
        raise RuntimeError("libvmaf_cuda scoring failed: " + process.stderr[-2000:])
    data = json.loads(metric_path.read_text(encoding="utf-8"))
    if len(data["frames"]) != math.ceil(video["frames"] / subsample):
        raise ValueError("CUDA scoring frame count mismatch")
    scores = sorted(frame["metrics"]["vmaf"] for frame in data["frames"])
    return {
        "vmaf": data["pooled_metrics"]["vmaf"]["mean"],
        "vmaf_p5": scores[max(0, int(len(scores) * 0.05) - 1)],
        "ssim": None,
        "scoring_backend": "libvmaf_cuda",
        "vmaf_frames": [
            {
                "frame_index": frame["frameNum"],
                "seconds": float(Fraction(frame["frameNum"], 1) / fps),
                "vmaf": frame["metrics"]["vmaf"],
            }
            for frame in data["frames"]
        ],
    }


def _pchip_slopes(xs: list[float], ys: list[float]) -> list[float]:
    """Compute Fritsch-Carlson monotonic cubic Hermite slopes."""
    n = len(xs)
    h = [xs[i + 1] - xs[i] for i in range(n - 1)]
    delta = [(ys[i + 1] - ys[i]) / h[i] for i in range(n - 1)]
    d = [0.0] * n

    for i in range(1, n - 1):
        if delta[i - 1] == 0.0 or delta[i] == 0.0 or (delta[i - 1] > 0) != (delta[i] > 0):
            d[i] = 0.0
        else:
            w1 = 2.0 * h[i] + h[i - 1]
            w2 = h[i] + 2.0 * h[i - 1]
            d[i] = (w1 + w2) / (w1 / delta[i - 1] + w2 / delta[i])

    # Endpoints using non-centered three-point shape-preserving formula.
    def _endpoint(h0: float, h1: float, del0: float, del1: float) -> float:
        slope = ((2.0 * h0 + h1) * del0 - h0 * del1) / (h0 + h1)
        if (slope > 0) != (del0 > 0):
            return 0.0
        if (del0 > 0) != (del1 > 0) and abs(slope) > abs(3.0 * del0):
            return 3.0 * del0
        return slope

    d[0] = _endpoint(h[0], h[1], delta[0], delta[1])
    d[-1] = _endpoint(h[-1], h[-2], delta[-1], delta[-2])
    return d


def _hermite_eval(
    x: float, x0: float, x1: float, y0: float, y1: float, m0: float, m1: float
) -> float:
    h = x1 - x0
    t = (x - x0) / h
    t2 = t * t
    t3 = t2 * t
    h00 = 2.0 * t3 - 3.0 * t2 + 1.0
    h10 = t3 - 2.0 * t2 + t
    h01 = -2.0 * t3 + 3.0 * t2
    h11 = t3 - t2
    return h00 * y0 + h10 * h * m0 + h01 * y1 + h11 * h * m1


def predict_quality_curve(
    points: list[tuple[int, float]],
    target_vmaf: float,
    low: int,
    high: int,
    *,
    inverted: bool = False,
) -> int | None:
    """Predict next integer quality control using PCHIP (3+ pts), linear (2 pts), or logit extrapolation.

    Never fabricates metrics; returns None if already satisfied, duplicate, or insufficient data.
    """
    if len(points) < 2:
        return None
    buckets: dict[int, list[float]] = {}
    for quality, vmaf in points:
        if math.isfinite(vmaf):
            buckets.setdefault(int(quality), []).append(float(vmaf))
    if len(buckets) < 2:
        return None
    ordered = sorted((q, statistics.mean(vs)) for q, vs in buckets.items())
    measured_qs = {q for q, _ in ordered}

    closest_q, closest_v = min(ordered, key=lambda item: abs(item[1] - target_vmaf))
    if abs(closest_v - target_vmaf) <= 0.5:
        return None

    # 1. Bracketing segment spanning target_vmaf.
    brackets: list[tuple[int, int, float, int, float]] = []
    for idx, ((q1, v1), (q2, v2)) in enumerate(zip(ordered, ordered[1:])):
        if min(v1, v2) <= target_vmaf <= max(v1, v2) and (q2 - q1) > 1:
            brackets.append((idx, q1, v1, q2, v2))

    raw: float | None = None
    active_bracket: tuple[int, int] | None = None
    if brackets:
        idx, q1, v1, q2, v2 = min(brackets, key=lambda b: (b[3] - b[1], abs(b[4] - b[2])))
        active_bracket = (q1, q2)
        if len(ordered) >= 3 and v2 != v1:
            xs = [float(q) for q, _ in ordered]
            ys = [v for _, v in ordered]
            slopes = _pchip_slopes(xs, ys)
            lo_x, hi_x = float(q1), float(q2)
            y_lo = ys[idx]
            increasing = ys[idx + 1] > y_lo
            for _ in range(24):
                mid = (lo_x + hi_x) / 2.0
                val = _hermite_eval(
                    mid, xs[idx], xs[idx + 1], ys[idx], ys[idx + 1], slopes[idx], slopes[idx + 1]
                )
                if (val < target_vmaf) == increasing:
                    lo_x = mid
                else:
                    hi_x = mid
            raw = (lo_x + hi_x) / 2.0
        elif v2 == v1:
            raw = (q1 + q2) / 2.0
        else:
            raw = q1 + (target_vmaf - v1) * (q2 - q1) / (v2 - v1)
    else:
        # 2. Clamped extrapolation (logit-VMAF above 92 to respect the VMAF=100 asymptote).
        if all(target_vmaf > v for _, v in ordered):
            if inverted:
                (q1, v1), (q2, v2) = ordered[-2], ordered[-1]
                anchor_q, anchor_v = ordered[-1]
            else:
                (q1, v1), (q2, v2) = ordered[0], ordered[1]
                anchor_q, anchor_v = ordered[0]
        else:
            if inverted:
                (q1, v1), (q2, v2) = ordered[0], ordered[1]
                anchor_q, anchor_v = ordered[0]
            else:
                (q1, v1), (q2, v2) = ordered[-2], ordered[-1]
                anchor_q, anchor_v = ordered[-1]

        expected_positive = inverted
        max_v = max(v for _, v in ordered)
        if target_vmaf > max_v and max_v >= 92.0 and v1 != v2:
            # Transform into asymptotic headroom space: log(100 - VMAF).
            t_target = math.log(max(0.25, 100.0 - target_vmaf))
            t1 = math.log(max(0.25, 100.0 - v1))
            t2 = math.log(max(0.25, 100.0 - v2))
            t_anchor = math.log(max(0.25, 100.0 - anchor_v))
            if t2 != t1:
                slope = (q2 - q1) / (t2 - t1)
                expected_t_positive = not inverted
                if (slope > 0) == expected_t_positive:
                    delta = (t_target - t_anchor) * slope
                else:
                    delta = 4.0 if (target_vmaf > anchor_v) == inverted else -4.0
            else:
                delta = 4.0 if (target_vmaf > anchor_v) == inverted else -4.0
        elif v2 != v1:
            slope = (q2 - q1) / (v2 - v1)
            if (slope > 0) == expected_positive:
                delta = (target_vmaf - anchor_v) * slope
            else:
                delta = 4.0 if (target_vmaf > anchor_v) == inverted else -4.0
        else:
            delta = 4.0 if (target_vmaf > anchor_v) == inverted else -4.0
        delta = max(-10.0, min(10.0, delta))
        raw = anchor_q + delta

    candidate = max(low, min(high, round(raw)))
    if candidate not in measured_qs:
        return candidate

    if active_bracket is not None:
        q1, q2 = active_bracket
        inner = [q for q in range(q1 + 1, q2) if q not in measured_qs]
        if inner:
            return min(inner, key=lambda q: abs(q - raw))
        return None

    if abs(closest_v - target_vmaf) <= 1.5:
        return None
    direction = 1 if ((target_vmaf > closest_v) == inverted) else -1
    for step_size in range(1, 3):
        neighbor = candidate + direction * step_size
        if low <= neighbor <= high and neighbor not in measured_qs:
            return neighbor
    return None


def analyze_pareto_frontier(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Identify the Pareto frontier and diminishing-returns (Kneedle) knee across measured rows."""
    valid = [
        r
        for r in rows
        if r.get("vmaf") is not None and math.isfinite(float(r["vmaf"])) and r.get("bytes", 0) > 0
    ]
    if not valid:
        return {"frontier": [], "knee": None, "summary": "No scored trials available yet."}

    # Sort by increasing bytes, descending VMAF.
    ordered = sorted(valid, key=lambda r: (float(r["bytes"]), -float(r["vmaf"])))
    frontier: list[dict[str, Any]] = []
    best_vmaf = -math.inf
    for row in ordered:
        v = float(row["vmaf"])
        if v > best_vmaf + 1e-6:
            frontier.append(row)
            best_vmaf = v

    enriched: list[dict[str, Any]] = []
    min_b = float(frontier[0]["bytes"])
    max_b = float(frontier[-1]["bytes"])
    min_v = float(frontier[0]["vmaf"])
    max_v = float(frontier[-1]["vmaf"])
    span_b = max(1.0, max_b - min_b)
    span_v = max(1e-6, max_v - min_v)

    best_idx = 0
    best_dist = -math.inf
    for idx, row in enumerate(frontier):
        nb = (float(row["bytes"]) - min_b) / span_b
        nv = (float(row["vmaf"]) - min_v) / span_v
        # Perpendicular signed distance above the chord (0,0) -> (1,1).
        chord_dist = (nv - nb) / math.sqrt(2.0)
        if idx > 0:
            prev = frontier[idx - 1]
            delta_vmaf = round(float(row["vmaf"]) - float(prev["vmaf"]), 2)
            delta_size_pct = round(
                (float(row["bytes"]) - float(prev["bytes"]))
                / max(1.0, float(prev["bytes"]))
                * 100.0,
                1,
            )
            eff = round(delta_vmaf / (delta_size_pct / 10.0), 2) if delta_size_pct > 0 else None
        else:
            delta_vmaf = None
            delta_size_pct = None
            eff = None
        entry = {
            "variant": row.get("variant"),
            "encoder": row["encoder"],
            "effort": row.get("effort", "balanced"),
            "quality": int(row["quality"]),
            "vmaf": round(float(row["vmaf"]), 2),
            "bytes": int(row["bytes"]),
            "encode_seconds": round(float(row.get("encode_seconds", 0.0)), 3),
            "chord_distance": round(chord_dist, 4),
            "delta_vmaf": delta_vmaf,
            "delta_size_pct": delta_size_pct,
            "vmaf_per_10pct_size": eff,
        }
        enriched.append(entry)
        if len(frontier) >= 3 and 0 < idx < len(frontier) - 1 and chord_dist > best_dist:
            best_dist = chord_dist
            best_idx = idx

    if len(frontier) < 3:
        best_idx = len(frontier) // 2 if len(frontier) == 2 else 0
    knee = enriched[best_idx]

    if best_idx + 1 < len(enriched):
        nxt = enriched[best_idx + 1]
        dv = nxt["vmaf"] - knee["vmaf"]
        ds = round((nxt["bytes"] - knee["bytes"]) / max(1, knee["bytes"]) * 100.0, 1)
        summary = (
            f"Sweet spot: {knee['encoder']} q{knee['quality']} "
            f"(VMAF {knee['vmaf']:.2f}). Stepping up to {nxt['encoder']} q{nxt['quality']} "
            f"adds {dv:+.2f} VMAF for {ds:+.0f}% file size."
        )
    else:
        summary = f"Sweet spot: {knee['encoder']} q{knee['quality']} (VMAF {knee['vmaf']:.2f})."

    return {"frontier": enriched, "knee": knee, "summary": summary}
