"""Opt in with uv run --python 3.15 tests/time_discovery.py (FFmpeg + libx264 + libvmaf).

Synthetic only. Compare the smallest slot of a four-goal Thorough pack with
single-goal search. Use --goal fastest to compare speed instead of size.
Cold means an empty ArchiveBench cache, not a cold OS.
Cached runs resume the identical output. Frozen searches may emit no tuning rows.
Times start before run_progressive and exclude fixture creation.

--compare-search runs regular, Bayesian, Bayesian 5% and 9% stops in balanced
orders, then repeats them using their exact cached results. --example-4k
runs all four once on 60 seconds of generated UHD video. Four-hour figures
extrapolate measured tuning samples, excluding scoring, audio and verification.
"""

import argparse
import json
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

from archivebench.discovery import configure
from archivebench.optimization import analyze
from archivebench.presets import resolve_settings
from archivebench.progressive import run_progressive, save_pack_to_library


THRESHOLDS = {"bayesian-5pct": 5, "bayesian-9pct": 9}


def measure(
    root: Path,
    pair: int,
    mode: str,
    phase: str,
    goal: str = "smallest",
    example_4k: bool = False,
) -> dict[str, Any]:
    starts = (0, 15, 30) if example_4k else (0, 1)
    seconds = 10 if example_4k else 1
    config: dict[str, Any] = dict(
        depth="thorough",
        scoring="vmaf",
        quality_floor=93,
        predict_targets=[93],
        budget_minutes=20 if example_4k else 2,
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
            dict(path=str(root / "fixture.mkv"), label=f"scene {s}", start=s, seconds=seconds)
            for s in starts
        ],
    )
    if mode != "pack":
        configure(
            config,
            goal=goal,
            floor=93,
            search="bayesian" if mode.startswith("bayesian") else None,
            min_improvement_pct=THRESHOLDS.get(mode),
        )
    base = root / f"{pair}-{mode}"
    output = base / "run"
    row: dict[str, Any] = dict(
        pair=pair, goal=goal, mode=mode, phase=phase, first_pass=None, qualified=None, saved=None
    )
    passing: dict[int, set[str]] = {}

    def observe(event):
        if event["type"] == "trial" and row["first_pass"] is None:
            t = event["trial"]
            if t["stage"] == "tuning" and t["vmaf"] >= 93:
                # First provisional answer requires the same q on all tuning sections.
                seen = passing.setdefault(t["quality"], set())
                seen.add(t["sample"])
                if len(seen) == len(starts):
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
        if decision := result.get("discovery"):
            attempts = decision["attempts"]
            row.update(
                controls=[a["quality"] for a in attempts],
                expected_gain_pct=[
                    a.get("prediction", {}).get("expected_improvement_pct") for a in attempts
                ],
                model_proposals=sum("prediction" in a for a in attempts),
                stops=decision.get("stops", []),
                search_complete=decision["search_complete"],
            )
        if phase == "cached" and any(k not in ("cache", "resume") for k in row["trials"]):
            raise ValueError("Replay required new work")
        pack = result["preset_pack"]
        slot = next((s for s in pack["slots"] if s["id"] == goal), None)
        if not slot:
            row["evidence"] = "no answer"
            return row
        row.update(
            q=slot["quality"],
            tuning_min=slot["vmaf"],
            fresh=slot["validation_vmaf"],
            tuning_bytes=slot["bytes"],
            tuning_seconds=slot["encode_seconds"],
            tuning_source_seconds=len(starts) * seconds,
            evidence=slot["evidence_status"],
        )
        if not (
            slot["met_tier"]
            and slot["evidence_status"] == "validated"
            and slot["target_vmaf"] == 93
            and slot["coverage"] == slot["expected"] == len(starts)
            and slot["validation_coverage"] == slot["validation_expected"] == 1
        ):
            return row
        row["qualified"] = timing["qualified_seconds"]
        [saved] = save_pack_to_library(pack, base / phase, slots=[goal])
        # The library already reloads and resolves the file. Verify identity outside the timer.
        elapsed = perf_counter() - start
        preset = json.loads(Path(saved["path"]).read_text(encoding="utf-8"))
        settings = resolve_settings(preset)
        assert preset == slot["preset"] and settings["quality"] == row["q"]
        assert preset["evidence"]["measurement_status"] == "validated"
        if mode != "pack" and goal == "fastest":
            # Exercise the same post-hoc calculation as the CLI, outside the timed interval.
            stored = json.loads((output / "results.json").read_text(encoding="utf-8"))
            payback = analyze(stored)["search_payback"]
            if phase == "cached":
                assert payback is None, "Replaying a frozen result advertised a time saving"
            elif stored["status"] == "completed" and not stored["skipped"]:
                assert payback, "Missing payback on a completed cold Fastest run"
            if payback:
                assert payback["winner"]["quality"] == row["q"]
                row["payback"] = {
                    "first_q": payback["first"]["quality"],
                    "extra_search_seconds": payback["extra_search_seconds"],
                    "seconds_saved_per_hour": payback["seconds_saved_per_hour"],
                    "break_even_source_seconds": payback["break_even_source_seconds"],
                }
        if example_4k:
            winner = result["discovery"]["winner"]
            factor = 4 * 3600 / row["tuning_source_seconds"]
            row.update(
                projected_four_hour_encode_seconds=winner["encode_seconds"] * factor,
                projected_four_hour_video_gib=winner["bytes"] * factor / 2**30,
                tuning_scores=winner["scores"],
                fresh_scores=result["discovery"]["fresh_scores"],
                attempts=[
                    {
                        "q": a["quality"],
                        "status": a["status"],
                        "encode_seconds": a["encode_seconds"],
                        "scenes": len(a["scores"]),
                        "min_vmaf": min(a["scores"].values(), default=None),
                    }
                    for a in result["discovery"]["attempts"]
                ],
            )
        row["saved"] = elapsed
    except Exception as exc:
        row["error"] = repr(exc)
    finally:
        row["elapsed"] = perf_counter() - start
    return row


