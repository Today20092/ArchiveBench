"""Search one explicit objective. Only full-precision tuning rows guide this search."""

from collections.abc import Callable
import math
import statistics
from typing import Any

from .bayesian import propose
from .encoders import SPECS, available_efforts
from .formats import format_variants, retention
from .presets import resolve_settings
from .scoring import predict_quality_curve
from .worth import from_search


def anchor_qualities(encoder: str, count: int = 2) -> list[int]:
    """Return spaced anchor quality controls bracketing typical archive VMAF targets."""
    _, initial, low, high, _ = SPECS[encoder]
    if encoder.endswith("_videotoolbox"):
        pairs = [min(high, initial + 10), max(low, initial - 10)]
    else:
        pairs = [max(low, initial - 4), min(high, initial + 6)]
    unique = list(dict.fromkeys(pairs))
    if count <= 1:
        return [initial]
    if len(unique) < 2:
        return unique
    return unique[:count]


def validate_search(goal: str | None, search: str | None, threshold: float | None) -> None:
    if search is not None and (search != "bayesian" or goal not in ("smallest", "fastest")):
        raise ValueError("Use --search bayesian only with --goal smallest or fastest")
    if threshold is not None:
        if search != "bayesian":
            raise ValueError("--min-improvement-pct requires --search bayesian")
        if type(threshold) not in (int, float) or not 0 <= threshold <= 100:
            raise ValueError("Use a finite --min-improvement-pct from 0 to 100")


def validate_limits(floor: float | None, max_gib_hour: float | None) -> None:
    if (
        floor is None
        or type(floor) not in (float, int)
        or not 75 <= floor <= 99
        or floor * 2 != round(floor * 2)
    ):
        raise ValueError("Use a quality floor from 75 to 99 in half-point steps")
    if max_gib_hour is not None and (
        type(max_gib_hour) not in (float, int) or not 0 < max_gib_hour < math.inf
    ):
        raise ValueError("Use a positive finite GiB per hour limit")


def configure(
    config: dict[str, Any],
    *,
    goal: str,
    floor: float,
    preset: dict[str, Any] | None = None,
    max_gib_hour: float | None = None,
    search: str | None = None,
    min_improvement_pct: float | None = None,
) -> None:
    """Use the selected preset's real video controls, never its old score or approval."""
    if goal not in ("check", "smallest", "fastest"):
        raise ValueError("Choose check, smallest or fastest")
    validate_search(goal, search, min_improvement_pct)
    validate_limits(floor, max_gib_hour)
    if goal == "check" and preset is None:
        raise ValueError("Select a saved preset to check")
    if preset is not None:
        settings = resolve_settings(preset)
        if type(settings["quality"]) is not int:
            raise ValueError("The saved quality control must be an integer")
        variant = {
            "id": settings.get("variant", "saved"),
            "label": settings.get("variant_label", "Saved format"),
            "pixel_format": settings["pixel_format"],
            "resolution": settings.get("resolution", "original"),
        }
        config.update(
            variants=format_variants({"variants": [variant]}),
            encoders=[settings["encoder"]],
            efforts=[settings.get("effort", "balanced")],
            seed_quality=settings["quality"],
            **retention(settings),
        )
        config["saved_policy"] = {
            k: settings[k]
            for k in ("container", "data_mode", "timecode_mode", "minimum_saving")
            if k in settings
        }
    if len(format_variants(config)) != 1:
        raise ValueError("Select one format for a single goal or use the Preset Pack")
    if search:
        config.update(search=search, min_improvement_pct=min_improvement_pct or 0.0)
    config.update(
        goal=goal,
        quality_floor=floor,
        max_gib_hour=max_gib_hour,
        predict_targets=[floor],
        depth="thorough",
        scoring="vmaf",
    )


def _evaluation_seconds(trial: dict[str, Any]) -> float | None:
    # Original encode + scoring work survives replay. Cache lookup time does not.
    size = trial.get("bytes", 0)
    duration = trial.get("encode_seconds", 0)
    scoring = trial.get("scoring_seconds", 0)
    if (
        trial.get("scoring_backend") == "xpsnr"
        or trial.get("status") in ("failed", "incomplete")
        or type(trial.get("subsample")) is not int
        or any(
            type(v) not in (int, float) or not math.isfinite(v) for v in (size, duration, scoring)
        )
        or size <= 0
        or duration <= 0
        or scoring < 0
    ):
        return None
    return duration + scoring


