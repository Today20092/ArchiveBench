"""The quality slider with moving clips, and personal VMAF floor profiles."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import statistics
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any

from . import core
from .locks import locked
from .encoders import SPECS, available_efforts
from .optimization import matched_scoring
from .progressive import (
    aggregate_configs,
    build_preset_pack,
    make_slot_preset,
    save_pack_to_library,
)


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
    preference: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist the user's personal VMAF floor without altering hardware fingerprints."""
    clamped = max(75.0, min(99.0, float(floor)))
    path = _profile_file(profile_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    history = (load_eye_profile(path) or {}).get("preferences", {})
    if not isinstance(history, dict):
        history = {}
    if preference:
        history[core.fingerprint(preference["scope"])] = {
            **preference,
            "floor": clamped,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
    record = {
        "version": 1,
        "preferences": history,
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


# Purposes a chosen setting can be saved for: id -> preset label.
PURPOSES = {
    "keep": "Footage to keep",
    "edit": "Footage to edit again",
    "client": "Client work",
}


def preference_scope(result: dict, purpose: str, variant_id: str) -> dict | None:
    """Match a camera mode and output policy independently of project, path and old scores."""
    if purpose not in PURPOSES:
        raise ValueError("Choose keep, edit or client")
    variant = next((v for v in result["config"].get("variants", []) if v["id"] == variant_id), None)
    if not variant:
        return None
    modes = {}
    for sample in result.get("samples", []):
        if sample.get("stage", "tuning") != "tuning":
            continue
        video = sample.get("video", {})
        if not all(video.get(k) for k in ("codec_name", "width", "height", "pix_fmt", "fps")):
            return None
        mode = {
            k: video.get(k)
            for k in (
                "codec_name",
                "width",
                "height",
                "pix_fmt",
                "fps",
                "color_transfer",
                "color_range",
                "color_primaries",
                "color_space",
            )
        }
        tags = video.get("tags", {})
        mode["model"] = tags.get("model") or tags.get("com.apple.quicktime.model")
        modes[core.fingerprint(mode)] = mode
    if not modes:
        return None
    return {
        "purpose": purpose,
        "modes": [modes[k] for k in sorted(modes)],
        "pixel_format": variant["pixel_format"],
        "resolution": variant.get("resolution", "original"),
    }


def preferred_setting(
    result: dict, encoders: list[str], profile_path: Path | None = None
) -> dict | None:
    config = result["config"]
    if not config.get("purpose") or "seed_quality" in config:
        return None
    scope = preference_scope(result, config["purpose"], config["variants"][0]["id"])
    history = (load_eye_profile(profile_path) or {}).get("preferences")
    if not scope or not isinstance(history, dict):
        return None
    entry = history.get(core.fingerprint(scope))
    if not isinstance(entry, dict) or entry.get("scope") != scope:
        return None
    encoder, effort, q = entry.get("encoder"), entry.get("effort"), entry.get("quality")
    if (
        encoder not in encoders
        or effort not in config["efforts"]
        or effort not in available_efforts(encoder)
        or type(q) is not int
        or not SPECS[encoder][2] <= q <= SPECS[encoder][3]
    ):
        return None
    return {"encoder": encoder, "effort": effort, "quality": q}


MAX_STOPS = 5
CLIP_SECONDS = 6
COLUMNS = 2


def _slider_stops(result: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The hardest scene, and up to five tested settings on it from smallest to best picture."""
    samples = {
        s["id"]: s for s in result.get("samples", []) if s.get("stage", "tuning") == "tuning"
    }
    originals = [s["original_bps"] for s in samples.values() if s.get("original_bps", 0) > 0]
    original_rate = statistics.mean(originals) / 8 if originals else None
    rows = [
        row
        for row in aggregate_configs(result)
        if row["complete"]
        and row["video_bytes_per_second"]
        and (original_rate is None or row["video_bytes_per_second"] < original_rate)
        and all(t.get("output") and Path(t["output"]).is_file() for t in row["trials"])
    ]
    if not rows:
        raise ValueError("No tested setting with intact files makes this footage smaller")
    # One output format only, so the slider changes the compression and nothing else.
    variants = [row["variant"] for row in rows]
    variant = "match-source" if "match-source" in variants else statistics.mode(variants)
    matched, note = matched_scoring(
        [r for r in rows if r["variant"] == variant],
        result.get("config", {}),
        status=result.get("status"),
    )
    if not matched:
        raise ValueError(note)
    frontier: list[dict[str, Any]] = []
    for row in sorted(
        matched,
        key=lambda r: (r["video_bytes_per_second"], -r["vmaf"]),
    ):
        if not frontier or row["vmaf"] > frontier[-1]["vmaf"]:
            frontier.append(row)
    if len(frontier) > MAX_STOPS:
        # Spread the stops over both size and quality.
        sizes = [math.log(r["video_bytes_per_second"]) for r in frontier]
        scores = [r["vmaf"] for r in frontier]
        places = [
            (size - sizes[0]) / (sizes[-1] - sizes[0])
            + (score - scores[0]) / (scores[-1] - scores[0])
            for size, score in zip(sizes, scores, strict=True)
        ]
        picked = {0, len(places) - 1}
        for i in range(1, MAX_STOPS - 1):
            wanted = 2 * i / (MAX_STOPS - 1)
            rest = set(range(len(places))) - picked
            picked.add(min(rest, key=lambda place: abs(places[place] - wanted)))
        frontier = [frontier[i] for i in sorted(picked)]
    hardest = min(
        samples,
        key=lambda sid: statistics.mean(
            t["vmaf"] for row in frontier for t in row["trials"] if t["sample"] == sid
        ),
    )
    return samples[hardest], frontier


def _even(value: float) -> int:
    return max(2, int(value) // 2 * 2)


def _render_stops(
    ffmpeg: str, clips: list[Path], video: dict[str, Any], session_dir: Path, timeout: float
) -> dict[str, dict[str, int]]:
    """Put every stop side by side in one video, so they always play in step."""
    width, height = int(video["width"]), int(video["height"])
    scale = min(1.0, 1280 / width, 1280 / height, math.sqrt(1.1e6 / (width * height)))
    tile = _even(width * scale), _even(height * scale)
    # Zoom shows real pixels, and always at least twice as close as the normal view.
    crop = _even(min(tile[0], width / 2)), _even(min(tile[1], height / 2))
    fps = Fraction(video["fps"])
    step = math.ceil(fps / 60)
    color = "out_range=tv:out_color_matrix=bt709,format=yuv420p,setsar=1"
    layout = "|".join(
        f"{'w0' if i % COLUMNS else '0'}_{'+'.join(['h0'] * (i // COLUMNS)) or '0'}"
        for i in range(len(clips))
    )
    stack = f"xstack=inputs={len(clips)}:layout={layout}:fill=black"
    graph = []
    for i in range(len(clips)):
        graph += [
            f"[{i}:v:0]select=not(mod(n\\,{step})),setpts=N/({fps / step}*TB),split[a{i}][b{i}]",
            f"[a{i}]scale={tile[0]}:{tile[1]}:{color}[n{i}]",
            f"[b{i}]scale={width}:{height},crop={crop[0]}:{crop[1]},scale={color}[z{i}]",
        ]
    for name in ("n", "z"):
        graph.append("".join(f"[{name}{i}]" for i in range(len(clips))) + f"{stack}[{name}]")

    views = {"normal": ("n", tile), "zoom": ("z", crop)}
    partial = {view: session_dir / f"{view}-{secrets.token_hex(4)}.part.mp4" for view in views}
    args = [ffmpeg, "-v", "error", "-nostdin", "-y"]
    for clip in clips:
        args += ["-i", str(clip)]
    args += ["-filter_complex", ";".join(graph)]
    for view, (name, _) in views.items():
        args += ["-map", f"[{name}]", "-map_metadata", "-1"]
        args += ["-r", str(fps / step), "-t", str(CLIP_SECONDS)]
        args += ["-c:v", "libx264", "-preset", "fast", "-crf", "14", "-pix_fmt", "yuv420p"]
        args += ["-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709"]
        args += ["-color_trc", "bt709", "-movflags", "+faststart", str(partial[view])]
    try:
        core.run(args, timeout=timeout)
        for view, path in partial.items():
            path.replace(session_dir / f"{view}.mp4")
    finally:
        for path in partial.values():
            path.unlink(missing_ok=True)
    return {view: {"width": size[0], "height": size[1]} for view, (_, size) in views.items()}


def prepare_eye_calibration(run_dir: Path, *, seconds: float = 300.0) -> dict[str, Any]:
    """Make the moving clips for the quality slider; an unchanged run reuses its earlier clips."""
    root = run_dir.resolve()
    result_path = root / "results.json"
    if not result_path.is_file():
        raise ValueError("No results.json found in run directory")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    config = result.get("config", {})
    sample, rows = _slider_stops(result)
    reference = root / sample["id"] / "reference.mkv"
    reference_sha = core.reference_sha(reference)
    if reference_sha is None:
        raise ValueError("Sample reference clip missing or modified")
    trials = [next(t for t in row["trials"] if t["sample"] == sample["id"]) for row in rows]

    identity = json.dumps(
        [
            "slider-2",
            reference_sha,
            [
                (t["sha256"], t["vmaf"], t.get("subsample"), t.get("scoring_backend"))
                for t in trials
            ],
        ]
    )
    session_id = hashlib.sha256(identity.encode()).hexdigest()[:12]
    session_dir = root / "calibration" / session_id
    session_path = session_dir / "stops.json"
    if session_path.is_file():
        session = json.loads(session_path.read_text(encoding="utf-8"))
        if all((root / view["path"]).is_file() for view in session["views"].values()):
            return session

    session_dir.mkdir(parents=True, exist_ok=True)
    stored = core.primary(core.probe(reference, config.get("ffprobe", "ffprobe")))
    video = {"width": stored["width"], "height": stored["height"], "fps": sample["video"]["fps"]}
    sizes = _render_stops(
        config.get("ffmpeg", "ffmpeg"),
        [*(Path(t["output"]) for t in trials), reference],
        video,
        session_dir,
        seconds,
    )
    original_rate = float(sample.get("original_bps") or 0) / 8
    stops = [
        {
            "id": f"s{i + 1}",
            "variant": row["variant"],
            "encoder": row["encoder"],
            "effort": row["effort"],
            "quality": row["quality"],
            "vmaf": round(row["vmaf"], 2),
            "bytes_per_second": row["video_bytes_per_second"],
        }
        for i, row in enumerate(rows)
    ]
    session = {
        "session_id": session_id,
        "scene": sample.get("label", sample["id"]),
        "columns": COLUMNS,
        "rows": math.ceil((len(stops) + 1) / COLUMNS),
        "views": {
            view: {"path": f"calibration/{session_id}/{view}.mp4", **size}
            for view, size in sizes.items()
        },
        "stops": [*stops, {"id": "original", "bytes_per_second": original_rate or None}],
    }
    core.save(session_path, session)
    return session


def submit_eye_calibration(
    run_dir: Path,
    session_id: str,
    stop_id: str,
    purpose: str,
    library_dir: Path,
    *,
    save_profile: bool = True,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Save the chosen setting as a preset and aim the Preset Pack at its quality."""
    root = run_dir.resolve()
    result_path = root / "results.json"
    if not re.fullmatch(r"[0-9a-f]{12}", session_id):
        raise ValueError("Invalid calibration session id")
    if purpose not in PURPOSES:
        raise ValueError(f"Purpose must be one of: {', '.join(PURPOSES)}")
    session_path = root / "calibration" / session_id / "stops.json"
    if not session_path.is_file():
        raise ValueError("Calibration session not found")
    stops = json.loads(session_path.read_text(encoding="utf-8"))["stops"]
    stop = next((s for s in stops if s["id"] == stop_id and s["id"] != "original"), None)
    if stop is None:
        raise ValueError("Choose one of the tested settings")

    with locked(root):
        result = json.loads(result_path.read_text(encoding="utf-8"))
        if result["config"].get("goal"):
            raise ValueError("Use a Preset Pack for calibration. A single-goal choice is frozen.")
        keys = ("variant", "encoder", "effort", "quality")
        row = next(
            (r for r in aggregate_configs(result) if all(r[k] == stop[k] for k in keys)), None
        )
        if row is None:
            raise ValueError("That setting is no longer in this run; open the slider again")
        # Round down, so the floor never excludes the setting that was just accepted.
        floor = max(75.0, min(99.0, math.floor(row["vmaf"] * 2) / 2))
        slot = {"id": purpose, "label": PURPOSES[purpose], "target_vmaf": floor}
        preset = make_slot_preset(result, row, slot)
        saved = save_pack_to_library({"slots": [{**row, **slot, "preset": preset}]}, library_dir)
        pack = build_preset_pack(result, quality_floor=floor)
        summary = {
            "session_id": session_id,
            "personal_vmaf_floor": floor,
            "purpose": purpose,
            "choice": stop,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        result["eye_calibration"] = summary
        result["preset_pack"] = pack
        result["pareto_analysis"] = pack.get("pareto_analysis")
        core.save(result_path, result)
        from .report import write_report

        write_report(result, root)

    if save_profile:
        scope = preference_scope(result, purpose, row["variant"])
        save_eye_profile(
            floor,
            source_run=str(root),
            note=preset["name"],
            profile_path=profile_path,
            preference=(
                {"scope": scope, **{k: row[k] for k in ("encoder", "effort", "quality")}}
                if scope and row["complete"]
                else None
            ),
        )
    return {**summary, "saved": saved[0], "preset_pack": pack}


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
    with locked(root):
        result = json.loads(result_path.read_text(encoding="utf-8"))
        if result["config"].get("goal"):
            raise ValueError("A single-goal floor is frozen. Use optimize for a stricter check.")
        pack = build_preset_pack(result, quality_floor=quality_floor)
        clamped = pack["quality_floor"]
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
