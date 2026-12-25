"""Blind A/B Eye Calibration, shadow-lift crop review, and personal VMAF floor profiles."""

from __future__ import annotations

import json
import math
import os
import random
import secrets
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any

from . import core
from .progressive import build_preset_pack


def _profile_file(profile_path: Path | None = None) -> Path:
    if profile_path is not None:
        return profile_path
    override = os.environ.get("ARCHIVEBENCH_PROFILE_PATH")
    if override:
        return Path(override)
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".config"))
    return base / "ArchiveBench" / "eye-profile.json"


def load_eye_profile(profile_path: Path | None = None) -> dict[str, Any] | None:
    """Load the saved personal VMAF floor profile, or None if not calibrated yet."""
    path = _profile_file(profile_path)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        floor = float(data["personal_vmaf_floor"])
        if not math.isfinite(floor):
            return None
        return data
    except OSError, ValueError, KeyError, TypeError:
        return None


def save_eye_profile(
    floor: float,
    *,
    source_run: str | None = None,
    note: str = "",
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Persist the user's personal VMAF floor without altering hardware fingerprints."""
    clamped = round(max(75.0, min(99.0, float(floor))) * 2.0) / 2.0
    path = _profile_file(profile_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "version": 1,
        "personal_vmaf_floor": clamped,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "source_run": source_run,
        "note": note,
    }
    core.save(path, record)
    return record


def clear_eye_profile(profile_path: Path | None = None) -> bool:
    path = _profile_file(profile_path)
    if path.is_file():
        path.unlink()
        return True
    return False


def _select_calibration_trials(
    result: dict[str, Any],
    tiers: tuple[float, ...],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    tuning_samples = [s for s in result.get("samples", []) if s.get("stage", "tuning") == "tuning"]
    if not tuning_samples:
        raise ValueError("No tuning samples available for Eye Calibration")
    sample = tuning_samples[0]
    scored = [
        t
        for t in result.get("trials", [])
        if t.get("stage", "tuning") == "tuning"
        and t.get("sample") == sample["id"]
        and t.get("vmaf") is not None
        and math.isfinite(float(t["vmaf"]))
        and Path(t["output"]).is_file()
    ]
    if len(scored) < 2:
        raise ValueError("Need at least two VMAF-scored trials with intact files to calibrate")

    chosen: list[dict[str, Any]] = []
    used_keys: set[tuple[str, str, int]] = set()
    used_vmafs: list[float] = []
    for target in tiers:
        candidates = [
            t
            for t in scored
            if (t["encoder"], t.get("effort", "balanced"), int(t["quality"])) not in used_keys
        ]
        if not candidates:
            break
        # Prefer distinct VMAF points when available.
        distinct = [
            t for t in candidates if all(abs(float(t["vmaf"]) - v) >= 1.0 for v in used_vmafs)
        ]
        pool = distinct if distinct else candidates
        pick = min(pool, key=lambda t: (abs(float(t["vmaf"]) - target), int(t["bytes"])))
        chosen.append(pick)
        used_keys.add((pick["encoder"], pick.get("effort", "balanced"), int(pick["quality"])))
        used_vmafs.append(float(pick["vmaf"]))
    chosen.sort(key=lambda t: float(t["vmaf"]))
    return sample, chosen


def _pick_common_worst_frame(chosen: list[dict[str, Any]]) -> int:
    common: set[int] | None = None
    for trial in chosen:
        idxs = {
            int(f["frame_index"])
            for f in trial.get("vmaf_frames", [])
            if isinstance(f.get("frame_index"), int) and math.isfinite(f["vmaf"])
        }
        if idxs:
            common = idxs if common is None else (common & idxs)
    if not common:
        return 0
    lowest = chosen[0]
    scored_common = [
        f
        for f in lowest.get("vmaf_frames", [])
        if isinstance(f.get("frame_index"), int)
        and int(f["frame_index"]) in common
        and math.isfinite(f["vmaf"])
    ]
    if not scored_common:
        return min(common)
    return int(
        min(scored_common, key=lambda f: (float(f["vmaf"]), int(f["frame_index"])))["frame_index"]
    )


def _extract_trio(
    ffmpeg: str,
    source: Path,
    frame_index: int,
    out_dir: Path,
    prefix: str,
    timeout: float,
) -> dict[str, Path]:
    full_path = out_dir / f"{prefix}-full.png"
    crop_path = out_dir / f"{prefix}-crop.png"
    push_path = out_dir / f"{prefix}-push.png"
    crop_expr = "crop=min(iw\\,960):min(ih\\,540):(iw-min(iw\\,960))/2:(ih-min(ih\\,540))/2"
    graph = (
        f"[0:v]select=eq(n\\,{frame_index}),split=3[a][b][c];"
        f"[b]{crop_expr}[bc];"
        f"[c]{crop_expr},eq=gamma=1.8:contrast=1.25:saturation=1.35[cp]"
    )
    core.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-i",
            str(source),
            "-filter_complex",
            graph,
            "-map",
            "[a]",
            "-frames:v",
            "1",
            "-fps_mode",
            "passthrough",
            str(full_path),
            "-map",
            "[bc]",
            "-frames:v",
            "1",
            "-fps_mode",
            "passthrough",
            str(crop_path),
            "-map",
            "[cp]",
            "-frames:v",
            "1",
            "-fps_mode",
            "passthrough",
            str(push_path),
        ],
        timeout=max(5.0, timeout),
    )
    return {"full": full_path, "crop": crop_path, "push": push_path}


