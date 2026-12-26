from copy import deepcopy
import json

import pytest

from archivebench.optimization import analyze
from archivebench.progressive import build_preset_pack

GIB = 2**30


def run(scores=(90, 95, 96), *, seconds=(10,)):
    samples = [
        {"id": f"sample-{i}", "seconds": n, "source_id": f"source-{i}"}
        for i, n in enumerate(seconds, 1)
    ]
    return {
        "config": {"strategy": "fixed", "samples": [{} for _ in samples]},
        "samples": samples,
        "trials": [
            {
                "sample": sample["id"],
                "encoder": "libx264",
                "quality": 32 - i,
                "effort": "compact" if i == 1 else "balanced",
                "bytes": (i + 1) * GIB,
                "encode_seconds": (i + 1) * 30,
                "vmaf": score,
            }
            for i, score in enumerate(scores)
            for sample in samples
        ],
    }


def validate(result, scores):
    result["config"].update(strategy="tune", validation_samples=[{}], target_vmaf=90)
    result["validation_required"] = 1
    result["samples"].append({"id": "validation-1", "seconds": 10, "stage": "validation"})
    result["validation_shortlist"] = []
    for trial, score in zip(result["trials"].copy(), scores, strict=True):
        key = {k: trial[k] for k in ("encoder", "quality", "effort")}
        result["validation_shortlist"].append({**key, "evidence_status": "validated"})
        result["trials"].append(
            {**key, "sample": "validation-1", "stage": "validation", "vmaf": score}
        )


def explore(result, **kwargs):
    return analyze(result, **kwargs)["variants"]["legacy"]["exploration"]


def test_thirty_more_seconds():
    result = run()
    before = deepcopy(result)
    domain = explore(result)
    assert result == before
    for axis in ("time", "storage"):
        curve = domain[axis]
        assert curve["knee"]["effort"] == "compact"
        assert "sample encoding time" in curve["summary"]
        first, middle, last = curve["frontier"]
        assert first["normalized_cost"] == 0 and last["normalized_vmaf"] == 1
        assert middle["vmaf_per_second"] == pytest.approx(5 / 30)
        assert last["vmaf_per_second"] == pytest.approx(1 / 30)
        assert middle["vmaf_per_gib"] == 5
        assert middle["vmaf_per_10pct_size"] == 0.5
        assert last["delta_time_pct"] == last["delta_size_pct"] == 50
    assert not analyze(result)["variants"]["legacy"]["validated"]["options"]


@pytest.mark.parametrize(
    "scores", [(91,), (91, 92), (91, 91, 91), (90, 92, 94), (90, 91, 94), (90, 95, 98, 99)]
)
def test_no_clear_knee(scores):
    for axis in ("time", "storage"):
        curve = explore(run(scores))[axis]
        assert curve["knee"] is None and curve["reason"]


def test_dominance_ties_equal_cost_and_savings():
    result = run()
    a, b, c = result["trials"]
    a["bytes"] = 3 * GIB
    result["trials"].extend([{**a, "quality": 19, "encode_seconds": 31}, {**c, "quality": 20}])
    domain = explore(result)
    assert {o["quality"] for o in domain["options"]} == {32, 31, 30, 20}
    assert domain["time"]["frontier"][1]["minutes_per_gib_saved"] == 0.5
    assert len(domain["storage"]["frontier"]) == 2
    c["bytes"] = b["bytes"]
    assert explore(result)["time"]["frontier"][-1]["vmaf_per_gib"] is None


@pytest.mark.parametrize(
    "change", ["duplicate", "missing", "nonfinite", "negative", "unknown", "format", "bad_time"]
)
def test_unmatched_measurements_are_excluded(change):
    result = run(seconds=(5, 6))
    trial = result["trials"][0]
    if change == "duplicate":
        result["trials"].append(trial)
    elif change == "missing":
        trial.pop("encode_seconds")
    elif change == "nonfinite":
        trial["bytes"] = float("inf")
    elif change == "negative":
        trial["encode_seconds"] = -1
    elif change == "unknown":
        trial["sample"] = "other"
    elif change == "format":
        result["config"]["variants"] = [{"id": "legacy", "resolution": "original"}]
        trial["resolution"] = "720p"
    else:
        trial["encode_seconds"] = float("nan")
    assert {o["quality"] for o in explore(result)["options"]} == {30, 31}
    json.dumps(analyze(result), allow_nan=False)


def test_holdout_gates_only_and_strict_floor():
    result = run()
    validate(result, [99, 89, 94])
    result["preset_pack"] = {"quality_floor": 99, "pareto_analysis": {"summary": "stale"}}
    analysis = analyze(result)["variants"]["legacy"]
    assert analysis["exploration"]["storage"]["knee"]["evidence_status"] == "failed"
    assert {r["quality"] for r in analysis["validated"]["options"]} == {30, 32}
    assert build_preset_pack(result)["pareto_analysis"]["knee"] is None
    assert analyze(result, quality_floor=80)["quality_floor"] == 90
    higher = analyze(result, quality_floor=95)["variants"]["legacy"]
    assert not higher["validated"]["options"]
    assert higher["exploration"]["storage"]["knee"] is None
    assert not build_preset_pack(result, quality_floor=95)["pareto_analysis"]["frontier"]
    result["config"]["strategy"] = "fixed"
    assert not analyze(result)["variants"]["legacy"]["validated"]["options"]


def test_separate_formats_and_frozen_goal():
    result = run()
    result["trials"].append({**result["trials"][0], "variant": "downscaled"})
    assert set(analyze(result)["variants"]) == {"legacy", "downscaled"}
    assert build_preset_pack(result)["pareto_analysis"]["reason"] == "Mixed formats."
    result = run()
    validate(result, [99, 89, 94])
    result["config"].update(goal="check", quality_floor=90)
    result["discovery"] = {"winner": result["validation_shortlist"][1]}
    assert analyze(result)["frozen"]
    assert not analyze(result)["variants"]["legacy"]["validated"]["options"]
