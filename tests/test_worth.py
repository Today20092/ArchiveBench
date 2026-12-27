from typing import Any

import pytest

from archivebench.discovery import search
from archivebench.worth import Chance, ExpectedSaving, worth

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
