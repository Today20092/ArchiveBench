"""Unified progressive benchmark engine, measurement cache, scene hints, and Preset Packs."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import time
from collections.abc import Callable
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any

from . import core, programs, sampling
from .advisories import clip_summary, collect_advisories
from .archive import candidates, safe
from .budget import deadline
from .discovery import anchor_qualities, describe_choice, search, validate_limits, validate_search
from .encoders import EFFORTS, SPECS, available_efforts, is_hardware_encoder, options
from .formats import VARIANT_PRESETS, format_variants, output_video
from .hardware import availability, inventory, probe_encode
from .hardware_limits import check_capability
from .locks import locked
from .optimization import (
    matched_scoring,
    nondominated,
    requested_setting,
    storage_summary,
    vmaf_backend,
)
from .presets import make_preset, resolve_settings
from .scoring import (
    detect_scoring_backends,
    optimal_vmaf_threads,
    predict_quality_curve,
    score_xpsnr,
)
from .telemetry import TelemetrySampler, aggregate_telemetry
from .validation import validation_sections

DEPTHS: dict[str, dict[str, Any]] = {
    "scout": {
        "label": "Scout",
        "budget_minutes": 3.0,
        "subsample": 4,
        "include_ssim": False,
        "count_frames": False,
        "efforts": ["balanced"],
        "anchors_per_encoder": 2,
        "predict_targets": [],
        "max_scenes": 1,
        "validate_holdouts": False,
        "default_sample_seconds": 5.0,
    },
    "quick": {
        "label": "Quick",
        "budget_minutes": 10.0,
        "subsample": 4,
        "include_ssim": False,
        "count_frames": False,
        "efforts": ["balanced"],
        "anchors_per_encoder": 2,
        "predict_targets": [88.0, 93.0, 96.0],
        "max_scenes": 1,
        "validate_holdouts": False,
        "default_sample_seconds": 5.0,
    },
    "standard": {
        "label": "Standard",
        "budget_minutes": 20.0,
        "subsample": 2,
        "include_ssim": True,
        "count_frames": False,
        "efforts": ["fast", "balanced", "compact"],
        "anchors_per_encoder": 2,
        "predict_targets": [88.0, 93.0, 96.0],
        "max_scenes": 3,
        "validate_holdouts": False,
        "default_sample_seconds": 6.0,
    },
    "thorough": {
        "label": "Thorough",
        "budget_minutes": 45.0,
        "subsample": 1,
        "include_ssim": True,
        "count_frames": True,
        "efforts": ["fast", "balanced", "compact"],
        "anchors_per_encoder": 2,
        "predict_targets": [88.0, 93.0, 96.0],
        "max_scenes": 3,
        "validate_holdouts": True,
        "default_sample_seconds": 6.0,
    },
}

DEPTH_ORDER = ("scout", "quick", "standard", "thorough")

PREFERRED_ENCODER_ORDER = (
    "hevc_nvenc",
    "av1_nvenc",
    "h264_nvenc",
    "hevc_qsv",
    "av1_qsv",
    "h264_qsv",
    "hevc_amf",
    "av1_amf",
    "h264_amf",
    "hevc_videotoolbox",
    "h264_videotoolbox",
    "hevc_vaapi",
    "av1_vaapi",
    "h264_vaapi",
    "vp9_qsv",
    "vp9_vaapi",
    "libx265",
    "libsvtav1",
    "libx264",
    "libvpx-vp9",
    "libaom-av1",
    "librav1e",
)

PACK_SLOTS: tuple[dict[str, Any], ...] = (
    {
        "id": "max_quality",
        "label": "Quality priority",
        "description": "Smallest measured encode reaching VMAF 96 or higher.",
        "target_vmaf": 96.0,
    },
    {
        "id": "balanced",
        "label": "Balanced everyday",
        "description": "Best size-to-speed balance at VMAF 93 or higher.",
        "target_vmaf": 93.0,
    },
    {
        "id": "smallest",
        "label": "Smallest storage",
        "description": "Lowest measured video size at VMAF 88 or higher.",
        "target_vmaf": 88.0,
    },
    {
        "id": "fastest",
        "label": "Fastest encode",
        "description": "Fastest measured encoder reaching VMAF 90 or higher.",
        "target_vmaf": 90.0,
    },
)

FAST_CHUNK = 1024 * 1024


def default_progressive_encoders(
    hardware: dict[str, Any],
    clips: list[dict[str, Any]],
    lanes: list[dict[str, Any]],
    *,
    limit: int = 4,
) -> list[str]:
    """Pick a fast, hardware-first default encoder set (no slow research codecs or OS stubs)."""
    configured = list(hardware.get("configured", []))
    hw_preferred = (
        "hevc_nvenc",
        "av1_nvenc",
        "hevc_qsv",
        "hevc_amf",
        "hevc_videotoolbox",
        "hevc_vaapi",
    )
    cpu_preferred = ("libx265", "libsvtav1", "libx264")
    candidates_list = [e for e in (*hw_preferred, *cpu_preferred) if e in configured]
    chosen: list[str] = []
    for encoder in candidates_list:
        supported_somewhere = False
        for lane in lanes:
            for clip in clips:
                pix_fmt = (
                    clip.get("pix_fmt", "yuv420p")
                    if lane["pixel_format"] == "source"
                    else lane["pixel_format"]
                )
                cap = check_capability(hardware, encoder, pix_fmt)
                if cap["status"] in ("verified", "candidate"):
                    supported_somewhere = True
                    break
            if supported_somewhere:
                break
        if supported_somewhere:
            chosen.append(encoder)
        if len(chosen) >= limit:
            break
    if not chosen:
        chosen = [e for e in cpu_preferred if e in configured][:limit]
    return chosen


def _encoder_sort_key(name: str) -> tuple[int, int, str]:
    hw = 0 if is_hardware_encoder(name) else 1
    try:
        rank = PREFERRED_ENCODER_ORDER.index(name)
    except ValueError:
        rank = len(PREFERRED_ENCODER_ORDER)
    return (hw, rank, name)


def fast_source_fingerprint(path: Path) -> str:
    """Fast content hash over file size plus first, middle, and last 1 MiB (mtime-independent)."""
    resolved = path.resolve()
    size = resolved.stat().st_size
    hasher = hashlib.sha256()
    hasher.update(f"archivebench-fast-v1:{size}:".encode())
    with resolved.open("rb") as stream:
        if size <= FAST_CHUNK * 3:
            while block := stream.read(FAST_CHUNK):
                hasher.update(block)
        else:
            hasher.update(stream.read(FAST_CHUNK))
            stream.seek(max(0, size // 2 - FAST_CHUNK // 2))
            hasher.update(stream.read(FAST_CHUNK))
            stream.seek(max(0, size - FAST_CHUNK))
            hasher.update(stream.read(FAST_CHUNK))
    return hasher.hexdigest()


def predict_quality(
    points: list[tuple[int, float]],
    target_vmaf: float,
    low: int,
    high: int,
    *,
    inverted: bool = False,
) -> int | None:
    """Curve-fit next integer quality control toward target_vmaf from measured (quality, vmaf) pairs.

    Uses linear interpolation on 2 points, Fritsch-Carlson monotonic PCHIP on 3+ points, and
    asymptotic logit-VMAF extrapolation above VMAF 92. Never fabricates metrics.
    """
    return predict_quality_curve(points, target_vmaf, low, high, inverted=inverted)


def _default_cache_dir(cache_dir: Path | None = None) -> Path:
    if cache_dir is not None:
        return cache_dir
    override = os.environ.get("ARCHIVEBENCH_CACHE_DIR")
    if override:
        return Path(override)
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".cache"))
    return base / "ArchiveBench" / "measurements"


def _cache_base_key(
    *,
    ref_sha: str,
    target: dict[str, Any],
    encoder: str,
    effort: str,
    quality: int,
    tools: dict[str, Any],
    environment: dict[str, Any],
) -> str:
    controls = options(encoder, quality, target["pix_fmt"], effort=effort)
    # A bit-identical reference does not prove that a past encode used the
    # current signaling policy. Retain the original cache key for other inputs.
    color = {"rec709_policy": core.REC709_POLICY} if core.declares_rec709(target) else {}
    return core.fingerprint(
        {
            "protocol": 1,
            **color,
            "reference_sha": ref_sha,
            "target": {
                "pix_fmt": target["pix_fmt"],
                "width": target["width"],
                "height": target["height"],
            },
            "encoder": encoder,
            "effort": effort,
            "quality": quality,
            "controls": controls,
            "tools": tools,
            "environment": environment,
        }
    )


def _lookup_cache(
    cache_dir: Path,
    base_key: str,
    subsample: int,
    include_ssim: bool,
) -> dict[str, Any] | None:
    """Prefer exact scores. Other scoring passes can supply the encoded file only."""
    bucket = cache_dir / base_key[:2]
    if not bucket.is_dir():
        return None
    matches: list[tuple[int, int, dict[str, Any]]] = []
    for path in bucket.glob(f"{base_key}-s*-m*.json"):
        match = re.fullmatch(re.escape(base_key) + r"-s(\d+)-m([01])\.json", path.name)
        if not match:
            continue
        cached_sub = int(match.group(1))
        cached_ssim = bool(int(match.group(2)))
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            if (
                isinstance(entry, dict)
                and entry.get("base_key") == base_key
                and entry.get("subsample") == cached_sub
                and entry.get("include_ssim") is cached_ssim
                and isinstance(entry.get("output"), str)
                and entry.get("output")
                and type(entry.get("bytes")) is int
                and entry["bytes"] > 0
                and type(entry.get("encode_seconds")) in (int, float)
                and 0 < entry["encode_seconds"] < math.inf
            ):
                exact = cached_sub == subsample and (cached_ssim or not include_ssim)
                matches.append((int(not exact), cached_sub, entry))
        except OSError, ValueError, KeyError, TypeError:
            continue
    for _, _, entry in sorted(matches, key=lambda item: item[:2]):
        encoded = Path(entry["output"])
        try:
            if (
                encoded.is_file()
                and encoded.stat().st_size == entry["bytes"]
                and core.digest(encoded) == entry.get("sha256")
            ):
                return entry
        except OSError, ValueError:
            continue
    return None


def _write_cache(
    cache_dir: Path,
    base_key: str,
    subsample: int,
    include_ssim: bool,
    entry: dict[str, Any],
) -> None:
    try:
        bucket = cache_dir / base_key[:2]
        bucket.mkdir(parents=True, exist_ok=True)
        dest = bucket / f"{base_key}-s{subsample}-m{int(include_ssim)}.json"
        payload = {
            **entry,
            "base_key": base_key,
            "subsample": subsample,
            "include_ssim": include_ssim,
        }
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=bucket, delete=False
        ) as stream:
            tmp = Path(stream.name)
            json.dump(payload, stream, allow_nan=False)
        try:
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
    except OSError:
        pass


def _expand_sources(paths: list[Path]) -> list[Path]:
    expanded: list[Path] = []
    for raw in paths:
        path = safe(Path(raw))
        if path.is_dir():
            expanded.extend(candidates(path))
        elif path.is_file():
            expanded.append(path)
        else:
            raise ValueError(f"Source path not found: {raw}")
    unique = list(dict.fromkeys(expanded))
    if not unique:
        raise ValueError("No eligible video clips found")
    return unique


def _candidate_lanes(clips: list[dict[str, Any]]) -> list[dict[str, Any]]:
    has_422 = any(clip["is_422"] for clip in clips)
    lanes: list[dict[str, Any]] = []
    for preset in VARIANT_PRESETS:
        lane: dict[str, Any] = dict(preset)
        lane["recommended_opt_in"] = False
        lane["note"] = ""
        if lane["id"] == "match-source":
            lane["note"] = "Preserves each clip's native chroma, bit depth, and resolution."
        elif lane["id"] == "420-10-original" and has_422:
            lane["recommended_opt_in"] = True
            lane["note"] = (
                "Explicit opt-in: 4:2:2 camera footage sidelines most GPU encoders and SVT-AV1. "
                "Converting to 10-bit 4:2:0 unlocks hardware acceleration; ArchiveBench never converts silently."
            )
        elif lane["id"] == "420-10-original":
            lane["note"] = "10-bit 4:2:0 at original resolution."
        elif lane["id"] == "420-10-1080p":
            lane["note"] = "10-bit 4:2:0 capped at 1080p (never upscales)."
        elif lane["id"] == "420-8-1080p":
            lane["note"] = "8-bit 4:2:0 capped at 1080p for smallest legacy files."
        lanes.append(lane)
    return lanes


def hardware_matrix(
    paths: list[Path],
    *,
    refresh: bool = False,
    probe: bool = False,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
) -> dict[str, Any]:
    """Build a Hardware x Format compatibility matrix without silently converting footage."""
    sources = _expand_sources(paths)
    hardware = inventory(ffmpeg, ffprobe)
    clips: list[dict[str, Any]] = []
    raw_videos: dict[str, dict[str, Any]] = {}
    for src in sources:
        info = core.probe(src, ffprobe)
        video = core.primary(info)
        clips.append(clip_summary(src, video, info))
        raw_videos[str(src)] = video

    lanes = _candidate_lanes(clips)
    encoders = sorted(hardware["configured"], key=_encoder_sort_key)
    probe_end = time.monotonic() + 30.0
    cells: list[dict[str, Any]] = []
    for lane in lanes:
        for encoder in encoders:
            statuses: list[str] = []
            reasons: list[str] = []
            target_formats: list[str] = []
            for clip in clips:
                video = raw_videos[clip["path"]]
                try:
                    target = output_video(video, {**lane, "encoder": encoder})
                    target_formats.append(target["pix_fmt"])
                    cap = check_capability(hardware, encoder, target["pix_fmt"])
                    status = cap["status"]
                    reason = cap["reason"]
                    if probe and status != "unsupported" and time.monotonic() < probe_end:
                        result = probe_encode(
                            hardware,
                            encoder,
                            SPECS[encoder][1],
                            target,
                            refresh=refresh,
                        )
                        status = result["status"]
                        reason = result.get("reason", reason)
                    statuses.append(status)
                    reasons.append(reason)
                except ValueError as error:
                    statuses.append("unsupported")
                    reasons.append(str(error))
            if all(s == "verified" for s in statuses):
                overall = "verified"
            elif any(s == "unsupported" for s in statuses):
                overall = "unsupported"
            elif all(s == "candidate" for s in statuses):
                overall = "candidate"
            else:
                overall = "unknown"
            cells.append(
                {
                    "lane": lane["id"],
                    "encoder": encoder,
                    "codec": SPECS[encoder][0],
                    "hardware": is_hardware_encoder(encoder),
                    "efforts": available_efforts(encoder),
                    "target_formats": sorted(set(target_formats)),
                    "status": overall,
                    "reason": reasons[0] if reasons else "",
                }
            )
    advisories = collect_advisories(clips=clips, encoders=encoders)
    return {
        "clips": clips,
        "has_422": any(clip["is_422"] for clip in clips),
        "hardware": {
            "platform": hardware["platform"],
            "cpu": hardware["cpu"],
            "logical_cpus": hardware["logical_cpus"],
            "gpu_names": list(dict.fromkeys(d["name"] for d in hardware["devices"])),
            "configured": encoders,
            "libvmaf": hardware["libvmaf"],
        },
        "lanes": lanes,
        "encoders": [
            {
                "encoder": e,
                "codec": SPECS[e][0],
                "hardware": is_hardware_encoder(e),
                "efforts": available_efforts(e),
                "default_quality": SPECS[e][1],
                "range": [SPECS[e][2], SPECS[e][3]],
            }
            for e in encoders
        ],
        "default_encoders": default_progressive_encoders(
            hardware, clips, [lane for lane in lanes if lane["id"] == "match-source"]
        ),
        "cells": cells,
        "advisories": advisories,
        "note": (
            "Match source preserves exact chroma and bit depth. "
            "Hardware support is inferred from driver/FFmpeg tables unless probed."
        ),
    }


def _thumbnail_data_url(ffmpeg: str, path: Path, start: float) -> str:
    try:
        with tempfile.TemporaryDirectory(prefix="archivebench-thumb-") as scratch:
            out = Path(scratch) / "thumb.jpg"
            core.run(
                [
                    ffmpeg,
                    "-v",
                    "error",
                    "-nostdin",
                    "-y",
                    "-ss",
                    f"{start:.3f}",
                    "-i",
                    str(path),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=320:-2",
                    "-q:v",
                    "5",
                    str(out),
                ],
                timeout=10,
            )
            if out.is_file():
                return "data:image/jpeg;base64," + base64.b64encode(out.read_bytes()).decode()
    except OSError, RuntimeError, subprocess.TimeoutExpired:
        pass
    return ""


def _pick_starts_from_packets(
    ffprobe: str, path: Path, starts: list[float], seconds: float, demanding_first: bool
) -> list[dict[str, Any]]:
    from .sampling import rank_windows

    volumes = dict.fromkeys(starts, 0)
    try:
        raw = core.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-read_intervals",
                ",".join(f"{s}%{s + seconds}" for s in starts),
                "-show_entries",
                "packet=pts_time,size",
                "-of",
                "csv=p=0",
                str(path),
            ],
            timeout=10,
        )
        # Keyframe seeks may emit the same packets across adjacent intervals.
        for line in set(raw.splitlines()):
            try:
                stamp, size, *_ = line.split(",")
                pts = float(stamp)
                packet_bytes = int(size)
            except ValueError:
                continue
            for start in starts:
                if start <= pts < start + seconds:
                    volumes[start] += packet_bytes
                    break
        if all(volumes.values()):
            return rank_windows(
                {s: {"packet_bytes": n} for s, n in volumes.items()}, demanding_first
            )
    except OSError, RuntimeError, subprocess.TimeoutExpired:
        pass
    return [
        {
            "start": s,
            "role": "representative",
            "reason": "Even spacing, no usable image or packet observations",
            "selection_method": "spacing",
            "observations": {},
        }
        for s in starts
    ]


def suggest_scenes(
    paths: list[Path],
    *,
    count: int = 3,
    sample_seconds: float = 5.0,
    reserve_validation: bool = False,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
) -> list[dict[str, Any]]:
    """Cover different recording modes first, then additional sources and intervals.

    From two scenes up, the darkest and the grainiest observed windows join the `count`
    picks. Every scene carries the same `scan` report: cost, outliers and what was missed.
    """
    from . import sampling
    from .sampling import MAX_SCENES, add_darkest, observe, rank_windows, source_groups

    started = time.monotonic()
    not_looked_at: list[dict[str, Any]] = []
    sources = _expand_sources(paths)
    count = max(1, min(MAX_SCENES, int(count)))
    sample_seconds = max(0.5, min(60.0, float(sample_seconds)))
    groups = source_groups(sources, ffprobe)
    # Only inspect images from selected sources, at most six windows apiece.
    selected = []
    for index in range(count):
        for clips in groups.values():
            if index < len(clips):
                selected.append(clips[index])
                if len(selected) == count:
                    break
        if len(selected) == min(count, len(sources)):
            break

    choices: list[list[dict[str, Any]]] = []
    for index, clip in enumerate(selected):
        path = Path(clip["path"])
        duration = clip["duration"]
        seconds = min(sample_seconds, duration)
        reserve = min(60, 2 * seconds)
        if reserve_validation and duration >= seconds + reserve:
            duration -= reserve
            # Keep the fresh section clear of the clip's end without dropping a whole scene.
            spare = duration - seconds * min(6, int(duration / seconds))
            duration -= min(sampling.END_GAP_SECONDS, spare)
        windows = min(6, int(duration / seconds))
        starts = [round((duration - seconds) * i / max(1, windows - 1), 6) for i in range(windows)]
        demanding_first = index % 2 == 1
        jobs = [(ffmpeg, path, start) for start in starts]
        looked = dict(zip(starts, sampling.look(started, observe, jobs)))
        not_looked_at += [
            {"path": clip["path"], "start": start, "signal": "images"}
            for start, metrics in looked.items()
            if metrics is sampling.LATE
        ]
        observations = {s: m for s, m in looked.items() if m and m is not sampling.LATE}
        ranked = (
            rank_windows(observations, demanding_first)
            if len(observations) == windows
            else _pick_starts_from_packets(ffprobe, path, starts, seconds, demanding_first)
        )
        choices.append([{**clip, "seconds": seconds, **pick} for pick in ranked])

    picks = [ranked[i] for i in range(count) for ranked in choices if i < len(ranked)][:count]
    windows = [w for ranked in choices for w in ranked]
    darkest = add_darkest(picks, windows, count)
    grainiest, skipped = sampling.add_grainiest(picks, windows, count, ffmpeg, started)
    sampled = {p["path"] for p in picks}
    missed = [str(p) for p in sources if str(p) not in sampled]
    scan = {
        "limit_seconds": sampling.SCAN_LIMIT_SECONDS,
        "not_looked_at": not_looked_at + skipped,
        "outliers": sampling.outliers(windows),
        "uncovered": sampling.uncovered(picks),
        "files_without_a_section": {"count": len(missed), "first": missed[:20]},
    }
    thumbnails = sampling.together(
        _thumbnail_data_url, [(ffmpeg, Path(p["path"]), p["start"]) for p in picks]
    )
    scenes = [
        {
            **scene,
            "id": f"scene-{number}",
            "label": f"{Path(scene['path']).name} ({scene['role']})",
            "untested_sources": len(sources) - len(selected),
            "untested_groups": max(0, len(groups) - len(selected)),
            "darkest": darkest,
            "grainiest": grainiest,
            "scan": scan,
            "thumbnail": thumbnail,
        }
        for number, (scene, thumbnail) in enumerate(zip(picks, thumbnails), 1)
    ]
    scan["seconds"] = round(time.monotonic() - started, 2)
    return scenes


def _config_key(trial: dict[str, Any]) -> tuple[str, str, str, int]:
    return (
        trial.get("variant", "legacy"),
        trial["encoder"],
        trial.get("effort", "balanced"),
        int(trial["quality"]),
    )


def _frontier_keys(rows: list[dict[str, Any]]) -> set[tuple[str, str, str, int]]:
    scored = [r for r in rows if r.get("vmaf") is not None and math.isfinite(float(r["vmaf"]))]
    return {_config_key(row) for row in nondominated(scored)}


def _scored(trial: dict[str, Any]) -> bool:
    score = trial.get("vmaf")
    return score is not None and type(score) in (int, float) and math.isfinite(score)


def _cpu_vmaf(config: dict[str, Any], trials: list[dict[str, Any]]) -> bool:
    """CPU scoring is the common fallback when CUDA cannot score every setting."""
    return bool(
        config.get("include_ssim")
        or config.get("scoring") == "vmaf"
        or any(
            t.get("stage", "tuning") == "tuning"
            and requested_setting(t, config)
            and t.get("subsample") == config.get("subsample")
            and _scored(t)
            and vmaf_backend(t) == "libvmaf"
            for t in trials
        )
    )


def _matches_plan(
    trial: dict, sample: dict, variants: dict[str, dict], *, full: bool = True
) -> bool:
    """A score belongs to the measured output of this lane on this particular source."""
    if (full and trial.get("subsample", 1) != 1) or trial.get("scoring_backend") == "xpsnr":
        return False
    variant = variants.get(trial.get("variant", "legacy"))
    if not variant:
        return not variants
    if trial.get("resolution", "original") != variant.get("resolution", "original"):
        return False
    video = sample.get("video", {})
    if not all(k in video for k in ("pix_fmt", "width", "height")):
        return True  # Older reports do not record the resolved geometry.
    try:
        target = output_video(video, {**variant, "encoder": trial["encoder"]})
    except ValueError:
        return False
    return all(
        trial.get(field) == target[k]
        for field, k in (
            ("pixel_format", "pix_fmt"),
            ("width", "width"),
            ("height", "height"),
        )
    )


def _tuning_view(result: dict[str, Any]) -> dict[str, Any]:
    """Select candidates without looking at current or previous fresh checks."""
    view = {
        **result,
        "config": dict(result["config"]),
        "validation_required": 0,
        "validation_shortlist": [],
    }
    view["config"].pop("validation_samples", None)
    for key in ("samples", "trials", "skipped"):
        view[key] = [r for r in result.get(key, []) if r.get("stage") != "validation"]
    return view


def aggregate_configs(result: dict[str, Any]) -> list[dict[str, Any]]:
    config = result.get("config", {})
    samples = result.get("samples", [])
    tuning = [s for s in samples if s.get("stage", "tuning") == "tuning"]
    sample_map = {s["id"]: s for s in tuning}
    required = (
        {f"sample-{i + 1}" for i in range(len(config["samples"]))}
        if "samples" in config
        else set(sample_map)
    )
    fresh = [s for s in samples if s.get("stage") == "validation"]
    sections = {s["id"]: s for s in samples}
    variants = {v["id"]: v for v in config.get("variants", [])}
    plan = config.get("validation_samples", [])
    count = len(plan)
    val_req = int(result.get("validation_required", 0))
    expected = {f"validation-{i + 1}": section for i, section in enumerate(plan)}
    fresh_matches = (
        len(fresh) == count == val_req > 0
        and {s["id"] for s in fresh} == set(expected)
        and not any(
            f.get("stage") == "validation" and f.get("sample") in expected and "quality" not in f
            for f in result.get("skipped", [])
        )
        and required.isdisjoint(expected)
        and all(
            "start" not in expected[s["id"]] or s.get("start") == expected[s["id"]]["start"]
            for s in fresh
        )
        and all(
            a["start"] + a["seconds"] <= b["start"] or b["start"] + b["seconds"] <= a["start"]
            for i, a in enumerate(plan)
            for b in [*config.get("samples", []), *plan[:i]]
            if a.get("path") and a["path"] == b.get("path")
        )
    )
    groups: dict[tuple[str, str, str, int], list[dict[str, Any]]] = {}
    for trial in result.get("trials", []):
        if type(trial.get("quality")) is int and trial.get("encoder") in SPECS:
            if trial.get("scoring_backend") is None and (backend := vmaf_backend(trial)):
                # Expose the same protocol to the pack, slider and blind test without
                # changing canonical measurements in an older results.json.
                trial = {**trial, "scoring_backend": backend}
            groups.setdefault(_config_key(trial), []).append(trial)
    rows: list[dict[str, Any]] = []
    for key, measurements in groups.items():
        variant, encoder, effort, quality = key
        tuned = [t for t in measurements if t.get("stage", "tuning") == "tuning"]
        by_sample = {
            t["sample"]: t
            for t in tuned
            if t.get("sample") in sample_map
            and _scored(t)
            and all(
                n is not None and type(n) in (int, float) and math.isfinite(n) and n > 0
                for n in (
                    t.get("bytes"),
                    t.get("encode_seconds"),
                    sample_map[t["sample"]].get("seconds"),
                )
            )
            and _matches_plan(t, sample_map[t["sample"]], variants, full=False)
        }
        trials = list(by_sample.values())
        if not trials:
            continue
        validation = [t for t in measurements if t.get("stage") == "validation"]
        scores = {
            t["sample"]: t["vmaf"] for t in validation if t["sample"] in expected and _scored(t)
        }
        failures = [
            f
            for f in result.get("skipped", [])
            if f.get("stage") in ("tuning", "validation")
            and f.get("quality") == quality
            and _config_key(f) == key
        ]
        complete = (
            set(by_sample) == required == set(sample_map)
            and len(tuned) == len(required) == len(tuning)
            and not any(f["stage"] == "tuning" for f in failures)
        )
        shortlisted = [
            c
            for c in result.get("validation_shortlist", [])
            if c.get("quality") == quality and _config_key(c) == key
        ]
        if any(f.get("terminal") for f in failures):
            status = "failed"
        elif (
            not complete
            or failures
            or any(c.get("superseded") for c in shortlisted)
            or (
                shortlisted
                and any(
                    not _matches_plan(t, sections.get(t["sample"], {}), variants)
                    for t in [*tuned, *validation]
                )
            )
        ):
            status = "incomplete"
        elif config.get("strategy") == "fixed":
            status = "measured starting point"
        elif not shortlisted:
            status = (
                "provisional"
                if count or val_req or config.get("depth") == "thorough"
                else "measured starting point"
            )
        elif (
            len(shortlisted) != 1
            or not fresh_matches
            or len(validation) != count
            or set(scores) != set(expected)
        ):
            status = "incomplete"
        else:
            status = "complete"
        seconds = sum(sample_map[sid]["seconds"] for sid in by_sample)
        total_bytes = sum(t["bytes"] for t in trials)
        total_encode = sum(t["encode_seconds"] for t in trials)
        min_vmaf = min(float(t["vmaf"]) for t in trials)
        p5_vals = [t["vmaf_p5"] for t in trials if t.get("vmaf_p5") is not None]
        ssim_vals = [t["ssim"] for t in trials if t.get("ssim") is not None]
        rows.append(
            {
                "variant": variant,
                "variant_label": trials[0].get("variant_label", variant),
                "encoder": encoder,
                "codec": SPECS[encoder][0],
                "effort": effort,
                "quality": quality,
                "resolution": trials[0].get("resolution", "original"),
                "pixel_format": trials[0].get("pixel_format", "source"),
                "complete": complete,
                "coverage": len(by_sample),
                "expected": len(required),
                "sample_seconds": seconds,
                "bytes": total_bytes,
                "encode_seconds": total_encode,
                "video_bytes_per_second": total_bytes / seconds if seconds > 0 else None,
                "encode_seconds_per_second": total_encode / seconds if seconds > 0 else None,
                "vmaf": min_vmaf,
                "vmaf_p5": min(p5_vals) if p5_vals else None,
                "ssim": min(ssim_vals) if ssim_vals else None,
                "validation_coverage": len(scores),
                "validation_expected": max(count, val_req),
                "validation_vmaf": min(scores.values(), default=None),
                "evidence_status": status,
                "trials": trials,
            }
        )
    return rows


def _target_status(row: dict[str, Any], target: float) -> str:
    status = row["evidence_status"]
    if status != "complete":
        return status
    return "validated" if min(row["vmaf"], row["validation_vmaf"]) >= target else "failed"


_COVERAGE = (
    "coverage",
    "expected",
    "validation_coverage",
    "validation_expected",
    "validation_vmaf",
)


def make_slot_preset(
    result: dict[str, Any], row: dict[str, Any], slot: dict[str, Any]
) -> dict[str, Any]:
    target = slot["target_vmaf"]
    status = _target_status(row, target)
    config = result["config"]
    variant = next(
        (v for v in format_variants(config) if v["id"] == row["variant"]),
        {
            "id": row["variant"],
            "label": row["variant_label"],
            "pixel_format": row["pixel_format"],
            "resolution": row["resolution"],
        },
    )
    settings: dict[str, Any] = {
        "version": 2,
        "type": "archive-settings",
        "encoder": row["encoder"],
        "quality": int(row["quality"]),
        "pixel_format": "source" if variant["pixel_format"] == "source" else row["pixel_format"],
        "resolution": row["resolution"],
        "variant": variant["id"],
        "variant_label": variant["label"],
        "measured_pixel_format": row["pixel_format"],
        "measured_width": row["trials"][0].get("width"),
        "measured_height": row["trials"][0].get("height"),
        "minimum_saving": 0.1,
        "audio_mode": config.get("audio_mode", "copy"),
        "drop_audio_tracks": config.get("drop_audio_tracks", []),
        "audio_kbps_per_channel": config.get("audio_kbps_per_channel", 192),
        "subtitles": config.get("subtitles", "copy"),
        "attachments": config.get("attachments", "copy"),
        "metadata": config.get("metadata", "copy"),
        "benchmark_identity": result.get("identity"),
        "source_sample": row["trials"][0]["sample"],
        "vmaf": row["vmaf"],
        "evidence_status": status,
        "validated": status == "validated",
        "validation_target": target or None,
        **{k: row[k] for k in _COVERAGE},
    }
    policy = config.get("saved_policy", {})
    for key in ("container", "data_mode", "timecode_mode", "minimum_saving"):
        if key in policy:
            settings[key] = policy[key]
    if row["effort"] != "balanced":
        settings["effort"] = row["effort"]

    codec = SPECS[row["encoder"]][0].upper()
    hardware = (
        "CPU"
        if not is_hardware_encoder(row["encoder"])
        else row["encoder"].rsplit("_", 1)[-1].upper()
    )
    effort_tag = f", {row['effort']}" if row["effort"] != "balanced" else ""
    tier_note = (
        "Measured without a quality target."
        if not target
        else f"Validated at VMAF {target:g}."
        if status == "validated"
        else f"VMAF {target:g} target unconfirmed ({status})."
    )
    name = f"{slot['label']} ({codec} / {row['encoder']} q{row['quality']}{effort_tag})"
    description = (
        f"{codec} via {row['encoder']} ({hardware}{effort_tag}), Q{row['quality']}, "
        f"measured weakest VMAF {row['vmaf']:.2f}. {tier_note} "
        f"Fresh coverage {row['validation_coverage']}/{row['validation_expected']}. Visual review remains separate."
    )
    preset = make_preset(settings, name=name, description=description)
    env = result.get("environment", {})
    preset["scope"]["environment"] = {
        k: env[k] for k in ("platform", "cpu", "logical_cpus", "gpu_names") if k in env
    }
    for tool_name in ("ffmpeg", "ffprobe"):
        if tool_name in result.get("tools", {}):
            preset["scope"]["environment"][tool_name] = result["tools"][tool_name]
    tuning_samples = [s for s in result.get("samples", []) if s.get("stage", "tuning") == "tuning"]
    preset["scope"]["footage"] = [
        {
            k: s["video"][k]
            for k in (
                "width",
                "height",
                "pix_fmt",
                "fps",
                "color_space",
                "color_transfer",
                "color_primaries",
            )
            if k in s.get("video", {}) and s["video"][k] is not None
        }
        for s in tuning_samples
    ]
    preset["evidence"]["benchmark_identity"] = result.get("identity")
    preset["evidence"].update({k: settings[k] for k in ("validation_target", *_COVERAGE)})
    preset["evidence"]["visual_status"] = "unreviewed"
    preset["evidence"]["estimates"] = {
        "basis": "measured" if row["sample_seconds"] > 0 else "unknown",
        "video_bytes_per_second": row["video_bytes_per_second"],
        "encode_seconds_per_second": row["encode_seconds_per_second"],
        "coverage": [
            {
                "source_id": s.get("source_id", s["id"]),
                "seconds": s["seconds"],
                "source_seconds": s.get("source_seconds"),
            }
            for s in tuning_samples
            if any(t["sample"] == s["id"] for t in row["trials"])
        ],
        "exclusions": ["retained streams", "verification", "untested footage"],
    }
    return preset


def _slots_for_floor(quality_floor: float | None) -> tuple[dict[str, Any], ...]:
    if quality_floor is None:
        return PACK_SLOTS
    floor = max(75.0, min(99.0, float(quality_floor)))
    targets = {
        "max_quality": max(floor, min(98.5, max(floor + 2.5, 96.0))),
        "balanced": floor,
        "smallest": floor,
        "fastest": floor,
    }
    return tuple(
        {
            **slot,
            "target_vmaf": targets[slot["id"]],
            "description": (
                f"Custom floor: {slot['label'].lower()} reaching VMAF {targets[slot['id']]:.1f} or higher."
            ),
        }
        for slot in PACK_SLOTS
    )


def _select_pack_slots(
    result: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    quality_floor: float | None = None,
    screening: bool = False,
) -> list[dict[str, Any]]:
    complete_rows = [r for r in rows if r["complete"]]
    pool = complete_rows if complete_rows else rows
    if complete_rows and not screening:
        pool, _ = matched_scoring(
            complete_rows, result.get("config", {}), status=result.get("status")
        )
    if not pool:
        return []
    slots: list[dict[str, Any]] = []
    min_bytes = max(1.0, min(r["bytes"] for r in pool))
    min_time = max(0.001, min(r["encode_seconds"] for r in pool))
    goals = _slots_for_floor(quality_floor)
    if goal := result.get("config", {}).get("goal"):
        slot_id = "balanced" if goal == "check" else goal
        floor = quality_floor if quality_floor is not None else result["config"]["quality_floor"]
        goals = tuple(
            {**s, "target_vmaf": floor, "description": f"At least VMAF {floor:g} on every section."}
            for s in goals
            if s["id"] == slot_id
        )
    for slot in goals:
        target = float(slot["target_vmaf"])
        validated = [r for r in pool if _target_status(r, target) == "validated"]
        qualifying = validated or [
            r
            for r in pool
            if r["vmaf"] >= target
            and _target_status(r, target) != "failed"
            and (r["validation_vmaf"] is None or r["validation_vmaf"] >= target)
        ]
        if slot["id"] == "smallest" and quality_floor is not None and not qualifying:
            continue
        candidates_pool = qualifying or pool
        if slot["id"] == "max_quality":
            chosen = (
                min(candidates_pool, key=lambda r: (r["bytes"], r["encode_seconds"], r["encoder"]))
                if qualifying
                else max(candidates_pool, key=lambda r: (r["vmaf"], -r["bytes"]))
            )
        elif slot["id"] == "balanced":
            chosen = (
                min(
                    candidates_pool,
                    key=lambda r: (
                        (r["bytes"] / min_bytes) * (max(0.001, r["encode_seconds"]) / min_time),
                        -r["vmaf"],
                    ),
                )
                if qualifying
                else min(candidates_pool, key=lambda r: (abs(r["vmaf"] - target), r["bytes"]))
            )
        elif slot["id"] == "smallest":
            chosen = min(
                candidates_pool, key=lambda r: (r["bytes"], -r["vmaf"], r["encode_seconds"])
            )
        else:  # fastest
            chosen = min(
                candidates_pool, key=lambda r: (r["encode_seconds"], r["bytes"], -r["vmaf"])
            )

        preset = make_slot_preset(result, chosen, slot)
        status = preset["evidence"]["measurement_status"]
        orig_bps = statistics.mean(
            [s["original_bps"] for s in result.get("samples", []) if s.get("original_bps", 0) > 0]
            or [0.0]
        )
        est_saving = None
        if orig_bps > 0 and chosen["video_bytes_per_second"] is not None:
            est_saving = round((1.0 - (chosen["video_bytes_per_second"] * 8) / orig_bps) * 100, 1)
        slots.append(
            {
                "id": slot["id"],
                "label": slot["label"],
                "description": slot["description"],
                "target_vmaf": target,
                "met_tier": status == "validated",
                "variant": chosen["variant"],
                "variant_label": chosen["variant_label"],
                "encoder": chosen["encoder"],
                "codec": chosen["codec"],
                "hardware": is_hardware_encoder(chosen["encoder"]),
                "effort": chosen["effort"],
                "quality": chosen["quality"],
                "pixel_format": chosen["pixel_format"],
                "resolution": chosen["resolution"],
                "vmaf": round(chosen["vmaf"], 2),
                "vmaf_p5": round(chosen["vmaf_p5"], 2) if chosen["vmaf_p5"] is not None else None,
                "ssim": round(chosen["ssim"], 4) if chosen["ssim"] is not None else None,
                "bytes": chosen["bytes"],
                "encode_seconds": round(chosen["encode_seconds"], 3),
                "video_bytes_per_second": chosen["video_bytes_per_second"],
                "encode_seconds_per_second": chosen["encode_seconds_per_second"],
                "estimated_saving_percent": est_saving,
                "evidence_status": status,
                "complete": chosen["complete"],
                **{k: chosen[k] for k in _COVERAGE},
                "note": f"VMAF {target:g} · {status}",
                "preset": preset,
            }
        )
    return slots


def build_preset_pack(
    result: dict[str, Any],
    *,
    quality_floor: float | None = None,
) -> dict[str, Any]:
    """Build 4-slot goal-based Preset Packs per variant and overall from benchmark results."""
    config = result.get("config", {})
    if quality_floor is not None and (
        type(quality_floor) not in (int, float) or not math.isfinite(quality_floor)
    ):
        raise ValueError("Quality floor must be finite")
    if config.get("goal"):
        # A stricter read of a frozen goal is allowed. A failed holdout must stay failed.
        quality_floor = max(config["quality_floor"], quality_floor or 0)
    clamped_floor = (
        max(75.0, min(99.0, float(quality_floor))) if quality_floor is not None else None
    )
    rows = aggregate_configs(result)
    if config.get("goal"):
        chosen = result.get("discovery", {}).get("winner")
        rows = [
            row
            for row in rows
            if chosen
            and row["complete"]
            and row["variant"] == chosen.get("variant", row["variant"])
            and all(row[k] == chosen[k] for k in ("encoder", "effort", "quality"))
        ]
    by_variant: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_variant.setdefault(row["variant"], []).append(row)
    variant_packs = {
        variant: _select_pack_slots(result, vrows, quality_floor=clamped_floor)
        for variant, vrows in by_variant.items()
    }
    slots = _select_pack_slots(result, rows, quality_floor=clamped_floor)
    pareto_analysis = storage_summary(rows, config, clamped_floor, status=result.get("status"))
    savings_vs_default_pct: float | None = None
    savings_vs_default_bps: float | None = None
    if clamped_floor is not None and rows:
        default_slots = _select_pack_slots(result, rows, quality_floor=None)
        default_bal = next((s for s in default_slots if s["id"] == "balanced"), None)
        custom_bal = next((s for s in slots if s["id"] == "balanced"), None)
        if (
            default_bal
            and custom_bal
            and default_bal["complete"]
            and custom_bal["complete"]
            and default_bal.get("bytes", 0) > 0
            and custom_bal.get("bytes", 0) > 0
        ):
            savings_vs_default_pct = round(
                (1.0 - float(custom_bal["bytes"]) / float(default_bal["bytes"])) * 100.0,
                1,
            )
            if (
                default_bal.get("video_bytes_per_second") is not None
                and custom_bal.get("video_bytes_per_second") is not None
            ):
                savings_vs_default_bps = round(
                    float(default_bal["video_bytes_per_second"])
                    - float(custom_bal["video_bytes_per_second"]),
                    1,
                )
    pack = {
        "version": 1,
        "depth": config.get("depth", "custom"),
        "benchmark_identity": result.get("identity"),
        "quality_floor": clamped_floor,
        "savings_vs_default_pct": savings_vs_default_pct,
        "savings_vs_default_bytes_per_sec": savings_vs_default_bps,
        "pareto_analysis": pareto_analysis,
        "slots": slots,
        "variants": variant_packs,
    }
    if config.get("goal"):
        pack["goal_qualified"] = len(slots) == 1 and slots[0]["evidence_status"] == "validated"
    return pack


def _validation_candidates(pack: dict[str, Any]) -> list[dict[str, Any]]:
    candidates: dict[tuple[str, str, str, int], dict[str, Any]] = {}
    for slots in pack["variants"].values():
        for slot in slots:
            target = slot["target_vmaf"]
            if not slot["complete"] or slot["preset"]["settings"]["vmaf"] < target:
                continue
            candidate = candidates.setdefault(
                _config_key(slot),
                {
                    **{k: slot[k] for k in ("variant", "encoder", "effort", "quality")},
                    "targets": [],
                },
            )
            if target not in candidate["targets"]:
                candidate["targets"].append(target)
    return list(candidates.values())


def _refresh_validation(result: dict[str, Any]) -> None:
    shortlist = result.get("validation_shortlist", [])
    if not shortlist:
        return
    rows = {_config_key(row): row for row in aggregate_configs(result)}
    for candidate in shortlist:
        row = rows.get(_config_key(candidate))
        targets = candidate.get("targets") or []
        candidate["target_statuses"] = {
            str(t): _target_status(row, t) if row else "incomplete" for t in targets
        }
        candidate["evidence_status"] = (
            candidate["target_statuses"][str(min(targets))] if targets else "incomplete"
        )
        candidate["validation_coverage"] = row["validation_coverage"] if row else 0
    current = [c for c in shortlist if not c.get("superseded")]
    passed = sum(c["evidence_status"] == "validated" for c in current)
    incomplete = sum(c["evidence_status"] == "incomplete" for c in current)
    result["validation_status"] = (
        f"{passed} validated, {incomplete} incomplete, {len(current) - passed - incomplete} failed"
    )
    if len(current) < len(shortlist):
        result["validation_status"] += f", {len(shortlist) - len(current)} superseded"


def saved_floor(result: dict[str, Any]) -> float | None:
    """The personal quality floor chosen for this run, kept when a deeper pass rebuilds the pack."""
    config = result.get("config", {})
    if config.get("goal"):
        return config["quality_floor"]
    return (result.get("preset_pack") or {}).get("quality_floor") or config.get("quality_floor")


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-") or "preset"


def save_pack_to_library(
    pack: dict[str, Any],
    library_dir: Path,
    *,
    slots: list[str] | None = None,
    variant: str | None = None,
    overwrite: bool = False,
) -> list[dict[str, Any]]:
    """Validate and write selected Preset Pack slots as portable archive-preset JSON files."""
    if pack.get("goal_qualified") is False:
        raise ValueError("The selected goal needs passing fresh checks before saving")
    dest_dir = safe(library_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    source_slots = pack.get("variants", {}).get(variant, []) if variant else pack.get("slots", [])
    wanted = set(slots) if slots else None
    saved: list[dict[str, Any]] = []
    for slot in source_slots:
        if wanted is not None and slot["id"] not in wanted:
            continue
        preset = slot["preset"]
        resolve_settings(preset)
        effort = slot.get("effort", "balanced")
        effort_part = f"-{_slug(effort)}" if effort != "balanced" else ""
        variant_part = (
            f"-{_slug(slot['variant'])}"
            if slot.get("variant") not in (None, "match-source", "legacy")
            else ""
        )
        stem = f"{_slug(slot['id'])}{variant_part}-{_slug(slot['encoder'])}{effort_part}-q{int(slot['quality'])}"
        path = dest_dir / f"{stem}.json"
        requested = path
        if not overwrite:
            # A rerun reuses an identical file instead of piling up numbered copies.
            content = json.dumps(preset, indent=2, allow_nan=False)
            suffix_num = 2
            while path.exists() and path.read_text(encoding="utf-8") != content:
                path = dest_dir / f"{stem}-{suffix_num}.json"
                suffix_num += 1
        saved_at = time.monotonic()
        if overwrite or not path.exists():
            core.save(path, preset)
        resolve_settings(json.loads(path.read_text(encoding="utf-8")))
        saved.append(
            {
                "id": slot["id"],
                "label": slot["label"],
                "name": preset["name"],
                "path": str(path),
                "save_reload_seconds": time.monotonic() - saved_at,
                **({"requested_path": str(requested)} if path != requested else {}),
            }
        )
    return saved


def _measure_trial(
    *,
    result: dict[str, Any],
    output: Path,
    cache_dir: Path,
    sample_id: str,
    sample: dict[str, Any],
    video: dict[str, Any],
    reference: Path,
    ref_sha: str,
    variant: dict[str, Any],
    target: dict[str, Any],
    encoder: str,
    effort: str,
    quality: int,
    stage: str,
    subsample: int,
    include_ssim: bool,
    count_frames: bool,
    hardware: dict[str, Any],
    work_end: float,
    emit: Callable[[dict[str, Any]], None],
    scoring_mode: str = "auto",
) -> dict[str, Any]:
    ffmpeg = result["config"].get("ffmpeg", "ffmpeg")
    ffprobe = result["config"].get("ffprobe", "ffprobe")
    source_path = Path(sample["path"]).resolve()
    effort_tag = f"-{effort}" if effort != "balanced" else ""
    trial_id = f"{variant['id']}-{stage}-{sample_id}-{encoder}{effort_tag}-q{quality}"
    directory = output / variant["id"] / sample_id / f"{encoder}-{effort}-q{quality}"
    directory.mkdir(parents=True, exist_ok=True)
    encoded = directory / "encoded.mkv"
    temporary = directory / "encoded.partial.mkv"
    base_key = _cache_base_key(
        ref_sha=ref_sha,
        target=target,
        encoder=encoder,
        effort=effort,
        quality=quality,
        tools=programs.cache_identity(result["tools"], output),
        environment=result["environment"],
    )

    # 1. Check existing trial in this run (for in-place depth upgrades).
    existing: dict[str, Any] | None = next(
        (
            t
            for t in result["trials"]
            if t.get("stage", "tuning") == stage
            and t.get("variant") == variant["id"]
            and t["sample"] == sample_id
            and t["encoder"] == encoder
            and t.get("effort", "balanced") == effort
            and int(t["quality"]) == quality
        ),
        None,
    )
    if existing is not None:
        local = Path(existing["output"])
        if not local.is_file() or core.digest(local) != existing["sha256"]:
            result["trials"].remove(existing)
            existing = None

    # 2. Recover verified bytes from another folder before deciding whether to score.
    from_cache = existing is None
    if from_cache:
        cached = _lookup_cache(cache_dir, base_key, subsample, include_ssim)
        if cached is not None:
            cached_out = Path(cached["output"])
            if cached_out.resolve() != encoded.resolve():
                shutil.copy2(cached_out, encoded)
            existing = {
                "id": trial_id,
                "sample": sample_id,
                "variant": variant["id"],
                "variant_label": variant["label"],
                "encoder": encoder,
                "effort": effort,
                "quality": quality,
                "stage": stage,
                "pixel_format": target["pix_fmt"],
                "width": target["width"],
                "height": target["height"],
                "resolution": variant["resolution"],
                "output": str(encoded),
                "sha256": cached["sha256"],
                "bytes": cached["bytes"],
                "encode_seconds": cached["encode_seconds"],
                "timings": cached.get("timings", [cached["encode_seconds"]]),
                "preparation_seconds": 0.0,
                "scoring_seconds": cached.get("scoring_seconds", 0.0),
                "subsample": cached["subsample"],
                "preview": cached.get("preview", ""),
                "cache_hit": "cache",
                "scoring_backend": vmaf_backend(cached),
                "vmaf": cached.get("vmaf"),
                "vmaf_p5": cached.get("vmaf_p5"),
                "ssim": cached.get("ssim"),
                "vmaf_frames": cached.get("vmaf_frames", []),
            }
            existing["work_seconds"] = 0.0

    if existing is not None:
        hit = "cache" if from_cache else "resume"
        backend = vmaf_backend(existing)
        compatible = (
            _scored(existing)
            and backend in ("libvmaf", "libvmaf_cuda")
            and (backend == "libvmaf" or (scoring_mode != "vmaf" and not include_ssim))
            and (not include_ssim or existing.get("ssim") is not None)
        )
        screened = scoring_mode == "fast" and existing.get("xpsnr_y") is not None
        if existing.get("subsample") != subsample or not (compatible or screened):
            # A score at another cadence cannot compete with fresh scores. Defer
            # publishing a cross-run trial until its replacement score succeeds.
            emit(
                {
                    "type": "progress",
                    "stage": "rescoring",
                    "trial_id": trial_id,
                    "reused_encode": True,
                }
            )
            scoring_start = time.monotonic()
            threads = result.get("scoring_threads", optimal_vmaf_threads())
            measured = core.score(
                ffmpeg,
                Path(existing["output"]),
                reference,
                video,
                target["pix_fmt"],
                directory,
                subsample,
                max(1.0, work_end - time.monotonic()),
                ffprobe,
                threads=threads,
                include_ssim=include_ssim,
                count_frames=count_frames,
                scoring_backend="auto" if scoring_mode != "vmaf" else "libvmaf",
            )
            scoring_seconds = time.monotonic() - scoring_start
            hit = "upgrade-rescore"
            existing.update(
                **measured,
                subsample=subsample,
                scoring_seconds=scoring_seconds,
                reused_encode=True,
                cache_hit=hit,
            )
            _write_cache(
                cache_dir,
                base_key,
                subsample,
                include_ssim,
                {
                    "sha256": existing["sha256"],
                    "bytes": existing["bytes"],
                    "encode_seconds": existing["encode_seconds"],
                    "timings": existing.get("timings", [existing["encode_seconds"]]),
                    "preview": existing.get("preview", ""),
                    "output": existing["output"],
                    "scoring_seconds": scoring_seconds,
                    **measured,
                },
            )
        if from_cache:
            result["trials"].append(existing)
        emit({"type": "trial", "trial": existing, "cache_hit": hit})
        return existing

    # 3. Fresh encode + validate + score.
    tick = time.monotonic()
    emit(
        {
            "type": "progress",
            "stage": "encode",
            "trial_id": trial_id,
            "encoder": encoder,
            "effort": effort,
            "quality": quality,
        }
    )
    encode_start = time.monotonic()
    with TelemetrySampler(interval=1.0) as sampler:
        core.run(
            core.encode_args(
                ffmpeg,
                source_path,
                sample["start"],
                video["frames"],
                temporary,
                encoder,
                quality,
                target["pix_fmt"],
                video,
                target,
                hardware,
                effort=effort,
            ),
            max(1.0, work_end - time.monotonic()),
        )
    encode_seconds = time.monotonic() - encode_start
    core.validate_output(temporary, target, encoder, target["pix_fmt"], ffprobe)

    emit({"type": "progress", "stage": "scoring", "trial_id": trial_id, "subsample": subsample})
    scoring_start = time.monotonic()
    threads = result.get("scoring_threads", optimal_vmaf_threads())
    result.setdefault("scoring_threads", threads)
    if scoring_mode == "fast":
        xpsnr = score_xpsnr(
            ffmpeg,
            temporary,
            reference,
            video,
            target["pix_fmt"],
            directory,
            subsample,
            max(1.0, work_end - time.monotonic()),
            ffprobe,
        )
        measured: dict[str, Any] = {
            "vmaf": None,
            "vmaf_p5": None,
            "ssim": None,
            "vmaf_frames": [],
            **xpsnr,
        }
    else:
        measured = core.score(
            ffmpeg,
            temporary,
            reference,
            video,
            target["pix_fmt"],
            directory,
            subsample,
            max(1.0, work_end - time.monotonic()),
            ffprobe,
            threads=threads,
            include_ssim=include_ssim,
            count_frames=count_frames,
            scoring_backend="auto" if scoring_mode == "auto" else "libvmaf",
        )
    scoring_seconds = time.monotonic() - scoring_start
    temporary.replace(encoded)
    sha256 = core.digest(encoded)
    preview_url = core.preview(ffmpeg, encoded, directory / "preview.jpg")
    trial = {
        "id": trial_id,
        "sample": sample_id,
        "variant": variant["id"],
        "variant_label": variant["label"],
        "encoder": encoder,
        "effort": effort,
        "quality": quality,
        "stage": stage,
        "pixel_format": target["pix_fmt"],
        "width": target["width"],
        "height": target["height"],
        "resolution": variant["resolution"],
        "output": str(encoded),
        "sha256": sha256,
        "bytes": encoded.stat().st_size,
        "encode_seconds": encode_seconds,
        "timings": [encode_seconds],
        "preparation_seconds": max(0.0, encode_start - tick),
        "scoring_seconds": scoring_seconds,
        "scoring_threads": threads,
        "subsample": subsample,
        "preview": preview_url,
        "cache_hit": "miss",
        "work_seconds": time.monotonic() - tick,
        "telemetry": sampler.summary,
        **measured,
    }
    result["trials"].append(trial)
    if measured.get("vmaf") is not None:
        _write_cache(
            cache_dir,
            base_key,
            subsample,
            include_ssim,
            {
                "sha256": sha256,
                "bytes": trial["bytes"],
                "encode_seconds": encode_seconds,
                "timings": trial["timings"],
                "preview": preview_url,
                "output": str(encoded),
                "scoring_seconds": scoring_seconds,
                **measured,
            },
        )
    emit({"type": "trial", "trial": trial, "cache_hit": "miss"})
    return trial


def _prior_scope(result: dict[str, Any]) -> str:
    from .calibration import preference_scope

    config = result["config"]
    (variant,) = config["variants"]
    purpose = config.get("purpose")
    scope = preference_scope(result, purpose or "keep", variant["id"])
    if not scope or not result.get("tools") or not result.get("environment"):
        raise ValueError("Prior guidance needs camera mode, toolchain and hardware details")
    tools = programs.comparable(result["tools"])
    return core.fingerprint([purpose, scope, tools, result["environment"]])


def prior_suggestion(path: Path, config: dict[str, Any]) -> dict[str, Any]:
    """Reduce a prior tuning curve to a scoped integer seed before saving anything."""
    if path.is_dir():
        path = path / "results.json"
    prior = json.loads(path.read_text(encoding="utf-8"))
    try:
        if prior["strategy"] != "progressive" or len(prior["config"]["variants"]) != 1:
            raise ValueError("Use a single-format progressive --prior-run")
        prior = _tuning_view(prior)
        scope = _prior_scope(prior)
        rows = [
            r
            for r in aggregate_configs(prior)
            if r["complete"]
            and (not config.get("encoders") or r["encoder"] in config["encoders"])
            and r["effort"] in config.get("efforts", EFFORTS)
            and r["effort"] in available_efforts(r["encoder"])
            and SPECS[r["encoder"]][2] <= r["quality"] <= SPECS[r["encoder"]][3]
            and all(
                type(t.get("subsample")) is int
                and t["subsample"] == 1
                and t.get("status") not in ("failed", "incomplete")
                for t in r["trials"]
            )
        ]
    except (KeyError, TypeError, AttributeError, ArithmeticError) as exc:
        raise ValueError("Invalid --prior-run measurements or configuration") from exc
    if not rows:
        raise ValueError(
            "No complete full-precision tuning settings for these encoders and efforts"
        )
    floor = config["quality_floor"]
    objective = "bytes" if config["goal"] == "smallest" else "encode_seconds"
    best = min(rows, key=lambda r: (max(0, floor - r["vmaf"]), r[objective]))
    encoder, effort = best["encoder"], best["effort"]
    points = [
        (r["quality"], r["vmaf"]) for r in rows if r["encoder"] == encoder and r["effort"] == effort
    ]
    _, _, low, high, _ = SPECS[encoder]
    q = predict_quality_curve(points, floor, low, high, inverted=encoder.endswith("_videotoolbox"))
    return {"scope": scope, "encoder": encoder, "effort": effort, "quality": q or best["quality"]}


def _checked_inputs(
    result: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, str]]:
    """Resume and point refinement must measure the same sources on the same setup."""
    if result.get("rec709_policy") != core.REC709_POLICY and any(
        core.declares_rec709(sample.get("video", {})) for sample in result.get("samples", [])
    ):
        raise ValueError("Rec.709 reference handling changed. Choose a new output folder.")
    config = result["config"]
    ffmpeg = config.get("ffmpeg", "ffmpeg")
    ffprobe = config.get("ffprobe", "ffprobe")
    versions = programs.toolchain(ffmpeg, ffprobe, result.get("tools"))
    if result.get("tools") and result["tools"] != versions:
        raise ValueError("Toolchain changed since prior run. Choose a new output folder.")
    prior_sources = result.get("source_fingerprints", {})
    source_fps: dict[str, str] = {}
    for sample in config["samples"]:
        path = Path(sample["path"]).resolve()
        key = str(path)
        if key not in source_fps:
            source_fps[key] = fast_source_fingerprint(path)
            if key in prior_sources and prior_sources[key] != source_fps[key]:
                raise ValueError(
                    "Source footage changed since prior run. Choose a new output folder."
                )
    hardware = inventory(ffmpeg, ffprobe)
    environment = core.machine(hardware)
    if result.get("environment") and result["environment"] != environment:
        raise ValueError("Machine/hardware changed since prior run. Choose a new output folder.")
    return hardware, environment, versions, source_fps


def run_progressive(
    config: dict[str, Any],
    output: Path,
    *,
    on_event: Callable[[dict[str, Any]], None] | None = None,
    stop_requested: Callable[[], bool] | None = None,
    cache_dir: Path | None = None,
    expected_checkpoint: str | None = None,
) -> dict[str, Any]:
    """Run or upgrade a progressive benchmark inside one reusable output directory."""
    started = time.monotonic()
    validate_search(config.get("goal"), config.get("search"), config.get("min_improvement_pct"))
    depth_name = str(config.get("depth", "quick"))
    if config.get("search"):
        validate_limits(config.get("quality_floor"), config.get("max_gib_hour"))
        if (
            depth_name != "thorough"
            or config.get("scoring") == "fast"
            or len(format_variants(config)) != 1
        ):
            raise ValueError("Bayesian search requires Thorough scoring and one format")
    prior = config.get("prior_seed")
    if prior is not None and (
        not config.get("search")
        or "seed_quality" in config
        or not isinstance(prior, dict)
        or set(prior) != {"encoder", "effort", "quality", "scope"}
        or not isinstance(prior["encoder"], str)
        or prior["encoder"] not in SPECS
        or prior["effort"] not in available_efforts(prior["encoder"])
        or type(prior["quality"]) is not int
        or not SPECS[prior["encoder"]][2] <= prior["quality"] <= SPECS[prior["encoder"]][3]
        or not re.fullmatch("[0-9a-f]{64}", str(prior["scope"]))
    ):
        raise ValueError("Invalid Bayesian prior setting")
    if depth_name not in DEPTHS:
        raise ValueError(f"Unsupported depth: {depth_name}. Choose from {', '.join(DEPTH_ORDER)}")
    depth = DEPTHS[depth_name]
    budget_minutes = float(config.get("budget_minutes", depth["budget_minutes"]))
    if not 0 < budget_minutes < float("inf"):
        raise ValueError("Set a positive finite time budget")
    budget_seconds = budget_minutes * 60
    output = output.resolve()
    sources_cfg = list(config.get("samples", []))
    if not sources_cfg:
        raise ValueError("Select at least one sample")
    if any(Path(s["path"]).resolve().is_relative_to(output) for s in sources_cfg):
        raise ValueError("Run output folder contains a selected source")
    output.mkdir(parents=True, exist_ok=True)
    cache_root = _default_cache_dir(cache_dir)

    last_stage = "initialization"
    changed_at = started
    phases: dict[str, float] = {}
    reuse: dict[str, int] = {}
    timing: dict[str, Any] = {
        "phase_seconds": phases,
        "first_score_seconds": None,
        "trial_counts": reuse,
    }

    def transition(stage: str) -> None:
        nonlocal last_stage, changed_at
        now = time.monotonic()
        phases[last_stage] = phases.get(last_stage, 0.0) + now - changed_at
        last_stage, changed_at = stage, now

    def emit(event: dict[str, Any]) -> None:
        if event["type"] == "progress" and event.get("trial_id"):
            transition(event["stage"])
        if event["type"] == "trial":
            kind = event["cache_hit"]
            reuse[kind] = reuse.get(kind, 0) + 1
            transition("recording")
        if on_event is not None:
            on_event({**event, "elapsed_seconds": round(time.monotonic() - started, 2)})

    def stopped() -> bool:
        return stop_requested() if stop_requested is not None else False

    with locked(output):
        end = started + budget_seconds
        reserve = min(45.0, budget_seconds * 0.12)
        validation_end = end - reserve
        work_end = validation_end
        result_path = output / "results.json"
        progress_path = output / "progress.json"
        existing_result = json.loads(result_path.read_bytes()) if result_path.is_file() else None
        # Another process can finish between a Resume click and this writer lock.
        if expected_checkpoint is not None and (
            existing_result is None or core.fingerprint(existing_result) != expected_checkpoint
        ):
            raise ValueError("This checkpoint changed. Reload the results before resuming.")
        ffmpeg = config.get("ffmpeg", "ffmpeg")
        ffprobe = config.get("ffprobe", "ffprobe")

        scoring_pref = str(config.get("scoring", "auto"))
        if scoring_pref not in ("auto", "vmaf", "fast"):
            raise ValueError("Unsupported scoring mode; choose auto, vmaf, or fast")
        backends = detect_scoring_backends(ffmpeg)
        use_fast_prescreen = (
            scoring_pref == "fast"
            and bool(backends.get("xpsnr"))
            and depth_name in ("scout", "quick")
        )
        normalized_config: dict[str, Any] = {
            **config,
            "version": 1,
            "strategy": "progressive",
            "mode": "thorough" if depth_name == "thorough" else "quick",
            "profile": config.get("profile", "compact"),
            "depth": depth_name,
            "scoring": scoring_pref,
            "budget_minutes": budget_minutes,
            "subsample": depth["subsample"],
            "include_ssim": depth["include_ssim"],
            "count_frames": depth["count_frames"],
            "variants": format_variants(config),
            "efforts": list(config.get("efforts") or depth["efforts"]),
            "predict_targets": list(config.get("predict_targets", depth["predict_targets"])),
            "target_vmafs": list(config.get("predict_targets", depth["predict_targets"])) or [93.0],
        }
        # A fresh plan belongs to the saved evidence in this folder only.
        normalized_config.pop("validation_samples", None)
        for effort in normalized_config["efforts"]:
            if effort not in EFFORTS:
                raise ValueError(f"Unsupported effort profile: {effort}")

        variants = normalized_config["variants"]
        # An upgrade can retain earlier formats for coverage without requesting new trials.
        normalized_config["active_variant_ids"] = [v["id"] for v in variants]
        search_keys = (
            "goal",
            "search",
            "scoring",
            "min_improvement_pct",
            "prior_seed",
            "quality_floor",
            "seed_quality",
            "saved_policy",
            "max_gib_hour",
            "efforts",
            "encoders",
            "variants",
            "samples",
            "depth",
            "purpose",
            "audio_mode",
            "drop_audio_tracks",
            "audio_kbps_per_channel",
            "subtitles",
            "metadata",
            "attachments",
        )
        search_config = {k: normalized_config.get(k) for k in search_keys}
        result: dict[str, Any]
        prior_holdouts: dict[str, dict[str, Any]] = {}
        if existing_result is not None:
            previous = existing_result.get("config", {})
            if previous.get("goal") or config.get("goal"):
                if any(previous.get(k) != value for k, value in search_config.items()):
                    raise ValueError("A changed search needs a new output folder")
            if existing_result.get("strategy") != "progressive":
                raise ValueError(
                    "Existing run folder uses a different strategy; choose a new output folder"
                )
            if not config.get("goal") and "variants" in previous:
                # Keep the policy for retained trials without scheduling old lanes again.
                policies = {v["id"]: v for v in variants}
                for old in format_variants(previous):
                    current = policies.setdefault(old["id"], old)
                    if current["pixel_format"] != old["pixel_format"] or current.get(
                        "resolution", "original"
                    ) != old.get("resolution", "original"):
                        raise ValueError(
                            f"Changed format for {old['id']}. Choose a new output folder"
                        )
                normalized_config["variants"] = list(policies.values())
            existing_samples = list(existing_result.get("config", {}).get("samples", []))
            if not existing_samples:
                for idx, sample_meta in enumerate(
                    s
                    for s in existing_result.get("samples", [])
                    if s.get("stage", "tuning") == "tuning"
                ):
                    fallback_path = (
                        sample_meta.get("path")
                        or sample_meta.get("video", {}).get("path")
                        or (sources_cfg[idx]["path"] if idx < len(sources_cfg) else None)
                    )
                    if fallback_path is None:
                        continue
                    existing_samples.append(
                        {
                            "path": str(fallback_path),
                            "label": sample_meta.get("label", Path(fallback_path).name),
                            "start": float(sample_meta["start"]),
                            "seconds": float(sample_meta["seconds"]),
                        }
                    )
            if existing_samples:
                reconciled_samples: list[dict[str, Any]] = []
                for idx, existing_sample in enumerate(existing_samples):
                    existing_path = Path(existing_sample["path"]).resolve()
                    if (
                        idx < len(sources_cfg)
                        and Path(sources_cfg[idx]["path"]).resolve() != existing_path
                    ):
                        raise ValueError(
                            "Source clip differs from existing run; choose a new output folder"
                        )
                    reconciled_samples.append(dict(existing_sample))
                for extra in sources_cfg[len(existing_samples) :]:
                    extra_path = Path(extra["path"]).resolve()
                    extra_start = float(extra["start"])
                    extra_seconds = float(extra["seconds"])
                    overlaps = any(
                        Path(old["path"]).resolve() == extra_path
                        and abs(extra_start - float(old["start"]))
                        < max(float(old["seconds"]), extra_seconds)
                        for old in reconciled_samples
                    )
                    if not overlaps:
                        reconciled_samples.append(dict(extra))
                sources_cfg = reconciled_samples
                normalized_config["samples"] = reconciled_samples
            prior_holdouts = {
                f"validation-{i}": section
                for i, section in enumerate(
                    existing_result["config"].get("validation_samples", []), 1
                )
                if any(
                    s.get("id") == f"validation-{i}" and s.get("start") == section.get("start")
                    for s in existing_result["samples"]
                )
            }
            if old_plan := previous.get("validation_samples"):
                if any(
                    Path(section["path"]).resolve() == Path(sample["path"]).resolve()
                    and section["start"] < sample["start"] + sample["seconds"]
                    and section["start"] + section["seconds"] > sample["start"]
                    for section in old_plan
                    for sample in sources_cfg
                ):
                    raise ValueError(
                        "Tuning would overlap a previous fresh check. Use a new output folder."
                    )
                normalized_config["validation_samples"] = old_plan
                # New sources still need a fresh section, even on a shallower rerun.
                existing_result["validation_required"] = max(
                    int(existing_result.get("validation_required", 0)),
                    len({Path(s["path"]).resolve() for s in sources_cfg}),
                )
            # Keep the finest measured cadence when a shallower pass adds an encoder.
            # Leave its budget and candidate list alone.
            for t in existing_result.get("trials", []):
                step = t.get("subsample")
                if (
                    t.get("stage", "tuning") == "tuning"
                    and _scored(t)
                    and type(step) is int
                    and step in (1, 2)
                    and step < normalized_config["subsample"]
                ):
                    normalized_config.update(
                        subsample=step, include_ssim=True, count_frames=step == 1
                    )
                    use_fast_prescreen = False
            result = existing_result
            result["config"] = normalized_config
            result["status"] = "running"
        else:
            result = {
                "version": 1,
                "identity": None,
                "config": normalized_config,
                "tools": {},
                "environment": {},
                "samples": [],
                "trials": [],
                "screening": [],
                "skipped": [],
                "status": "running",
                "strategy": "progressive",
                "depth_history": [],
                "validation_status": "not requested; measured starting points",
                "timing_scope": "Sequential measured encodes; fast source fingerprint + lossless reference SHA-256 verification.",
                "budget_scope": "wall clock including preparation, scoring, preset pack and report",
            }

        result["session_timing"] = timing
        published = False

        def publish(stage: str, **details: Any) -> None:
            nonlocal published
            transition(stage)
            payload = {
                "status": result["status"],
                "stage": stage,
                "depth": depth_name,
                "completed_trials": len(result["trials"]),
                "skipped_count": len(result["skipped"]),
                "elapsed_seconds": round(time.monotonic() - started, 2),
                "remaining_seconds": round(max(0.0, end - time.monotonic()), 2),
                "updated_at": datetime.now(timezone.utc).isoformat(),
                **details,
            }
            core.save(progress_path, payload)
            core.save(result_path, result)
            published = True
            emit({"type": "progress", **payload})

        token = deadline.set(work_end)
        try:
            hardware, environment, versions, source_fps = _checked_inputs(result)

            identity = core.fingerprint(
                {
                    "strategy": "progressive",
                    **({"search": search_config} if config.get("search") else {}),
                    "sources": source_fps,
                    "tools": versions,
                    "environment": environment,
                    "adapters": SPECS,
                    "samples": [
                        {k: s[k] for k in ("path", "start", "seconds") if k in s}
                        for s in sources_cfg
                    ],
                }
            )
            result.update(
                identity=identity,
                rec709_policy=core.REC709_POLICY,
                tools=versions,
                environment=environment,
                source_fingerprints={**result.get("source_fingerprints", {}), **source_fps},
            )
            if aliases := core.source_aliases(result["source_fingerprints"]):
                result["source_aliases"] = aliases
            if depth_name not in result.setdefault("depth_history", []):
                result["depth_history"].append(depth_name)

            # Determine encoders (hardware first).
            requested_encoders = config.get("encoders") or hardware["configured"]
            unknown_enc = [e for e in requested_encoders if e not in SPECS]
            if unknown_enc:
                raise ValueError(f"Unsupported encoder(s): {unknown_enc}")
            encoders = sorted(dict.fromkeys(requested_encoders), key=_encoder_sort_key)

            proposals: list[dict[str, Any]] = []
            if depth["validate_holdouts"]:
                paths = dict.fromkeys(str(Path(s["path"]).resolve()) for s in sources_cfg)
                durations = {
                    path: float(core.probe(Path(path), ffprobe)["format"]["duration"])
                    for path in paths
                }
                proposals = sampling.fresh_sections(sources_cfg, durations)
                saved_plan = normalized_config.get("validation_samples", [])
                if proposals[: len(saved_plan)] != saved_plan:
                    # Runs saved before the end gap keep the sections they started with.
                    proposals = validation_sections(sources_cfg, durations)
                if proposals[: len(saved_plan)] != saved_plan:
                    raise ValueError(
                        "The fresh sections changed. Use a new output folder to keep the old checks."
                    )
                if config.get("goal") and any("unavailable" in p for p in proposals):
                    raise ValueError(
                        "Insufficient non-overlapping footage for fresh checks. "
                        "Use shorter tuning scenes or a longer clip for each source."
                    )

            # Keep previous checks in every checkpoint, including cancellations before
            # the next validation phase. Selection below gets a tuning-only view.
            result.setdefault("validation_shortlist", [])
            result.setdefault("validation_required", 0)
            if result["validation_shortlist"]:
                _refresh_validation(result)
            elif depth["validate_holdouts"]:
                result["validation_status"] = "incomplete"
            result["preset_pack"] = {"quality_floor": saved_floor(result)}
            result.pop("pareto_analysis", None)
            publish("initialization")

            # Prepare tuning samples & lossless references.
            publish("preparation")
            contexts: dict[str, dict[str, Any]] = {}
            references: dict[str, tuple[Path, str]] = {}
            source_id_map = {
                k: f"source-{i + 1}" for i, k in enumerate(result["source_fingerprints"])
            }
            for idx, sample in enumerate(sources_cfg, 1):
                if stopped() or time.monotonic() >= work_end:
                    break
                sample_id = f"sample-{idx}"
                src_path = Path(sample["path"]).resolve()
                video = core.inspect_source(
                    src_path, float(sample["start"]), float(sample["seconds"]), ffprobe
                )
                ref_dir = output / sample_id
                ref_path, ref_sha = core.sample_reference_with_sha(
                    ref_dir,
                    src_path,
                    float(sample["start"]),
                    video,
                    ffmpeg,
                    max(1.0, work_end - time.monotonic()),
                )
                contexts[sample_id] = video
                references[sample_id] = (ref_path, ref_sha)
                if not any(s["id"] == sample_id for s in result["samples"]):
                    result["samples"].append(
                        {
                            "id": sample_id,
                            "source_id": source_id_map[str(src_path)],
                            "source_seconds": video["duration"],
                            "stage": "tuning",
                            "label": sample.get("label", src_path.name),
                            "start": float(sample["start"]),
                            "seconds": video["frames"] / float(Fraction(video["fps"])),
                            "video": video,
                            "original_bps": float(video.get("bit_rate", 0)),
                            "preview": core.preview(ffmpeg, ref_path, ref_dir / "original.jpg"),
                        }
                    )

            # Bounded capability checks (hardware first).
            publish("capability checks")
            cap_config = {
                **normalized_config,
                "variants": variants,
                "strategy": "fixed",
                "encoders": encoders,
                "fixed_settings": {e: [SPECS[e][1]] for e in encoders},
            }
            caps = availability(
                cap_config,
                seconds=min(30.0, max(1.0, work_end - time.monotonic())),
                hardware=hardware,
            )
            result["capabilities"] = caps
            if depth["validate_holdouts"]:
                validation_reserve = max(0.0, validation_end - time.monotonic()) * 0.3
                timing["validation_reserve_seconds"] = validation_reserve
                work_end -= validation_reserve
                deadline.set(work_end)
            unsupported_pairs = {
                (r["variant"], r["encoder"])
                for r in caps.get("checks", [])
                if r.get("status") == "unsupported"
            }

            subsample = int(normalized_config["subsample"])
            include_ssim = bool(normalized_config["include_ssim"])
            count_frames = bool(normalized_config["count_frames"])
            active_sample_ids = list(contexts.keys())
            first_sample = active_sample_ids[0] if active_sample_ids else None
            blocked: set[tuple[str, str]] = set(unsupported_pairs)
            active_lanes = {v["id"]: v for v in variants}
            active_config = {**normalized_config, "encoders": encoders}

            def active_trials() -> list[dict[str, Any]]:
                # Keep history in the report, but never let an inactive setting
                # eliminate a requested setting before the next phase.
                return [
                    t
                    for t in result["trials"]
                    if t.get("stage", "tuning") == "tuning"
                    and requested_setting(t, active_config)
                    and (t["variant"], t["encoder"]) not in blocked
                ]

            for variant, encoder in ((v["id"], e) for v in variants for e in encoders):
                if (variant, encoder) in unsupported_pairs:
                    reason = next(
                        (
                            r.get("reason", "Unsupported format")
                            for r in caps.get("checks", [])
                            if r["variant"] == variant
                            and r["encoder"] == encoder
                            and r["status"] == "unsupported"
                        ),
                        "Unsupported format",
                    )
                    if not any(
                        s.get("variant") == variant
                        and s.get("encoder") == encoder
                        and s.get("stage") == "capability"
                        for s in result["skipped"]
                    ):
                        entry = {
                            "stage": "capability",
                            "variant": variant,
                            "encoder": encoder,
                            "reason": reason,
                        }
                        result["skipped"].append(entry)
                        emit({"type": "skipped", **entry})

            cpu_vmaf = _cpu_vmaf(normalized_config, active_trials())

            def attempt_trial(
                sample_id: str,
                variant: dict[str, Any],
                encoder: str,
                effort: str,
                quality: int,
                stage: str = "tuning",
                scoring_mode: str | None = None,
            ) -> dict[str, Any] | None:
                nonlocal cpu_vmaf
                if stopped() or time.monotonic() >= work_end:
                    return None
                if (variant["id"], encoder) in blocked and stage == "tuning":
                    return None
                video = contexts[sample_id]
                sample = sources_cfg[int(sample_id.split("-")[-1]) - 1]
                ref_path, ref_sha = references[sample_id]
                effective_mode = scoring_mode or ("vmaf" if cpu_vmaf else "auto")
                try:
                    target = output_video(video, {**variant, "encoder": encoder})
                    transition("trial lookup")
                    measured_trial = _measure_trial(
                        result=result,
                        output=output,
                        cache_dir=cache_root,
                        sample_id=sample_id,
                        sample=sample,
                        video=video,
                        reference=ref_path,
                        ref_sha=ref_sha,
                        variant=variant,
                        target=target,
                        encoder=encoder,
                        effort=effort,
                        quality=quality,
                        stage=stage,
                        subsample=subsample,
                        include_ssim=include_ssim,
                        count_frames=count_frames,
                        hardware=hardware,
                        work_end=work_end,
                        emit=emit,
                        scoring_mode=effective_mode,
                    )
                    if vmaf_backend(measured_trial) == "libvmaf":
                        cpu_vmaf = True
                    if (
                        measured_trial.get("vmaf") is not None
                        and timing["first_score_seconds"] is None
                    ):
                        timing["first_score_seconds"] = time.monotonic() - started
                    transition("recording")
                    result["skipped"] = [
                        f
                        for f in result["skipped"]
                        if not (
                            f.get("stage") == stage
                            and f.get("sample") == sample_id
                            and f.get("quality") == quality
                            and _config_key(f) == (variant["id"], encoder, effort, quality)
                        )
                    ]
                    core.save(result_path, result)
                    return measured_trial
                except subprocess.TimeoutExpired:
                    return None
                except (ValueError, RuntimeError) as error:
                    entry = {
                        "stage": stage,
                        "sample": sample_id,
                        "variant": variant["id"],
                        "encoder": encoder,
                        "effort": effort,
                        "quality": quality,
                        "reason": str(error),
                    }
                    result["skipped"].append(entry)
                    emit({"type": "skipped", **entry})
                    if "preserve requested" in str(error) or "No capable devices" in str(error):
                        blocked.add((variant["id"], encoder))
                    return None

            def align_scorers() -> None:
                # A cached CPU score or CUDA fallback may arrive after a successful
                # GPU trial. Reuse that trial's video and give it the same scorer.
                if not cpu_vmaf:
                    return
                for t in active_trials():
                    if (
                        t["sample"] in contexts
                        and t.get("subsample") == subsample
                        and vmaf_backend(t) == "libvmaf_cuda"
                    ):
                        lane, enc, effort, q = _config_key(t)
                        attempt_trial(t["sample"], active_lanes[lane], enc, effort, q)

            def promote_xpsnr_candidates(per_encoder_limit: int) -> None:
                if not use_fast_prescreen or first_sample is None:
                    return
                publish("promoting_finalists")
                for variant in variants:
                    for encoder in encoders:
                        if stopped() or time.monotonic() >= work_end:
                            return
                        screened = [
                            t
                            for t in active_trials()
                            if t["sample"] == first_sample
                            and t["variant"] == variant["id"]
                            and t["encoder"] == encoder
                            and t.get("vmaf") is None
                            and t.get("xpsnr_y") is not None
                        ]
                        if not screened:
                            continue
                        # Promote highest XPSNR first (plus smallest file if limit >= 2).
                        picks = [max(screened, key=lambda t: float(t["xpsnr_y"]))]
                        if per_encoder_limit >= 2 and len(screened) > 1:
                            remaining = [t for t in screened if t["id"] != picks[0]["id"]]
                            if remaining:
                                picks.append(min(remaining, key=lambda t: int(t["bytes"])))
                        for pick in picks[:per_encoder_limit]:
                            if stopped() or time.monotonic() >= work_end:
                                return
                            attempt_trial(
                                first_sample,
                                variant,
                                encoder,
                                pick.get("effort", "balanced"),
                                int(pick["quality"]),
                            )

            if normalized_config.get("goal"):
                publish("search")
                search_variant = variants[0]

                def measure(sid: str, enc: str, profile: str, q: int) -> dict[str, Any] | None:
                    trial = attempt_trial(sid, search_variant, enc, profile, q)
                    if (
                        trial is None
                        or trial.get("stage", "tuning") != "tuning"
                        or trial["sample"] != sid
                        or _config_key(trial) != (search_variant["id"], enc, profile, q)
                    ):
                        return None
                    if config.get("search") and not _matches_plan(
                        trial, {"video": contexts[sid]}, {search_variant["id"]: search_variant}
                    ):
                        return None
                    return trial

                if result.get("discovery", {}).get("frozen"):
                    # Recheck the chosen encodes by hash, without exploring other settings.
                    frozen = result["discovery"]["winner"]
                    for sid in contexts:
                        if not measure(sid, frozen["encoder"], frozen["effort"], frozen["quality"]):
                            break
                else:
                    from .calibration import preferred_setting

                    def first_pass() -> None:
                        timing["first_provisional_seconds"] = time.monotonic() - started

                    if prior:
                        if (
                            prior["encoder"] not in encoders
                            or prior["effort"] not in normalized_config["efforts"]
                            or (
                                len(contexts) == len(sources_cfg)
                                and prior["scope"] != _prior_scope(result)
                            )
                        ):
                            raise ValueError(
                                "Incompatible --prior-run camera mode, purpose, format, hardware or tools"
                            )
                        preferred = {k: prior[k] for k in ("encoder", "effort", "quality")}
                    elif config.get("search") and "search_preference" in result:
                        preferred = result["search_preference"]
                    else:
                        preferred = preferred_setting(result, encoders)
                        if config.get("search") and len(contexts) == len(sources_cfg):
                            result["search_preference"] = preferred

                    result["discovery"] = search(
                        normalized_config,
                        [s for s in result["samples"] if s["id"] in contexts],
                        encoders,
                        measure,
                        lambda: stopped() or time.monotonic() >= work_end,
                        preferred=preferred,
                        first_pass=first_pass,
                        seconds_left=lambda: work_end - time.monotonic(),
                    )
                    timing["search_finished_seconds"] = time.monotonic() - started
                # Single-goal search replaces the four-goal exploration phases only.
                first_sample = None
                active_sample_ids = []

            # Phase A: Spaced anchor encodes on first scene (balanced effort, hardware first).
            if first_sample is not None:
                publish("anchors")
                for position in range(int(depth["anchors_per_encoder"])):
                    if stopped() or time.monotonic() >= work_end:
                        break
                    for variant in variants:
                        for encoder in encoders:
                            if stopped() or time.monotonic() >= work_end:
                                break
                            anchors = anchor_qualities(encoder, int(depth["anchors_per_encoder"]))
                            if position < len(anchors):
                                attempt_trial(
                                    first_sample,
                                    variant,
                                    encoder,
                                    "balanced",
                                    anchors[position],
                                    scoring_mode="fast" if use_fast_prescreen else None,
                                )

            # Phase B: 1-shot curve-fit predictions on first scene.
            targets = normalized_config["predict_targets"]
            if use_fast_prescreen and first_sample is not None:
                promote_xpsnr_candidates(per_encoder_limit=2 if targets else 1)
            if not config.get("goal"):
                align_scorers()
            if (
                first_sample is not None
                and targets
                and not stopped()
                and time.monotonic() < work_end
            ):
                publish("predictions")
                for target_vmaf in targets:
                    if stopped() or time.monotonic() >= work_end:
                        break
                    for variant in variants:
                        for encoder in encoders:
                            if stopped() or time.monotonic() >= work_end:
                                break
                            if (variant["id"], encoder) in blocked:
                                continue
                            points = [
                                (int(t["quality"]), float(t["vmaf"]))
                                for t in result["trials"]
                                if t.get("stage", "tuning") == "tuning"
                                and t["sample"] == first_sample
                                and t["variant"] == variant["id"]
                                and t["encoder"] == encoder
                                and t.get("effort", "balanced") == "balanced"
                                and t.get("vmaf") is not None
                            ]
                            _, _, low, high, _ = SPECS[encoder]
                            pred = predict_quality(
                                points,
                                float(target_vmaf),
                                low,
                                high,
                                inverted=encoder.endswith("_videotoolbox"),
                            )
                            if pred is not None:
                                attempt_trial(first_sample, variant, encoder, "balanced", pred)

            # Phase C: Extra effort profiles on frontier/winning encoders only.
            extra_efforts = [e for e in normalized_config["efforts"] if e != "balanced"]
            if (
                first_sample is not None
                and extra_efforts
                and not stopped()
                and time.monotonic() < work_end
            ):
                publish("efforts")
                first_trials = [t for t in active_trials() if t["sample"] == first_sample]
                frontier = _frontier_keys(first_trials)
                winning_pairs = list(dict.fromkeys((v, e) for v, e, _, _ in frontier))
                for variant_id, encoder in winning_pairs:
                    if stopped() or time.monotonic() >= work_end:
                        break
                    variant = active_lanes[variant_id]
                    allowed = available_efforts(encoder)
                    for effort in extra_efforts:
                        if stopped() or time.monotonic() >= work_end:
                            break
                        if effort not in allowed:
                            continue
                        # Pick anchor from best balanced trial near VMAF 93 (or median balanced quality).
                        balanced = [
                            t
                            for t in first_trials
                            if t["variant"] == variant_id
                            and t["encoder"] == encoder
                            and t.get("effort", "balanced") == "balanced"
                            and t.get("vmaf") is not None
                        ]
                        if not balanced:
                            continue
                        seed_q = int(min(balanced, key=lambda t: abs(t["vmaf"] - 93.0))["quality"])
                        attempt_trial(first_sample, variant, encoder, effort, seed_q)
                        if targets and not stopped() and time.monotonic() < work_end:
                            anchors = anchor_qualities(encoder, 2)
                            second_q = next((q for q in anchors if q != seed_q), None)
                            if second_q is not None:
                                attempt_trial(first_sample, variant, encoder, effort, second_q)
                            pts = [
                                (int(t["quality"]), float(t["vmaf"]))
                                for t in result["trials"]
                                if t.get("stage", "tuning") == "tuning"
                                and t["sample"] == first_sample
                                and t["variant"] == variant_id
                                and t["encoder"] == encoder
                                and t.get("effort", "balanced") == effort
                                and t.get("vmaf") is not None
                            ]
                            _, _, low, high, _ = SPECS[encoder]
                            pred = predict_quality(
                                pts,
                                93.0,
                                low,
                                high,
                                inverted=encoder.endswith("_videotoolbox"),
                            )
                            if pred is not None:
                                attempt_trial(first_sample, variant, encoder, effort, pred)

            # Phase D: Additional scenes check scene-1 frontier configs.
            if len(active_sample_ids) > 1 and not stopped() and time.monotonic() < work_end:
                publish("multi_scene")
                first_trials = [t for t in active_trials() if t["sample"] == first_sample]
                frontier = _frontier_keys(first_trials)
                for sample_id in active_sample_ids[1:]:
                    for variant_id, encoder, effort, quality in sorted(frontier):
                        if stopped() or time.monotonic() >= work_end:
                            break
                        attempt_trial(sample_id, active_lanes[variant_id], encoder, effort, quality)

            # Upgrades can retain an earlier target prediction that is no longer probed.
            # Re-score it before seeing any holdouts. A changed score can change the pack.
            if not config.get("goal"):
                align_scorers()
                attempted: set[tuple[str, str, str, int]] = set()
                while not stopped() and time.monotonic() < work_end:
                    active = active_trials()
                    sparse_trials = {
                        (_config_key(t), t["sample"])
                        for t in active
                        if t.get("subsample", 1) > subsample
                    }
                    sparse = {key for key, _ in sparse_trials} - attempted
                    if not sparse:
                        break
                    # Old sparse scores may nominate an encode for rescoring. The
                    # public pack only compares settings with matched scoring.
                    groups: dict[str, list[dict[str, Any]]] = {}
                    tuning_view = _tuning_view({**result, "trials": active})
                    for row in aggregate_configs(tuning_view):
                        groups.setdefault(row["variant"], []).append(row)
                    screening = {
                        lane: _select_pack_slots(
                            tuning_view, rows, quality_floor=saved_floor(result), screening=True
                        )
                        for lane, rows in groups.items()
                    }
                    needed = sparse.intersection(
                        _config_key(c) for c in _validation_candidates({"variants": screening})
                    )
                    if not needed:
                        break
                    attempted.update(needed)
                    for lane, enc, effort, q in sorted(needed):
                        for sid in active_sample_ids:
                            if ((lane, enc, effort, q), sid) in sparse_trials:
                                attempt_trial(sid, active_lanes[lane], enc, effort, q)

            # Phase E: Fresh holdout validation (thorough tier only).
            tuning_exhausted = time.monotonic() >= work_end
            work_end = validation_end
            deadline.set(work_end)
            has_candidate = not config.get("goal") or result["discovery"]["winner"] is not None
            if not has_candidate:
                result["validation_status"] = "no tuning candidate to validate"
            if (
                depth["validate_holdouts"]
                and has_candidate
                and not stopped()
                and time.monotonic() < work_end
            ):
                publish("validation")
                validation_start = time.monotonic()
                if any("unavailable" in p for p in proposals):
                    result["validation_status"] = (
                        "unavailable: insufficient non-overlapping footage"
                    )
                    result["validation_required"] = 0
                else:
                    # Freeze the candidates from tuning scores alone. A previous
                    # fresh failure must never send the search to a different setting.
                    selection = _tuning_view({**result, "trials": active_trials()})
                    selection["status"] = "selecting"
                    tentative_pack = build_preset_pack(selection, quality_floor=saved_floor(result))
                    shortlist = _validation_candidates(tentative_pack)
                    if shortlist:
                        timing.setdefault("first_provisional_seconds", time.monotonic() - started)
                    elif not result["validation_shortlist"]:
                        result["validation_status"] = "no tier-meeting candidates to validate"
                    val_refs: dict[str, tuple[Path, str, dict[str, Any], dict[str, Any]]] = {}
                    new_sections: list[dict[str, Any]] = []
                    for vidx, section in enumerate(proposals if shortlist else [], 1):
                        vid = f"validation-{vidx}"
                        if stopped() or time.monotonic() >= work_end:
                            break
                        vpath = Path(section["path"]).resolve()
                        vref_dir = output / vid
                        # A numbered reference can outlive its interval when tuning expands.
                        marker = vref_dir / "section.json"
                        cached_section = (
                            json.loads(marker.read_text(encoding="utf-8"))
                            if marker.exists()
                            else prior_holdouts.get(vid)
                        )
                        if (vref_dir / "reference.mkv").exists() and cached_section != section:
                            result["skipped"].append(
                                {
                                    "stage": "validation",
                                    "sample": vid,
                                    "reason": "Cached holdout interval changed or unverified. Use a new output folder.",
                                }
                            )
                            continue
                        core.save(marker, section)
                        try:
                            vvideo = core.inspect_source(
                                vpath, float(section["start"]), float(section["seconds"]), ffprobe
                            )
                            vref, vref_sha = core.sample_reference_with_sha(
                                vref_dir,
                                vpath,
                                float(section["start"]),
                                vvideo,
                                ffmpeg,
                                max(1.0, work_end - time.monotonic()),
                            )
                        except subprocess.TimeoutExpired as error:
                            result["skipped"].append(
                                {
                                    "stage": "validation",
                                    "sample": vid,
                                    "reason": str(error),
                                    "terminal": False,
                                }
                            )
                            break
                        val_refs[vid] = (vref, vref_sha, vvideo, section)
                        result["skipped"] = [
                            f
                            for f in result["skipped"]
                            if not (
                                f.get("stage") == "validation"
                                and f.get("sample") == vid
                                and "quality" not in f
                            )
                        ]
                        if not any(s["id"] == vid for s in result["samples"]):
                            new_sections.append(
                                {
                                    "id": vid,
                                    "source_id": source_id_map.get(str(vpath), vid),
                                    "source_seconds": vvideo["duration"],
                                    "stage": "validation",
                                    "label": f"{vpath.name} (holdout)",
                                    "start": float(section["start"]),
                                    "seconds": vvideo["frames"] / float(Fraction(vvideo["fps"])),
                                    "video": vvideo,
                                    "original_bps": float(vvideo.get("bit_rate", 0)),
                                    "preview": core.preview(
                                        ffmpeg, vref, vref_dir / "original.jpg"
                                    ),
                                }
                            )
                    # Commit the new shortlist only when a check can actually start.
                    # Retain the history for other settings and inactive lanes.
                    if shortlist and val_refs and not stopped() and time.monotonic() < work_end:
                        result["samples"].extend(new_sections)
                        result["config"]["validation_samples"] = proposals
                        result["validation_required"] = len(proposals)
                        keys = {_config_key(c) for c in shortlist}
                        retained = []
                        for old in result["validation_shortlist"]:
                            if _config_key(old) in keys:
                                continue
                            if requested_setting(old, active_config):
                                old["superseded"] = True
                            retained.append(old)
                        result["validation_shortlist"] = [*shortlist, *retained]
                        if config.get("goal"):
                            result["discovery"]["frozen"] = True
                        _refresh_validation(result)
                        core.save(result_path, result)
                    else:
                        shortlist = []
                    for slot in shortlist:
                        variant = next((v for v in variants if v["id"] == slot["variant"]), None)
                        if variant is None:
                            continue
                        for vid, (vref, vref_sha, vvideo, section) in val_refs.items():
                            if stopped() or time.monotonic() >= work_end:
                                break
                            try:
                                vtarget = output_video(
                                    vvideo, {**variant, "encoder": slot["encoder"]}
                                )
                                _measure_trial(
                                    result=result,
                                    output=output,
                                    cache_dir=cache_root,
                                    sample_id=vid,
                                    sample=section,
                                    video=vvideo,
                                    reference=vref,
                                    ref_sha=vref_sha,
                                    variant=variant,
                                    target=vtarget,
                                    encoder=slot["encoder"],
                                    effort=slot["effort"],
                                    quality=int(slot["quality"]),
                                    stage="validation",
                                    subsample=1,
                                    include_ssim=True,
                                    count_frames=True,
                                    hardware=hardware,
                                    work_end=work_end,
                                    emit=emit,
                                )
                                result["skipped"] = [
                                    f
                                    for f in result["skipped"]
                                    if not (
                                        f.get("stage") == "validation"
                                        and f.get("sample") == vid
                                        and f.get("quality") == slot["quality"]
                                        and _config_key(f) == _config_key(slot)
                                    )
                                ]
                            except (ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
                                failure = {
                                    **slot,
                                    "stage": "validation",
                                    "sample": vid,
                                    "reason": str(error),
                                    "terminal": not isinstance(error, subprocess.TimeoutExpired),
                                }
                                result["skipped"].append(failure)
                                emit({"type": "skipped", **failure})
                            _refresh_validation(result)
                            core.save(result_path, result)

                timing["validation_seconds"] = time.monotonic() - validation_start

            # Finalize status, Preset Pack, and standalone offline report.
            transition("pack")
            deadline.set(None)
            if stopped():
                result["status"] = "interrupted"
            elif tuning_exhausted or time.monotonic() >= work_end:
                result["status"] = "budget_exhausted"
            else:
                result["status"] = "completed"

            tuning_trials = [t for t in result["trials"] if t.get("stage", "tuning") == "tuning"]
            result["review_candidates"] = [
                {"variant": v, "encoder": e, "effort": ef, "quality": q}
                for v, e, ef, q in _frontier_keys(tuning_trials)
            ]
            result["telemetry"] = aggregate_telemetry(
                [t["telemetry"] for t in result["trials"] if t.get("telemetry")]
            )
            warnings: list[str] = []
            if subsample < depth["subsample"]:
                frequency = "every frame" if subsample == 1 else f"every {subsample} frames"
                warnings.append(
                    f"Scoring {frequency} to match earlier measurements in this folder. "
                    "The requested time budget still applies."
                )
            uncovered = max((s.get("untested_groups", 0) for s in sources_cfg), default=0)
            untested = max((s.get("untested_sources", 0) for s in sources_cfg), default=0)
            if uncovered or untested:
                warnings.append(
                    f"Scene selection left {untested} source(s) and {uncovered} recording mode(s) untested. Results cover selected sections only."
                )
            if result["telemetry"].get("throttled"):
                reasons_text = ", ".join(result["telemetry"].get("throttle_reasons", []))
                warnings.append(
                    f"Hardware throttling detected during encoding ({reasons_text}). "
                    "Longer archive jobs may encode slower than these short samples."
                )
            decision = result.get("discovery", {})
            if decision.get("search_complete") is False and decision.get("frozen"):
                warnings.append(
                    "Search incomplete. Fresh validation covers the frozen setting only. "
                    "Use a new output folder to compare more settings. Matching trials can be reused."
                )
            elif result["status"] == "budget_exhausted":
                warnings.append(
                    "Wall-clock budget exhausted before all planned trials finished; "
                    "rerun the same command with a larger --budget to continue from cache."
                )
            if any(
                "422" in str(s.get("video", {}).get("pix_fmt", ""))
                for s in result.get("samples", [])
            ) and any(s.get("stage") == "capability" for s in result.get("skipped", [])):
                warnings.append(
                    "4:2:2 footage excluded some GPU/AV1 encoders in Match source; "
                    "add --lane 420-10-original to explicitly compare 10-bit 4:2:0."
                )
            result["warnings"] = warnings
            result["scoring_backends"] = backends
            sample_clips = [
                {
                    "name": Path(s.get("label", "")).name or s.get("id", ""),
                    "path": s.get("video", {}).get("path", ""),
                    **s.get("video", {}),
                }
                for s in result.get("samples", [])
                if s.get("stage", "tuning") == "tuning"
            ]
            result["advisories"] = collect_advisories(
                clips=sample_clips,
                encoders=encoders,
                output_dir=output,
                telemetry=result["telemetry"],
            )
            _refresh_validation(result)
            result["preset_pack"] = build_preset_pack(result, quality_floor=saved_floor(result))
            result["pareto_analysis"] = result["preset_pack"].get("pareto_analysis")
            if config.get("goal"):
                describe_choice(result)
            timing["pack_seconds"] = time.monotonic() - started
            timing["qualified_seconds"] = (
                timing["pack_seconds"]
                if any(
                    s["evidence_status"] == "validated" and s["met_tier"]
                    for s in result["preset_pack"]["slots"]
                )
                else None
            )
            result["session_seconds"] = time.monotonic() - started
            result["budget_overrun_seconds"] = max(0.0, result["session_seconds"] - budget_seconds)
            emit({"type": "pack", "preset_pack": result["preset_pack"]})
            publish("report")
            from .report import write_report

            write_report(result, output)
            result["session_seconds"] = time.monotonic() - started
            result["budget_overrun_seconds"] = max(0.0, result["session_seconds"] - budget_seconds)
            publish("finished")
            emit(
                {
                    "type": "done",
                    "status": result["status"],
                    "output": str(output),
                    "report": str(output / "report.html"),
                    "completed_trials": len(result["trials"]),
                    "preset_pack": result["preset_pack"],
                }
            )
            return result
        except (Exception, KeyboardInterrupt) as error:
            result["status"] = "interrupted" if isinstance(error, KeyboardInterrupt) else "failed"
            if isinstance(error, subprocess.TimeoutExpired) and time.monotonic() >= work_end:
                result["status"] = "budget_exhausted"
            if published:
                # Retain only the last coherent measurements. An early identity mismatch
                # must leave an existing project untouched.
                checkpoint = json.loads(result_path.read_text(encoding="utf-8"))
                checkpoint["status"] = result["status"]
                core.save(result_path, checkpoint)
            core.save(progress_path, {"status": result["status"], "error": str(error)})
            emit({"type": "error", "message": str(error)})
            raise
        finally:
            deadline.reset(token)


def refine_progressive(
    output: Path,
    *,
    variant_id: str,
    encoder: str,
    effort: str = "balanced",
    quality: int | None = None,
    target_vmaf: float | None = None,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Encode one additional refined point into an existing progressive run and rebuild its pack."""
    output = output.resolve()
    result_path = output / "results.json"
    if not result_path.is_file():
        raise ValueError("No results.json found in run directory")
    if encoder not in SPECS:
        raise ValueError(f"Unsupported encoder: {encoder}")
    if effort not in EFFORTS:
        raise ValueError(f"Unsupported effort: {effort}")
    cache_root = _default_cache_dir(cache_dir)

    with locked(output):
        result = json.loads(result_path.read_text(encoding="utf-8"))
        config = result["config"]
        if config.get("goal"):
            raise ValueError(
                "A single-goal shortlist is frozen. Use a new folder for another search."
            )
        variants = format_variants(config)
        variant = next((v for v in variants if v["id"] == variant_id), None)
        if variant is None:
            raise ValueError(f"Unknown variant: {variant_id}")
        _, _, low, high, _ = SPECS[encoder]
        tuning_samples = [s for s in result["samples"] if s.get("stage", "tuning") == "tuning"]
        if not tuning_samples:
            raise ValueError("No tuning samples available in run")

        chosen_q = quality
        if chosen_q is None:
            if target_vmaf is None:
                raise ValueError("Provide either quality or target_vmaf")
            first_sid = tuning_samples[0]["id"]
            pts = [
                (int(t["quality"]), float(t["vmaf"]))
                for t in result["trials"]
                if t.get("stage", "tuning") == "tuning"
                and t["sample"] == first_sid
                and t["variant"] == variant_id
                and t["encoder"] == encoder
                and t.get("effort", "balanced") == effort
                and t.get("vmaf") is not None
            ]
            chosen_q = predict_quality(
                pts,
                float(target_vmaf),
                low,
                high,
                inverted=encoder.endswith("_videotoolbox"),
            )
            if chosen_q is None:
                return {
                    "added": [],
                    "preset_pack": build_preset_pack(result, quality_floor=saved_floor(result)),
                    "note": "No unmeasured quality step needed.",
                }

        if not low <= int(chosen_q) <= high:
            raise ValueError(f"Quality {chosen_q} outside {encoder} range {low}..{high}")

        hardware, _, _, _ = _checked_inputs(result)
        subsample = int(config.get("subsample", 4))
        include_ssim = bool(config.get("include_ssim", False))
        count_frames = bool(config.get("count_frames", False))
        added: list[dict[str, Any]] = []
        work_end = time.monotonic() + 300.0
        for sample_meta in tuning_samples:
            sid = sample_meta["id"]
            idx = int(sid.split("-")[-1]) - 1
            sample_cfg = config["samples"][idx]
            ref_path = output / sid / "reference.mkv"
            video = sample_meta["video"]
            ref_sha = core.reference_sha(ref_path, video)
            if ref_sha is None:
                raise ValueError(f"Reference missing or changed for {sid}")
            target = output_video(video, {**variant, "encoder": encoder})
            trial = _measure_trial(
                result=result,
                output=output,
                cache_dir=cache_root,
                sample_id=sid,
                sample=sample_cfg,
                video=video,
                reference=ref_path,
                ref_sha=ref_sha,
                variant=variant,
                target=target,
                encoder=encoder,
                effort=effort,
                quality=int(chosen_q),
                stage="tuning",
                subsample=subsample,
                include_ssim=include_ssim,
                count_frames=count_frames,
                hardware=hardware,
                work_end=work_end,
                emit=lambda _event: None,
                scoring_mode="vmaf" if _cpu_vmaf(config, result["trials"]) else "auto",
            )
            added.append(trial)
        _refresh_validation(result)
        result["preset_pack"] = build_preset_pack(result, quality_floor=saved_floor(result))
        result["pareto_analysis"] = result["preset_pack"]["pareto_analysis"]
        core.save(result_path, result)
        from .report import write_report

        write_report(result, output)
        return {"added": added, "quality": int(chosen_q), "preset_pack": result["preset_pack"]}
