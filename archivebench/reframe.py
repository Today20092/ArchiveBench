"""How much room a smaller picture leaves to reframe for a named delivery size.

Geometry, byte forecasts from measured presets, and crop stills. Nothing here judges quality,
encodes an archive copy, or changes a file that exists.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any

from .archive import candidates
from .choices import effects
from .core import crop, primary, probe, rotation, run
from .formats import RESOLUTIONS, output_video
from .presets import inspect_preset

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


def _scaled(
    video: dict[str, Any], width: Fraction, height: Fraction, turn: int, coded: tuple[int, int]
) -> tuple[Fraction, Fraction]:
    """The size as played of a copy whose stored picture is `coded`."""
    scale = (Fraction(coded[0], video["width"]), Fraction(coded[1], video["height"]))
    if turn % 180:
        scale = scale[::-1]
    return width * scale[0], height * scale[1]


def fills(
    video: dict[str, Any],
    coded: tuple[int, int],
    delivery: tuple[int, int],
    position: tuple | None = None,
) -> bool:
    """Whether a copy stored at `coded` pixels still fills the delivery without enlarging."""
    width, height, _, turn = _displayed(video)
    return _room(*_scaled(video, width, height, turn, coded), delivery, position)["fills"]


def parse_delivery(delivery: str, position: tuple | None = None) -> tuple[int, int]:
    found = re.fullmatch(r"([1-9]\d{0,4})x([1-9]\d{0,4})", delivery)
    if not found:
        raise ValueError("Give the delivery size as WIDTHxHEIGHT in pixels, such as 1080x1920")
    if position and not all(0 < value < 1 for value in position):
        raise ValueError("The crop position is two shares of the picture, each between 0 and 1")
    return int(found[1]), int(found[2])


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
        coded = (out["width"], out["height"])
        if coded == (video["width"], video["height"]):
            continue
        rows.append(row(name, *_scaled(video, width, height, turn, coded)))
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


def _estimate(
    path: Path,
    info: dict[str, Any],
    preset: dict[str, Any] | None,
    ffprobe: str,
) -> dict[str, Any]:
    """Forecast bytes from a preset's own measurements; unknown without them."""
    unknown = {"output_bytes": None, "saved_bytes": None}
    if preset is None:
        return {**unknown, "unknown_because": "no measured preset for this size"}
    size = path.stat().st_size
    effect = effects(path, size, info, {"size": preset}, {}, ffprobe)["size"]
    output = effect.get("output_bytes")
    if output is None:
        reason = effect["kept_because"] or "the preset has no measured size"
        return {**unknown, "unknown_because": reason}
    return {
        "output_bytes": output,
        "saved_bytes": size - output,
        "measured_footage": effect["measured_footage"],
        "kept_because": effect["kept_because"],
    }


def _stills(
    path: Path,
    rows: list[dict[str, Any]],
    delivery: tuple[int, int],
    at: float,
    folder: Path,
    ffmpeg: str,
) -> list[dict[str, str]]:
    """One frame per size, cropped as `rows` say and scaled to the delivery. Never overwrites."""
    targets = [folder / f"{path.stem}-{at:g}s-{row['size']}.png" for row in rows]
    if taken := next((t for t in targets if t.exists() or t.is_symlink()), None):
        raise ValueError(f"{taken} already exists; name another folder")
    with tempfile.TemporaryDirectory(prefix="archivebench-reframe-") as temporary:
        made = []
        for row, target in zip(rows, targets):
            window = row["crop"]
            x = window.get("x", (row["width"] - window["width"]) // 2)
            y = window.get("y", (row["height"] - window["height"]) // 2)
            chain = (
                f"scale={row['width']}:{row['height']}:flags=lanczos,setsar=1,format=rgb24,"
                f"crop={window['width']}:{window['height']}:{x}:{y},"
                f"scale={delivery[0]}:{delivery[1]}:flags=lanczos"
            )
            # ffmpeg reads "%" in an image name as a pattern, so it writes a plain name first.
            still = Path(temporary) / f"{row['size']}.png"
            run(
                [ffmpeg, "-v", "error", "-nostdin", "-ss", str(at), "-i", str(path)]
                + ["-map", "0:V:0", "-vf", chain, "-frames:v", "1", str(still)]
            )
            if not still.is_file():
                raise ValueError(f"No frame at {at:g} seconds")
            made.append((row["size"], still, target))
        folder.mkdir(parents=True, exist_ok=True)
        for _, still, target in made:
            with target.open("xb") as stream:
                stream.write(still.read_bytes())
    return [{"size": size, "path": str(target)} for size, _, target in made]


def reframe(
    source: Path,
    delivery: str,
    position: tuple[float, float] | None = None,
    compare: tuple[str, ...] | list[str] = (),
    keep: tuple[str, ...] | list[str] = (),
    ffprobe: str = "ffprobe",
    presets: list[dict[str, Any]] | tuple = (),
    preview: Path | None = None,
    at: float = 0,
    ffmpeg: str = "ffmpeg",
) -> dict[str, Any]:
    """One entry per clip: the source size, then each smaller size named in `compare`.

    `presets` are measured presets, at most one per picture size; they give each size its byte
    forecast. `preview` writes one still per size of one clip, `at` seconds in.
    """
    size = parse_delivery(delivery, position)
    measured: dict[str, dict[str, Any]] = {}
    for document in presets:
        preset = inspect_preset(document)["preset"]
        name = preset["settings"].get("resolution", "original")
        name = "source" if name == "original" else name
        if measured.setdefault(name, preset) is not preset:
            raise ValueError(f"Give one preset per picture size; two are for {name}")
    if preview:
        if not source.is_file():
            raise ValueError("A preview needs one clip, not a folder")
        if not at >= 0:
            raise ValueError("--at must be zero or more seconds")
    if unknown := set(compare) - set(SMALLER_SIZES):
        raise ValueError(f"Compare only {', '.join(SMALLER_SIZES)}; not {sorted(unknown)[0]}")
    paths = [source] if source.is_file() else candidates(source)
    names = [p.name if source.is_file() else p.relative_to(source).as_posix() for p in paths]
    protected = {Path(name).as_posix() for name in keep}
    # A protection that matches nothing would silently protect nothing.
    if missing := protected - set(names):
        raise ValueError(f"No clip to protect named {sorted(missing)[0]}")
    ordered = tuple(name for name in SMALLER_SIZES if name in compare)
    clips: list[dict[str, Any]] = []
    for name, path in zip(names, paths):
        clip = _clip(path, size, position, ordered, name in protected, ffprobe)
        if "sizes" in clip and name not in protected:
            info = probe(path, ffprobe)
            for row in clip["sizes"]:
                row["estimate"] = _estimate(path, info, measured.get(row["size"]), ffprobe)
        clips.append({"file": name, **clip})
    stills = []
    if preview:
        if "sizes" not in clips[0]:
            raise ValueError(f"No preview: {clips[0]['reason']}")
        stills = _stills(source, clips[0]["sizes"], size, at, preview, ffmpeg)
    return {
        "delivery": {"width": size[0], "height": size[1]},
        "position": list(position) if position else None,
        "limits": [
            "Quality, text and faces were not checked; byte figures are forecasts from presets",
            "Each clip is a full take; nothing was changed or approved",
        ],
        "clips": clips,
        "stills": stills,
        "untrusted_fields": ["clips[].file", "stills[].path"],
    }
