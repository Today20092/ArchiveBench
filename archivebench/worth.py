"""Is one more search trial worth its time across this project? Advice only.

Time only. Bytes and money are never converted into seconds: no rate is given here.
"""

import math
from dataclasses import dataclass
from typing import Any

Row = dict[str, Any]


@dataclass(frozen=True)
class Chance:
    """An improvement that may not happen. `saved_fraction` is its size if it does."""

    probability: float
    saved_fraction: float


@dataclass(frozen=True)
class ExpectedSaving:
    """A saving already weighted by its probability, so it takes none."""

    saved_fraction: float


def _known(value: float | None) -> bool:
    return value is not None and math.isfinite(value) and value >= 0


def worth(
    *,
    baseline: float | None,
    improvement: Chance | ExpectedSaving | None,
    trial_seconds: float | None,
    project_seconds: float | None,
    seconds_left: float,
    trials_left: int,
    untested: int,
) -> Row:
    """Compare one trial's time with the encoding time it is expected to save.

    `baseline` is the best measured candidate's encode seconds per source second.
    `seconds_left` and `trials_left` exclude what fresh validation reserves.
    """
    result: Row = {"untested": untested}

    def verdict(name: str, reason: str) -> Row:
        return {**result, "verdict": name, "reason": reason}

    if seconds_left <= 0 or trials_left <= 0:
        return verdict("stop", "the time or trial limit is used up")
    if baseline is None or not _known(baseline) or not baseline:
        return verdict("cannot decide", "no measured baseline passes")
    if improvement is None:
        return verdict("cannot decide", "no estimate of the chance and size of a gain")
    if trial_seconds is None or not _known(trial_seconds):
        return verdict("cannot decide", "the trial's runtime is unknown")
    if project_seconds is None or not _known(project_seconds) or not project_seconds:
        return verdict("cannot decide", "the project's footage duration is unknown")
    chance = improvement.probability if isinstance(improvement, Chance) else 1.0
    if not (0 <= chance <= 1 and 0 <= improvement.saved_fraction <= 1):
        raise ValueError("Probability and saved fraction must be from 0 to 1")
    saving = chance * improvement.saved_fraction * baseline * project_seconds
    result.update(
        expected_saving_seconds=saving,
        trial_seconds=trial_seconds,
        expected_net_seconds=saving - trial_seconds,
    )
    if trial_seconds > seconds_left:
        return verdict("stop", "the trial does not fit in the time left")
    if saving > trial_seconds:
        return verdict("continue", "expected to save more encoding time than it takes")
    return verdict("stop", "not expected to save more encoding time than it takes")


def from_search(
    goal: str,
    prediction: Row,
    best: Row,
    samples: list[Row],
    seconds_left: float,
    trials_left: int,
    untested: int,
    setup_seconds: float | None = None,
    project_seconds: float | None = None,
) -> Row:
    """Advice for one Bayesian proposal of the single-goal search.

    `setup_seconds` is one trial's recorded setup and output checks. `project_seconds` is the
    whole project's footage as the owner gave it; without it, only the sampled sources count.
    """
    if goal != "fastest":
        return {
            "verdict": "cannot decide",
            "reason": "a smaller file saves storage, not time, and no rate converts them",
            "untested": untested,
        }
    durations = {s["source_id"]: s.get("source_seconds") for s in samples}
    project = project_seconds
    known = [d for d in durations.values() if isinstance(d, (int, float)) and d > 0]
    if project is None and len(known) == len(durations):
        project = float(sum(known))
    trial = prediction["evaluation_seconds"]["mean"]
    if trial is not None and setup_seconds is not None:
        trial += setup_seconds
    result = worth(
        baseline=best["encode_seconds"] / sum(s["seconds"] for s in samples),
        # The search's expected gain already includes its chance of passing.
        improvement=ExpectedSaving(prediction["expected_improvement_pct"] / 100),
        trial_seconds=trial,
        project_seconds=project,
        seconds_left=seconds_left,
        trials_left=trials_left,
        untested=untested,
    )
    result["setup_and_verification_seconds"] = setup_seconds
    footage = (
        f"{len(durations)} sampled source(s) only, not other footage"
        if project_seconds is None
        else f"the whole project of {project_seconds / 3600:g} h, as you gave it"
    )
    setup = (
        "of unknown length and left out"
        if setup_seconds is None
        else f"measured at {setup_seconds:.1f}s per test"
    )
    result["basis"] = (
        f"model estimate for {footage}, video encode time; setup and verification of a test "
        f"{setup}; excludes transfer"
    )
    return result


def describe(advice: Row) -> str:
    text = f"Payback advice (does not change the search): {advice['verdict']}, {advice['reason']}"
    if "expected_net_seconds" in advice:
        text += f"; expected net {advice['expected_net_seconds'] / 60:+.1f} min"
    if "basis" in advice:
        text += f". Basis: {advice['basis']}"
    return text + f". {advice['untested']} settings untested."
