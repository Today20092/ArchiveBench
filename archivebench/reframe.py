"""How much room a smaller picture leaves to reframe for a named delivery size.

Geometry only: nothing here judges quality, encodes, or changes a file.
"""

from __future__ import annotations

import re
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any

from .archive import candidates
from .core import crop, primary, probe, rotation
from .formats import RESOLUTIONS, output_video

SMALLER_SIZES = tuple(name for name, bounds in RESOLUTIONS.items() if bounds)


def _displayed(video: dict[str, Any]) -> tuple[Fraction, Fraction, bool, int]:
    """Width and height in square pixels as played, whether the pixel shape was stated, rotation."""
    top, bottom, left, right = crop(video) or (0, 0, 0, 0)
    width = video.get("width", 0) - left - right
    height = video.get("height", 0) - top - bottom
    if width <= 0 or height <= 0:
        raise ValueError("The file does not report a picture size")
    shape = video.get("sample_aspect_ratio", "0:1")
    try:
        pixel = Fraction(shape.replace(":", "/"))
    except ValueError, ZeroDivisionError:
        pixel = Fraction(0)
    # Players show an unstated pixel shape as square; the result says that it was not stated.
    width, height = width * (pixel or 1), Fraction(height)
    turn = rotation(video)
    if turn % 90:
        raise ValueError(f"The picture is rotated {turn} degrees, not a quarter turn")
    if turn % 180:
        width, height = height, width
    return width, height, bool(pixel), turn


def _room(
    width: Fraction, height: Fraction, delivery: tuple[int, int], position: tuple | None
) -> dict[str, Any]:
    """`zoom` is how far a crop of the delivery's shape can tighten before it is enlarged."""
    target_w, target_h = delivery
    free_w, free_h = width, height
    if position:
        # The largest window centred on the position that stays inside the picture.
        x, y = (Fraction(str(value)) for value in position)
        free_w, free_h = 2 * min(x, 1 - x) * width, 2 * min(y, 1 - y) * height
    zoom = min(free_w / target_w, free_h / target_h)
    window = {"width": int(zoom * target_w), "height": int(zoom * target_h)}
    if position:
        window = {
            "x": int(x * width - zoom * target_w / 2),
            "y": int(y * height - zoom * target_h / 2),
            **window,
        }
    fills = zoom >= 1
    # How far a window of exactly the delivery size can travel.
    fits = width >= target_w and height >= target_h
    return {
        "fills": fills,
        "zoom": round(float(zoom), 4),
        "enlargement": None if fills else round(float(1 / zoom), 4),
        "crop": window,
        "move": {"x": int(width - target_w), "y": int(height - target_h)} if fits else None,
    }


def _lost(source: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """What this size gives up against the original: shares of pixels and zoom, pixels of travel."""
    before, after = (part["move"] or {"x": 0, "y": 0} for part in (source, row))
    return {
        "pixels": round(1 - row["width"] * row["height"] / (source["width"] * source["height"]), 4),
        "zoom": round(1 - row["zoom"] / source["zoom"], 4),
        "move": {axis: before[axis] - after[axis] for axis in before},
    }


def _clip(
    path: Path,
    delivery: tuple[int, int],
    position: tuple | None,
    compare: tuple[str, ...],
    protected: bool,
    ffprobe: str,
) -> dict[str, Any]:
    try:
        info = probe(path, ffprobe)
        video = primary(info)
        width, height, shape_stated, turn = _displayed(video)
    except (ValueError, KeyError, RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        reason = str(error) if isinstance(error, ValueError) else "ffprobe could not read it"
        status = "carried" if protected else "unresolved"
        return {"status": status, "reason": "protected original" if protected else reason}

    def row(size: str, w: Fraction, h: Fraction) -> dict[str, Any]:
        return {
            "size": size,
            "width": int(w),
            "height": int(h),
            **_room(w, h, delivery, position),
        }

    source = row("source", width, height)
    reason = None
    if protected:
        reason = "protected original"
    elif height > width and delivery[1] > delivery[0]:
        reason = "native portrait file; no reframe is needed"
    elif width < delivery[0] or height < delivery[1]:
        reason = "already smaller than the delivery needs; fewer pixels would only enlarge it more"
    rows = [source]
    for name in () if reason else compare:
        try:
            out = output_video(video, {"pixel_format": "yuv420p", "resolution": name})
        except ValueError:
            continue  # An odd size the preset would not reduce.
        scale = (Fraction(out["width"], video["width"]), Fraction(out["height"], video["height"]))
        if scale == (1, 1):
            continue
        if turn % 180:
            scale = scale[::-1]
        rows.append(row(name, width * scale[0], height * scale[1]))
    for item in rows:
        item["lost"] = _lost(source, item)
    duration = info.get("format", {}).get("duration")
    return {
        "status": "carried" if reason else "compared",
        "reason": reason,
        "seconds": float(duration) if duration else None,
        "rotation": turn,
        "unknown": [] if shape_stated else ["pixel shape is not stated; square pixels assumed"],
        "sizes": rows,
    }


def reframe(
    source: Path,
    delivery: str,
    position: tuple[float, float] | None = None,
    compare: tuple[str, ...] | list[str] = (),
    keep: tuple[str, ...] | list[str] = (),
    ffprobe: str = "ffprobe",
) -> dict[str, Any]:
    """One entry per clip: the source size, then each smaller size named in `compare`."""
    found = re.fullmatch(r"([1-9]\d{0,4})x([1-9]\d{0,4})", delivery)
    if not found:
        raise ValueError("Give the delivery size as WIDTHxHEIGHT in pixels, such as 1080x1920")
    if position and not all(0 < value < 1 for value in position):
        raise ValueError("The crop position is two shares of the picture, each between 0 and 1")
    if unknown := set(compare) - set(SMALLER_SIZES):
        raise ValueError(f"Compare only {', '.join(SMALLER_SIZES)}; not {sorted(unknown)[0]}")
    size = (int(found[1]), int(found[2]))
    paths = [source] if source.is_file() else candidates(source)
    names = [p.name if source.is_file() else p.relative_to(source).as_posix() for p in paths]
    protected = {Path(name).as_posix() for name in keep}
    # A protection that matches nothing would silently protect nothing.
    if missing := protected - set(names):
        raise ValueError(f"No clip to protect named {sorted(missing)[0]}")
    ordered = tuple(name for name in SMALLER_SIZES if name in compare)
    return {
        "delivery": {"width": size[0], "height": size[1]},
        "position": list(position) if position else None,
        "limits": [
            "Picture geometry only: quality, text, faces and file size were not checked",
            "Each clip is a full take; nothing was changed or approved",
        ],
        "clips": [
            {"file": name, **_clip(path, size, position, ordered, name in protected, ffprobe)}
            for name, path in zip(names, paths)
        ],
        "untrusted_fields": ["clips[].file"],
    }
