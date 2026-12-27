"""Apply one identical chain to a source section and its encode, and report the difference.

The chain is YUV to 16-bit RGB, an optional user LUT, then one stress step at a time.
Read-only: values, not verdicts. Nothing here scores, approves or cleans up."""

import math
import shutil
import tempfile
from pathlib import Path
from typing import Any

from .budget import capture
from .core import digest, primary, probe, run
from .defects import (
    _frames,
    _refusal,
    _stream,
    check_new,
    mismatch,
    save_record,
    stamp,
    tool_versions,
    worst_moments,
    write_views,
)

CHAIN = "look-check-1"
NOTICE = (
    "These values describe this chain only. They are not a score, a verdict or a forecast of "
    "how far a later grade can go. Keep the original if the footage will be graded."
)
# The conversion's matrix names, by the ffprobe tag.
MATRICES = {"bt709": "bt709", "smpte170m": "bt601", "bt470bg": "bt601", "bt2020nc": "bt2020"}
TRANSFERS = ("bt709", "smpte170m", "iec61966-2-1", "bt2020-10", "vlog", "other-log")
SOURCE_STATES = ("original", "baked-look", "finished-export")
# Rec.709 luma weights; saturation 1.5 is s on the diagonal plus (1 - s) of luma.
_LUMA = {"r": 0.2126, "g": 0.7152, "b": 0.0722}
_SATURATION = "colorchannelmixer=" + ":".join(
    f"{out}{key}={(1.5 if out == key else 0) - 0.5 * weight:.4f}"
    for out in "rgb"
    for key, weight in _LUMA.items()
)


def _rgb(expression: str) -> str:
    return "lutrgb=" + ":".join(f"{plane}='{expression}'" for plane in "rgb")


# `eq` is not used: it has 8-bit formats only, so FFmpeg would silently drop 10-bit input.
STEPS = {
    "look": "null",
    "shadow_lift": _rgb("pow(val/maxval,0.625)*maxval"),
    "contrast": _rgb("clip((val-maxval/2)*1.5+maxval/2,0,maxval)"),
    "saturation": _SATURATION,
    "exposure": _rgb("clip(val*2,0,maxval)"),
}


# What the views page shows of each side: label to (filters, whether it takes the whole frame).
VIEWS = {
    "picture": ("null", False),
    "false colour of luma (turbo): a view, not an exposure verdict": (
        "format=gray,format=gbrp,pseudocolor=preset=turbo",
        False,
    ),
    "detail (luma edges, 4 times): a view, not a focus or sharpness verdict": (
        "format=gray,sobel=scale=4",
        False,
    ),
    "8-bit luma histogram of the whole frame: a view, not a grading verdict": (
        "format=gray,histogram=level_height=200:scale_height=12",
        True,
    ),
}


def _facts(video: dict[str, Any]) -> dict[str, Any]:
    pix_fmt = video["pix_fmt"]
    depth = 12 if "p12" in pix_fmt else 10 if "p10" in pix_fmt else 8
    chroma = next((c for c in ("420", "422", "444") if c in pix_fmt), None)
    return {**video, "bit_depth": depth, "chroma": chroma and ":".join(chroma)}


def _difference(path: Path, depth: int, seconds_of: list[float]) -> dict[str, Any]:
    """Read a `psnr` stats file as RMS differences in RGB code values at the source's depth."""
    values = []
    for line in path.read_text(encoding="utf-8").splitlines():
        fields = dict(field.split(":", 1) for field in line.split())
        values.append(math.sqrt(float(fields["mse_avg"])) * (2**depth - 1) / 65535)
    if len(values) != len(seconds_of):
        raise RuntimeError(f"Compared {len(values)} frames of {len(seconds_of)}")
    worst = sorted(range(len(values)), key=values.__getitem__, reverse=True)[:3]
    return {
        "rms_difference": round(sum(values) / len(values), 4),
        "worst": [
            {
                "frame": i,
                "source_seconds": round(seconds_of[i], 3),
                "rms_difference": round(values[i], 4),
            }
            for i in worst
            if round(values[i], 4) > 0
        ],
    }


