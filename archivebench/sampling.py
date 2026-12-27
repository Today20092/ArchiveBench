"""Sparse observations for choosing scenes, independent of benchmark scores."""

import math
import statistics
import subprocess
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from fractions import Fraction
from pathlib import Path
from typing import Any

from . import core
from .budget import timeout
from .validation import validation_sections

MAX_SCENES = 6
# A sixth of a Scout run's three minutes. Past it, no further window is opened.
SCAN_LIMIT_SECONDS = 30.0
# Opening a 4K camera clip takes 1 to 2 seconds, so a scan opens a few at once.
LOOKS_AT_ONCE = 4
LATE: Any = object()
# Smallest difference from the group's middle worth naming, in 8-bit luma steps.
OUTLIER_SIGNALS = {
    "brightness": ("brightness", 40),
    "detail": ("detail", 6),
    "motion": ("motion", 6),
    "shadow_variation": ("shadow variation", 4),
    "grain": ("grain or fine texture", 4),
}


def together(read: Callable[..., Any], jobs: list[tuple]) -> list[Any]:
    """`read` each job, a few at once; results keep the order of the jobs."""
    with ThreadPoolExecutor(LOOKS_AT_ONCE) as pool:
        # A thread starts without the caller's benchmark deadline, so pass it on.
        waiting = [pool.submit(copy_context().run, read, *job) for job in jobs]
        try:
            return [item.result() for item in waiting]
        except BaseException:
            pool.shutdown(cancel_futures=True)
            raise


def source_groups(sources: list[Path], ffprobe: str) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for path, info in zip(sources, together(core.probe, [(path, ffprobe) for path in sources])):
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
            timeout=timeout(10),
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


def grain(ffmpeg: str, path: Path, start: float) -> float | None:
    """What a 3x3 median removes from the middle of one full-size frame.

    Grain, noise and very fine texture all raise it; it does not tell them apart.
    """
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
                "1",
                "-vf",
                "crop=min(iw\\,640):min(ih\\,360),format=gray,"
                "split[a][b];[b]median=radius=1[m];[a][m]blend=all_mode=difference",
                "-f",
                "rawvideo",
                "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=timeout(10),
        ).stdout
    except OSError, subprocess.SubprocessError:
        return None
    return round(statistics.mean(data), 2) if data else None


def look(started: float, read: Callable[..., Any], jobs: list[tuple]) -> list[Any]:
    """`read` each job `together`; `LATE` where the scan's time ran out."""

    def one(*job: Any) -> Any:
        if time.monotonic() - started > SCAN_LIMIT_SECONDS:
            return LATE
        return read(*job)

    return together(one, jobs)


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


# Rounding a section to whole frames can ask for up to a frame and a half past its end.
END_GAP_SECONDS = 0.1


def fresh_sections(
    samples: list[dict[str, Any]], durations: dict[str, float]
) -> list[dict[str, Any]]:
    """Choose the fresh sections, clear of the last frames of a clip where there is room."""
    exact = validation_sections(samples, durations)
    clear = validation_sections(samples, {p: d - END_GAP_SECONDS for p, d in durations.items()})
    return [e if "unavailable" in c else c for c, e in zip(clear, exact)]


def _add_extreme(
    picks: list[dict[str, Any]],
    seen: list[dict[str, Any]],
    count: int,
    level,
    role: str,
    reason: str,
    margin: float,
) -> tuple[str | None, str]:
    """Append the window with the highest `level`, unless a pick already stands for it."""
    best = max(seen, key=level)
    picked = {(p["path"], p["start"]): f"scene-{i}" for i, p in enumerate(picks, 1)}
    near = max((w for w in seen if (w["path"], w["start"]) in picked), key=level, default=None)
    same_clip = [p for p in picks if p["path"] == best["path"]]
    [fresh] = validation_sections(
        [*same_clip, best], {str(Path(best["path"]).resolve()): best["duration"]}
    )
    # Within `margin` of a section that is already there, another encode adds little.
    if near and level(near) >= level(best) - margin * abs(level(best)):
        return (
            picked[near["path"], near["start"]],
            f"{reason}, or within {margin:.0%} of it; already suggested",
        )
    if count == 1 or len(picks) >= MAX_SCENES:
        return None, "Not added: the suggestions reached their limit"
    if "unavailable" in fresh:
        return None, "Not added: no room would remain for a separate fresh section"
    picks.append({**best, "role": role, "reason": reason})
    return f"scene-{len(picks)}", reason


