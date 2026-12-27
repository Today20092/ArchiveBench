"""Measure the returns on a small fixed grid with uv run tests/measure_tradeoffs.py.

Use six generated patterns so the source interval and within-section timing
noise can both be inspected. These patterns are not a camera population.
The temporary project contains only synthetic footage. Requires FFmpeg,
libx264 and libvmaf. Progress goes to stderr and the summary to stdout.
"""

from contextlib import redirect_stdout
import json
from pathlib import Path
import sys
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from archivebench.core import benchmark, run, save
from archivebench.optimization import analyze

PATTERNS = ("testsrc2", "testsrc", "mandelbrot", "rgbtestsrc", "smptebars", "smptehdbars")
CONTROLS = [14, 16, 18, 20, 24, 28, 32]


def measure(root: Path) -> dict:
    samples = []
    for pattern in PATTERNS:
        path = root / f"{pattern}.mkv"
        run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"{pattern}=size=320x180:rate=24",
                "-t",
                "2",
                "-pix_fmt",
                "yuv420p",
                "-c:v",
                "ffv1",
                str(path),
            ]
        )
        samples.append({"path": str(path), "label": pattern, "start": 0, "seconds": 1})
    config = {
        "version": 1,
        "strategy": "fixed",
        "mode": "quick",
        "profile": "compact",
        "budget_minutes": 6,
        "pixel_format": "yuv420p",
        "resolution": "original",
        "samples": samples,
        "encoders": ["libx264"],
        "fixed_settings": {"libx264": CONTROLS},
        "encode_repeats": 3,
    }
    save(root / "config.json", config)
    output = root / "benchmark"
    start = perf_counter()
    with redirect_stdout(sys.stderr):
        benchmark(root / "config.json", output)
    benchmark_seconds = perf_counter() - start
    path = output / "results.json"
    result = json.loads(path.read_text(encoding="utf-8"))
    actual = len(result["trials"])
    if (
        result["status"] != "completed"
        or result["skipped"]
        or actual != len(PATTERNS) * len(CONTROLS)
        or any(len(t["timings"]) != 3 for t in result["trials"])
    ):
        raise RuntimeError(f"Incomplete grid ({actual} trials). Check benchmark diagnostics.")
    examples = {}
    # Reopen the same evidence as optimization requests do, excluding HTTP and rendering.
    latencies = []
    for tolerance in (0, 0.5, 1) * 10:
        start = perf_counter()
        stored = json.loads(path.read_text(encoding="utf-8"))
        analysis = analyze(stored, priority="storage", quality_floor=93, tolerance=tolerance)
        latencies.append((perf_counter() - start) * 1000)
        [lane] = analysis["variants"].values()
        assert not lane["validated"]["choices"]["personal"]
        pick = lane["exploration"]["choices"]["personal"]
        assert examples.setdefault(str(tolerance), pick) == pick
    [lane] = analyze(result)["variants"].values()
    return {
        "generated_patterns": PATTERNS,
        "benchmark_seconds": benchmark_seconds,
        "reopen_and_analyze_ms": {
            "n": len(latencies),
            "median": median(latencies),
            "min": min(latencies),
            "max": max(latencies),
        },
        "trials": actual,
        "timings": sum(len(t["timings"]) for t in result["trials"]),
        "storage_choices_at_floor_93_by_tolerance": examples,
        "time": lane["exploration"]["time"],
        "storage": lane["exploration"]["storage"],
    }


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        print(json.dumps(measure(Path(directory)), indent=2, allow_nan=False))
