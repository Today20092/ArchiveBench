"""Compare FFmpeg's analysis filters with known defects: uv run tests/measure_analysis_tools.py.

Generates every clip in a temporary folder, about 1 GB. Nothing here is camera footage.
Results: docs/research/2026-12-26-analysis-tool-reuse.md. Needs a full FFmpeg build
(libx264, libx265, libvidstab, libvmaf). Modes: accuracy, pairs (added loss), timing,
scans (which sections to tune on) and picks (do the darkest and flattest sections help).
Run timing and scans alone. scans tunes with the ffmpeg on PATH. The thresholds were chosen on these clips, so real footage will do worse.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from itertools import pairwise
import json
import math
import os
from pathlib import Path
import random
import re
from statistics import mean, median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from archivebench.discovery import configure
from archivebench.presets import resolve_settings
from archivebench.progressive import run_progressive, save_pack_to_library, suggest_scenes

FPS = 25
SECONDS = 10
# FFmpeg 8.1.2 on Windows finds no default font.
FONT = "fontfile='C\\:/Windows/Fonts/consola.ttf':" if os.name == "nt" else ""
STILL = (
    "testsrc2=s=2560x1440:r=25,trim=end_frame=1,format=yuv420p,noise=alls=40:allf=u:all_seed=1,"
    "loop=loop=-1:size=1,setpts=N,trim=duration=10"
)
STATIC = f"{STILL},crop=1280:720:640:360"
# Whole even steps: crop rounds to even pixels in 4:2:0, and rounding would look like shake.
MOVING = f"{STILL},crop=1280:720:x='n*2':y=360"
FOCUS = (
    f"{MOVING},gblur=sigma=1:enable='gte(t,2)*lt(t,3)+gte(t,7)*lt(t,8)',"
    "gblur=sigma=2:enable='gte(t,3)*lt(t,4)+gte(t,6)*lt(t,7)',"
    "gblur=sigma=4:enable='gte(t,4)*lt(t,6)'"
)
CUTS = (
    "testsrc2=s=1280x720:r=25:d=2[a];smptebars=s=1280x720:r=25:d=2[b];"
    "rgbtestsrc=s=1280x720:r=25:d=2[c];color=c=0x808080:s=1280x720:r=25:d=2[d];"
    f"{MOVING},trim=duration=2[e];[a][b][c][d][e]concat=n=5:v=1:a=0"
)
BLACK_FREEZE = (
    f"{MOVING},loop=loop=25:size=1:start=150,setpts=N,trim=duration=10,"
    "drawbox=c=black:t=fill:enable='between(n,50,74)'"
)
BLACK_TRUTH = {
    "cut": [(2.0, 2.0), (3.0, 3.0)],
    "black": [(2.0, 3.0)],
    "freeze": [(2.0, 3.0), (6.0, 7.0)],
}
# Lifted blacks and half the contrast in 10 bits, like an ungraded log picture.
LOG = "format=yuv420p10le,lutyuv=y='128+(val-64)*0.5':u='512+(val-512)*0.5':v='512+(val-512)*0.5'"
TEN = "yuv420p10le"
FLAT = "color=s=1280x720:r=25:d=10,format=yuv420p10le"

# name: (graph, pixel format, {defect: [(start, end), ...]}). Unlisted defects are absent.
CLIPS: dict[str, tuple[str, str, dict[str, list[tuple[float, float]]]]] = {
    "clean": (MOVING, "yuv420p", {}),
    "text": (
        f"{STATIC},drawtext={FONT}text='ArchiveBench 0123456789 Il1O0':fontsize=18:fontcolor=white:"
        "box=1:boxcolor=black:x=40:y=40",
        "yuv420p",
        {"freeze": [(0, 10)]},
    ),
    "haze": (
        f"{MOVING},eq=contrast=0.35:brightness=0.12:enable='gte(t,3)*lt(t,6)'",
        "yuv420p",
        {"haze": [(3, 6)]},
    ),
    "grain": (
        f"{STATIC},noise=alls=20:allf=t+u:all_seed=7:enable='gte(t,3)*lt(t,7)'",
        "yuv420p",
        {"freeze": [(0, 3), (7, 10)]},
    ),
    "shake": (
        f"{STILL},crop=1280:720:"
        "x='640+(between(t,3,4.99)*4+between(t,5,6.99)*24)*sin(2*PI*6*t)':"
        "y='360+(between(t,3,4.99)*3+between(t,5,6.99)*18)*sin(2*PI*7.3*t)'",
        "yuv420p",
        {"shake": [(3, 7)], "freeze": [(0, 3), (7, 10)]},
    ),
    "pan": (
        f"{STILL},crop=1280:720:x='clip((n-50)*6,0,900)':y=360",
        "yuv420p",
        {"freeze": [(0, 2), (8, 10)]},
    ),
    "pan_shake": (
        f"{STILL},crop=1280:720:x='100+n*4+gte(t,3)*lt(t,7)*8*sin(2*PI*6*t)':"
        "y='360+gte(t,3)*lt(t,7)*6*sin(2*PI*7.3*t)'",
        "yuv420p",
        {"shake": [(3, 7)]},
    ),
    "subject": (
        f"{STATIC}[bg];{STILL},crop=400:400:0:0[box];"
        "[bg][box]overlay=x='100+t*70':y='160+60*sin(t)'",
        "yuv420p",
        {},
    ),
    "focus": (FOCUS, "yuv420p", {"blur": [(2, 8)]}),
    "cuts": (
        CUTS,
        "yuv420p",
        {"cut": [(2, 2), (4, 4), (6, 6), (8, 8)], "freeze": [(2, 8)]},
    ),
    # The same texture on both sides, then again at a fifth of the brightness.
    "matched_cuts": (
        f"{MOVING},trim=duration=3[a];{MOVING},hflip,trim=duration=3[b];"
        f"{MOVING},vflip,trim=duration=4[c];[a][b][c]concat=n=3:v=1:a=0,"
        "lutyuv=y='16+(val-16)*0.2':enable='gte(t,4)'",
        "yuv420p",
        {"cut": [(3, 3), (6, 6)]},
    ),
    "dissolve": (
        f"{MOVING},trim=duration=6[a];mandelbrot=s=1280x720:r=25,trim=duration=5,format=yuv420p[b];"
        "[a][b]xfade=duration=1:offset=5",
        "yuv420p",
        {"cut": [(5, 6)]},
    ),
    "flashes": (
        f"{MOVING},drawbox=c=white:t=fill:enable='eq(n,75)+eq(n,150)+between(n,200,201)'",
        "yuv420p",
        {},
    ),
    "flicker": (
        f"{MOVING},eq=eval=frame:"
        "brightness='(gte(t,3)*lt(t,5)*0.02+gte(t,5)*lt(t,7)*0.06)*sin(2*PI*6*t)'",
        "yuv420p",
        {"flicker": [(3, 7)]},
    ),
    "lowlight": (
        f"{MOVING},lutyuv=y='16+(val-16)*0.2':enable='lt(t,5)',"
        "lutyuv=y='16+(val-16)*0.05':enable='gte(t,5)'",
        "yuv420p",
        {},
    ),
    "blackfreeze": (BLACK_FREEZE, "yuv420p", BLACK_TRUTH),
    "black_end": (
        f"{MOVING},drawbox=c=black:t=fill:enable='gte(t,8)'",
        "yuv420p",
        {"cut": [(8, 8)], "black": [(8, 10)], "freeze": [(8, 10)]},
    ),
    "repeats": ("testsrc2=s=1280x720:r=25/2:d=10,fps=25", "yuv420p", {}),
    "gradient": (f"{FLAT},geq=lum='256+X*128/W':cb=512:cr=512", TEN, {"freeze": [(0, 10)]}),
    "sky": (f"{FLAT},geq=lum='500+Y*120/H+N/25':cb=600:cr=440", TEN, {}),
    "vfr": (f"{MOVING},select='not(between(n,75,149)*mod(n,3))'", "yuv420p", {}),
    "tenbit": (MOVING, TEN, {}),
    "log_clean": (f"{MOVING},{LOG}", TEN, {}),
    "log_cuts": (
        f"{CUTS},{LOG}",
        TEN,
        {"cut": [(2, 2), (4, 4), (6, 6), (8, 8)], "freeze": [(2, 8)]},
    ),
    "log_focus": (f"{FOCUS},{LOG}", TEN, {"blur": [(2, 8)]}),
    "log_shake": (
        f"{STILL},crop=1280:720:x='640+4*sin(2*PI*6*t)':y='360+3*sin(2*PI*7.3*t)',{LOG}",
        TEN,
        {"shake": [(0, 10)]},
    ),
    "log_black": (f"{BLACK_FREEZE},{LOG}", TEN, BLACK_TRUTH),
}

HIGH = [
    "signalstats=stat=brng",
    "scdet=threshold=10",
    "blackdetect=d=0.1",
    "freezedetect=n=-60dB:d=0.5",
]
LOW = ["blurdetect=block_width=32:block_height=32:block_pct=80", "blockdetect"]
SHAKE = "vidstabdetect=shakiness=8:result=shake.trf:fileformat=ascii"


def ffmpeg(binary: str, *args: str, cwd: Path) -> str:
    done = subprocess.run(
        [binary, "-hide_banner", "-nostdin", "-y", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        errors="replace",
    )
    if done.returncode:
        raise RuntimeError(done.stderr[-1500:])
    return done.stderr


def make(binary: str, target: Path, graph: str, pixel: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg(
        binary,
        *("-filter_complex", f"{graph},format={pixel}[v]", "-map", "[v]"),
        *("-fps_mode", "passthrough", "-c:v", "libx264", "-qp", "0", "-preset", "veryfast"),
        target.name,
        cwd=target.parent,
    )


def graph(every: int = 1) -> str:
    """One decode. Blur, block and shake accept 8-bit only, so they branch off first.

    Blur and block are single-threaded and slow, but judge each frame alone, so they can skip
    frames. Shake compares neighbours and cannot.
    """
    return (
        f"[0:v:0]split=3[hi][lo][mo];[hi]{','.join(HIGH)},metadata=mode=print:file=hi.txt[a];"
        f"[lo]select='not(mod(n,{every}))',format=yuv420p,{','.join(LOW)},"
        f"metadata=mode=print:file=lo.txt[b];[mo]format=yuv420p,{SHAKE}[c]"
    )


def outputs(*labels: str) -> list[str]:
    return [
        part
        for label in labels
        for part in ("-map", f"[{label}]", "-fps_mode", "passthrough", "-f", "null", "-")
    ]


def parse(path: Path) -> list[dict[str, float]]:
    frames: list[dict[str, float]] = []
    for line in path.read_text().splitlines():
        if line.startswith("frame:"):
            frames.append({"t": float(line.rsplit("pts_time:", 1)[1])})
        else:
            key, value = line.removeprefix("lavfi.").split("=", 1)
            try:
                frames[-1][key] = float(value)
            except ValueError:
                pass
    return frames


def global_motion(path: Path) -> list[tuple[float, float]]:
    """Median local motion per frame in pixels; no matched block counts as unknown (nan)."""
    out = []
    for line in path.read_text().splitlines():
        if line.startswith("Frame"):
            local = re.findall(r"LM (-?\d+) (-?\d+)", line)
            out.append(
                (median(int(x) for x, _ in local), median(int(y) for _, y in local))
                if local
                else (math.nan, math.nan)
            )
    return out


def scan(
    binary: str, source: Path, every: int = 1, window: tuple[float, float] | None = None
) -> list[dict[str, float]]:
    """Per-frame values; a skipped blur or block value repeats the last measured one."""
    work = source.parent
    seek = ("-ss", str(window[0]), "-t", str(window[1])) if window else ()
    graphs = ("-filter_complex", graph(every), *outputs("a", "b", "c"))
    ffmpeg(binary, *seek, "-i", source.name, "-an", *graphs, cwd=work)
    frames = parse(work / "hi.txt")
    low = parse(work / "lo.txt")
    moves = global_motion(work / "shake.trf")
    if len(frames) != len(moves) or len(low) != math.ceil(len(frames) / every):
        raise RuntimeError(f"{source}: partial report ({len(frames)}, {len(low)}, {len(moves)})")
    for i, (frame, (x, y)) in enumerate(zip(frames, moves)):
        sampled = low[i // every]
        frame.update({k: v for k, v in sampled.items() if k != "t"}, dx=x, dy=y)
        frame["t"] += window[0] if window else 0
    return frames


def runs(frames: list[dict], flags: list[bool], shortest: float) -> list[tuple[float, float]]:
    found, start = [], None
    for frame, flag in zip([*frames, {"t": frames[-1]["t"] + 1 / FPS}], [*flags, False]):
        if flag and start is None:
            start = frame["t"]
        elif not flag and start is not None:
            if frame["t"] - start >= shortest - 1e-6:
                found.append((round(start, 2), round(frame["t"], 2)))
            start = None
    return found


def closed(frames: list[dict], start: str, end: str) -> list[tuple[float, float]]:
    """Pair the interval keys. FFmpeg never reports the end when the file stops first."""
    last = frames[-1]["t"] + 1 / FPS
    offset = frames[0]["t"]
    starts = [f[start] + offset for f in frames if start in f]
    ends = [f[end] + offset for f in frames if end in f]
    return [
        (round(s, 2), round(ends[i] if i < len(ends) else last, 2)) for i, s in enumerate(starts)
    ]


def rolling(values: list[float], size: int = FPS) -> list[list[float]]:
    half = size // 2
    return [values[max(0, i - half) : i + half + 1] for i in range(len(values))]


def turns(window: list[float], smallest: float) -> int:
    """Direction changes. Shake and flicker swing back and forth; a pan start or fade does not."""
    return sum(a * b < 0 for a, b in pairwise([v for v in window if abs(v) > smallest]))


def shake_rms(frames: list[dict]) -> list[float]:
    """Motion left after removing the one-second average, which is the pan."""
    total = [0.0] * len(frames)
    swings = [0] * len(frames)
    for axis in ("dx", "dy"):
        # A cut has no camera motion. Dropped frames make a longer step, so use speed.
        values = [0.0]
        for a, b in pairwise(frames):
            known = not math.isnan(b[axis]) and "scd.time" not in b
            values.append(b[axis] / ((b["t"] - a["t"]) * FPS) if known else 0.0)
        fast = [v - mean(w) for v, w in zip(values, rolling(values))]
        total = [t + mean(v * v for v in w) for t, w in zip(total, rolling(fast, 13))]
        swings = [max(n, turns(w, 0.5)) for n, w in zip(swings, rolling(fast))]
    return [math.sqrt(t) if n >= 4 else 0.0 for t, n in zip(total, swings)]


def flicker_level(frames: list[dict]) -> list[float]:
    """How far mean luma swings, in 8-bit codes, where it reverses at least 6 times a second."""
    scale = 4 if frames[0].get("signalstats.YBITDEPTH", 8) > 8 else 1
    luma = [f["signalstats.YAVG"] / scale for f in frames]
    steps = [0.0, *(b - a for a, b in pairwise(luma))]
    out = []
    for window in rolling(steps):
        out.append(median(abs(s) for s in window) if turns(window, 0.25) >= 6 else 0.0)
    return out


def detect(frames: list[dict]) -> dict[str, list[tuple[float, float]]]:
    blur = [f.get("blur", math.nan) for f in frames]
    known = sorted(b for b in blur if math.isfinite(b))
    sharp = known[len(known) // 10] if known else math.nan
    spread = [f["signalstats.YHIGH"] - f["signalstats.YLOW"] for f in frames]
    normal = sorted(spread)[len(spread) * 9 // 10]
    return {
        "cut": [(round(f["t"], 2),) * 2 for f in frames if "scd.time" in f],
        "black": closed(frames, "black_start", "black_end"),
        "freeze": closed(frames, "freezedetect.freeze_start", "freezedetect.freeze_end"),
        "blur": runs(frames, [b > 1.25 * sharp for b in blur], 0.5),
        "haze": runs(frames, [s < 0.6 * normal for s in spread], 0.5),
        "shake": runs(frames, [s > 1 for s in shake_rms(frames)], 0.5),
        "flicker": runs(frames, [v > 1 for v in flicker_level(frames)], 0.5),
    }


def compare(found: list, truth: list, slack: float) -> dict[str, list]:
    near = [(f, t) for f in found for t in truth if f[0] <= t[1] + slack and f[1] >= t[0] - slack]
    return {
        "hit": [t for t in truth if any(t == n for _, n in near)],
        "missed": [t for t in truth if all(t != n for _, n in near)],
        "false": [f for f in found if all(f != n for n, _ in near)],
    }


def judge(binary: str, root: Path, every: int, name: str) -> dict:
    source, pixel, truth = CLIPS[name]
    path = root / name / f"{name}.mkv"
    make(binary, path, source, pixel)
    frames = scan(binary, path, every)
    found = detect(frames)
    shake, flicker = shake_rms(frames), flicker_level(frames)
    seconds = []
    for second in range(SECONDS):
        part = [i for i, f in enumerate(frames) if second <= f["t"] < second + 1]
        row = {
            key.rsplit(".")[-1]: round(median(frames[i].get(key, math.nan) for i in part), 2)
            for key in ("blur", "block", *(f"signalstats.{k}" for k in ("YMIN", "YAVG", "YDIF")))
        }
        row["spread"] = median(
            frames[i]["signalstats.YHIGH"] - frames[i]["signalstats.YLOW"] for i in part
        )
        row["cut_score"] = max(frames[i].get("scd.score", 0) for i in part)
        row["shake"] = round(max(shake[i] for i in part), 2)
        row["flicker"] = round(max(flicker[i] for i in part), 2)
        seconds.append(row)
    checks = {k: compare(v, truth.get(k, []), 0.05) for k, v in found.items()}
    return dict(clip=name, frames=len(frames), found=found, checks=checks, seconds=seconds)


def accuracy(binary: str, root: Path, every: int) -> None:
    totals: dict[str, dict[str, int]] = {}
    with ThreadPoolExecutor(8) as pool:
        for row in pool.map(lambda name: judge(binary, root, every, name), CLIPS):
            for kind, check in row["checks"].items():
                total = totals.setdefault(kind, dict(hit=0, missed=0, false=0, clips_with_false=0))
                for key, values in check.items():
                    total[key] += len(values)
                total["clips_with_false"] += bool(check["false"])
            print(json.dumps(row), flush=True)
    print(json.dumps(dict(totals=totals)))


def pairs(binary: str, root: Path) -> None:
    """Added loss against a matched source, including sources that were already bad."""
    lossless = ("-c:v", "libx264", "-qp", "0", "-preset", "veryfast")
    lossy = ("-c:v", "libx264", "-preset", "veryfast", "-crf")
    for name in ("clean", "grain", "focus", "gradient", "sky"):
        make(binary, root / f"{name}.mkv", CLIPS[name][0], CLIPS[name][1])
    # Steps in 10-bit codes: 4 is what an 8-bit copy leaves, 16 is gross banding.
    steps = "lutyuv=y='floor(val/{0})*{0}':enable='between(t,3,6.99)'"
    derived = {
        "banded": ("gradient", ("-vf", steps.format(4), *lossless)),
        "banded_16": ("gradient", ("-vf", steps.format(16), *lossless)),
        "sky_8bit": ("sky", ("-pix_fmt", "yuv420p", *lossy, "35")),
        "clean_good": ("clean", (*lossy, "16")),
        "clean_blocky": ("clean", (*lossy, "45", "-x264-params", "no-deblock=1")),
        "clean_soft": ("clean", ("-vf", "gblur=sigma=1.5", *lossless)),
        "grain_lost": ("grain", (*lossy, "35")),
        "focus_good": ("focus", (*lossy, "16")),
    }
    for name, (source, options) in derived.items():
        ffmpeg(binary, "-i", f"{source}.mkv", *options, f"{name}.mkv", cwd=root)

    def sides(name: str) -> dict[str, float]:
        work = root / f"scan_{name}"
        work.mkdir(exist_ok=True)
        (work / "in.mkv").write_bytes((root / f"{name}.mkv").read_bytes())
        frames = [f for f in scan(binary, work / "in.mkv", 5) if 3 <= f["t"] < 7]
        keys = ("blur", "block", "signalstats.YAVG", "signalstats.YDIF")
        return {k: round(median(f.get(k, math.nan) for f in frames), 2) for k in keys}

    def cambi(output: str, source: str, contrast: int = 2) -> dict:
        log = f"cambi_{output}_{contrast}.json"
        ffmpeg(
            binary,
            *("-i", f"{output}.mkv", "-i", f"{source}.mkv", "-lavfi"),
            "[0:v]format=yuv420p10le[d];[1:v]format=yuv420p10le[r];[d][r]libvmaf="
            f"feature='name=cambi\\:full_ref=true\\:max_log_contrast={contrast}':"
            f"n_threads=4:log_fmt=json:log_path={log}",
            *("-f", "null", "-"),
            cwd=root,
        )
        report = json.loads((root / log).read_text())
        rows = [f["metrics"] for f in report["frames"]]
        names = sorted(k for k in rows[0] if "cambi" in k)
        return dict(
            version=report["version"],
            **{k: [round(median(r[k] for r in rows[a:b]), 2) for a, b in PHASES] for k in names},
        )

    PHASES = ((0, 75), (75, 175), (175, 250))
    jobs: list[tuple] = [(n, s) for n, (s, _) in derived.items()]
    jobs += [("clean", "clean"), ("banded", "banded")]
    jobs += [("banded", "gradient", 5), ("banded_16", "gradient", 5)]
    with ThreadPoolExecutor(6) as pool:
        measured = dict(
            zip(names := sorted({n for j in jobs for n in j[:2]}), pool.map(sides, names))
        )
        for (output, source, *_), bands in zip(jobs, pool.map(lambda j: cambi(*j), jobs)):
            row = dict(output=output, source=source, before=measured[source])
            print(json.dumps(dict(**row, after=measured[output], cambi=bands)), flush=True)


def timing(binary: str, root: Path, rounds: int) -> None:
    """Alternate one shared decode with one decode per filter on 4K 10-bit HEVC."""
    ffmpeg(
        binary,
        "-filter_complex",
        "testsrc2=s=4352x2448:r=25,trim=end_frame=1,format=yuv420p10le,"
        "noise=alls=40:allf=u:all_seed=1,loop=loop=-1:size=1,setpts=N,trim=duration=4,"
        "crop=3840:2160:x='n*2':y=100,noise=alls=6:allf=t:all_seed=2,format=yuv420p10le[v]",
        *("-map", "[v]", "-c:v", "libx265", "-preset", "ultrafast", "-b:v", "150M"),
        *("-x265-params", "log-level=error:keyint=12", "source.mkv"),
        cwd=root,
    )

    def timed(*args: str) -> dict[str, float]:
        start = perf_counter()
        log = ffmpeg(binary, "-benchmark", "-i", "source.mkv", "-an", *args, cwd=root)
        seconds = perf_counter() - start
        return dict(
            seconds=seconds,
            cpu=float(re.findall(r"utime=([\d.]+)", log)[-1]),
            peak_mib=int(re.findall(r"maxrss=(\d+)", log)[-1]) / 1024,
        )

    def alone(chain: str) -> dict[str, float]:
        return timed("-vf", chain, "-fps_mode", "passthrough", "-f", "null", "-")

    sampled = "select='not(mod(n,12))',format=yuv420p,"
    text = ",metadata=mode=print:file=one.txt"
    filters = {f.split("=")[0]: f + text for f in HIGH}
    filters |= {f.split("=")[0]: sampled + f + text for f in LOW}
    filters["vidstabdetect"] = f"format=yuv420p,{SHAKE}"
    rows: dict[str, list[dict[str, float]]] = {}
    for number in range(rounds):
        order = ["shared", "separate"][:: 1 if number % 2 else -1]
        for kind in ["decode", *order]:
            if kind == "decode":
                rows.setdefault(kind, []).append(alone("null"))
            elif kind == "shared":
                args = ("-filter_complex", graph(12), *outputs("a", "b", "c"))
                rows.setdefault(kind, []).append(timed(*args))
            else:
                parts = {name: alone(chain) for name, chain in filters.items()}
                for name, part in parts.items():
                    rows.setdefault(name, []).append(part)
                total = {k: sum(p[k] for p in parts.values()) for k in ("seconds", "cpu")}
                total["peak_mib"] = max(p["peak_mib"] for p in parts.values())
                rows.setdefault(kind, []).append(total)
    summary = {
        name: {
            key: [round(f(r[key] for r in values), 2) for f in (median, min, max)]
            for key in ("seconds", "cpu", "peak_mib")
        }
        for name, values in rows.items()
    }
    ratios = [
        a["seconds"] / b["seconds"] for a, b in zip(rows["separate"], rows["shared"], strict=True)
    ]
    size = (root / "source.mkv").stat().st_size
    written = sum((root / n).stat().st_size for n in ("hi.txt", "lo.txt", "shake.trf"))
    details = dict(rounds=rounds, frames=100, source_bytes=size, report_bytes=written)
    print(json.dumps(dict(**details, median_low_high=summary, separate_over_shared=ratios)))


REEL = (
    "text haze grain shake pan focus cuts flashes lowlight blackfreeze repeats gradient sky tenbit"
).split()


def packet_windows(source: Path) -> list[float]:
    """Five-second windows, most packet bytes first."""
    command = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-of", "csv=p=0"]
    listing = subprocess.run(
        [*command, "-show_entries", "packet=pts_time,size", str(source)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    sizes: dict[float, int] = {}
    for line in listing.split():
        time, size = line.split(",")[:2]
        window = float(time) // 5 * 5
        sizes[window] = sizes.get(window, 0) + int(size)
    return sorted(sizes, key=lambda w: sizes[w], reverse=True)


def signal_windows(frames: list[dict]) -> list[float]:
    """Busiest, flattest and darkest window. Written for this reel, so its result is a best case."""
    windows: dict[float, list[dict]] = {}
    for frame in frames:
        windows.setdefault(frame["t"] // 5 * 5, []).append(frame)

    def level(window: float, key: str) -> float:
        return median(f[key] for f in windows[window])

    def edges(window: float) -> float:
        return mean(math.isfinite(f["blur"]) for f in windows[window])

    busy = max(windows, key=lambda w: level(w, "signalstats.YDIF"))
    flat = max((w for w in windows if edges(w) < 0.5), key=lambda w: level(w, "signalstats.YAVG"))
    lit = [w for w in windows if w not in (busy, flat) and level(w, "signalstats.YAVG") > 90]
    return [busy, flat, min(lit, key=lambda w: level(w, "signalstats.YAVG"))]


def tuned_quality(source: Path, starts: list[float], work: Path) -> int:
    """Quality of the smallest libx264 preset at VMAF 93, after fresh validation and a reload."""
    config: dict = dict(
        depth="thorough",
        scoring="vmaf",
        quality_floor=93,
        predict_targets=[93],
        budget_minutes=5,
        encoders=["libx264"],
        efforts=["balanced"],
        variants=[dict(id="match", label="Match", pixel_format="source", resolution="original")],
        samples=[dict(path=str(source), label=f"{t:g}s", start=t, seconds=5) for t in starts],
    )
    configure(config, goal="smallest", floor=93)
    result = run_progressive(config, work / "run", cache_dir=work / "cache")
    pack = result["preset_pack"]
    [slot] = [s for s in pack["slots"] if s["id"] == "smallest"]
    if result["skipped"] or slot["evidence_status"] != "validated":
        raise RuntimeError(f"No qualified preset: {result['skipped']}, {slot['evidence_status']}")
    [saved] = save_pack_to_library(pack, work / "library", slots=["smallest"])
    preset = json.loads(Path(saved["path"]).read_text(encoding="utf-8"))
    return resolve_settings(preset)["quality"]


def section_scores(binary: str, source: Path, quality: int) -> dict[str, float]:
    output, log = f"q{quality}.mkv", f"q{quality}.json"
    options = ("-c:v", "libx264", "-preset", "medium", "-crf", str(quality), "-pix_fmt", TEN)
    ffmpeg(binary, "-i", source.name, *options, output, cwd=source.parent)
    score = f"libvmaf=model=version=vmaf_v0.6.1:n_threads=16:log_fmt=json:log_path={log}"
    sides = ("-i", output, "-i", source.name)
    ffmpeg(binary, *sides, "-lavfi", score, "-f", "null", "-", cwd=source.parent)
    frames = json.loads((source.parent / log).read_text())["frames"]
    size = FPS * SECONDS
    return {
        name: round(mean(f["metrics"]["vmaf"] for f in frames[i * size : (i + 1) * size]), 1)
        for i, name in enumerate(REEL)
    }


def scans(binary: str, root: Path) -> None:
    """Does a sparse, high-risk or full scan lead to a preset that holds for every section?"""
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda n: make(binary, root / f"{n}.mkv", *CLIPS[n][:2]), REEL))
    count = len(REEL)
    source = root / "reel" / "reel.mkv"
    source.parent.mkdir(exist_ok=True)
    ffmpeg(
        binary,
        *(part for name in REEL for part in ("-i", f"{name}.mkv")),
        "-filter_complex",
        "".join(f"[{i}:v]format={TEN},setsar=1[v{i}];" for i in range(count))
        + "".join(f"[v{i}]" for i in range(count))
        + f"concat=n={count}:v=1:a=0[v]",
        *("-map", "[v]", "-c:v", "libx265", "-preset", "fast", "-crf", "12"),
        *("-x265-params", "log-level=error:keyint=25", str(source)),
        cwd=root,
    )

    def risky() -> list[float]:
        windows = packet_windows(source)[:6]
        for start in windows:
            scan(binary, source, 12, (start, 5))
        return windows[:3]

    choices = {
        "sparse": lambda: [s["start"] for s in suggest_scenes([source], count=3)],
        "high_risk": risky,
        "full": lambda: signal_windows(scan(binary, source, 12)),
    }
    for name, choose in choices.items():
        start = perf_counter()
        starts = choose()
        scanned = perf_counter()
        with redirect_stdout(sys.stderr):
            quality = tuned_quality(source, starts, root / name)
        saved = perf_counter()
        scores = section_scores(binary, source, quality)
        row = dict(
            scan=name,
            starts=starts,
            quality=quality,
            scan_seconds=round(scanned - start, 1),
            saved_seconds=round(saved - start, 1),
            under_floor={k: v for k, v in scores.items() if v < 93},
            sections=scores,
        )
        print(json.dumps(row), flush=True)


def replace_redundant(scenes: list[dict], count: int) -> list[dict]:
    """Drop the current picks that look most like another section until `count` remain."""
    kept = list(scenes)
    keys = scenes[0]["observations"]
    span = {
        k: max(s["observations"][k] for s in scenes) - min(s["observations"][k] for s in scenes)
        for k in keys
    }

    def nearest(scene: dict) -> float:
        return min(
            sum(
                abs(scene["observations"][k] - other["observations"][k]) / (span[k] or 1)
                for k in keys
            )
            for other in kept
            if other is not scene
        )

    while len(kept) > count:
        current = [s for s in kept if s["role"] not in ("darkest", "flattest")]
        # Two similar picks always tie: drop the typical one, then the later one.
        kept.remove(min(reversed(current), key=lambda s: (nearest(s), s["role"] == "demanding")))
    return kept


def picks(binary: str, root: Path, reels: int) -> None:
    """Weak sections with the current, added and replaced picks, over shuffled reels.

    Every clip is scored once per quality, so a reel's preset is the smallest one at which
    all its chosen sections reach VMAF 93. Nothing is tuned, validated or timed here.
    A clip played once is shorter than the gap between two looks, so a chosen window often
    straddles two clips. Played twice, it fills the window more often.
    """
    seconds, floor = 5, 93
    qualities = range(29, 13, -3)

    def score(name: str) -> dict[int, list[float]]:
        raw, source = root / f"{name}.mkv", root / f"{name}-5s.mkv"
        make(binary, raw, *CLIPS[name][:2])
        ffmpeg(
            binary,
            *("-i", raw.name, "-t", str(seconds), "-pix_fmt", TEN, "-r", str(FPS)),
            *("-c:v", "libx265", "-preset", "fast", "-crf", "12"),
            *("-x265-params", "log-level=error:keyint=25", source.name),
            cwd=root,
        )
        raw.unlink()
        rows = {}
        for quality in qualities:
            output, log = f"{name}-{quality}.mkv", f"{name}-{quality}.json"
            options = ("-c:v", "libx264", "-preset", "medium", "-crf", str(quality))
            ffmpeg(binary, "-i", source.name, *options, "-pix_fmt", TEN, output, cwd=root)
            metric = f"libvmaf=model=version=vmaf_v0.6.1:n_threads=2:log_fmt=json:log_path={log}"
            pair = ("-i", output, "-i", source.name)
            ffmpeg(binary, *pair, "-lavfi", metric, "-f", "null", "-", cwd=root)
            frames = json.loads((root / log).read_text())["frames"]
            rows[quality] = [f["metrics"]["vmaf"] for f in frames]
        return rows

    with ThreadPoolExecutor(8) as pool:
        scores = dict(zip(REEL, pool.map(score, REEL)))

    def compare_reel(layout: tuple[int, int]) -> dict:
        plays, seed = layout
        order = list(REEL)
        if seed:
            random.Random(seed).shuffle(order)
        listing, reel = root / f"reel-{plays}-{seed}.txt", root / f"reel-{plays}-{seed}.mkv"
        listing.write_text("".join(f"file '{name}-5s.mkv'\n" * plays for name in order))
        ffmpeg(
            binary,
            *("-f", "concat", "-i", listing.name, "-c", "copy", reel.name),
            cwd=root,
        )
        levels = {q: [v for name in order for v in scores[name][q] * plays] for q in qualities}

        def weak(starts: list[float]) -> tuple[int, list[str]]:
            """The preset these sections lead to, and the clips it leaves below the floor."""
            size = seconds * FPS
            chosen = [round(start * FPS) for start in starts]
            passing = [
                q for q in qualities if all(mean(levels[q][i : i + size]) >= floor for i in chosen)
            ]
            quality = passing[0] if passing else qualities[-1]
            return quality, [n for n in order if mean(scores[n][quality]) < floor]

        scenes = suggest_scenes([reel], count=3, ffmpeg=binary)
        reel.unlink()
        chosen = {
            "current": scenes[:3],
            "added": scenes,
            "replaced": replace_redundant(scenes, 3),
        }
        base = set(weak([s["start"] for s in chosen["current"]])[1])
        rows = {}
        for variant, sections in chosen.items():
            starts = [s["start"] for s in sections]
            quality, missed = weak(starts)
            hard = [s for s in sections if s["role"] in ("darkest", "flattest")]
            # A false pick is a hard section whose removal leaves the preset as it is.
            false = [
                s["role"]
                for s in hard
                if weak([t for t in starts if t != s["start"]])[0] == quality
            ]
            rows[variant] = dict(
                sections={
                    s["start"]: f"{s['role']}: {order[int(s['start'] // (seconds * plays))]}"
                    for s in sections
                },
                quality=quality,
                found=sorted(base - set(missed)),
                missed=missed,
                newly_weak=sorted(set(missed) - base),
                false_picks=false,
                encoded_seconds=seconds * len(sections),
            )
        return rows

    for plays in (1, 2):
        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(compare_reel, [(plays, seed) for seed in range(reels)]))
        for seed, rows in enumerate(results):
            print(json.dumps(dict(plays=plays, reel=seed, **rows)))
        for variant in results[0]:
            rows = [r[variant] for r in results]
            total = {
                k: sum(len(r[k]) for r in rows)
                for k in ("found", "missed", "newly_weak", "false_picks")
            }
            seconds_encoded = sum(r["encoded_seconds"] for r in rows)
            print(
                json.dumps(
                    dict(
                        section_seconds=seconds * plays,
                        variant=variant,
                        **total,
                        encoded_seconds=seconds_encoded,
                        presets=[r["quality"] for r in rows],
                    )
                )
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode",
        nargs="?",
        choices=("accuracy", "pairs", "timing", "scans", "picks"),
        default="accuracy",
    )
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--every", type=int, default=1, help="blur and block on every Nth frame")
    parser.add_argument("--rounds", type=int, default=5, help="alternating timing rounds")
    parser.add_argument("--reels", type=int, default=12, help="shuffled reels for picks")
    parser.add_argument("--keep", type=Path, help="use this folder and leave the clips in it")
    args = parser.parse_args()
    with TemporaryDirectory() as temporary:
        root = args.keep or Path(temporary)
        root.mkdir(parents=True, exist_ok=True)
        if args.mode == "accuracy":
            accuracy(args.ffmpeg, root, args.every)
        elif args.mode == "pairs":
            pairs(args.ffmpeg, root)
        elif args.mode == "timing":
            timing(args.ffmpeg, root, args.rounds)
        elif args.mode == "picks":
            picks(args.ffmpeg, root, args.reels)
        else:
            scans(args.ffmpeg, root)