def search(
    config: dict[str, Any],
    samples: list[dict[str, Any]],
    encoders: list[str],
    measure: Callable[[str, str, str, int], dict[str, Any] | None],
    expired: Callable[[], bool],
    preferred: dict[str, Any] | None = None,
    first_pass: Callable[[], None] | None = None,
    seconds_left: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Explore quality controls, ranking complete choices only. Holdouts are never inputs."""
    goal = config["goal"]
    floor = config["quality_floor"]
    limit = config.get("max_gib_hour")
    bayesian = config.get("search") == "bayesian"
    threshold = config.get("min_improvement_pct") or 0.0
    stops: list[dict[str, Any]] = []
    trace: dict[str, Any] = {"stops": stops} if bayesian or goal == "fastest" else {}
    if bayesian:
        trace.update(search="bayesian", min_improvement_pct=threshold)
    attempts: list[dict[str, Any]] = []
    winner = None
    samples = [s for s in samples if s.get("stage", "tuning") == "tuning"]
    # Sample-byte sums preserve the ordering for one source with equal section lengths.
    comparable = len({(s["source_id"], s["seconds"]) for s in samples}) == 1
    required = [s["id"] for s in samples]
    # Recorded time of each fresh trial beyond its encode and scoring: setup and output checks.
    overheads: list[float] = []
    total_seconds = sum(s["seconds"] for s in samples)
    if (
        not required
        or len(set(required)) != len(config["samples"])
        or len(required) != len(set(required))
    ):
        if trace:
            stops.extend(
                {
                    "encoder": e,
                    "effort": f,
                    "reason": "missing tuning sections",
                    "untested": SPECS[e][3] - SPECS[e][2] + 1,
                }
                for e in encoders
                for f in config["efforts"]
            )
        return {
            **trace,
            "attempts": [],
            "winner": None,
            "status": "incomplete",
            "search_complete": False,
        }

    seed = preferred or {}
    unfinished = []
    for encoder in sorted(dict.fromkeys(encoders), key=lambda e: e != seed.get("encoder")):
        _, default, low, high, _ = SPECS[encoder]
        step = -1 if encoder.endswith("_videotoolbox") else 1
        use_seed = encoder == seed.get("encoder")
        for effort in sorted(
            dict.fromkeys(config["efforts"]), key=lambda e: use_seed and e != seed.get("effort")
        ):
            pair = {"encoder": encoder, "effort": effort}
            untested = high - low + 1
            supported = effort in available_efforts(encoder)
            if not supported or expired():
                if trace:
                    reason = "budget or cancellation" if supported else "unsupported effort"
                    stops.append({**pair, "reason": reason, "untested": untested})
                    unfinished.append(pair)
                continue
            order = required.copy()
            q = config.get("seed_quality", default)
            reason = "preset" if "seed_quality" in config else "default"
            if use_seed and effort == seed.get("effort"):
                q = seed["quality"]
                reason = "prior tuning" if config.get("prior_seed") else "local preference"
            passing: int | None = None
            failing: int | None = None
            tried: set[int] = set()
            finished = False
            probed_speed = False
            complete_rows = []
            prediction = proposed_advice = None
            stop: dict[str, Any] = {"reason": "trial limit"}
            observations: dict[str, list[tuple[int, float]]] = {sid: [] for sid in required}
            for _ in range(7):
                if q in tried or not low <= q <= high or expired():
                    stop["reason"] = "no untried proposal"
                    break
                tried.add(q)
                record: dict[str, Any] = {
                    **pair,
                    "quality": q,
                    "scores": {},
                    "bytes": 0,
                    "encode_seconds": 0.0,
                    "status": "incomplete",
                }
                if bayesian:
                    record.update(reason=reason, evaluation_seconds=0.0)
                    if prediction is not None:
                        record["prediction"] = prediction
                        if proposed_advice:
                            record["worth"] = proposed_advice
                attempts.append(record)
                for sid in order:
                    if expired():
                        break
                    trial = measure(sid, encoder, effort, q)
                    if (
                        trial is None
                        or trial.get("subsample") != 1
                        or trial.get("stage", "tuning") != "tuning"
                    ):
                        break
                    score = trial.get("vmaf")
                    if score is None or type(score) not in (float, int) or not math.isfinite(score):
                        break
                    if bayesian:
                        cost = _evaluation_seconds(trial)
                        if cost is None or not math.isfinite(record["evaluation_seconds"] + cost):
                            break
                        record["evaluation_seconds"] += cost
                    record["scores"][sid] = score
                    work = trial.get("work_seconds")
                    if work and trial.get("cache_hit", "miss") == "miss":
                        overheads.append(
                            max(
                                0.0,
                                work
                                - trial.get("encode_seconds", 0)
                                - trial.get("scoring_seconds", 0),
                            )
                        )
                    observations[sid].append((q, score))
                    record["bytes"] += trial["bytes"]
                    record["encode_seconds"] += trial["encode_seconds"]
                    if score < floor and not (goal == "check" and len(tried) == 1):
                        record["status"] = "below floor"
                        break
                    if (
                        goal == "smallest"
                        and comparable
                        and winner
                        and record["bytes"] >= winner["bytes"]
                        and sid != order[-1]
                    ):
                        record["status"] = "larger"
                        break
                else:
                    record["gib_hour"] = record["bytes"] * 3600 / total_seconds / 2**30
                    if min(record["scores"].values()) < floor:
                        record["status"] = "below floor"
                    elif limit is not None and record["gib_hour"] > limit:
                        record["status"] = "over size limit"
                    else:
                        record["status"] = "passed tuning"
                        if winner is None and first_pass is not None:
                            first_pass()
                        rank = (
                            ("encode_seconds", "bytes")
                            if goal == "fastest"
                            else ("bytes", "encode_seconds")
                        )
                        if not winner or tuple(record[k] for k in rank) < tuple(
                            winner[k] for k in rank
                        ):
                            winner = record
                        if goal == "check" and len(tried) == 1:
                            finished = True
                            break

                if record["status"] == "incomplete" or (
                    goal == "check" and record["status"] == "over size limit"
                ):
                    stop["reason"] = "incomplete measurement"
                    break
                # Start the next setting on the hardest observed tuning section.
                order.sort(key=lambda sid: record["scores"].get(sid, math.inf))
                if record["status"] == "below floor":
                    failing = q
                else:
                    # A byte-bound stop guides the next probe toward more compression.
                    # It does not supply a quality score or make this setting eligible.
                    passing = q
                if bayesian:
                    full = len(record["scores"]) == len(required)
                    if full:
                        record["vmaf"] = min(record["scores"].values())
                        complete_rows.append(record)
                    if len(tried) == 7 or expired():
                        break
                    prediction = None
                    reason = "curve fallback"
                    if passing is None:
                        guess = predict_quality_curve(
                            observations[order[0]], floor, low, high, inverted=step < 0
                        )
                        if guess is not None and guess not in tried and step * (guess - q) < 0:
                            q = guess
                            continue
                    if full and winner and len(complete_rows) >= 2:
                        # Keep the bracketing search after a partial miss. Never fit its totals.
                        choices = [t for t in range(low, high + 1) if t not in tried]
                        if failing is not None and (
                            passing is None or (passing - failing) * step < 0
                        ):
                            choices = [t for t in choices if (t - failing) * step < 0]
                        if goal == "smallest" and passing is not None:
                            ordered = sorted(complete_rows, key=lambda r: r["quality"] * step)
                            if all(a["bytes"] > b["bytes"] for a, b in zip(ordered, ordered[1:])):
                                choices = [t for t in choices if (t - passing) * step > 0]
                        suggestion = propose(
                            complete_rows,
                            choices,
                            high - low,
                            winner,
                            goal,
                            floor,
                            limit * 2**30 * total_seconds / 3600 if limit is not None else None,
                            threshold,
                        )
                        if suggestion:
                            # Advice only: nothing below reads it to pick or skip a trial.
                            estimate = suggestion.pop("best_prediction", None)
                            estimate = suggestion.get("prediction", estimate)
                            advice = None
                            if seconds_left and estimate:
                                advice = from_search(
                                    goal,
                                    estimate,
                                    winner,
                                    samples,
                                    seconds_left(),
                                    7 - len(tried),
                                    untested - len(tried),
                                    statistics.mean(overheads) * len(required)
                                    if overheads
                                    else None,
                                    config.get("project_footage_seconds"),
                                )
                            if "quality" not in suggestion:
                                stop = {"reason": "below minimum improvement", **suggestion}
                                if advice:
                                    stop["worth"] = advice
                                break
                            q, prediction = suggestion["quality"], suggestion["prediction"]
                            proposed_advice = advice
                            reason = "expected improvement per second"
                            continue
                if passing is not None and failing is not None:
                    if abs(passing - failing) <= 1:
                        # The quality crossing says nothing about a speed minimum on the passing side.
                        if bayesian and goal == "fastest" and not probed_speed and winner:
                            probe = min(
                                (
                                    t
                                    for t in range(low, high + 1)
                                    if t not in tried and (t - passing) * step < 0
                                ),
                                key=lambda t: abs(t - (passing - 8 * step)),
                                default=None,
                            )
                            if probe is not None:
                                q, reason = probe, "speed probe on passing side"
                                probed_speed = True
                                continue
                        finished = True
                        break
                    # Fit just one section's curve. A prediction always needs a real trial.
                    points = observations[order[0]]
                    candidate = predict_quality_curve(points, floor, low, high, inverted=step < 0)
                    if (
                        candidate is not None
                        and min(passing, failing) < candidate < max(passing, failing)
                        and candidate not in tried
                    ):
                        q = candidate
                    elif record["status"] == "below floor" and floor - points[-1][1] <= 0.5:
                        q = failing - step
                    else:
                        q = (passing + failing) // 2
                elif (
                    goal == "smallest"
                    and len(tried) == 1
                    and q == default
                    and not use_seed
                    and "seed_quality" not in config
                    and record["status"] == "passed tuning"
                    and min(record["scores"].values()) > floor + 1.5
                ):
                    # When there is headroom, bracket with the same spaced anchor as a pack.
                    q = anchor_qualities(encoder)[-1]
                else:
                    direction = -step if failing is not None else step
                    next_q = min(high, max(low, q + direction * min(8, 2 ** (len(tried) - 1))))
                    if next_q == q:
                        finished = True
                        break
                    q = next_q
            if trace:
                if expired():
                    stop["reason"] = "budget or cancellation"
                    finished = False
                elif finished:
                    stop["reason"] = "quality bound"
                    if goal == "fastest" and len(tried) < untested:
                        finished = False
                stops.append({**pair, **stop, "untested": untested - len(tried)})
            if not finished:
                unfinished.append(pair)

    complete = bool(attempts) and not unfinished and not expired()
    return {
        **trace,
        "attempts": attempts,
        "unfinished": unfinished,
        "search_complete": complete,
        "preferred_setting": preferred,
        "winner": winner,
        "status": "shortlisted" if winner else "no passing setting" if complete else "incomplete",
        "unmeasured_sections": sum(len(required) - len(a["scores"]) for a in attempts),
    }


def describe_choice(result: dict[str, Any]) -> None:
    """Present the frozen decision separately from the original preset's tuning misses."""
    decision = result["discovery"]
    config = result["config"]
    floor = config["quality_floor"]
    winner = decision["winner"]
    if not winner:
        return
    attempts = decision["attempts"]
    previous = attempts[0] if config["goal"] == "check" else None
    if previous:
        decision["preset_misses"] = [
            sid for sid, score in previous["scores"].items() if score < floor
        ]
        decision["proposed_change"] = previous["quality"] != winner["quality"]
    alternatives = [
        a
        for a in attempts
        if a["encoder"] == winner["encoder"]
        and a["effort"] == winner["effort"]
        and a["quality"] != winner["quality"]
    ]
    if alternatives:
        near = min(alternatives, key=lambda a: abs(a["quality"] - winner["quality"]))
        decision["alternative"] = {
            "quality": near["quality"],
            "status": near["status"],
            "bytes_delta": near["bytes"] - winner["bytes"]
            if near["scores"].keys() == winner["scores"].keys()
            else None,
        }
    evidence = [
        t
        for t in result["trials"]
        if t.get("variant") == config["variants"][0]["id"]
        and t.get("encoder") == winner["encoder"]
        and t.get("quality") == winner["quality"]
        and t.get("effort", "balanced") == winner["effort"]
        and t.get("vmaf") is not None
        and math.isfinite(t["vmaf"])
    ]
    if evidence:
        weakest = min(evidence, key=lambda t: t["vmaf"])
        decision["weakest"] = {
            k: weakest.get(k) for k in ("id", "sample", "stage", "vmaf", "vmaf_p5")
        }
    decision["fresh_scores"] = {
        t["sample"]: t["vmaf"] for t in evidence if t.get("stage") == "validation"
    }
    slots = result["preset_pack"]["slots"]
    if slots:
        decision["status"] = slots[0]["evidence_status"]
    else:
        # A strict Smallest slot is omitted on a miss. Keep the actual verdict visible.
        candidates = result.get("validation_shortlist", [])
        decision["status"] = (
            candidates[0]["evidence_status"] if len(candidates) == 1 else "incomplete"
        )