def prepare_eye_calibration(
    run_dir: Path,
    *,
    seed: int | None = None,
    tiers: tuple[float, ...] = (86.0, 90.0, 94.0, 97.0),
    seconds: float = 60.0,
) -> dict[str, Any]:
    """Generate a blind A/B Eye Calibration set (zero VMAF/encoder details in the returned items)."""
    root = run_dir.resolve()
    result_path = root / "results.json"
    if not result_path.is_file():
        raise ValueError("No results.json found in run directory")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    ffmpeg = result.get("config", {}).get("ffmpeg", "ffmpeg")
    sample, chosen = _select_calibration_trials(result, tiers)
    ref_path = root / sample["id"] / "reference.mkv"
    if not ref_path.is_file() or core.reference_sha(ref_path) is None:
        raise ValueError("Sample reference clip missing or modified")

    frame_index = _pick_common_worst_frame(chosen)
    fps = Fraction(sample["video"]["fps"])
    frame_seconds = round(float(Fraction(frame_index, 1) / fps), 2)

    session_id = secrets.token_hex(6)
    session_dir = root / "calibration" / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    orig_assets = _extract_trio(ffmpeg, ref_path, frame_index, session_dir, "original", seconds)

    rng = random.Random(seed)
    order = list(chosen)
    rng.shuffle(order)

    orig_bps = float(sample.get("original_bps") or 0.0)
    sample_sec = float(sample.get("seconds") or 0.0)
    key_entries: list[dict[str, Any]] = []
    blind_items: list[dict[str, Any]] = []

    for idx, trial in enumerate(order):
        label = f"Sample {chr(ord('A') + idx)}"
        token = f"t{idx + 1}"
        cand_assets = _extract_trio(
            ffmpeg,
            Path(trial["output"]),
            frame_index,
            session_dir,
            token,
            seconds,
        )
        saving_pct = None
        if orig_bps > 0 and sample_sec > 0:
            saving_pct = round(
                (1.0 - (float(trial["bytes"]) * 8.0 / sample_sec) / orig_bps) * 100.0,
                1,
            )
        key_entries.append(
            {
                "token": token,
                "blind_label": label,
                "trial_id": trial["id"],
                "encoder": trial["encoder"],
                "effort": trial.get("effort", "balanced"),
                "quality": int(trial["quality"]),
                "vmaf": round(float(trial["vmaf"]), 2),
                "bytes": int(trial["bytes"]),
                "estimated_saving_percent": saving_pct,
            }
        )
        # Strict blind contract: NEVER include encoder, quality, VMAF, bitrate, or trial_id here.
        blind_items.append(
            {
                "token": token,
                "blind_label": label,
                "frame_index": frame_index,
                "seconds": frame_seconds,
                "original": {k: v.relative_to(root).as_posix() for k, v in orig_assets.items()},
                "candidate": {k: v.relative_to(root).as_posix() for k, v in cand_assets.items()},
            }
        )

    core.save(
        session_dir / "key.json",
        {
            "session_id": session_id,
            "frame_index": frame_index,
            "seconds": frame_seconds,
            "items": key_entries,
        },
    )
    return {
        "session_id": session_id,
        "frame_index": frame_index,
        "seconds": frame_seconds,
        "items": blind_items,
        "note": (
            "Metrics are hidden during calibration. Compare the 1:1 native detail crop "
            "and shadow-lift view, then mark whether each sample looks good enough for archiving."
        ),
    }


