import json
import math
import sys

import pytest
from compare_search import comparison

from archivebench.bayesian import propose
from archivebench.cli import main
from archivebench.discovery import configure, search
from archivebench.presets import starter_paths


def curve(q):
    seconds = math.exp((24 - q) / 20)
    return dict(
        quality=q,
        vmaf=94 + 0.6 * (24 - q),
        bytes=int(1e6 * math.exp((24 - q) / 12)),
        encode_seconds=seconds,
        evaluation_seconds=seconds + 2,
    )


def test_unseen_points_are_within_two_posterior_standard_deviations():
    rows = [curve(q) for q in (18, 22, 26, 30)]
    for q in (17, 20, 24, 28, 31):
        choice = propose(rows, [q], 28, rows[0], "smallest", 89, None, 0)
        assert choice
        for field in ("vmaf", "bytes", "encode_seconds", "evaluation_seconds"):
            estimate = choice["prediction"][field]
            assert 0 < estimate["sd"] < 0.05 * curve(q)[field]
            assert abs(estimate["mean"] - curve(q)[field]) <= 2 * estimate["sd"]


def test_equal_gain_prefers_lower_cost_and_flat_observations_explore():
    rows = [{**curve(24), "quality": q} for q in (20, 24, 28)]

    def choose(candidates):
        choice = propose(rows, candidates, 28, rows[1], "smallest", 90, None, 0)
        assert choice
        return choice

    assert choose([25, 34])["quality"] == 34
    for cheap, costly in ((0, 2), (2, 0)):
        rows[cheap]["evaluation_seconds"], rows[costly]["evaluation_seconds"] = 2, 5
        left, right = [choose([q])["prediction"] for q in (21, 27)]
        assert left["expected_improvement_pct"] == pytest.approx(right["expected_improvement_pct"])
        assert choose([21, 27])["quality"] == (21 if cheap == 0 else 27)
    rows[0]["evaluation_seconds"] = 0
    assert propose(rows, [22], 28, rows[1], "smallest", 90, None, 0) is None


def run(measure, *, count=1, encoder="libx265", goal="smallest", expired=lambda: False, **kw):
    samples = [dict(id=str(i), source_id="A", seconds=5) for i in range(count)]
    config = dict(goal=goal, quality_floor=93, samples=samples, efforts=["balanced"], **kw)
    holdout = dict(samples[0], id="fresh", stage="validation")
    return search(config, [*samples, holdout], [encoder], measure, expired)


def row(score=95, size=100, seconds=1, **kw):
    return {"vmaf": score, "bytes": size, "encode_seconds": seconds, "subsample": 1, **kw}


@pytest.mark.parametrize(
    "bad",
    [
        None,
        row(float("nan")),
        row(subsample=4),
        row(status="failed"),
        row(scoring_backend="xpsnr"),
        row(stage="validation"),
        row(size=-1),
        row(seconds=0),
        row(seconds=float("inf")),
        row(scoring_seconds=float("nan")),
        row(seconds=True),
    ],
)
def test_bad_measurement_never_completes_a_partial_setting(bad):
    result = run(lambda s, *_: row() if s == "0" else bad, count=2, search="bayesian")
    assert result["winner"] is None and not result["search_complete"]
    assert result["unmeasured_sections"] == 1
    assert result["stops"][0]["reason"] == "incomplete measurement"


def test_replay_uses_measured_cost_and_stops_only_after_three_complete_settings():
    def replay(cache):
        def measure(s, e, f, q):
            assert s != "fresh"
            return row(scoring_seconds=2, work_seconds=0 if cache else 4, cache_hit=cache)

        return run(measure, count=2, search="bayesian", min_improvement_pct=10)

    result = replay("cache")
    assert result == replay(False)
    assert len(result["attempts"]) == 3
    assert result["stops"][0]["reason"] == "below minimum improvement"
    assert result["stops"][0]["best_expected_improvement_pct"] < 10
    assert not result["search_complete"] and result["winner"]
    actual = result["attempts"][-1]
    prediction = actual["prediction"]
    assert actual["evaluation_seconds"] == 6
    assert prediction["evaluation_seconds"]["mean"] == pytest.approx(6, rel=0.01)
    assert prediction["expected_improvement_pct_per_second"] == pytest.approx(
        prediction["expected_improvement_pct"] / prediction["evaluation_seconds"]["mean"]
    )
    assert math.isfinite(prediction["expected_improvement_pct_per_second"])


