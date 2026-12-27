from typing import Any

import pytest

from archivebench.discovery import search
from archivebench.worth import Chance, ExpectedSaving, from_search, worth

# One encode second per source second over 80 source minutes: a 50% saving is 40 minutes.
BASE: dict[str, Any] = dict(
    baseline=1.0,
    improvement=Chance(probability=0.6, saved_fraction=0.5),
    trial_seconds=300.0,
    project_seconds=4800.0,
    seconds_left=3600.0,
    trials_left=3,
    untested=20,
)


def ask(**kw):
    return worth(**{**BASE, **kw})


def test_ticket_examples():
    gain = ask()
    assert gain["verdict"] == "continue" and gain["expected_net_seconds"] == 19 * 60
    loss = ask(improvement=Chance(0.6, 0.05))
    assert loss["verdict"] == "stop"
    assert loss["expected_net_seconds"] == pytest.approx(-2.6 * 60)


def test_weighted_input_is_not_weighted_again():
    # The same 24 expected minutes, already weighted by probability.
    assert ask(improvement=ExpectedSaving(saved_fraction=0.3))["expected_net_seconds"] == 19 * 60
    with pytest.raises(TypeError):
        ExpectedSaving(probability=0.6, saved_fraction=0.5)  # ty: ignore
    with pytest.raises(ValueError):
        ask(improvement=Chance(1.5, 0.5))


def test_stops_on_zero_chance_and_spent_budgets():
    zero = ask(improvement=Chance(0, 0.5))
    assert zero["verdict"] == "stop" and zero["expected_net_seconds"] == -300
    for spent in (dict(seconds_left=0.0), dict(seconds_left=299.0), dict(trials_left=0)):
        result = ask(**spent)
        assert result["verdict"] == "stop" and result["untested"] == 20


@pytest.mark.parametrize(
    "missing",
    ["baseline", "improvement", "trial_seconds", "project_seconds"],
)
def test_unknown_inputs_cannot_decide(missing):
    for value in (None, float("nan")) if missing != "improvement" else (None,):
        result = ask(**{missing: value})
        assert result["verdict"] == "cannot decide" and result["reason"]
        assert "expected_net_seconds" not in result


def test_search_shows_advice_without_changing_the_trials():
    samples = [dict(id="s", source_id="A", seconds=5, source_seconds=3600)]
    config = dict(
        goal="fastest",
        quality_floor=93,
        search="bayesian",
        samples=samples,
        efforts=["balanced"],
        min_improvement_pct=5,
    )

    def measure(s, e, f, q):
        return dict(vmaf=96 if q <= 30 else 92, bytes=100, encode_seconds=40 - q, subsample=1)

    plain = search(config, samples, ["libx265"], measure, lambda: False)
    advised = search(
        config, samples, ["libx265"], measure, lambda: False, seconds_left=lambda: 600.0
    )
    keys = ("quality", "status")
    assert [[a[k] for k in keys] for a in plain["attempts"]] == [
        [a[k] for k in keys] for a in advised["attempts"]
    ]
    assert plain["winner"]["quality"] == advised["winner"]["quality"]
    advice = [a["worth"] for a in advised["attempts"] if "prediction" in a]
    advice += [s["worth"] for s in advised["stops"] if "worth" in s]
    assert advice and all(a["verdict"] in ("continue", "stop") for a in advice)
    assert not any("worth" in a for a in plain["attempts"])
    smallest = search(
        {**config, "goal": "smallest"},
        samples,
        ["libx265"],
        measure,
        lambda: False,
        seconds_left=lambda: 600.0,
    )
    told = [a["worth"] for a in smallest["attempts"] if "worth" in a]
    told += [s["worth"] for s in smallest["stops"] if "worth" in s]
    assert told and all(a["verdict"] == "cannot decide" for a in told)


def test_advice_counts_the_whole_project_and_recorded_setup():
    samples = [dict(id="s", source_id="A", seconds=5, source_seconds=60)]
    prediction = dict(expected_improvement_pct=10, evaluation_seconds=dict(mean=20.0))
    best = dict(encode_seconds=5.0)

    def told(**kw):
        return from_search("fastest", prediction, best, samples, 600, 3, 9, **kw)

    short = told()
    assert short["verdict"] == "stop" and short["setup_and_verification_seconds"] is None
    assert "unknown" in short["basis"]
    whole = told(setup_seconds=7.0, project_seconds=36000)
    assert whole["verdict"] == "continue" and whole["trial_seconds"] == 27
    assert "10 h" in whole["basis"] and "7.0s per test" in whole["basis"]


def test_search_takes_setup_from_the_fresh_trials_it_measured():
    samples = [dict(id="s", source_id="A", seconds=5, source_seconds=3600)]
    config = dict(
        goal="fastest",
        quality_floor=93,
        search="bayesian",
        samples=samples,
        efforts=["balanced"],
        min_improvement_pct=5,
        project_footage_seconds=36000,
    )

    def measure(s, e, f, q):
        vmaf = 96 if q <= 30 else 92
        times = dict(encode_seconds=40 - q, scoring_seconds=1.0, work_seconds=40 - q + 4.0)
        return dict(vmaf=vmaf, bytes=100, subsample=1, **times)

    found = search(config, samples, ["libx265"], measure, lambda: False, seconds_left=lambda: 600.0)
    advice = [a["worth"] for a in found["attempts"] if "worth" in a]
    advice += [s["worth"] for s in found["stops"] if "worth" in s]
    assert advice and all(a["setup_and_verification_seconds"] == 3.0 for a in advice)
    assert all("10 h" in a["basis"] for a in advice)