def check(
    source: Path,
    encoded: Path,
    start: float = 0,
    seconds: float | None = None,
    lut: Path | None = None,
    lut_kind: str | None = None,
    source_state: str | None = None,
    transfer: str | None = None,
    matrix: str | None = None,
    color_range: str | None = None,
    allow_double_transform: bool = False,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
    views: Path | None = None,
    save: Path | None = None,
) -> dict[str, Any]:
    """Compare the source section [start, start + seconds) with its encode under one chain.

    `transfer`, `matrix` and `color_range` are the person's word for facts the file does not
    carry. Writes nothing outside a temporary folder unless asked: `views` is a new folder for
    the pictures of the worst moments, `save` a new file for the values.
    """
    if start < 0 or (seconds is not None and seconds <= 0):
        raise ValueError("--start must not be negative and --seconds must be positive")
    if lut_kind and not lut:
        raise ValueError("--lut-kind needs --lut")
    source, encoded = source.resolve(), encoded.resolve()
    lut = lut and lut.resolve()
    for path in (source, encoded, *([lut] if lut else [])):
        if not path.is_file():
            raise FileNotFoundError(f"Not a file: {path}")
    check_new(views, save)
    stamps = [stamp(source), stamp(encoded)]
    streams = [_stream(source, ffprobe), _stream(encoded, ffprobe)]
    video = streams[0]
    # `_stream` reads untagged YUV as limited range; ask here instead of relying on that.
    tagged_range = primary(probe(source, ffprobe)).get("color_range", "unknown") != "unknown"
    tagged = {
        "transfer": video["color_transfer"],
        "matrix": video["color_space"],
        "range": video["color_range"]
        if tagged_range or video["pix_fmt"].startswith("yuvj")
        else "unknown",
    }
    stated = {"transfer": transfer, "matrix": matrix, "range": color_range}
    colour: dict[str, dict[str, str]] = {}
    for name, tag in tagged.items():
        if tag != "unknown" and stated[name] and stated[name] != tag:
            raise ValueError(f"You stated {name} {stated[name]}, but the file is tagged {tag}")
        value = stated[name] if tag == "unknown" else tag
        colour[name] = {
            "value": value or "unknown",
            "from": "file tag" if tag != "unknown" else "user" if value else "unknown",
        }
    lut_fact: dict[str, Any] | None = None
    if lut:
        lut_fact = {"file": str(lut), "kind": lut_kind, "sha256": digest(lut)}
    chain: dict[str, Any] = {
        "name": CHAIN,
        "conversion": None,
        "lut": lut_fact,
        "steps": STEPS,
        "double_transform_allowed": allow_double_transform,
    }
    facts = _facts(video)
    result: dict[str, Any] = {
        "notice": NOTICE,
        "comparison": "compared",
        "reason": None,
        "questions": [],
        "source": {"file": str(source), "start": start, "seconds": seconds, **facts},
        "encode": {"file": str(encoded), **_facts(streams[1])},
        "colour": {**colour, "gamut": video["color_primaries"]},
        "source_state": source_state or "not stated",
        "chain": chain,
        "method": tool_versions(ffmpeg, ffprobe),
        "frames": None,
        "steps": {},
        "limits": [
            "Differences are RMS over the whole frame, so a small damaged patch reads low.",
            "Each stress step acts on display code values after the LUT, not on scene light.",
            "Whether the LUT expects this transfer and gamut is not checked.",
        ],
        "untrusted_fields": ["source.file", "encode.file", "chain.lut.file"],
    }

    def done() -> dict[str, Any]:
        if save:
            save_record(result, save, stamps)
        return result

    if refused := _refusal(*streams):
        result["comparison"], result["reason"] = refused
        return done()
    flags = {"transfer": "--transfer", "matrix": "--matrix", "range": "--range"}
    result["questions"] = [
        f"The source has no {name} tag. Which is it ({flags[name]})? A camera or brand tag "
        "does not answer this."
        for name, fact in colour.items()
        if fact["from"] == "unknown"
    ]
    if lut and not lut_kind:
        result["questions"].append(
            "Is the LUT a technical transform (Log to display) or a look (--lut-kind)?"
        )
    if result["questions"]:
        result["comparison"], result["reason"] = "needs_input", "Answer the questions and rerun"
        return done()
    if (
        lut_kind == "technical"
        and source_state in ("baked-look", "finished-export")
        and not allow_double_transform
    ):
        result["comparison"] = "refused"
        result["reason"] = (
            f"The source is stated as {source_state}, so a technical LUT would transform it "
            "twice. Pass --allow-double-transform to do it anyway."
        )
        return done()
    if colour["matrix"]["value"] not in MATRICES:
        result["comparison"] = "unsupported"
        result["reason"] = f"No RGB conversion for matrix {colour['matrix']['value']}"
        return done()
    available = set(run([ffmpeg, "-hide_banner", "-filters"]).split())
    needed = {"signalstats", "psnr", "lutrgb", "colorchannelmixer", *(["lut3d"] if lut else [])}
    if missing := sorted(needed - available):
        result["comparison"] = "unsupported"
        result["reason"] = f"This FFmpeg has no {', '.join(missing)}"
        return done()

    conversion = (
        f"scale=in_color_matrix={MATRICES[colour['matrix']['value']]}"
        f":in_range={colour['range']['value']}:out_range=pc"
        ":flags=accurate_rnd+full_chroma_int+bitexact,format=gbrp16le"
    )
    chain["conversion"] = conversion
    cut = ["-ss", str(start), *([] if seconds is None else ["-t", str(seconds)])]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        work = Path(temporary)
        look = conversion
        if lut and lut_fact:
            # A plain name in the working folder needs no filter escaping, and the hash
            # is of the bytes FFmpeg reads.
            copy = work / f"lut{lut.suffix.lower()}"
            shutil.copyfile(lut, copy)
            lut_fact["sha256"] = digest(copy)
            look += f",lut3d=file={copy.name}"
        parts = []
        for side, number, stream in zip("se", (0, 1), streams, strict=True):
            labels = "".join(f"[{side}_{name}]" for name in STEPS)
            # Frames pair by number; their timestamps are checked after the run.
            parts.append(
                f"[{number}:{stream['index']}]signalstats,metadata=print:file={side}.txt,"
                f"settb=1,setpts=N,{look},split={len(STEPS)}{labels}"
            )
            parts += [f"[{side}_{name}]{step}[{side}{name}]" for name, step in STEPS.items()]
        parts += [f"[e{name}][s{name}]psnr=stats_file={name}.log[{name}]" for name in STEPS]
        command = [ffmpeg, "-v", "error", "-xerror", "-nostdin"]
        command += [*cut, "-noautorotate", "-i", str(source)]
        command += ["-noautorotate", "-i", str(encoded), "-filter_complex", ";".join(parts)]
        for name in STEPS:
            command += ["-map", f"[{name}]"]
        command += ["-fps_mode", "passthrough", "-f", "null", "-"]
        process = capture(command, 6 * 3600, cwd=work)
        if process.returncode:
            raise RuntimeError("Look check failed: " + process.stderr[-2000:])
        sides = {side: _frames(work / f"{side}.txt") for side in "se"}
        if reason := mismatch(sides["s"], sides["e"]):
            result["comparison"], result["reason"] = "cannot_compare", reason
            return done()
        result["frames"] = len(sides["s"])
        seconds_of = [start + frame["pts_time"] for frame in sides["s"]]
        result["steps"] = {
            name: _difference(work / f"{name}.log", facts["bit_depth"], seconds_of)
            for name in STEPS
        }
        if views:
            worst = {name: step["worst"] for name, step in result["steps"].items()}
            rows = [
                {
                    "frame": item["frame"],
                    "chain": f"{look},{STEPS[name]}",
                    "title": f"{name}: frame {item['frame']}, source {item['source_seconds']} s, "
                    f"RMS difference {item['rms_difference']}",
                }
                for name, item in worst_moments(worst)
            ]
            written = write_views(
                views.resolve(),
                work,
                [(source, streams[0]), (encoded, streams[1])],
                cut,
                rows,
                VIEWS,
                [
                    f"Chain {CHAIN}. Both sides: {conversion}"
                    + (
                        f", then the LUT {lut.name} (SHA-256 {lut_fact['sha256']})"
                        if lut and lut_fact
                        else ", no LUT"
                    )
                    + ", then the step named above each moment.",
                    "Native size at 100% browser and screen zoom. Rotation and crop tags are "
                    "not applied. RGB PNG conversions cannot certify source chroma or bit depth.",
                    "The crop is where the luma of the two differs most after the step, so "
                    "damage elsewhere in the frame or in colour alone can be outside it.",
                ],
                ffmpeg,
            )
            result["views"] = {**written, "filters": {k: v[0] for k, v in VIEWS.items()}}
    return done()