def test_no_incumbent_partial_misses_and_inverted_controls():
    def measure(s, e, f, q):
        return row(92.999 if q < 69 and s == "0" else 95, size=q)

    result = run(
        measure, count=2, encoder="hevc_videotoolbox", search="bayesian", min_improvement_pct=100
    )
    assert result["winner"]["quality"] == 69
    assert result["attempts"][0]["scores"] == {"0": 92.999}
    assert all("vmaf" not in a for a in result["attempts"] if len(a["scores"]) < 2)
    assert all(20 <= a["quality"] <= 95 for a in result["attempts"])
    missed = run(lambda *_: row(92.999), search="bayesian", min_improvement_pct=100)
    assert not missed["winner"] and missed["stops"][0]["reason"] != "below minimum improvement"


@pytest.mark.parametrize("encoder,start,step", [("libx265", 24, 1), ("hevc_videotoolbox", 65, -1)])
@pytest.mark.parametrize("cache_hit", ["miss", "cache"])
def test_fastest_search_checks_the_passing_side_after_a_partial_miss(
    encoder, start, step, cache_hit
):
    optimum = start - step * 8

    def measure(s, e, f, q):
        score = 92.99 if s == "0" and (q - start) * step > 0 else 95
        return row(score, seconds=1 + 0.004 * (q - optimum) ** 2, cache_hit=cache_hit)

    default = run(measure, count=3, goal="fastest", encoder=encoder)
    assert not default["search_complete"] and len(default["attempts"]) == 2
    assert default["stops"][0]["reason"] == "quality bound"
    result = run(measure, count=3, goal="fastest", encoder=encoder, search="bayesian")
    attempts = result["attempts"]
    assert [a["quality"] for a in attempts[:3]] == [start, start + step, optimum]
    assert len(attempts[1]["scores"]) == 1
    assert "prediction" not in attempts[2] and "prediction" in attempts[3]
    assert result["winner"]["quality"] == optimum
    assert not result["search_complete"] and len(attempts) <= 7


def test_fastest_bound_respects_failure_cap_time_and_minimum_gain():
    calls = []

    def measure(s, e, f, q):
        calls.append((s, q))
        if q == 16 and s == "1":
            return None
        return row(96 if q <= 24 else 92, size=100 if q == 24 else 120)

    options = dict(count=3, goal="fastest", search="bayesian")
    stopped = run(measure, expired=lambda: len(calls) >= 4, **options)
    assert calls == [("0", 24), ("1", 24), ("2", 24), ("0", 25)]
    assert stopped["stops"][0]["reason"] == "budget or cancellation"
    failed = run(measure, **options)
    assert failed["winner"]["quality"] == 24
    assert failed["stops"][0]["reason"] == "incomplete measurement"
    capped = run(
        lambda s, e, f, q: row(
            96 if q <= 24 else 92, size=100 if q == 24 else 120, seconds=1 if q == 24 else 0.1
        ),
        max_gib_hour=100 * 3600 / 5 / 2**30,
        min_improvement_pct=100,
        **options,
    )
    assert capped["attempts"][2]["status"] == "over size limit"
    assert capped["winner"]["quality"] == 24
    assert capped["stops"][0]["reason"] == "below minimum improvement"
    assert not capped["search_complete"]


@pytest.mark.parametrize("cap", [0, -1, float("nan"), float("inf"), True])
def test_invalid_bayesian_cap(cap):
    with pytest.raises(ValueError, match="GiB per hour"):
        configure({}, goal="fastest", floor=93, search="bayesian", max_gib_hour=cap)


def test_no_trials_after_expiry_including_pending_encoders():
    calls = []
    samples = [dict(id="s", source_id="a", seconds=5)]
    config = dict(
        goal="smallest",
        quality_floor=93,
        search="bayesian",
        samples=samples,
        efforts=["fast", "balanced"],
    )
    result = search(
        config,
        samples,
        ["libx265", "libx264"],
        lambda *args: calls.append(args) or row(),
        lambda: len(calls) == 2,
    )
    assert len(calls) == 2 and result["winner"] and not result["search_complete"]
    assert len(result["stops"]) == 4
    assert all(s["reason"] == "budget or cancellation" for s in result["stops"])
    assert result["stops"][-1]["untested"] == 29


