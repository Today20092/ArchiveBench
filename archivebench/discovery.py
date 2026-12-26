"""Search one explicit objective. Only full-precision tuning rows guide this search."""

from collections.abc import Callable
import math
from typing import Any

from .encoders import SPECS, available_efforts
from .formats import format_variants, retention
from .presets import resolve_settings
from .scoring import predict_quality_curve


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


def configure(
    config: dict[str, Any],
    *,
    goal: str,
    floor: float,
    preset: dict[str, Any] | None = None,
    max_gib_hour: float | None = None,
) -> None:
    """Use the selected preset's real video controls, never its old score or approval."""
    if goal not in ("check", "smallest", "fastest"):
        raise ValueError("Choose check, smallest or fastest")
    if not 75 <= floor <= 99 or floor * 2 != round(floor * 2):
        raise ValueError("Use a quality floor from 75 to 99 in half-point steps")
    if max_gib_hour is not None and not 0 < max_gib_hour < math.inf:
        raise ValueError("Use a positive finite GiB per hour limit")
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
    config.update(
        goal=goal,
        quality_floor=floor,
        max_gib_hour=max_gib_hour,
        predict_targets=[floor],
        depth="thorough",
        scoring="vmaf",
    )


def search(
    config: dict[str, Any],
    samples: list[dict[str, Any]],
    encoders: list[str],
    measure: Callable[[str, str, str, int], dict[str, Any] | None],
    expired: Callable[[], bool],
    preferred: dict[str, Any] | None = None,
    first_pass: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Explore quality controls, ranking complete choices only. Holdouts are never inputs."""
    goal = config["goal"]
    floor = config["quality_floor"]
    limit = config.get("max_gib_hour")
    attempts: list[dict[str, Any]] = []
    winner = None
    # Sample-byte sums preserve the ordering for one source with equal section lengths.
    comparable = len({(s["source_id"], s["seconds"]) for s in samples}) == 1
    required = [s["id"] for s in samples]
    total_seconds = sum(s["seconds"] for s in samples)
    if (
        not required
        or len(set(required)) != len(config["samples"])
        or len(required) != len(set(required))
    ):
        return {"attempts": [], "winner": None, "status": "incomplete", "search_complete": False}

    seed = preferred or {}
    unfinished = []
    for encoder in sorted(encoders, key=lambda e: e != seed.get("encoder")):
        _, default, low, high, _ = SPECS[encoder]
        step = -1 if encoder.endswith("_videotoolbox") else 1
        use_seed = encoder == seed.get("encoder")
        for effort in sorted(config["efforts"], key=lambda e: use_seed and e != seed.get("effort")):
            if effort not in available_efforts(encoder) or expired():
                continue
            order = required.copy()
            q = config.get("seed_quality", default)
            if use_seed and effort == seed.get("effort"):
                q = seed["quality"]
            passing: int | None = None
            failing: int | None = None
            tried: set[int] = set()
            finished = False
            observations: dict[str, list[tuple[int, float]]] = {sid: [] for sid in required}
            for _ in range(7):
                if q in tried or not low <= q <= high or expired():
                    break
                tried.add(q)
                record: dict[str, Any] = {
                    "encoder": encoder,
                    "effort": effort,
                    "quality": q,
                    "scores": {},
                    "bytes": 0,
                    "encode_seconds": 0.0,
                    "status": "incomplete",
                }
                attempts.append(record)
                for sid in order:
                    if expired():
                        break
                    trial = measure(sid, encoder, effort, q)
                    if trial is None or trial.get("subsample") != 1:
                        break
                    score = trial.get("vmaf")
                    if score is None or type(score) not in (float, int) or not math.isfinite(score):
                        break
                    record["scores"][sid] = score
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
                    break
                # Start the next setting on the hardest observed tuning section.
                order.sort(key=lambda sid: record["scores"].get(sid, math.inf))
                if record["status"] == "below floor":
                    failing = q
                else:
                    # A byte-bound stop guides the next probe toward more compression.
                    # It does not supply a quality score or make this setting eligible.
                    passing = q
                if passing is not None and failing is not None:
                    if abs(passing - failing) <= 1:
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
            if not finished:
                unfinished.append({"encoder": encoder, "effort": effort})

    complete = bool(attempts) and not unfinished and not expired()
    return {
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
