"""Sparse observations for choosing scenes, independent of benchmark scores."""

import math
import statistics
import subprocess
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

from . import core
from .budget import timeout
from .validation import validation_sections

MAX_SCENES = 6
# Sections that packet volume misses: cheap to store, yet often the weakest after encoding.
HARD_SECTIONS: dict[str, tuple[str, Callable[[dict[str, float]], float]]] = {
    "darkest": ("Darkest", lambda seen: seen["brightness"]),
    "flattest": (
        "Least detail for its brightness",
        lambda seen: seen["detail"] / seen["brightness"],
    ),
}


def source_groups(sources: list[Path], ffprobe: str) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for path in sources:
        info = core.probe(path, ffprobe)
        video = core.primary(info)
        fmt = info.get("format", {})
        duration = float(fmt.get("duration") or video.get("duration") or 0)
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError(f"Unknown duration for {path.name}. Choose a sample manually.")
        tags = {k.lower(): v for k, v in {**fmt.get("tags", {}), **video.get("tags", {})}.items()}
        camera = tags.get("com.apple.quicktime.model") or tags.get("model", "")
        fps = video.get("avg_frame_rate", "unknown")
        try:
            fps = str(Fraction(fps))
        except ValueError, ZeroDivisionError:
            pass
        pixel = video.get("pix_fmt", "unknown")
        group = " ".join(
            filter(
                None,
                [
                    camera,
                    video.get("codec_name"),
                    f"{video.get('width')}x{video.get('height')}",
                    pixel,
                    f"{fps} fps",
                    video.get("color_transfer"),
                    video.get("field_order"),
                ],
            )
        )
        groups.setdefault(group, []).append(
            {
                "path": str(path),
                "duration": duration,
                "pix_fmt": pixel,
                "group": group,
            }
        )
    return groups


def observe(ffmpeg: str, path: Path, start: float) -> dict[str, float] | None:
    """Two adjacent small luma frames. Shadow variation also includes texture."""
    width, height = 64, 36
    size = width * height
    try:
        data = subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-nostdin",
                "-ss",
                str(start),
                "-i",
                str(path),
                "-an",
                "-frames:v",
                "2",
                "-vf",
                f"scale={width}:{height},format=gray",
                "-f",
                "rawvideo",
                "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=timeout(5),
        ).stdout
    except OSError, subprocess.SubprocessError:
        return None
    if len(data) != 2 * size:
        return None
    frame = data[:size]
    differences = [abs(v - frame[i - 1]) for i, v in enumerate(frame) if i % width]
    motion = [abs(a - b) for a, b in zip(frame, data[size:])]
    return {
        "brightness": round(statistics.mean(frame), 2),
        "detail": round(statistics.mean(differences), 2),
        "motion": round(statistics.mean(motion), 2),
        "shadow_variation": round(sum(d for d, v in zip(motion, frame) if v < 64) / size, 2),
    }


def rank_windows(
    windows: dict[float, dict[str, float]], demanding_first: bool
) -> list[dict[str, Any]]:
    """Alternate typical and demanding windows without selecting an interval twice."""
    keys = next(iter(windows.values())).keys()
    medians = {k: statistics.median(v[k] for v in windows.values()) for k in keys}
    spans = {
        k: max(v[k] for v in windows.values()) - min(v[k] for v in windows.values()) or 1
        for k in keys
    }
    method = "packets" if "packet_bytes" in keys else "images"
    demand = {
        s: sum(v[k] / spans[k] for k in keys if k != "brightness") for s, v in windows.items()
    }
    picks = []
    remaining = dict(windows)
    while remaining:
        if demanding_first:
            start = max(remaining, key=demand.__getitem__)
            reason = (
                "Higher packet volume"
                if method == "packets"
                else "Higher motion, detail or shadow variation"
            )
        else:
            start = min(
                remaining,
                key=lambda s: (
                    sum(abs(remaining[s][k] - medians[k]) / spans[k] for k in keys),
                    demand[s],
                ),
            )
            reason = (
                "Near median packet volume"
                if method == "packets"
                else "Near typical brightness, detail and motion"
            )
        if len(windows) == 1:
            reason = "Only one full interval fits"
            demanding_first = False
        elif demanding_first and demand[start] <= min(demand.values()):
            reason = "Additional interval with similar or lower measured activity"
            demanding_first = False
        picks.append(
            {
                "start": start,
                "role": "demanding" if demanding_first else "representative",
                "reason": reason,
                "selection_method": method,
                "observations": remaining.pop(start),
            }
        )
        demanding_first = not demanding_first
    return picks


def add_hard_sections(
    picks: list[dict[str, Any]], windows: list[dict[str, Any]], count: int
) -> dict[str, dict[str, Any]]:
    """Append the darkest and flattest observed window to `picks`; say why when one is not added.

    The picks already there stay as they are: a resumed search compares their saved fields.
    """
    images = [w for w in windows if w["selection_method"] == "images"]
    unmeasured = len({w["path"] for w in windows}) - len({w["path"] for w in images})
    # A black frame holds no picture to judge.
    seen = [w for w in images if w["observations"]["brightness"] >= 1]
    picked = {(p["path"], p["start"]): f"scene-{i}" for i, p in enumerate(picks, 1)}
    found = {}
    for role, (title, measure) in HARD_SECTIONS.items():
        scene = None
        if not images:
            reason = "Not measured: no usable images"
        elif not seen:
            reason = "Not measured: every window looked at is black"
        else:
            best = min(seen, key=lambda w: measure(w["observations"]))
            level = measure(best["observations"])
            near = min(
                (w for w in seen if (w["path"], w["start"]) in picked),
                key=lambda w: measure(w["observations"]),
                default=None,
            )
            same_clip = [p for p in picks if p["path"] == best["path"]]
            [fresh] = validation_sections(
                [*same_clip, best], {str(Path(best["path"]).resolve()): best["duration"]}
            )
            reason = f"{title} of {len(seen)} windows looked at"
            # Within 5% of a section that is already there, another encode adds little.
            if near and level >= 0.95 * measure(near["observations"]):
                scene = picked[near["path"], near["start"]]
                reason += ", or within 5% of it; already suggested"
            elif count == 1 or len(picks) >= MAX_SCENES:
                reason = "Not added: the suggestions reached their limit"
            elif "unavailable" in fresh:
                reason = "Not added: no room would remain for a separate fresh section"
            else:
                picks.append({**best, "role": role, "reason": reason})
                scene = picked[best["path"], best["start"]] = f"scene-{len(picks)}"
        found[role] = {"scene": scene, "reason": reason, "clips_not_measured": unmeasured}
    return found