def submit_eye_calibration(
    run_dir: Path,
    session_id: str,
    verdicts: dict[str, str],
    *,
    save_profile: bool = True,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Score blind verdicts, compute a personal VMAF floor, and rebuild the Preset Pack."""
    root = run_dir.resolve()
    result_path = root / "results.json"
    if not result_path.is_file():
        raise ValueError("No results.json found in run directory")
    if not session_id or "/" in session_id or "\\" in session_id or ".." in session_id:
        raise ValueError("Invalid calibration session id")
    key_path = root / "calibration" / session_id / "key.json"
    if not key_path.is_file():
        raise ValueError("Calibration session not found")

    key_data = json.loads(key_path.read_text(encoding="utf-8"))
    items = list(key_data["items"])
    normalized: dict[str, str] = {}
    for item in items:
        tok = item["token"]
        raw = str(verdicts.get(tok, "")).strip().lower()
        if raw == "reject":
            raw = "too_soft"
        if raw not in ("acceptable", "too_soft"):
            raise ValueError(f"Verdict for {item['blind_label']} must be acceptable or too_soft")
        normalized[tok] = raw

    revealed = sorted(
        [{**item, "verdict": normalized[item["token"]]} for item in items],
        key=lambda x: float(x["vmaf"]),
    )
    acceptable = [r for r in revealed if r["verdict"] == "acceptable"]
    too_soft = [r for r in revealed if r["verdict"] == "too_soft"]

    if acceptable and not too_soft:
        raw_floor = float(min(r["vmaf"] for r in acceptable))
        floor_note = "Every shown sample looked acceptable; your floor was anchored at the lowest tested quality."
    elif too_soft and not acceptable:
        raw_floor = min(98.5, float(max(r["vmaf"] for r in too_soft)) + 1.5)
        floor_note = "Every shown sample showed visible loss; consider higher quality or keeping camera originals."
    else:
        highest_bad = max(float(r["vmaf"]) for r in too_soft)
        above_bad = [float(r["vmaf"]) for r in acceptable if float(r["vmaf"]) > highest_bad]
        raw_floor = min(above_bad) if above_bad else min(98.5, highest_bad + 1.5)
        floor_note = (
            "Set to the lowest acceptable sample above every sample where you spotted visible loss."
        )

    personal_floor = round(max(75.0, min(99.0, raw_floor)) * 2.0) / 2.0

    with core.locked(root):
        result = json.loads(result_path.read_text(encoding="utf-8"))
        default_pack = build_preset_pack(result, quality_floor=None)
        personal_pack = build_preset_pack(result, quality_floor=personal_floor)
        default_bal = next(
            (s for s in default_pack.get("slots", []) if s["id"] == "balanced"), None
        )
        personal_bal = next(
            (s for s in personal_pack.get("slots", []) if s["id"] == "balanced"), None
        )
        extra_saving_pct = None
        if (
            default_bal
            and personal_bal
            and default_bal.get("bytes", 0) > 0
            and personal_bal.get("bytes", 0) > 0
        ):
            extra_saving_pct = round(
                (1.0 - float(personal_bal["bytes"]) / float(default_bal["bytes"])) * 100.0,
                1,
            )
        summary = {
            "session_id": session_id,
            "personal_vmaf_floor": personal_floor,
            "default_vmaf_floor": 93.0,
            "extra_saving_vs_default_pct": extra_saving_pct,
            "note": floor_note,
            "revealed": revealed,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        result["eye_calibration"] = summary
        result["preset_pack"] = personal_pack
        result["pareto_analysis"] = personal_pack.get("pareto_analysis")
        core.save(result_path, result)
        from .report import write_report

        write_report(result, root)

    profile = (
        save_eye_profile(
            personal_floor,
            source_run=str(root),
            note=floor_note,
            profile_path=profile_path,
        )
        if save_profile
        else load_eye_profile(profile_path)
    )
    return {
        **summary,
        "profile": profile,
        "preset_pack": personal_pack,
        "pareto_analysis": personal_pack.get("pareto_analysis"),
    }


def apply_quality_floor(
    run_dir: Path,
    quality_floor: float | None,
    *,
    save_profile: bool = False,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Rebuild a run's Preset Pack around an explicit personal quality floor (or reset to default)."""
    root = run_dir.resolve()
    result_path = root / "results.json"
    if not result_path.is_file():
        raise ValueError("No results.json found in run directory")
    clamped = (
        round(max(75.0, min(99.0, float(quality_floor))) * 2.0) / 2.0
        if quality_floor is not None
        else None
    )
    with core.locked(root):
        result = json.loads(result_path.read_text(encoding="utf-8"))
        pack = build_preset_pack(result, quality_floor=clamped)
        result["preset_pack"] = pack
        result["pareto_analysis"] = pack.get("pareto_analysis")
        core.save(result_path, result)
        from .report import write_report

        write_report(result, root)
    profile = (
        save_eye_profile(
            clamped,
            source_run=str(root),
            note="Updated via quality floor slider",
            profile_path=profile_path,
        )
        if (save_profile and clamped is not None)
        else load_eye_profile(profile_path)
    )
    return {
        "quality_floor": clamped,
        "preset_pack": pack,
        "pareto_analysis": pack.get("pareto_analysis"),
        "profile": profile,
    }
