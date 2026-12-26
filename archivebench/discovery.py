"""Search one explicit objective. Only full-precision tuning rows guide this search."""

from collections.abc import Callable
import math
from typing import Any

from .encoders import SPECS, available_efforts
from .formats import format_variants, retention
from .presets import resolve_settings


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
            k: settings[k] for k in ("container", "data_mode", "timecode_mode", "minimum_saving")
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
    if not required or len(set(required)) != len(config["samples"]) or len(required) != len(set(required)):
        return {"attempts": [], "winner": None, "status": "incomplete"}

    seed = preferred or {}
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
            for _ in range(7):
                if q in tried or not low <= q <= high or expired():
                    break
                tried.add(q)
                record: dict[str, Any] = {
                    "encoder": encoder, "effort": effort, "quality": q,
                    "scores": {}, "bytes": 0, "encode_seconds": 0.0,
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
                    if score is None or not math.isfinite(score):
                        break
                    record["scores"][sid] = score
                    record["bytes"] += trial["bytes"]
                    record["encode_seconds"] += trial["encode_seconds"]
                    if score < floor and not (goal == "check" and len(tried) == 1):
                        record["status"] = "below floor"
                        break
                    if (goal == "smallest" and comparable and winner
                            and record["bytes"] >= winner["bytes"] and sid != order[-1]):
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
                        rank = ("encode_seconds", "bytes") if goal == "fastest" else ("bytes", "encode_seconds")
                        if not winner or tuple(record[k] for k in rank) < tuple(winner[k] for k in rank):
                            winner = record
                        if goal == "check":
                            break

                if record["status"] == "incomplete":
                    break
                # Start the next setting on the hardest observed tuning section.
                order.sort(key=lambda sid: record["scores"].get(sid, math.inf))
                if record["status"] == "below floor":
                    failing = q
                elif record["status"] != "larger":
                    passing = q
                if passing is not None and failing is not None:
                    if abs(passing - failing) <= 1:
                        break
                    q = (passing + failing) // 2
                else:
                    direction = -step if failing is not None else step
                    q = min(high, max(low, q + direction * min(8, 2 ** (len(tried) - 1))))

    return {
        "attempts": attempts,
        "preferred_setting": preferred,
        "winner": winner,
        "status": "shortlisted" if winner else "incomplete"
        if expired() or any(a["status"] == "incomplete" for a in attempts) or not attempts
        else "no passing setting",
        "unmeasured_sections": sum(len(required) - len(a["scores"]) for a in attempts),
    }
