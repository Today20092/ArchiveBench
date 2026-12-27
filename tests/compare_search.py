"""Run with uv run --python 3.15 tests/compare_search.py.

One synthetic section, libx265 integer range, linear VMAF, exponential size and
quadratic encode time. No FFmpeg, validation, real footage or hardware timing.
Positive deltas mean higher cost. The exhaustive reference is invisible to search.
"""

import json
import math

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
}


def compare(goal, offset):
    sample = [dict(id="one", source_id="A", seconds=5)]
    boundary, center = (offset, 20) if goal == "smallest" else (30, offset)
    objective = "bytes" if goal == "smallest" else "encode_seconds"

    def measure(s, e, f, q):
        return dict(
            vmaf=min(100, 93.1 + 0.6 * (boundary - q)),
            bytes=int(1e6 * math.exp((24 - q) / 12)),
            encode_seconds=1 + 0.002 * (q - center) ** 2,
            scoring_seconds=1,
            subsample=1,
        )

    _, _, low, high, _ = SPECS["libx265"]
    grid = {q: measure(None, None, None, q) for q in range(low, high + 1)}
    feasible = {q: r[objective] for q, r in grid.items() if r["vmaf"] >= 93}
    optimum = min(feasible, key=feasible.__getitem__)
    runs: dict[str, dict] = {}
    for name, options in MODES.items():
        config = dict(goal=goal, quality_floor=93, samples=sample, efforts=["balanced"], **options)
        result = search(config, sample, ["libx265"], measure, lambda: False)
        controls = [a["quality"] for a in result["attempts"]]
        q = (result["winner"] or {}).get("quality")
        assert len(set(controls)) == len(controls) <= 7 and q in controls and q in feasible
        cost = sum(grid[t]["encode_seconds"] + grid[t]["scoring_seconds"] for t in controls)
        runs[name] = dict(
            controls=controls,
            trials=len(controls),
            choice=q,
            feasible=q in feasible,
            exact=q == optimum,
            objective=feasible[q],
            regret_pct=100 * (feasible[q] / feasible[optimum] - 1),
            cost=cost,
        )
        for key in ("cost", "objective"):
            runs[name][key + "_delta_pct"] = 100 * (runs[name][key] / runs["default"][key] - 1)
    return dict(goal=goal, offset=offset, optimum=optimum, runs=runs)


def comparison():
    cases = [compare(goal, offset) for goal, offsets in CASES.items() for offset in offsets]
    baseline = [c["runs"]["default"] for c in cases]
    summary = {}
    for name in MODES:
        rows = [c["runs"][name] for c in cases]
        hits = sum(r["exact"] for r in rows)
        summary[name] = dict(
            exact=hits,
            misses=len(rows) - hits,
            feasible=sum(r["feasible"] for r in rows),
            trials=sum(r["trials"] for r in rows),
            fewer_trials=sum(r["trials"] < b["trials"] for r, b in zip(rows, baseline)),
            more_trials=sum(r["trials"] > b["trials"] for r, b in zip(rows, baseline)),
            better=sum(r["objective_delta_pct"] < 0 for r in rows),
            worse=sum(r["objective_delta_pct"] > 0 for r in rows),
            worst_regret_pct=max(r["regret_pct"] for r in rows),
            cost_delta_pct=100
            * (sum(r["cost"] for r in rows) / sum(r["cost"] for r in baseline) - 1),
        )
    return dict(summary=summary, cases=cases)


if __name__ == "__main__":
    print(json.dumps(comparison(), indent=2))
