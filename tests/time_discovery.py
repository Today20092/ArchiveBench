"""Opt in with uv run --python 3.15 tests/time_discovery.py (FFmpeg + libx264 + libvmaf).

Synthetic only. Compare the smallest slot of a four-goal Thorough pack with
single-goal search. Cold means an empty ArchiveBench cache, not a cold OS.
Cached runs resume the identical output. Frozen searches may emit no tuning rows.
Times start before run_progressive and exclude fixture creation.
"""

import json
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

from archivebench.discovery import configure
from archivebench.presets import resolve_settings
from archivebench.progressive import run_progressive, save_pack_to_library


def measure(root: Path, pair: int, mode: str, phase: str) -> dict[str, Any]:
    config: dict[str, Any] = dict(
        depth="thorough",
        scoring="vmaf",
        quality_floor=93,
        predict_targets=[93],
        budget_minutes=2,
        encoders=["libx264"],
        efforts=["balanced"],
        variants=[
            dict(
                id="match-source",
                label="Match source",
                pixel_format="source",
                resolution="original",
            )
        ],
        samples=[
            dict(path=str(root / "fixture.mkv"), label=f"scene {s}", start=s, seconds=1)
            for s in (0, 1)
        ],
    )
    if mode == "single":
        configure(config, goal="smallest", floor=93)
    base = root / f"{pair}-{mode}"
    output = base / "run"
    row: dict[str, Any] = dict(
        pair=pair, mode=mode, phase=phase, first_pass=None, qualified=None, saved=None
    )
    passing: dict[int, set[str]] = {}

    def observe(event):
        if event["type"] == "trial" and row["first_pass"] is None:
            t = event["trial"]
            if t["stage"] == "tuning" and t["vmaf"] >= 93:
                # First provisional answer requires the same q on both tuning sections.
                seen = passing.setdefault(t["quality"], set())
                seen.add(t["sample"])
                if len(seen) == 2:
                    row["first_pass"] = perf_counter() - start

    start = perf_counter()
    try:
        result = run_progressive(config, output, cache_dir=base / "cache", on_event=observe)
        timing = result["session_timing"]
        row.update(
            status=result["status"],
            skipped=result["skipped"],
            trials=timing["trial_counts"],
            first_score=timing["first_score_seconds"],
            validation=result.get("validation_status"),
        )
        if phase == "cached" and any(k not in ("cache", "resume") for k in row["trials"]):
            raise ValueError("Replay required new work")
        pack = result["preset_pack"]
        slot = next((s for s in pack["slots"] if s["id"] == "smallest"), None)
        if not slot:
            row["evidence"] = "no answer"
            return row
        row.update(
            q=slot["quality"],
            tuning_min=slot["vmaf"],
            fresh=slot["validation_vmaf"],
            tuning_bytes=slot["bytes"],
            evidence=slot["evidence_status"],
        )
        if not (
            slot["met_tier"]
            and slot["evidence_status"] == "validated"
            and slot["target_vmaf"] == 93
            and slot["coverage"] == slot["expected"] == 2
            and slot["validation_coverage"] == slot["validation_expected"] == 1
        ):
            return row
        row["qualified"] = timing["qualified_seconds"]
        [saved] = save_pack_to_library(pack, base / phase, slots=["smallest"])
        # The library already reloads and resolves the file. Verify identity outside the timer.
        elapsed = perf_counter() - start
        preset = json.loads(Path(saved["path"]).read_text(encoding="utf-8"))
        settings = resolve_settings(preset)
        assert preset == slot["preset"] and settings["quality"] == row["q"]
        assert preset["evidence"]["measurement_status"] == "validated"
        row["saved"] = elapsed
    except Exception as exc:
        row["error"] = repr(exc)
    finally:
        row["elapsed"] = perf_counter() - start
    return row


def main(root: Path):
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=24:duration=4",
            "-c:v",
            "ffv1",
            str(root / "fixture.mkv"),
        ],
        check=True,
    )
    modes = ("pack", "single")
    for phase in ("cold", "cached"):
        rows = []
        for pair in range(1, 6):
            for mode in modes if pair % 2 else reversed(modes):
                row = measure(root, pair, mode, phase)
                rows.append(row)
                print(json.dumps(row), flush=True)
            pack, single = sorted(rows[-2:], key=lambda r: r["mode"])
            if pack["saved"] and single["saved"]:
                print(
                    json.dumps(
                        dict(
                            pair=pair,
                            phase=phase,
                            different_q=pack["q"] != single["q"],
                            single_extra_bytes=single["tuning_bytes"] - pack["tuning_bytes"],
                            single_extra_seconds=single["saved"] - pack["saved"],
                        )
                    ),
                    flush=True,
                )
        for mode in modes:
            group = [r for r in rows if r["mode"] == mode]
            summary = {}
            for key in ("first_score", "first_pass", "qualified", "saved"):
                values = [r[key] for r in group if r.get(key) is not None]
                if values:
                    summary[key] = dict(
                        n=len(values), median=median(values), low=min(values), high=max(values)
                    )
            print(
                json.dumps(
                    dict(
                        phase=phase,
                        mode=mode,
                        no_save=sum(r["saved"] is None for r in group),
                        seconds=summary,
                    )
                ),
                flush=True,
            )


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        main(Path(directory))
