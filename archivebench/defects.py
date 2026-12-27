"""What the source already had and what the encode added, at matching frames.

Advisory and read-only: nothing here scores, approves or cleans up. Values, not verdicts."""

import json
import math
import re
import tempfile
from pathlib import Path
from typing import Any

from .budget import capture
from .core import crop, primary, probe, rotation, run

ADVISORY = (
    "Advisory only: these values change no score, quality floor, approval or cleanup. "
    "Watch the listed moments before drawing a conclusion."
)
# blurdetect costs about 0.2 s per 4K frame, so it sees every 12th frame only.
BLUR_STEP = 12
# libvmaf's CAMBI refuses pictures with both sides under this.
CAMBI_SIDE = 216
# signalstats and CAMBI are only checked on planar YUV.
FORMATS = re.compile(r"yuvj?4(20|22|44)p(10le|12le)?")

# name: (metadata key, what it reads, which direction of `added` is the loss)
SIGNALS = {
    "blocking": ("lavfi.block", "blockdetect on 8-bit luma; higher is blockier", 1),
    "blur": ("lavfi.blur", "blurdetect edge width in pixels on 8-bit luma; higher is softer", 1),
    "brightness": ("lavfi.signalstats.YAVG", "mean luma code value", 0),
    "dark_level": ("lavfi.signalstats.YLOW", "10th percentile luma code value", 0),
    "bright_level": ("lavfi.signalstats.YHIGH", "90th percentile luma code value", 0),
    "chroma_u": ("lavfi.signalstats.UAVG", "mean U code value", 0),
    "chroma_v": ("lavfi.signalstats.VAVG", "mean V code value", 0),
    "frame_change": (
        "lavfi.signalstats.YDIF",
        "mean luma change from the previous frame; lost change is grain, noise or a freeze",
        -1,
    ),
}


def _stream(path: Path, ffprobe: str) -> dict[str, Any]:
    video = primary(probe(path, ffprobe))
    aspect = video.get("sample_aspect_ratio", "1:1")
    color_range = video.get("color_range", "unknown")
    if color_range == "unknown":
        # Untagged YUV is limited range; the yuvj formats say full.
        color_range = "pc" if video.get("pix_fmt", "").startswith("yuvj") else "tv"
    return {
        "index": video["index"],
        "pix_fmt": video.get("pix_fmt", "unknown"),
        "field_order": video.get("field_order", "unknown"),
        "geometry": [
            video["width"],
            video["height"],
            "1:1" if aspect in ("0:1", "N/A") else aspect,
            rotation(video),
            list(crop(video)),
        ],
        "color_range": color_range,
        **{
            key: {"unspecified": "unknown"}.get(video.get(key), video.get(key, "unknown"))
            for key in ("color_transfer", "color_space", "color_primaries")
        },
    }


def _refusal(source: dict[str, Any], encoded: dict[str, Any]) -> tuple[str, str] | None:
    for side, video in (("source", source), ("encode", encoded)):
        if not FORMATS.fullmatch(video["pix_fmt"]):
            return "unsupported", f"The {side} pixel format {video['pix_fmt']} is not planar YUV"
        if video["color_transfer"] in ("smpte2084", "arib-std-b67"):
            return "unsupported", f"The {side} is HDR; these signals were not checked on HDR"
        if video["field_order"] not in ("progressive", "unknown"):
            return "unsupported", f"The {side} is interlaced"
    for key in ("geometry", "color_range", "color_transfer", "color_space", "color_primaries"):
        if source[key] != encoded[key]:
            return (
                "cannot_compare",
                f"{key} differs: source {source[key]}, encode {encoded[key]}",
            )
    return None


