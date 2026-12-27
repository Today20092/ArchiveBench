"""What the source already had and what the encode added, at matching frames.

Advisory and read-only: nothing here scores, approves or cleans up. Values, not verdicts."""

import html
import json
import math
import os
import re
import shutil
import tempfile
from importlib.metadata import PackageNotFoundError, version
from itertools import zip_longest
from pathlib import Path
from typing import Any

from . import brand
from .budget import capture
from .core import crop, digest, primary, probe, rotation, run

ADVISORY = (
    "Advisory only: these values change no score, quality floor, approval or cleanup. "
    "Watch the listed moments before drawing a conclusion."
)
# blurdetect costs about 0.2 s per 4K frame, so it sees every 12th frame only.
BLUR_STEP = 12
# libvmaf's CAMBI refuses pictures with both sides under this.
CAMBI_SIDE = 216
# The most moments and the largest native-size crop that a views page holds.
SHOWN = 12
CROP = (640, 360)
LOOK_YOURSELF = (
    "A person has to look at these pictures. They are review aids, not a verdict: they cannot "
    "show that nothing was lost, and they change no score, quality floor, approval or cleanup."
)
# signalstats and CAMBI are only checked on planar YUV.
FORMATS = re.compile(r"yuvj?4(20|22|44)p(10le|12le)?")