def main(
    root: Path, *, compare_search: bool = False, goal: str = "smallest", example_4k: bool = False
):
    source = "3840x2160:rate=30:duration=60" if example_4k else "320x180:rate=24:duration=4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size={source}",
            "-c:v",
            "ffv1",
            str(root / "fixture.mkv"),
        ],
        check=True,
    )
    compare_search = compare_search or example_4k
    modes = ("single", "bayesian", *THRESHOLDS) if compare_search else ("pack", "single")
    if example_4k:
        orders = [modes]
    elif compare_search:
        # Each mode occupies every position and follows every other mode once per block.
        orders = [tuple(modes[(i + k) % 4] for k in (0, 1, 3, 2)) for i in range(4)] * 2
    else:
        orders = [modes, modes[::-1]] * 2 + [modes]
    errors = 0
    for phase in ("cold", "cached"):
        rows = []
        for pair, order in enumerate(orders, 1):
            for mode in order:
                row = measure(root, pair, mode, phase, goal, example_4k)
                rows.append(row)
                errors += "error" in row
                print(json.dumps(row), flush=True)
            if compare_search:
                continue
            pack, single = sorted(rows[-2:], key=lambda r: r["mode"])
            if pack["saved"] and single["saved"]:
                print(
                    json.dumps(
                        dict(
                            pair=pair,
                            phase=phase,
                            goal=goal,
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
            details = {}
            if compare_search and mode != "single":
                baseline = [r for r in rows if r["mode"] == "single"]
                matched = [
                    (a, b)
                    for a, b in zip(baseline, group, strict=True)
                    if a["saved"] is not None and b["saved"] is not None
                ]
                if matched:
                    changes = [b["saved"] - a["saved"] for a, b in matched]
                    details["paired_change_vs_single"] = dict(
                        n=len(matched),
                        earlier=sum(change < 0 for change in changes),
                        median_seconds=median(changes),
                        low_seconds=min(changes),
                        high_seconds=max(changes),
                        different_q=sum(a["q"] != b["q"] for a, b in matched),
                        median_tuning_time_change=median(
                            b["tuning_seconds"] - a["tuning_seconds"] for a, b in matched
                        ),
                        median_extra_bytes=median(
                            b["tuning_bytes"] - a["tuning_bytes"] for a, b in matched
                        ),
                    )
            print(
                json.dumps(
                    dict(
                        phase=phase,
                        mode=mode,
                        goal=goal,
                        errors=sum("error" in r for r in group),
                        no_save=sum(r["saved"] is None for r in group),
                        seconds=summary,
                        **details,
                    )
                ),
                flush=True,
            )
    if errors:
        raise RuntimeError(f"{errors} discovery timing runs failed. Inspect the rows above.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare-search", action="store_true")
    parser.add_argument("--goal", choices=("smallest", "fastest"), default="smallest")
    parser.add_argument("--example-4k", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        main(Path(directory), **vars(args))