def _frames(path: Path) -> list[dict[str, float]]:
    """Parse one `metadata=print` file into one {key: value} per frame."""
    frames: list[dict[str, float]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("frame:"):
            frames.append({"pts_time": float(line.rsplit("pts_time:", 1)[1])})
        else:
            key, _, value = line.partition("=")
            frames[-1][key] = float(value)
    return frames


def mismatch(source: list[dict[str, float]], encoded: list[dict[str, float]]) -> str | None:
    """Why two `_frames` lists cannot be paired by number, or None when they can."""
    if len(source) != len(encoded) or not source:
        return f"frame count differs: source {len(source)}, encode {len(encoded)}"
    # Containers round timestamps to 1 ms, so allow 2 ms.
    for number, (before, after) in enumerate(zip(source, encoded, strict=True)):
        a = before["pts_time"] - source[0]["pts_time"]
        b = after["pts_time"] - encoded[0]["pts_time"]
        if abs(a - b) > 0.002:
            return (
                f"timing differs at frame {number}: source {a:.3f} s, "
                f"encode {b:.3f} s after the first frame"
            )
    return None


def _branches(side: str, stream: str, pix_fmt: str, filters: set[str]) -> str:
    stats = f"[{stream}]format={pix_fmt},signalstats,metadata=print:file={side}.txt"
    branches = []
    luma = "extractplanes=y,format=gray"
    if "blockdetect" in filters:
        branches.append(f"{luma},blockdetect,metadata=print:file={side}_blocking.txt,nullsink")
    if "blurdetect" in filters:
        branches.append(
            f"select='not(mod(n\\,{BLUR_STEP}))',{luma},blurdetect,"
            f"metadata=print:file={side}_blur.txt,nullsink"
        )
    labels = "".join(f"[{side}{i}]" for i in range(len(branches)))
    # Pair frames by number for CAMBI; their timestamps are checked after the run.
    graph = f"{stats},split={len(branches) + 1}{labels}[{side}n];[{side}n]settb=1,setpts=N[{side}]"
    return ";".join([graph, *(f"[{side}{i}]{branch}" for i, branch in enumerate(branches))])


def _summary(
    pairs: list[tuple[int, float, float | None, float | None, float | None]],
    harm: int,
    step: int,
) -> dict[str, Any]:
    """pairs: (frame, source seconds, source value, encode value, added)."""
    known = [
        (frame, seconds, float(a), float(b), float(c))
        for frame, seconds, a, b, c in pairs
        if a is not None and b is not None and c is not None and all(map(math.isfinite, (a, b, c)))
    ]
    result: dict[str, Any] = {
        "sampled_every": step,
        "frames_measured": len(known),
        "frames_unknown": len(pairs) - len(known),
    }
    if not known:
        return {**result, "status": "unknown", "reason": "The filter gave no value on any frame"}
    for column, name in enumerate(("source", "encode", "added"), 2):
        result[name] = round(sum(pair[column] for pair in known) / len(known), 4)

    def size(added: float) -> float:
        return added * harm if harm else abs(added)

    result["worst"] = [
        {
            "frame": frame,
            "source_seconds": round(seconds, 3),
            "source": round(before, 4),
            "encode": round(after, 4),
            "added": round(added, 4),
        }
        for frame, seconds, before, after, added in sorted(
            known, key=lambda pair: size(pair[4]), reverse=True
        )[:3]
        if round(size(added), 3) > 0
    ]
    return {**result, "status": "measured"}


def compare(
    source: Path,
    encoded: Path,
    start: float = 0,
    seconds: float | None = None,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
) -> dict[str, Any]:
    """Compare the source section [start, start + seconds) with its encode. Writes nothing."""
    if start < 0 or (seconds is not None and seconds <= 0):
        raise ValueError("--start must not be negative and --seconds must be positive")
    source, encoded = source.resolve(), encoded.resolve()
    for path in (source, encoded):
        if not path.is_file():
            raise FileNotFoundError(f"Not a file: {path}")
    streams = [_stream(source, ffprobe), _stream(encoded, ffprobe)]
    result: dict[str, Any] = {
        "advisory": ADVISORY,
        "comparison": "compared",
        "reason": None,
        "source": {"file": str(source), "start": start, "seconds": seconds, **streams[0]},
        "encode": {"file": str(encoded), **streams[1]},
        "method": {
            "ffmpeg": run([ffmpeg, "-version"]).splitlines()[0],
            "libvmaf": None,
            "measured_pix_fmt": streams[0]["pix_fmt"],
            "viewing_transform": "none",
            "tone_mapping": "none",
        },
        "frames": None,
        "signals": {},
        "untrusted_fields": ["source.file", "encode.file"],
    }
    if refused := _refusal(*streams):
        result["comparison"], result["reason"] = refused
        return result

    available = set(run([ffmpeg, "-hide_banner", "-filters"]).split())
    if "signalstats" not in available:
        result["comparison"], result["reason"] = "unsupported", "This FFmpeg has no signalstats"
        return result
    unsupported = {
        name: f"This FFmpeg has no {needed}"
        for name, needed in [("blocking", "blockdetect"), ("blur", "blurdetect")]
        if needed not in available
    }
    if "libvmaf" not in available:
        unsupported["banding"] = "This FFmpeg has no libvmaf"
    elif max(streams[0]["geometry"][:2]) < CAMBI_SIDE:
        unsupported["banding"] = f"CAMBI needs a side of at least {CAMBI_SIDE} pixels"

    pix_fmt = streams[0]["pix_fmt"]
    inputs = [f"0:{streams[0]['index']}", f"1:{streams[1]['index']}"]
    graph = ";".join(
        _branches(side, stream, pix_fmt, available)
        for side, stream in zip("se", inputs, strict=True)
    )
    if "banding" in unsupported:
        maps = ["-map", "[s]", "-map", "[e]"]
    else:
        graph += (
            ";[e][s]libvmaf=feature=name=cambi\\\\:full_ref=true\\\\:max_log_contrast=5"
            ":log_fmt=json:log_path=vmaf.json[v]"
        )
        maps = ["-map", "[v]"]
    cut = ["-ss", str(start), *([] if seconds is None else ["-t", str(seconds)])]
    # A new folder per run: a killed launcher can leave the real FFmpeg writing.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        work = Path(temporary)
        command = [ffmpeg, "-v", "error", "-xerror", "-nostdin"]
        command += [*cut, "-noautorotate", "-i", str(source)]
        command += ["-noautorotate", "-i", str(encoded)]
        command += ["-filter_complex", graph, *maps, "-fps_mode", "passthrough"]
        command += ["-f", "null", "-"]
        process = capture(command, 6 * 3600, cwd=work)
        if process.returncode:
            raise RuntimeError("Defect comparison failed: " + process.stderr[-2000:])
        sides = {side: _frames(work / f"{side}.txt") for side in "se"}
        if reason := mismatch(sides["s"], sides["e"]):
            result["comparison"], result["reason"] = "cannot_compare", reason
            return result
        result["frames"] = len(sides["s"])
        # A source time, counted from the start of the file.
        seconds_of = [start + frame["pts_time"] for frame in sides["s"]]

        for name, (key, reads, harm) in SIGNALS.items():
            if name in unsupported:
                continue
            step = BLUR_STEP if name == "blur" else 1
            file = f"_{name}" if name in ("blocking", "blur") else ""
            values = [_frames(work / f"{side}{file}.txt") for side in "se"]
            pairs = []
            for i, (before, after) in enumerate(zip(*values, strict=True)):
                a, b = before.get(key), after.get(key)
                added = None if a is None or b is None else b - a
                pairs.append((i * step, seconds_of[i * step], a, b, added))
            result["signals"][name] = {"reads": reads, **_summary(pairs, harm, step)}
        if "banding" not in unsupported:
            data = json.loads((work / "vmaf.json").read_text(encoding="utf-8"))
            result["method"]["libvmaf"] = data["version"]
            pairs = [
                (
                    i,
                    seconds_of[i],
                    frame["metrics"]["cambi_source"],
                    frame["metrics"]["cambi_mlc_5"],
                    frame["metrics"]["cambi_full_reference"],
                )
                for i, frame in enumerate(data["frames"][: len(sides["s"])])
            ]
            result["signals"]["banding"] = {
                "reads": "libvmaf CAMBI, max_log_contrast=5; `added` is its full-reference value",
                **_summary(pairs, 1, 1),
            }
    for name, reason in unsupported.items():
        result["signals"][name] = {"status": "unsupported", "reason": reason}
    return result