# name: (metadata key, what it reads, which direction of `added` is the loss)
SIGNALS = {
    "blocking": (
        "lavfi.block",
        "blockdetect on 8-bit luma over the whole section; higher is blockier",
        1,
    ),
    "blur": ("lavfi.blur", "blurdetect edge width in pixels on 8-bit luma; higher is softer", 1),
    "brightness": ("lavfi.signalstats.YAVG", "mean luma code value", 0),
    "dark_level": ("lavfi.signalstats.YLOW", "10th percentile luma code value", 0),
    "bright_level": ("lavfi.signalstats.YHIGH", "90th percentile luma code value", 0),
    "chroma_u": ("lavfi.signalstats.UAVG", "mean U code value", 0),
    "chroma_v": ("lavfi.signalstats.VAVG", "mean V code value", 0),
    "detail": (
        "lavfi.siti.si",
        "siti spatial information of 8-bit luma (edge spread); lower is lost detail or texture",
        -1,
    ),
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


def _branches(side: str, stream: str, pix_fmt: str, filters: set[str], detail_step: int) -> str:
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
    if "siti" in filters:
        every = f"select='not(mod(n\\,{detail_step}))'," if detail_step > 1 else ""
        branches.append(f"{every}{luma},siti,metadata=print:file={side}_detail.txt,nullsink")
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


def _black_and_frozen(
    sides: dict[str, list[dict[str, float]]], seconds_of: list[float], video: dict[str, Any]
) -> dict[str, Any]:
    """Frames that are black, or repeat the one before, and which are so only in the encode.

    A fade or a damaged source shows on both sides. Values, not verdicts: strong compression
    of a still scene can repeat a frame too.
    """
    code = 2 ** (int(re.search(r"p(10|12)?", video["pix_fmt"])[1] or 8) - 8)  # ty: ignore
    darkest = (0 if video["color_range"] == "pc" else 16) * code

    def black(frame: dict[str, float]) -> bool:
        return frame.get("lavfi.signalstats.YMAX", math.inf) <= darkest + 8 * code

    def change(frame: dict[str, float]) -> float | None:
        return frame.get("lavfi.signalstats.YDIF")

    rows: dict[str, dict[str, Any]] = {}
    for name, held in (("black", black), ("frozen", lambda frame: change(frame) == 0)):
        found = {}
        for side, frames in sides.items():
            # The first frame has none before it to repeat.
            first = 1 if name == "frozen" else 0
            found[side] = {i for i, frame in enumerate(frames) if i >= first and held(frame)}
        new = sorted(found["e"] - found["s"])
        if name == "frozen":
            # Less change than one code value is noise that an encode may drop.
            new = [i for i in new if (change(sides["s"][i]) or 0) >= code]
        rows[name] = {
            "source_frames": len(found["s"]),
            "encode_frames": len(found["e"]),
            "only_in_encode": len(new),
            "first_only_in_encode": [
                {"frame": i, "source_seconds": round(seconds_of[i], 3)} for i in new[:3]
            ],
        }
    return rows


def check_new(*paths: Path | None) -> None:
    """Refuse before a long measurement rather than after it."""
    for path in paths:
        if path and (path.exists() or path.is_symlink()):
            raise FileExistsError(f"Already exists, choose a new name: {path}")


def worst_moments(groups: dict[str, list[dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    """Every group's worst moment first, then every second one, and so on."""
    rounds = zip_longest(*([(name, item) for item in items] for name, items in groups.items()))
    return [entry for one in rounds for entry in one if entry]


def _most_different(
    difference: bytes, width: int, height: int, grid: tuple[int, int]
) -> tuple[int, int]:
    """Middle of the crop-sized tile where two frames differ most, or of the frame when equal.

    Summed here: swscale's averages are wrong when it shrinks a picture this much.
    """
    if len(difference) != width * height:
        raise RuntimeError("Views failed: the frames are not the probed size")
    columns, lines = grid
    totals = {}
    for line in range(lines):
        top, bottom = line * height // lines, (line + 1) * height // lines
        for column in range(columns):
            left, right = column * width // columns, (column + 1) * width // columns
            total = sum(
                sum(difference[row * width + left : row * width + right])
                for row in range(top, bottom)
            )
            totals[(left + right) // 2, (top + bottom) // 2] = total
    if not any(totals.values()):
        return width // 2, height // 2
    return max(totals, key=totals.__getitem__)


def write_views(
    folder: Path,
    work: Path,
    inputs: list[tuple[Path, dict[str, Any]]],
    cut: list[str],
    rows: list[dict[str, Any]],
    views: dict[str, tuple[str, bool]],
    notes: list[str],
    ffmpeg: str,
    same_cut: bool = False,
) -> dict[str, Any]:
    """Write one offline page of source and encode at native size into the new `folder`.

    `inputs` is (file, `_stream` facts) for source and encode, `cut` selects the source
    section, and with `same_cut` the encode's too. A row has `frame`, `title` and `chain`, the filters both sides go through first.
    A view is label: (filters, whether it takes the whole frame instead of the crop).
    Everything is rendered in `work` first, so a failure leaves no folder behind.
    """
    shown, left_out = rows[:SHOWN], len(rows[SHOWN:])
    pages = work / "views"
    pages.mkdir()

    def render(arguments: list[str]) -> None:
        process = capture(
            [ffmpeg, "-v", "error", "-xerror", "-nostdin", *arguments], 3600, cwd=work
        )
        if process.returncode:
            raise RuntimeError("Views failed: " + process.stderr[-2000:])

    frames = sorted({row["frame"] for row in shown})
    width, height = inputs[0][1]["geometry"][:2]
    crop_width, crop_height = min(CROP[0], width), min(CROP[1], height)
    grid = math.ceil(width / crop_width), math.ceil(height / crop_height)
    if shown:
        # One decode of the section; every row then reads these lossless frames.
        wanted = "+".join(f"eq(n\\,{frame})" for frame in frames)
        command = [*cut, "-noautorotate", "-i", str(inputs[0][0])]
        command += [*(cut if same_cut else []), "-noautorotate", "-i", str(inputs[1][0])]
        command.append("-filter_complex")
        command.append(
            ";".join(
                f"[{number}:{stream['index']}]select='{wanted}'[{side}]"
                for side, number, (_, stream) in zip("se", (0, 1), inputs, strict=True)
            )
        )
        for side in "se":
            command += ["-map", f"[{side}]", "-c:v", "ffv1", "-fps_mode", "passthrough"]
            command.append(f"frames_{side}.mkv")
        render(command)
    sections = []
    for number, row in enumerate(shown):
        pick = f"select='eq(n\\,{frames.index(row['frame'])})',setpts=0,{row['chain']}"
        read = ["-i", "frames_s.mkv", "-i", "frames_e.mkv", "-filter_complex"]
        render(
            [
                "-y",
                *read,
                f"[0:v]{pick},format=gray[s];[1:v]{pick},format=gray[e];"
                "[s][e]blend=all_mode=difference",
                *("-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "difference.raw"),
            ]
        )
        column, line = _most_different((work / "difference.raw").read_bytes(), width, height, grid)
        x = min(max(column - crop_width // 2, 0), width - crop_width)
        y = min(max(line - crop_height // 2, 0), height - crop_height)
        cropped = f"crop={crop_width}:{crop_height}:{x}:{y}:exact=1"
        graph, outputs, figures = [], [], []
        for side, name in enumerate(("source", "encode")):
            labels = "".join(f"[{name}{i}]" for i in range(len(views)))
            graph.append(f"[{side}:v]{pick},split={len(views)}{labels}")
        for i, (label, (filters, whole)) in enumerate(views.items()):
            images = []
            for name in ("source", "encode"):
                graph.append(f"[{name}{i}]{'' if whole else cropped + ','}{filters}[{name}out{i}]")
                file = f"{number}-{i}-{name}.png"
                outputs += ["-map", f"[{name}out{i}]", "-frames:v", "1", f"views/{file}"]
                images.append(
                    f"<figure><figcaption>{name.title()}</figcaption>"
                    f'<img src="{file}" alt="{name.title()}, {html.escape(label)}"></figure>'
                )
            figures.append(f"<h3>{html.escape(label)}</h3><div>{''.join(images)}</div>")
        render([*read, ";".join(graph), *outputs])
        sections.append(
            f"<section><h2>{html.escape(row['title'])}</h2>"
            f"<p>Crop {crop_width}x{crop_height} at x={x}, y={y}.</p>{''.join(figures)}</section>"
        )
    if not shown:
        sections.append("<p>No moment differed, so there is no picture. That is not a verdict.</p>")
    if left_out:
        notes = [*notes, f"{left_out} more reported moments are not shown; see the values."]
    names = " against ".join(path.name for path, _ in inputs)
    page = brand.add(
        """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file: data:; style-src 'unsafe-inline'">
<title>Source and encode views</title><link rel="icon" href="__ICON__">
<style>body{font:16px system-ui;margin:2em;background:#111;color:#eee}
header svg{width:12em;height:auto}section div{display:flex;gap:8px;overflow-x:auto}
figure{margin:0;flex:none}img{display:block;image-rendering:pixelated}</style>
</head><body><header>__LOGO__</header><main><h1>Source and encode</h1>
"""
    )
    page += f"<p><strong>{LOOK_YOURSELF}</strong></p><p>{html.escape(names)}</p>"
    page += "".join(f"<p>{html.escape(note)}</p>" for note in notes)
    page += "".join(sections) + "</main></body></html>\n"
    (pages / "index.html").write_text(page, encoding="utf-8", errors="replace")
    # Fails when the folder appeared meanwhile: nothing is ever written over.
    shutil.copytree(pages, folder)
    return {
        "folder": str(folder),
        "page": "index.html",
        "moments_shown": len(shown),
        "moments_left_out": left_out,
    }


def save_record(result: dict[str, Any], path: Path, before: list[tuple[int, int]]) -> None:
    """Keep the values with what was measured: file hashes beside the tools and chain."""
    for name, stat in zip(("source", "encode"), before, strict=True):
        file = Path(result[name]["file"])
        result[name]["sha256"] = digest(file)
        if stamp(file) != stat:
            raise RuntimeError(f"The {name} changed while it was measured; nothing was saved")
    with path.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)


def stamp(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def tool_versions(ffmpeg: str, ffprobe: str) -> dict[str, str]:
    try:
        package = version("archivebench")
    except PackageNotFoundError:
        package = "unknown"
    return {
        "archivebench": package,
        "ffmpeg": run([ffmpeg, "-version"]).splitlines()[0],
        "ffprobe": run([ffprobe, "-version"]).splitlines()[0],
    }


def compare(
    source: Path,
    encoded: Path,
    start: float = 0,
    seconds: float | None = None,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
    views: Path | None = None,
    save: Path | None = None,
    same_cut: bool = False,
    detail_step: int = 1,
) -> dict[str, Any]:
    """Compare the source section [start, start + seconds) with its encode.

    The encode is that section alone, or with `same_cut` the whole clip, cut at the same time.
    `detail_step` measures detail on every n-th frame only; it is the slowest signal.
    Writes nothing unless asked: `views` is a new folder for the pictures of the worst
    moments, `save` a new file for the values."""
    if start < 0 or (seconds is not None and seconds <= 0):
        raise ValueError("--start must not be negative and --seconds must be positive")
    source, encoded = source.resolve(), encoded.resolve()
    for path in (source, encoded):
        if not path.is_file():
            raise FileNotFoundError(f"Not a file: {path}")
    check_new(views, save)
    stamps = [stamp(source), stamp(encoded)]
    streams = [_stream(source, ffprobe), _stream(encoded, ffprobe)]
    result: dict[str, Any] = {
        "advisory": ADVISORY,
        "comparison": "compared",
        "reason": None,
        "source": {"file": str(source), "start": start, "seconds": seconds, **streams[0]},
        "encode": {"file": str(encoded), **streams[1]},
        "method": {
            **tool_versions(ffmpeg, ffprobe),
            "libvmaf": None,
            "measured_pix_fmt": streams[0]["pix_fmt"],
            "viewing_transform": "none",
            "tone_mapping": "none",
        },
        "frames": None,
        "signals": {},
        "untrusted_fields": ["source.file", "encode.file"],
    }

    def done() -> dict[str, Any]:
        if save:
            save_record(result, save, stamps)
        return result

    if refused := _refusal(*streams):
        result["comparison"], result["reason"] = refused
        return done()

    available = set(run([ffmpeg, "-hide_banner", "-filters"]).split())
    if "signalstats" not in available:
        result["comparison"], result["reason"] = "unsupported", "This FFmpeg has no signalstats"
        return done()
    unsupported = {
        name: f"This FFmpeg has no {needed}"
        for name, needed in [
            ("blocking", "blockdetect"),
            ("blur", "blurdetect"),
            ("detail", "siti"),
        ]
        if needed not in available
    }
    if "libvmaf" not in available:
        unsupported["banding"] = "This FFmpeg has no libvmaf"
    elif max(streams[0]["geometry"][:2]) < CAMBI_SIDE:
        unsupported["banding"] = f"CAMBI needs a side of at least {CAMBI_SIDE} pixels"

    pix_fmt = streams[0]["pix_fmt"]
    inputs = [f"0:{streams[0]['index']}", f"1:{streams[1]['index']}"]
    graph = ";".join(
        _branches(side, stream, pix_fmt, available, detail_step)
        for side, stream in zip("se", inputs, strict=True)
    )
    if "banding" in unsupported:
        maps = ["-map", "[s]", "-map", "[e]"]
    else:
        graph += (
            f";[e][s]libvmaf=n_threads={min(8, os.cpu_count() or 1)}:feature=name=cambi\\\\:full_ref=true\\\\:max_log_contrast=5"
            ":log_fmt=json:log_path=vmaf.json[v]"
        )
        maps = ["-map", "[v]"]
    cut = ["-ss", str(start), *([] if seconds is None else ["-t", str(seconds)])]
    # A new folder per run: a killed launcher can leave the real FFmpeg writing.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        work = Path(temporary)
        command = [ffmpeg, "-v", "error", "-xerror", "-nostdin"]
        command += [*cut, "-noautorotate", "-i", str(source)]
        command += [*(cut if same_cut else []), "-noautorotate", "-i", str(encoded)]
        command += ["-filter_complex", graph, *maps, "-fps_mode", "passthrough"]
        command += ["-f", "null", "-"]
        process = capture(command, 6 * 3600, cwd=work)
        if process.returncode:
            raise RuntimeError("Defect comparison failed: " + process.stderr[-2000:])
        sides = {side: _frames(work / f"{side}.txt") for side in "se"}
        if reason := mismatch(sides["s"], sides["e"]):
            result["comparison"], result["reason"] = "cannot_compare", reason
            return done()
        result["frames"] = len(sides["s"])
        # A source time, counted from the start of the file.
        seconds_of = [start + frame["pts_time"] for frame in sides["s"]]

        result["black_and_frozen"] = _black_and_frozen(sides, seconds_of, streams[0])
        for name, (key, reads, harm) in SIGNALS.items():
            if name in unsupported:
                continue
            step = {"blur": BLUR_STEP, "detail": detail_step}.get(name, 1)
            file = f"_{name}" if name in ("blocking", "blur", "detail") else ""
            values = [_frames(work / f"{side}{file}.txt") for side in "se"]
            pairs = []
            for i, (before, after) in enumerate(zip(*values, strict=True)):
                a, b = before.get(key), after.get(key)
                added = None if a is None or b is None else b - a
                pairs.append((i * step, seconds_of[i * step], a, b, added))
            if name == "blocking":
                # blockdetect never clears its sums, so a frame's value covers every frame so
                # far: only the last one says something, and it names no moment.
                summary = _summary(pairs[-1:], harm, step)
                if summary["status"] == "measured":
                    summary |= {"frames_measured": len(pairs), "worst": []}
            else:
                summary = _summary(pairs, harm, step)
            result["signals"][name] = {"reads": reads, **summary}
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
    if views:
        worst = {name: signal.get("worst", []) for name, signal in result["signals"].items()}
        rows: dict[int, dict[str, Any]] = {}
        for name, item in worst_moments(worst):
            row = rows.setdefault(
                item["frame"],
                {
                    "frame": item["frame"],
                    "chain": "format=rgb24",
                    "title": f"Frame {item['frame']}, source {item['source_seconds']} s:",
                    "seconds": item["source_seconds"],
                    "signals": [],
                },
            )
            row["signals"].append(name)
            row["title"] += (
                f" {name} added {item['added']} (source {item['source']}, encode {item['encode']});"
            )
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            result["views"] = write_views(
                views.resolve(),
                Path(temporary),
                [(source, streams[0]), (encoded, streams[1])],
                cut,
                list(rows.values()),
                {"picture": ("null", False)},
                [
                    "Native size at 100% browser and screen zoom. Rotation and crop tags are "
                    "not applied. RGB PNG conversions cannot certify source chroma or bit depth.",
                    "The crop is where the luma of the two differs most, so damage elsewhere "
                    "in the frame or in colour alone can be outside it.",
                ],
                ffmpeg,
                same_cut,
            )
        result["views"]["moments"] = [
            {key: row[key] for key in ("frame", "seconds", "signals")}
            for row in list(rows.values())[:SHOWN]
        ]
    return done()
