"""Run with uv run --python 3.15 tests/compare_search.py.

Default and --full-grid use one section with linear VMAF, exponential size and
quadratic encode time. --stress uses three sources, nonlinear quality, U-shaped
or falling time, jitter, occasional size caps and intentionally infeasible floors.
Costs sum simulated encode and score times for actual section calls. Positive
deltas mean higher cost. No FFmpeg, validation, real footage or hardware timing.
"""

import argparse
import json
import math
import random

from archivebench.discovery import search
from archivebench.encoders import SPECS

CASES = {
    "smallest": (18, 21, 23, 24, 25, 26, 27, 28, 29, 31, 34, 38, 40),
    "fastest": (13, 18, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 31, 34),
}
MODES = {
    "default": {},
    "bayesian": {"search": "bayesian"},
    "bayesian_5pct": {"search": "bayesian", "min_improvement_pct": 5},
    "bayesian_9pct": {"search": "bayesian", "min_improvement_pct": 9},
}
_, _, LOW, HIGH, _ = SPECS["libx265"]
CONTROLS = range(LOW, HIGH + 1)


def _grid(goal, offset):
    boundary, center = (offset, 20) if goal == "smallest" else (30, offset)
    return {
        q: {
            "0": dict(
                vmaf=min(100, 93.1 + 0.6 * (boundary - q)),
                bytes=int(1e6 * math.exp((24 - q) / 12)),
                encode_seconds=1 + 0.002 * (q - center) ** 2,
                scoring_seconds=1,
                subsample=1,
            )
        }
        for q in CONTROLS
    }


def _stress_grid(index):
    # Generate the whole grid first so every policy sees identical noise in any order.
    rng = random.Random(46 + index)
    boundary = LOW - 2 if index % 8 == 0 else rng.uniform(16, HIGH)
    center = rng.uniform(LOW, HIGH)
    grid: dict[int, dict] = {q: {} for q in CONTROLS}
    for scene in range(3):
        crossing = boundary - rng.uniform(0, 3)
        slope = rng.uniform(0.4, 0.8)
        size = rng.uniform(8e5, 1.2e6)
        cost = rng.uniform(0.8, 1.2)
        for q in CONTROLS:
            d = crossing - q
            time = math.exp((24 - q) / 35) if index % 2 else 1 + 0.002 * (q - center) ** 2
            grid[q][str(scene)] = dict(
                vmaf=min(100, 93 + d * (slope + 0.004 * abs(d)) + rng.uniform(-0.04, 0.04)),
                bytes=int(size * math.exp((24 - q) / 12) * rng.uniform(0.99, 1.01)),
                encode_seconds=cost * time * rng.uniform(0.995, 1.005),
                scoring_seconds=cost,
                subsample=1,
            )
    return grid


def compare(goal, offset, *, stress=False):
    grid = _stress_grid(offset) if stress else _grid(goal, offset)
    samples = [dict(id=s, source_id=s, seconds=5) for s in grid[LOW]]
    cap = 1.0 if stress and offset % 3 == 2 else None
    objective = "bytes" if goal == "smallest" else "encode_seconds"
    feasible = {}
    for q, sections in grid.items():
        rate = sum(r["bytes"] for r in sections.values()) * 3600 / (5 * len(samples)) / 2**30
        if all(r["vmaf"] >= 93 for r in sections.values()) and (cap is None or rate <= cap):
            feasible[q] = sum(r[objective] for r in sections.values())
    optimum = min(feasible, key=feasible.__getitem__, default=None)
    runs: dict[str, dict] = {}
    for name, options in MODES.items():
        calls = []

        def measure(s, e, f, q):
            calls.append((q, s))
            return grid[q][s]

        config = dict(
            goal=goal,
            quality_floor=93,
            samples=samples,
            efforts=["balanced"],
            max_gib_hour=cap,
            **options,
        )
        result = search(config, samples, ["libx265"], measure, lambda: False)
        controls = [a["quality"] for a in result["attempts"]]
        q = (result["winner"] or {}).get("quality")
        assert len(set(controls)) == len(controls) <= 7
        assert len(set(calls)) == len(calls) <= 7 * len(samples)
        valid = q in feasible and all((q, s) in calls for s in grid[q])
        cost = sum(grid[t][s]["encode_seconds"] + grid[t][s]["scoring_seconds"] for t, s in calls)
        runs[name] = dict(
            controls=controls,
            trials=len(controls),
            section_calls=len(calls),
            search_complete=result["search_complete"],
            choice=q,
            feasible=valid,
            false_pass=q is not None and not valid,
            missing_feasible=optimum is not None and not valid,
            exact=valid and q == optimum,
            objective=feasible[q] if valid else None,
            regret_pct=100 * (feasible[q] / feasible[optimum] - 1) if valid else None,
            cost=cost,
        )
        for key in ("cost", "objective"):
            value, base = runs[name][key], runs["default"][key]
            runs[name][key + "_delta_pct"] = 100 * (value / base - 1) if value and base else None
    return dict(goal=goal, offset=offset, max_gib_hour=cap, optimum=optimum, runs=runs)


def comparison(*, full_grid=False, stress=False):
    grid = range(32) if stress else CONTROLS if full_grid else None
    cases = [
        compare(goal, offset, stress=stress)
        for goal, offsets in CASES.items()
        for offset in grid or offsets
    ]
    baseline = [c["runs"]["default"] for c in cases]
    answerable = sum(c["optimum"] is not None for c in cases)
    summary = {}
    for name in MODES:
        rows = [c["runs"][name] for c in cases]
        hits = sum(r["exact"] for r in rows)
        deltas = [r["objective_delta_pct"] for r in rows if r["objective_delta_pct"] is not None]
        summary[name] = dict(
            exact=hits,
            misses=answerable - hits,
            feasible=sum(r["feasible"] for r in rows),
            missing_feasible=sum(r["missing_feasible"] for r in rows),
            false_passes=sum(r["false_pass"] for r in rows),
            false_fastest_completions=sum(
                r["search_complete"] and r["trials"] < len(CONTROLS)
                for c, r in zip(cases, rows)
                if c["goal"] == "fastest"
            ),
            trials=sum(r["trials"] for r in rows),
            section_calls=sum(r["section_calls"] for r in rows),
            fewer_trials=sum(r["trials"] < b["trials"] for r, b in zip(rows, baseline)),
            more_trials=sum(r["trials"] > b["trials"] for r, b in zip(rows, baseline)),
            better=sum(d < 0 for d in deltas),
            worse=sum(d > 0 for d in deltas),
            worst_regret_pct=max((r["regret_pct"] for r in rows if r["feasible"]), default=None),
            cost_delta_pct=100
            * (sum(r["cost"] for r in rows) / sum(r["cost"] for r in baseline) - 1),
        )
    return dict(
        summary=summary,
        feasible_cases=answerable,
        infeasible_cases=len(cases) - answerable,
        cases=cases,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--full-grid", action="store_true", help="All 29 offsets for each goal")
    modes.add_argument(
        "--stress", action="store_true", help="32 seeded three-section cases per goal"
    )
    print(json.dumps(comparison(**vars(parser.parse_args())), indent=2))