def add_darkest(
    picks: list[dict[str, Any]], windows: list[dict[str, Any]], count: int
) -> dict[str, Any]:
    """Append the darkest observed window to `picks`, or say why it is not added.

    Low light is cheap to store, so activity and packet volume miss it, yet it can be the
    weakest section after encoding. The picks already there stay as they are: a resumed
    search compares their saved fields.
    """
    images = [w for w in windows if w["selection_method"] == "images"]
    unmeasured = len({w["path"] for w in windows}) - len({w["path"] for w in images})

    def darkness(window: dict[str, Any]) -> float:
        return -window["observations"]["brightness"]

    # A black frame holds no picture to judge.
    seen = [w for w in images if -darkness(w) >= 1]
    scene = None
    if not images:
        reason = "Not measured: no usable images"
    elif not seen:
        reason = "Not measured: every window looked at is black"
    else:
        scene, reason = _add_extreme(
            picks,
            seen,
            count,
            darkness,
            "darkest",
            f"Darkest of {len(seen)} windows looked at",
            0.05,
        )
    return {"scene": scene, "reason": reason, "clips_not_measured": unmeasured}


def add_grainiest(
    picks: list[dict[str, Any]],
    windows: list[dict[str, Any]],
    count: int,
    ffmpeg: str,
    started: float,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Append the window with the most grain, and list the windows the time limit left out.

    Motion and detail are read from 64x36 thumbnails, where grain averages away. Each
    measured window keeps its value as `grain` for `outliers`.
    """
    images = [w for w in windows if w["selection_method"] == "images"]
    skipped = []
    if count > 1:
        jobs = [(ffmpeg, Path(window["path"]), window["start"]) for window in images]
        for window, value in zip(images, look(started, grain, jobs)):
            if value is LATE:
                skipped.append(
                    {"path": window["path"], "start": window["start"], "signal": "grain"}
                )
                continue
            if value is not None:
                window["grain"] = value
    seen = [w for w in images if w.get("grain")]
    scene = None
    if count == 1:
        reason = "Not measured: one section was asked for"
    elif not seen:
        reason = "Not measured: no usable full-size frames"
    else:
        scene, reason = _add_extreme(
            picks,
            seen,
            count,
            lambda w: w["grain"],
            "grainiest",
            f"Most grain or fine texture of {len(seen)} windows looked at",
            # At 5%, weak noisy sections were dropped as already covered (#74).
            0.01,
        )
    unmeasured = len({w["path"] for w in windows}) - len({w["path"] for w in seen})
    return {"scene": scene, "reason": reason, "clips_not_measured": unmeasured}, skipped


def _stand_out(rows: list[dict[str, Any]], least: int) -> list[dict[str, Any]]:
    """Rows far from their group's middle: over three median deviations and the floor."""
    found: dict[int, list[str]] = {}
    for key, (name, floor) in OUTLIER_SIGNALS.items():
        have = [(i, row["values"][key]) for i, row in enumerate(rows) if key in row["values"]]
        if len(have) < least:
            continue
        middle = statistics.median(v for _, v in have)
        spread = statistics.median(abs(v - middle) for _, v in have)
        for i, value in have:
            if abs(value - middle) > max(floor, 3 * spread):
                side = "above" if value > middle else "below"
                found.setdefault(i, []).append(
                    f"{name} {value:g}, {side} the group's middle of {middle:g}"
                )
    return [{**rows[i]["where"], "reasons": reasons} for i, reasons in sorted(found.items())]


def outliers(windows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sections, and whole files, that differ strongly from others of their recording mode.

    A reason to test them separately, not a finding that they compress badly.
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for window in windows:
        if window["selection_method"] == "images":
            values = dict(window["observations"])
            if "grain" in window:
                values["grain"] = window["grain"]
            groups.setdefault(window["group"], []).append({**window, "values": values})
    found = []
    for rows in groups.values():
        sections = [
            {"values": r["values"], "where": {"path": r["path"], "start": r["start"]}} for r in rows
        ]
        files = []
        for path in dict.fromkeys(r["path"] for r in rows):
            own = [r["values"] for r in rows if r["path"] == path]
            keys = set.intersection(*(set(v) for v in own))
            files.append(
                {
                    "values": {k: round(statistics.median(v[k] for v in own), 2) for k in keys},
                    "where": {"path": path, "start": None},
                }
            )
        found += _stand_out(files, 3) + _stand_out(sections, 4)
    return found


def uncovered(picks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The parts of each sampled file that no suggested section covers."""
    found = []
    for path, duration in dict.fromkeys((p["path"], p["duration"]) for p in picks):
        gaps, end = [], 0.0
        for start, seconds in sorted(
            (p["start"], p["seconds"]) for p in picks if p["path"] == path
        ):
            if start - end > 0.05:
                gaps.append([round(end, 2), round(start, 2)])
            end = max(end, start + seconds)
        if duration - end > 0.05:
            gaps.append([round(end, 2), round(duration, 2)])
        found.append(
            {
                "path": path,
                "uncovered_seconds": round(sum(b - a for a, b in gaps), 2),
                "duration": round(duration, 2),
                "gaps": gaps,
            }
        )
    return found
