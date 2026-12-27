from copy import deepcopy
import json
import sys

import pytest

from archivebench import core, fixed, hardware, programs, progressive
from archivebench.cli import main
from archivebench.optimization import analyze, describe, load_preferences
from archivebench.progressive import build_preset_pack
from archivebench.report import public_result

GIB = 2**30


def run(scores=(90, 95, 96), *, seconds=(10,)):
    samples = [
        {"id": f"sample-{i}", "seconds": n, "source_id": f"source-{i}"}
        for i, n in enumerate(seconds, 1)
    ]
    return {
        "config": {"strategy": "fixed", "samples": [{} for _ in samples]},
        "samples": samples,
        "skipped": [],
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


def test_upgrade_uses_one_scoring_cadence_before_thresholds_and_fresh_checks():
    result = run((93.1, 94.6, 99))
    validate(result, [94, 95, 100])
    result["config"].update(strategy="progressive", depth="thorough", quality_floor=93)
    result["depth_history"] = ["quick", "thorough"]
    result["trials"][2]["subsample"] = 4
    before = deepcopy(result)
    analysis = analyze(result)
    assert result == before
    for domain in analysis["variants"]["legacy"].values():
        assert domain["choices"]["best_vmaf"] == 94.6
        assert domain["choices"]["personal"]["quality"] == 31
        assert [p["quality"] for p in domain["time"]["frontier"]] == [32, 31]
        assert domain["storage"]["knee"] is None
    note = analysis["scoring_notes"]["legacy"]
    assert "every frame" in note and "Excluded 1" in note
    assert note in describe(analysis)
    assert public_result(result)["optimization"]["scoring_notes"]["legacy"] == note
    assert not explore(result, quality_floor=96)["options"]
    assert build_preset_pack(result)["pareto_analysis"]["knee"] is None
    assert all(s["quality"] != 30 for s in build_preset_pack(result)["slots"])


def test_sparse_scores_stay_useful_when_consistent_and_never_mix_backends():
    result = run(seconds=(5, 6))
    for t in result["trials"]:
        t.update(subsample=4, scoring_backend="libvmaf")
    assert len(explore(result)["options"]) == 3
    assert "every 4 frames" in describe(analyze(result))
    result["trials"][0]["subsample"] = 1
    result["trials"][-1]["scoring_backend"] = "libvmaf_cuda"
    assert [p["quality"] for p in explore(result)["options"]] == [31]
    result["trials"][-2]["scoring_backend"] = "libvmaf_cuda"
    assert [p["quality"] for p in explore(result)["options"]] == [31]
    result["trials"].reverse()
    assert [p["quality"] for p in explore(result)["options"]] == [31]
    for trial in result["trials"]:
        trial["subsample"] = 0
    assert not explore(result)["options"]


@pytest.mark.parametrize("cached", [None, "missing"])
def test_legacy_cached_ssim_identifies_cpu_vmaf_without_rewriting_results(cached):
    result = run((93.5, 96), seconds=(5, 6))
    for trial in result["trials"]:
        trial.update(subsample=1, scoring_backend="libvmaf")
    old = result["trials"][0]
    old.update(ssim=0.98, cache_hit="cache")
    if cached is None:
        old["scoring_backend"] = None
    else:
        del old["scoring_backend"]
    result["config"].update(strategy="progressive", depth="thorough", quality_floor=93)
    result["config"]["validation_samples"] = [{}]
    result["validation_required"] = 1
    result["samples"].append({"id": "validation-1", "stage": "validation", "seconds": 5})
    key = {k: old[k] for k in ("encoder", "quality", "effort")}
    result["validation_shortlist"] = [key]
    result["trials"].append({**key, "stage": "validation", "sample": "validation-1", "vmaf": 95})
    before = deepcopy(result)
    note = analyze(result)["scoring_notes"]["legacy"]
    assert "backend libvmaf." in note and "Excluded" not in note
    balanced = build_preset_pack(result)["slots"][1]
    assert balanced["quality"] == 32 and balanced["evidence_status"] == "validated"
    assert result == before
    # An unknown scorer with no SSIM evidence must remain separate.
    old.pop("ssim")
    assert [o["quality"] for o in explore(result)["options"]] == [31]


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
    assert explore(result)["choices"]["personal"] is None
    assert "failed" in explore(result)["choices"]["reason"]


def test_old_target_runs_keep_their_default_floor():
    result = run()
    validate(result, [94, 94, 94])
    result["config"].pop("target_vmaf")
    result["config"].pop("strategy")
    assert analyze(result)["quality_floor"] == 95
    assert not analyze(result)["variants"]["legacy"]["validated"]["options"]


def test_multiple_targets_use_strictest_saved_level():
    result = run()
    validate(result, [93, 93, 93])
    result["config"].update(target_vmafs=[90, 95], target_vmaf=90)
    assert analyze(result)["quality_floor"] == 95
    assert not analyze(result)["variants"]["legacy"]["validated"]["options"]


def test_fixed_preset_without_floor_has_no_invented_target():
    from archivebench.progressive import aggregate_configs, make_slot_preset

    result = run((95,))
    [row] = aggregate_configs(result)
    slot = {"id": "personal", "label": "Personal choice", "target_vmaf": 0}
    preset = make_slot_preset(result, row, slot)
    assert preset["evidence"]["validation_target"] is None
    assert preset["evidence"]["measurement_status"] == "measured starting point"
    assert "without a quality target" in preset["description"]


def test_blank_floor_uses_progressive_pack_preference_without_trusting_saved_picks():
    result = run((94, 96))
    result["config"]["strategy"] = "progressive"
    result["preset_pack"] = {"quality_floor": 96, "slots": [{"quality": 99}]}
    analysis = analyze(result, priority="storage", tolerance=5)
    assert analysis["preferences"]["quality_floor"] is None
    assert analysis["quality_floor"] == 96
    assert analysis["variants"]["legacy"]["exploration"]["choices"]["personal"]["quality"] == 31
    explicit = explore(result, quality_floor=93, tolerance=5, priority="storage")
    assert explicit["choices"]["personal"]["quality"] == 32


def uncertainty(result):
    return explore(result)["storage"]["frontier"][1]["uncertainty"]


@pytest.mark.parametrize("strategy", ["fixed", "tune", "progressive"])
@pytest.mark.parametrize("copies", [True, False])
def test_source_copies_share_one_statistical_unit(tmp_path, monkeypatch, strategy, copies):
    samples = []
    for i in range(6):
        path = tmp_path / f"private-copy-{i}"
        path.write_bytes(b"same footage" if copies else bytes([i]))
        samples.append({"path": str(path), "start": 0, "seconds": 1})
    config = dict(
        version=1,
        strategy=strategy,
        mode="quick",
        profile="compact",
        pixel_format="source",
        budget_minutes=1,
        encoders=["libx264"],
        samples=samples,
    )
    plan = tmp_path / "config.json"
    core.save(plan, config)
    for module in (hardware, fixed, progressive):
        monkeypatch.setattr(module, "inventory", lambda *a: {})
        monkeypatch.setattr(module, "availability", lambda *a, **kw: {"checks": []})
    monkeypatch.setattr(progressive, "detect_scoring_backends", lambda *a: {})
    monkeypatch.setattr(core, "toolchain", lambda *a: {})
    monkeypatch.setattr(programs, "toolchain", lambda *a: {})
    monkeypatch.setattr(core, "machine", lambda *a: {})
    monkeypatch.setattr(core, "run", lambda *a: "")

    def stop_before_encoding(*args):
        raise InterruptedError("fixture checkpoint")

    monkeypatch.setattr(core, "inspect_source", stop_before_encoding)
    with pytest.raises(InterruptedError, match="fixture checkpoint"):
        core.benchmark(plan, tmp_path / "run")
    result = json.loads((tmp_path / "run" / "results.json").read_text(encoding="utf-8"))
    if copies:
        assert result["source_aliases"] == {f"source-{i}": "source-1" for i in range(2, 7)}
    else:
        assert "source_aliases" not in result
    measurements = run((95, 96), seconds=(1,) * 6)
    result.update(samples=measurements["samples"], trials=measurements["trials"])
    public = public_result(result)
    assert "private-copy" not in json.dumps(public)
    assert "source_fingerprints" not in public
    for evidence in (result, public):
        paired = uncertainty(evidence)
        assert paired["sources"] == (1 if copies else 6)
        assert ("weakest_vmaf" not in paired) == copies
        assert explore(evidence)["options"][0]["coverage"] == 6
        assert len({s["source_id"] for s in evidence["samples"]}) == 6


def test_legacy_fingerprints_group_copies_and_repeated_sections_in_any_trial_order():
    result = run((95, 96), seconds=(1, 2, 3, 4, 5, 6, 7, 8, 9))
    result["samples"][-1]["source_id"] = "source-2"
    assert uncertainty(result)["sources"] == 8
    result["source_fingerprints"] = {f"path-{i}": fp for i, fp in enumerate("abacdebf")}
    paired = uncertainty(result)
    assert paired["sources"] == 6
    assert paired["weakest_vmaf"]["ci95"] == [1, 1]
    # Group a contributes 60 / (1 + 3), group b contributes 90 / (2 + 7 + 9).
    assert paired["hours_per_source_hour"]["ci95"] == [30 / 8, 15]
    result["samples"].reverse()
    result["trials"].reverse()
    assert uncertainty(result) == paired
    assert "source_aliases" not in result


def test_paired_median_uses_independent_sources_and_duration_rates():
    result = run((90, 92), seconds=(1, 2, 3, 4, 5, 6, 7, 8, 9, 10))
    for i, trial in enumerate(result["trials"][10:], 1):
        trial["encode_seconds"] = 30 + i * i
        trial["bytes"] = GIB + i * GIB
    paired = uncertainty(result)
    assert paired["sources"] == 10
    assert paired["weakest_vmaf"] == {"median": 2, "ci95": [2, 2], "inconclusive": False}
    assert paired["hours_per_source_hour"] == {"median": 5.5, "ci95": [2, 9], "inconclusive": False}
    assert paired["gib_per_source_hour"]["ci95"] == [3600, 3600]
    result["trials"].reverse()
    assert uncertainty(result) == paired


def test_thin_or_unknown_pairs_and_timing_noise():
    result = run((90, 92), seconds=(1,) * 6)
    result["samples"][0]["source_id"] = "source-2"
    for t in result["trials"][:6]:
        t["timings"] = [27, 30, 33]
    step = explore(result)["time"]["frontier"]
    assert step[0]["timing_noise"] == {"repeated_sections": 6, "timings": 18, "median_cv_pct": 10}
    assert step[1]["timing_noise"]["median_cv_pct"] is None
    assert uncertainty(result)["sources"] == 5 and uncertainty(result)["reason"]
    result["samples"][0].pop("source_id")
    assert uncertainty(result)["sources"] == 0 and uncertainty(result)["reason"]


def test_sections_share_one_source_observation():
    result = run((90, 92), seconds=(1, 9, 10, 10, 10, 10, 10))
    result["samples"][0]["source_id"] = "source-2"
    result["trials"][7]["encode_seconds"] = 40
    paired = uncertainty(result)
    assert paired["sources"] == 6
    # First source costs (10 + 30) / (1 + 9) more hours per hour.
    assert paired["hours_per_source_hour"]["ci95"] == [3, 4]


def test_source_noise_does_not_change_the_weakest_section_gate():
    result = run((90, 92), seconds=(10,) * 6)
    for trial, score in zip(result["trials"], [90, 90, 92, 92, 93, 94]):
        trial["vmaf"] = score
        trial["encode_seconds"] = 60
    paired = uncertainty(result)
    assert paired["weakest_vmaf"] == {"median": 0, "ci95": [-2, 2], "inconclusive": True}
    assert paired["hours_per_source_hour"]["ci95"] == [0, 0]
    assert paired["hours_per_source_hour"]["inconclusive"]
    assert len(explore(result, quality_floor=91)["options"]) == 1


def test_exact_tolerance_and_deterministic_ties():
    result = run((90, 95.5, 96))
    result["trials"].append({**result["trials"][1], "quality": 20})
    choices = explore(result)["choices"]
    assert choices["fastest"]["quality"] == choices["smallest"]["quality"] == 20
    assert choices["best_vmaf"] == 96
    result["trials"].reverse()
    assert explore(result)["choices"] == choices
    assert explore(result, tolerance=0.49999)["choices"]["fastest"]["quality"] == 30
    assert explore(result, tolerance=0)["choices"]["fastest"]["quality"] == 30


def test_personal_choice_and_runner_up_stay_inside_tolerance():
    result = run((89, 92, 94, 94.3, 94.4))
    wide = explore(result, quality_floor=93, priority="time", tolerance=0.5)
    strict = explore(result, quality_floor=93, priority="time", tolerance=0.05)
    assert wide["choices"]["personal"]["encode_seconds"] == 90
    assert wide["choices"]["alternative"]["encode_seconds"] == 120
    assert strict["choices"]["personal"]["encode_seconds"] == 150
    assert strict["choices"]["alternative"] is None
    assert "within tolerance" in strict["choices"]["summary"]
    for key in ("time", "storage", "options"):
        assert wide[key] == strict[key]


def test_failed_and_incomplete_settings_stay_observations_only():
    result = run((95.5, 95.7, 96))
    validate(result, [89, None, 96])
    domain = explore(result, priority="quality")
    assert [p["evidence_status"] for p in domain["time"]["frontier"]] == [
        "failed",
        "incomplete",
        "validated",
    ]
    assert domain["choices"]["personal"]["vmaf"] == 96
    assert domain["choices"]["fastest"] is None
    assert domain["choices"]["smallest"] is None
    assert domain["choices"]["alternative"] is None
    # A failed tuning leader still cannot promote the next setting.
    assert explore(result, priority="time")["choices"]["personal"] is None


def test_shortlist_cannot_reset_best_or_tolerance():
    result = run((93.5, 96.2, 98))
    validate(result, [95, 95, 95])
    result["validation_shortlist"] = result["validation_shortlist"][:1]
    result["trials"] = result["trials"][:4]
    analysis = analyze(result, priority="time", tolerance=0.5)
    domains = analysis["variants"]["legacy"]
    assert domains["exploration"]["choices"]["personal"]["vmaf"] == 98
    checked = domains["validated"]["choices"]
    assert checked["best_vmaf"] == 98
    for key in ("personal", "fastest", "smallest", "alternative"):
        assert checked[key] is None
    assert checked["reason"] in describe(analysis)
    wider = analyze(result, priority="time", tolerance=4.5)["variants"]["legacy"]
    assert wider["validated"]["choices"]["personal"]["vmaf"] == 93.5
    assert wider["validated"]["choices"]["alternative"] is None


def test_shortlist_cannot_reset_opportunity_cost():
    result = run((94, 94.5))
    fast, slow = result["trials"]
    fast.update(encode_seconds=60, bytes=2 * GIB)
    slow.update(encode_seconds=3660, bytes=GIB)
    validate(result, [95, 95])
    result["validation_shortlist"].pop(0)
    result["trials"].pop(2)
    for cap in (1, 60):
        domains = analyze(result, priority="storage", max_minutes_per_gib=cap)["variants"]["legacy"]
        checked = domains["validated"]["choices"]
        assert checked["baseline"] == domains["exploration"]["choices"]["baseline"]
        assert checked["baseline"]["encode_seconds"] == 60
        if cap == 1:
            assert checked["personal"] is None and checked["reason"]
            assert not domains["validated"]["options"]
        else:
            assert checked["personal"]["extra_minutes_per_gib"] == 60
            assert checked["fastest"] is None


def test_fresh_failure_only_withholds_the_affected_choices():
    result = run((94, 94.2, 94.4))
    result["trials"][0]["bytes"] = 4 * GIB
    validate(result, [92, 95, 95])
    analysis = analyze(result, priority="time", quality_floor=93)
    for domain in analysis["variants"]["legacy"].values():
        choices = domain["choices"]
        assert choices["personal"] is choices["fastest"] is choices["alternative"] is None
        assert choices["smallest"]["vmaf"] == 94.2
        assert "failed" in choices["reason"]
    assert "smallest" in describe(analysis)
    lowered = analyze(result, priority="time", quality_floor=92)["variants"]["legacy"]
    assert lowered["validated"]["choices"]["personal"]["vmaf"] == 94
    assert lowered["validated"]["choices"]["alternative"]["vmaf"] == 94.2


def test_no_new_bend_or_runner_up_after_a_failed_holdout():
    result = run((90, 95, 97, 98))
    assert build_preset_pack(result)["pareto_analysis"]["knee"]["vmaf"] == 95
    validate(result, [95, 89, 95, 95])
    analysis = analyze(result, priority="time", tolerance=8)
    domains = analysis["variants"]["legacy"]
    for domain in domains.values():
        assert domain["choices"]["personal"]["vmaf"] == 90
        assert domain["choices"]["alternative"] is None
        assert "alternative" in domain["choices"]["summary"]
    assert domains["exploration"]["time"]["knee"]["vmaf"] == 95
    for axis in ("time", "storage"):
        assert domains["validated"][axis]["knee"] is None
        assert domains["validated"][axis]["reason"]
    assert build_preset_pack(result)["pareto_analysis"]["knee"] is None
    result["trials"][5]["vmaf"] = 95
    checked = analyze(result)["variants"]["legacy"]["validated"]
    assert checked["time"]["knee"]["vmaf"] == 95
    assert "tuning" in checked["time"]["summary"].lower()
    assert build_preset_pack(result)["pareto_analysis"]["knee"]["vmaf"] == 95


def test_time_cap_quality_and_personal_priorities():
    result = run()
    assert explore(result, priority="quality")["choices"]["personal"]["quality"] == 30
    assert (
        explore(result, max_hours_per_hour=6, priority="time")["choices"]["personal"]["vmaf"] == 95
    )
    capped = explore(result, max_hours_per_hour=6, priority="time", tolerance=5)["choices"]
    assert capped["personal"]["quality"] == 32
    assert capped["alternative"]["quality"] == 31
    assert capped["alternative"]["delta_encode_seconds"] == 30
    assert capped["best_vmaf"] == 95
    impossible = explore(result, max_hours_per_hour=2.9999)["choices"]
    assert impossible["personal"] is None and "time" in impossible["reason"]
    assert not explore(result, quality_floor=95, max_hours_per_hour=3)["options"]
    result["trials"][0].pop("encode_seconds")
    assert not explore(result, max_hours_per_hour=3)["options"]


def test_cost_of_extra_time_and_run_size_cap():
    result = run()
    result["trials"][0]["bytes"] = 3 * GIB
    limits = {"priority": "storage", "max_minutes_per_gib": 0.5, "tolerance": 5}
    choices = explore(result, **limits)["choices"]
    assert choices["baseline"]["quality"] == 32
    assert choices["personal"]["quality"] == 31
    assert choices["personal"]["extra_minutes_per_gib"] == 0.5
    assert choices["alternative"]["quality"] == 32
    assert len(explore(result, max_minutes_per_gib=0.499999)["options"]) == 1
    result["config"]["max_gib_hour"] = 720
    assert explore(result)["choices"]["baseline"]["quality"] == 31
    result["config"]["max_gib_hour"] = 719.999
    assert not explore(result)["options"]


def test_savings_are_duration_weighted_and_require_all_source_rates():
    result = run(seconds=(1, 3))
    result["samples"][0]["original_bps"] = 2 * GIB * 8
    result["samples"][1]["original_bps"] = 6 * GIB * 8
    assert explore(result, min_saving_pct=90)["choices"]["personal"]["saving_pct"] == 90
    assert not explore(result, min_saving_pct=90.001)["options"]
    result["samples"][0].pop("original_bps")
    assert explore(result)["choices"]["personal"]["saving_pct"] is None
    assert "Missing" in explore(result, min_saving_pct=0)["choices"]["reason"]


@pytest.mark.parametrize(
    "values",
    [
        {"priority": "cheap"},
        {"quality_floor": 0},
        {"quality_floor": 101},
        {"tolerance": float("nan")},
        {"tolerance": -1},
        {"tolerance": None},
        {"max_hours_per_hour": False},
        {"max_hours_per_hour": 0},
        {"max_minutes_per_gib": float("inf")},
        {"max_minutes_per_gib": -1},
        {"min_saving_pct": 101},
        {"min_saving_pct": "20"},
    ],
)
def test_invalid_preferences(values):
    with pytest.raises(ValueError):
        analyze(run(), **values)


def test_frozen_setting_cannot_be_replaced_by_preferences():
    result = run()
    validate(result, [99, 95, 99])
    result["config"].update(goal="check", quality_floor=93)
    result["discovery"] = {"winner": result["validation_shortlist"][1], "frozen": True}
    before = deepcopy(result)
    domain = analyze(result, priority="quality")["variants"]["legacy"]
    assert domain["validated"]["choices"]["personal"]["quality"] == 31
    higher = analyze(result, quality_floor=96)["variants"]["legacy"]
    assert not higher["validated"]["choices"]["personal"]
    assert not higher["exploration"]["choices"]["personal"]
    assert result == before


def fastest_run():
    result = run((95, 94), seconds=(30,))
    first, final = result["trials"]
    first["encode_seconds"], final["encode_seconds"] = 52.5, 48.75
    validate(result, [97, 94])
    # Only the selected setting gets fresh evidence. The first is a tuning baseline.
    result["validation_shortlist"].pop(0)
    result["trials"].pop(2)
    result["config"].update(
        goal="fastest", quality_floor=93, strategy="progressive", depth="thorough"
    )
    attempts = [
        {
            **{k: t[k] for k in ("encoder", "effort", "quality", "bytes", "encode_seconds")},
            "status": "passed tuning",
            "scores": {t["sample"]: t["vmaf"]},
        }
        for t in (first, final)
    ]
    result.update(
        status="completed",
        discovery=dict(winner=attempts[1], attempts=attempts, frozen=True, search_complete=False),
        session_timing=dict(
            first_provisional_seconds=90,
            search_finished_seconds=390,
            validation_seconds=50,
            pack_seconds=442,
            trial_counts={"miss": 3},
        ),
    )
    return result


def test_extra_search_time_and_break_even_do_not_promote_the_baseline():
    result = fastest_run()
    before = deepcopy(result)
    analysis = analyze(result)
    payback = analysis["search_payback"]
    assert result == before
    assert payback["first"]["quality"] == 32 and payback["winner"]["quality"] == 31
    assert payback["extra_search_seconds"] == 300
    assert payback["seconds_saved_per_hour"] == 450
    assert payback["break_even_source_seconds"] == 2400
    change = payback["change"]
    assert change["faster_sections"] == change["sections"] == change["sources"] == 1
    assert change["size_change_pct"] == 100
    assert change["gib_change_per_hour"] == 120
    assert change["hours_saved_per_source_hour"] is None
    assert "one source" in describe(analysis)
    assert not payback["includes_pack"]
    assert [r["quality"] for r in explore(result)["options"]] == [31]
    assert "40 min" in describe(analysis)
    assert public_result(result)["optimization"]["search_payback"] == payback
    assert analyze(result, quality_floor=95)["search_payback"] is None
    assert analyze(result, max_hours_per_hour=1)["search_payback"] is None
    # Older runs captured pack and fresh validation time but not the end of search.
    del result["session_timing"]["search_finished_seconds"]
    legacy = analyze(result)["search_payback"]
    assert legacy["includes_pack"] and legacy["extra_search_seconds"] == 302


def test_payback_separates_project_total_from_paired_source_savings():
    result = fastest_run()
    attempts = result["discovery"]["attempts"]
    for i in range(2, 7):
        sid = f"sample-{i}"
        result["samples"].append({"id": sid, "seconds": 15, "source_id": f"source-{i}"})
        result["config"]["samples"].append({})
        for j, seconds in enumerate((30, 32 if i == 6 else 27)):
            t = {**result["trials"][j], "sample": sid, "encode_seconds": seconds}
            result["trials"].append(t)
            attempts[j]["scores"][sid] = t["vmaf"]
            attempts[j]["encode_seconds"] += seconds
            attempts[j]["bytes"] += t["bytes"]
    result["session_timing"]["trial_counts"] = {"miss": len(result["trials"])}
    result["trials"].reverse()
    payback = analyze(result)["search_payback"]
    assert payback["seconds_saved_per_hour"] == pytest.approx(13.75 * 3600 / 105)
    change = payback["change"]
    assert change["faster_sections"] == 5 and change["sections"] == 6
    interval = change["hours_saved_per_source_hour"]
    assert interval["median"] == pytest.approx(0.2)
    assert interval["ci95"] == pytest.approx([-2 / 15, 0.2])
    assert interval["inconclusive"] and "inconclusive" in change["summary"]
    result["samples"][-1]["source_id"] = "source-1"
    repeated = analyze(result)["search_payback"]["change"]
    assert repeated["sources"] == 5 and repeated["hours_saved_per_source_hour"] is None


def test_payback_uses_readable_minutes_even_for_long_searches():
    result = fastest_run()
    result["session_timing"].update(search_finished_seconds=1890, pack_seconds=1942)
    text = describe(analyze(result))
    assert "extra testing took 30 min" in text and "240 min of footage" in text
    assert "e+03" not in text


def test_optimization_text_scales_costs_and_preserves_signed_differences():
    result = run((90, 95, 95.25))
    for i, trial in enumerate(result["trials"], 1):
        trial.update(encode_seconds=1800 * i, bytes=i * GIB // 2)
    text = describe(analyze(result, priority="quality"))
    assert "90 min and 1.5 GiB on tuning samples" in text
    assert "-30 min and -512 MiB" in text
    assert "sample encoding time by +30 min" in text

    result = run((95, 95.25))
    result["trials"][1].update(encode_seconds=30.0000123, bytes=GIB - 15)
    text = describe(analyze(result, priority="time"))
    assert "+0.0000123 s and -15 B" in text


@pytest.mark.parametrize(
    "goal, expected",
    [
        ("smallest", "1.5 GiB ± 32 MiB (measured 768 MiB)"),
        ("fastest", "30 min ± 0.125 s (measured 25 min)"),
    ],
)
def test_bayesian_cli_formats_costs_only_in_text(tmp_path, monkeypatch, capsys, goal, expected):
    scene = dict(path="clip.mov", label="clip", start=0, seconds=5)
    monkeypatch.setattr(progressive, "suggest_scenes", lambda *a, **kw: [scene])
    attempt = dict(
        encoder="libx264",
        effort="balanced",
        quality=26,
        status="passed tuning",
        scores={"sample-1": 95},
        vmaf=95,
        bytes=768 * 2**20 + 7,
        encode_seconds=1500.001,
        evaluation_seconds=2100.001,
        prediction=dict(
            bytes=dict(mean=1.5 * GIB + 3, sd=32 * 2**20),
            encode_seconds=dict(mean=1800.001, sd=0.125),
            evaluation_seconds=dict(mean=2400.001),
            vmaf=dict(mean=95, sd=0.1),
            expected_improvement_pct=1.5,
            expected_improvement_pct_per_second=0.000625,
        ),
    )
    discovery = dict(
        search="bayesian", status="validated", min_improvement_pct=0, attempts=[attempt]
    )
    original = deepcopy(discovery)
    monkeypatch.setattr(
        progressive, "run_progressive", lambda *_: dict(trials=[], discovery=discovery)
    )
    args = ["archivebench", "bench", str(tmp_path), "--output", str(tmp_path / "run")]
    args += ["--goal", goal, "--search", "bayesian", "--encoder", "libx264"]
    monkeypatch.setattr(sys, "argv", args)
    main()
    text = capsys.readouterr().out
    assert expected in text
    assert "evaluation 40 min (measured 35 min)" in text
    monkeypatch.setattr(sys, "argv", [*args, "--json"])
    main()
    assert json.loads(capsys.readouterr().out)["discovery"] == original


def test_extra_testing_without_a_faster_setting_has_no_break_even_point():
    result = fastest_run()
    result["discovery"]["attempts"].reverse()
    payback = analyze(result)["search_payback"]
    assert payback["seconds_saved_per_hour"] == 0
    assert payback["break_even_source_seconds"] is None
    assert payback["change"] is None
    assert "no measured" in describe(analyze(result)).lower()


@pytest.mark.parametrize(
    "change",
    ["replay", "missing", "stale", "partial", "failed", "slow", "aborted", "wrong_goal", "limit"],
)
def test_payback_requires_a_current_matched_pair_and_fresh_winner(change):
    result = fastest_run()
    timing = result["session_timing"]
    if change == "replay":
        timing["trial_counts"] = {"miss": 2, "resume": 1}
    elif change == "missing":
        del timing["first_provisional_seconds"]
    elif change == "stale":
        result["trials"][0]["encode_seconds"] += 1
    elif change == "partial":
        result["discovery"]["attempts"][0]["scores"].clear()
    elif change == "failed":
        result["trials"][-1]["vmaf"] = 92
    elif change == "slow":
        timing["search_finished_seconds"] = 60
    elif change == "aborted":
        result["status"] = "interrupted"
    elif change == "wrong_goal":
        result["config"]["goal"] = "smallest"
    else:
        result["config"]["max_gib_hour"] = 1
    assert analyze(result)["search_payback"] is None


def test_cli_profiles_are_explicit_private_and_read_only(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "prefs"))
    folder = tmp_path / "run"
    folder.mkdir()
    data = run()
    data["samples"][0]["label"] = "private-test-path"
    data["config"]["samples"][0]["path"] = "private-test-path"
    data["trials"][0]["output"] = "private-test-path"
    path = folder / "results.json"
    path.write_text(json.dumps(data))
    before = path.read_bytes()

    def invoke(*args):
        monkeypatch.setattr(sys, "argv", ["archivebench", *args])
        main()
        output = capsys.readouterr().out
        assert "private-test-path" not in output
        return output

    text = invoke("optimize", str(folder))
    assert "Exploration only" in text and "No winner" in text and "baseline" in text
    assert not (tmp_path / "prefs").exists()
    result = json.loads(
        invoke("--json", "optimize", str(path), "--save-preferences", "keep", "--priority", "time")
    )
    assert result["preferences"]["priority"] == "time"
    invoke("optimize", str(folder), "--priority", "quality", "--save-preferences", "client")
    assert load_preferences("client")["priority"] == "quality"
    loaded = json.loads(
        invoke("optimize", str(folder), "--json", "--load-preferences", "keep", "--tolerance", "0")
    )
    assert loaded["preferences"] == {**result["preferences"], "tolerance": 0}
    assert load_preferences("keep") == result["preferences"]
    assert (
        json.loads(invoke("optimize", str(folder), "--json"))["preferences"]["priority"]
        == "balanced"
    )
    with pytest.raises(ValueError):
        load_preferences("edit")
    with pytest.raises(SystemExit):
        invoke(
            "optimize", str(folder), "--json", "--tolerance", "nan", "--save-preferences", "keep"
        )
    assert json.loads(capsys.readouterr().err)["reason"] == "invalid_input"
    assert load_preferences("keep") == result["preferences"]
    assert list(folder.iterdir()) == [path] and path.read_bytes() == before
