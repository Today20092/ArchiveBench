"""Write a small generated archive and its recovery bundle to a zip, to be checked elsewhere.

`tests/moved_archives/` holds one zip made on Windows and one made on Linux, both by GitHub's
runners: uv run tests/create_moved_archive.py NEW_FOLDER ARCHIVE.zip
"""

import shutil
import sys
from pathlib import Path

from archivebench.acceptance import record_acceptance
from archivebench.core import run, save
from archivebench.jobs import create_job, run_job
from archivebench.recovery import export_inventory

KEPT = "Day 1/Kept.mkv"
NAMES = [
    "Clip.mkv",
    KEPT,
    "Day 1/Gr\u00fc\u00dfe.mkv",  # Composed, as Windows and Linux keyboards type it.
    "Day 1/Cafe\u0301.mkv",  # Decomposed, as some Mac programs store it.
    "\u064a\u0648\u0645/\u0644\u0642\u0637\u0629 1.mkv",
    "\u6771\u4eac.mkv",
]


def main() -> None:
    base, target = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    source, output = base / "Originals", base / "Archived"
    source.mkdir(parents=True)
    names = [*NAMES]
    (source / "Probe").touch()
    if not (source / "probe").exists():
        names.append("clip.mkv")  # Two files, on a disk that keeps letter case.
    (source / "Probe").unlink()
    for number, name in enumerate(names):
        path = source / name
        path.parent.mkdir(exist_ok=True)
        run(
            ["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i"]
            + [f"testsrc2=size=64x64:rate=10,hue=h={number * 40}", "-t", "1"]
            + ["-c:v", "ffv1", str(path)]
        )
    settings = {
        **{"version": 2, "type": "archive-settings", "encoder": "libx264", "quality": 30},
        "pixel_format": "source",
    }
    job = create_job(source, output, settings, [{"path": KEPT, "action": "keep-original"}])
    config = base / "job.json"
    save(config, job)
    run_job(config, True, accept_uncertain_suitability=True)
    record_acceptance(output, "quality-tradeoff", "accept", "Tester", note="Generated clips")
    export_inventory(output, base / "Bundle", "Generated")
    shutil.rmtree(source)
    config.unlink()
    shutil.make_archive(str(target.with_suffix("")), "zip", base)


if __name__ == "__main__":
    main()