def test_noisy_profiles_keep_separate_models_and_choose_only_observed_passes():
    samples = [dict(id="one", source_id="A", seconds=5)]
    config = dict(
        goal="fastest",
        quality_floor=93,
        search="bayesian",
        samples=samples,
        efforts=["fast", "balanced", "fast"],
    )
    preferred = dict(encoder="libx264", effort="balanced", quality=21)

    def measure(s, e, f, q):
        scale = (1 if e == "libx264" else 1.15) * (1 if f == "fast" else 1.08)
        return row(
            92.99 if q % 7 == 6 else 96,
            100 + q % 3,
            scale * (1 + (q % 4) / 100),
            scoring_seconds=100 if e == "libx264" else 0,
        )

    result = search(config, samples, ["libx265", "libx264"], measure, lambda: False, preferred)
    attempts = result["attempts"]
    assert all(attempts[0][k] == value for k, value in preferred.items())
    assert len(result["stops"]) == 4 and not result["search_complete"]
    for stop in result["stops"]:
        profile = [
            a for a in attempts if (a["encoder"], a["effort"]) == (stop["encoder"], stop["effort"])
        ]
        assert 3 <= len(profile) <= 7
        if len(profile) == 7:
            assert stop["reason"] == "trial limit" and stop["untested"] == 22
        assert all("prediction" not in a for a in profile[:2])
        predicted = profile[2]["prediction"]["evaluation_seconds"]["mean"]
        assert 0.9 < predicted / profile[2]["evaluation_seconds"] < 1.1
    assert result["winner"]["encode_seconds"] == min(
        a["encode_seconds"] for a in attempts if a["scores"]["one"] >= 93
    )


def test_saved_preset_and_size_cap_are_binding():
    preset = json.loads(starter_paths()[0].read_text())
    samples = [dict(id="s", source_id="a", seconds=5)]
    config: dict = {"samples": samples}
    configure(
        config,
        goal="fastest",
        floor=93,
        search="bayesian",
        preset=preset,
        max_gib_hour=100 * 3600 / 5 / 2**30,
    )
    seed = config["seed_quality"]
    result = search(
        config,
        samples,
        config["encoders"],
        lambda s, e, f, q: row(95, 101, 0.001) if q == seed else row(),
        lambda: False,
    )
    assert result["attempts"][0]["quality"] == seed
    assert result["attempts"][0]["status"] == "over size limit"
    assert result["winner"]["bytes"] == 100
    assert result["winner"]["effort"] == config["efforts"][0]


def test_known_optima_and_evaluation_counts_against_regular_search():
    summary = comparison()["summary"]
    default, model, threshold = (summary[k] for k in ("default", "bayesian", "bayesian_5pct"))
    assert model["exact"] == model["feasible"] == 27
    assert model["better"] and model["worse"] == 0
    assert threshold["trials"] < default["trials"] < model["trials"]
    assert threshold["cost_delta_pct"] < 0 < model["cost_delta_pct"]
    assert threshold["feasible"] == 27 and threshold["misses"] > default["misses"]
    assert summary["bayesian_9pct"]["feasible"] == 27
    assert summary["bayesian_9pct"]["false_passes"] == 0


def test_full_grid_and_seeded_stress_check_coverage_and_section_costs():
    grid = comparison(full_grid=True)
    assert grid["feasible_cases"] == 58
    assert all(r["section_calls"] == r["trials"] for r in grid["summary"].values())
    stress = comparison(stress=True)
    assert 0 < stress["infeasible_cases"] < len(stress["cases"])
    for row in stress["summary"].values():
        assert row["trials"] < row["section_calls"] < row["trials"] * 3
        assert row["feasible"] + row["missing_feasible"] == stress["feasible_cases"]
        assert row["false_passes"] == row["false_fastest_completions"] == 0


def test_speed_probe_stays_in_range_when_there_is_no_passing_side():
    for search_mode in (None, "bayesian"):
        result = run(
            lambda s, e, f, q: row(95 if q == 12 else 92),
            count=3,
            goal="fastest",
            seed_quality=12,
            search=search_mode,
        )
        assert [a["quality"] for a in result["attempts"]] == [12, 13]
        assert not result["search_complete"]
        assert result["stops"][0]["reason"] == "quality bound"


@pytest.mark.parametrize(
    "args",
    [
        ["--search", "bayesian"],
        ["--goal", "smallest", "--search", "unavailable"],
        ["--goal", "check", "--search", "bayesian"],
        ["--goal", "fastest", "--min-improvement-pct", "1"],
        ["--goal", "smallest", "--prior-run", "other"],
        *[
            ["--goal", "fastest", "--search", "bayesian", "--min-improvement-pct", v]
            for v in ("-1", "101", "nan", "inf")
        ],
    ],
)
def test_invalid_cli_options_fail_before_inspection(monkeypatch, capsys, args):
    monkeypatch.setattr(
        sys, "argv", ["archivebench", "--json", "bench", "video", "--output", "out", *args]
    )
    with pytest.raises(SystemExit):
        main()
    assert json.loads(capsys.readouterr().err)["reason"] == "invalid_input"
