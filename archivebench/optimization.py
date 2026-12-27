"""Read-only comparisons of matched, measured settings. Holdouts only gate validation."""

from collections import Counter
import json
import math
import os
from pathlib import Path
import re
import statistics
from typing import Any

from .encoders import EFFORTS

type Row = dict[str, Any]

_GIB = 2**30
_SETTING = ("variant", "encoder", "effort", "quality")
_FIELDS = (
    *_SETTING,
    "bytes",
    "encode_seconds",
    "sample_seconds",
    "vmaf",
    "evidence_status",
    "coverage",
    "expected",
    "validation_vmaf",
    "validation_coverage",
    "validation_expected",
    "timing_noise",
    "hours_per_source_hour",
    "gib_per_source_hour",
    "saving_pct",
    "extra_minutes_per_gib",
)

PRIORITIES = ("balanced", "quality", "time", "storage")


def _preferences_path(purpose: str) -> Path:
    from .calibration import PURPOSES

    if purpose not in PURPOSES:
        raise ValueError("Unknown optimization purpose")
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".config"))
    return base / "ArchiveBench" / f"optimization-{purpose}.json"


def _check_preferences(values: Row) -> None:
    if not isinstance(values, dict) or values.get("priority") not in PRIORITIES:
        raise ValueError("Choose balanced, quality, time or storage priority")
    bounds = {
        "quality_floor": 100,
        "tolerance": 100,
        "min_saving_pct": 100,
        "max_hours_per_hour": math.inf,
        "max_minutes_per_gib": math.inf,
    }
    if values.keys() != {*bounds, "priority"}:
        raise ValueError("Invalid optimization preferences")
    for key, maximum in bounds.items():
        value = values[key]
        if value is None and key != "tolerance":
            continue
        if (
            not _finite(value)
            or not 0 <= value <= maximum
            or (key in ("quality_floor", "max_hours_per_hour") and value == 0)
        ):
            raise ValueError(f"Invalid {key.replace('_', ' ')}")


def load_preferences(purpose: str) -> Row:
    path = _preferences_path(purpose)
    if not path.is_file():
        raise ValueError(f"No saved optimization preferences for {purpose}")
    values = json.loads(path.read_text(encoding="utf-8"))
    _check_preferences(values)
    return values


def save_preferences(purpose: str, values: Row) -> None:
    from .core import save

    _check_preferences(values)
    save(_preferences_path(purpose), values)


def _key(row: Row) -> tuple:
    return tuple(row[k] for k in _SETTING)


def _point(row: Row) -> Row:
    return {k: row[k] for k in _FIELDS if k in row}


def _name(row: Row) -> str:
    return f"{row['encoder']} {row['effort']} q{row['quality']}"


def _number(value: float, *, signed: bool = False) -> str:
    # Keep three significant digits for small differences without exponent notation.
    places = 2 - math.floor(math.log10(abs(value))) if 0 < abs(value) < 1 else 3
    prefix = "+" if signed and value > 0 else ""
    return f"{prefix}{value:.{places}f}".rstrip("0").rstrip(".")


def duration_text(seconds: float, *, signed: bool = False) -> str:
    if abs(seconds) >= 60:
        return f"{_number(seconds / 60, signed=signed)} min"
    return f"{_number(seconds, signed=signed)} s"


def size_text(size: float, *, signed: bool = False) -> str:
    for scale, unit in ((_GIB, "GiB"), (2**20, "MiB"), (2**10, "KiB")):
        if abs(size) >= scale:
            return f"{_number(size / scale, signed=signed)} {unit}"
    return f"{_number(size, signed=signed)} B"


def _finite(n: Any) -> bool:
    return type(n) in (int, float) and math.isfinite(n)


def _floor(config: Row, requested: float | None) -> float:
    from .validation import quality_targets

    required = config.get("quality_floor")
    if required is None and config.get("strategy") not in ("progressive", "fixed") and config:
        required = max(quality_targets(config))
    if required is None:
        required = config.get("target_vmaf")
    for n in (required, requested):
        if n is not None and not (_finite(n) and 0 < n <= 100):
            raise ValueError("Quality floor must be greater than 0 and at most 100")
    if required is None and requested is None and config.get("strategy") == "progressive":
        from .progressive import PACK_SLOTS

        return next(s["target_vmaf"] for s in PACK_SLOTS if s["id"] == "balanced")
    return max(required or 0, requested or 0)


def vmaf_backend(trial: Row) -> str | None:
    """Older cache hits omitted the scorer. Only CPU libvmaf ever ran with SSIM."""
    backend = trial.get("scoring_backend")
    ssim = trial.get("ssim")
    if backend is None and ssim is not None and _finite(ssim) and -1 <= ssim <= 1:
        return "libvmaf"
    return backend


def requested_setting(row: Row, config: Row) -> bool:
    """A pack always measures balanced anchors in addition to any requested efforts."""
    lanes = config.get("active_variant_ids")
    encoders = config.get("encoders")
    efforts = config.get("efforts")
    effort = row.get("effort", "balanced")
    return (
        (not lanes or row.get("variant") in lanes)
        and (not encoders or row.get("encoder") in encoders)
        and (not efforts or effort in efforts or (effort == "balanced" and not config.get("goal")))
    )


def matched_scoring(
    rows: list[Row], config: Row, *, status: str | None = None
) -> tuple[list[Row], str]:
    """Pick a common VMAF measurement protocol before applying any quality or holdout gate."""
    # The original target-tuning runner used a fixed cadence without recording it per trial.
    legacy_quick = config.get("mode") == "quick" and config.get("strategy") not in (
        "fixed",
        "progressive",
    )
    complete = [row for row in rows if row.get("complete", True)]
    if not complete:
        return [], ""
    groups: dict[tuple[int, str], list[Row]] = {}
    for row in complete:
        signature = None
        for trial in row.get("trials", [row]):
            step = trial.get("subsample", 2 if legacy_quick else 1)
            backend = vmaf_backend(trial)
            if (
                type(step) is not int
                or step < 1
                or backend not in (None, "libvmaf", "libvmaf_cuda")
            ):
                break
            current = (step, backend or "unrecorded")
            if signature and current != signature:
                break
            signature = current
        else:
            if signature:
                groups.setdefault(signature, []).append(row)
    if not groups:
        return [], "No complete setting has consistent VMAF scoring across tuning sections."
    # A previous encoder can have more scores than the entire current comparison.
    # Select a protocol using the requested settings, then show comparable history.
    counts = {key: len(group) for key, group in groups.items()}
    if len(groups) > 1 and config.get("strategy") == "progressive":
        counts = {
            key: count
            for key, group in groups.items()
            if (count := sum(requested_setting(r, config) for r in group))
        } or counts
    # One rescored anchor can otherwise displace the rest of an interrupted upgrade.
    # Once the fresh plan is frozen, a sparse group cannot supersede its full scores.
    partial = (
        config.get("strategy") == "progressive"
        and not config.get("validation_samples")
        and status in ("running", "interrupted", "budget_exhausted", "failed")
    )
    if partial:
        selected = min(counts, key=lambda key: (-counts[key], key[0], key[1]))
    else:
        selected = min(counts, key=lambda key: (key[0], -counts[key], key[1]))
    matched = groups[selected]
    step, backend = selected
    frequency = "every frame" if step == 1 else f"one frame every {step} frames"
    note = f"VMAF on {frequency}. Scoring backend {backend}."
    if partial and len(groups) > 1:
        note += " Upgrade incomplete. Using the largest matching group until rescoring finishes."
    if omitted := len(complete) - len(matched):
        noun = "setting" if omitted == 1 else "settings"
        note += f" Excluded {omitted} complete {noun} with different or inconsistent scoring."
    return matched, note


def _eligible(rows: list[Row], floor: float) -> list[Row]:
    from .progressive import _target_status

    counts = Counter(map(_key, rows))
    eligible = []
    for row in rows:
        if counts[_key(row)] != 1 or row["effort"] not in EFFORTS:
            continue
        if not row.get("complete", True) or not _finite(row.get("vmaf")) or row["vmaf"] < floor:
            continue
        if not all(_finite(row.get(k)) and row[k] > 0 for k in ("bytes", "encode_seconds")):
            continue
        status = _target_status(row, floor) if "evidence_status" in row else "measured"
        eligible.append({**row, "evidence_status": status})
    return sorted(eligible, key=_key)


def _source_rates(
    row: Row, samples: Row, aliases: dict[str, str]
) -> dict[str, tuple[float, float, float]]:
    """One observation per source, on the same complete tuning sections for each setting."""
    groups: dict[str, list[Row]] = {}
    for trial in row["trials"]:
        source = samples[trial["sample"]].get("source_id")
        if not isinstance(source, str) or not source:
            return {}
        groups.setdefault(aliases.get(source, source), []).append(trial)
    rates = {}
    for source, trials in groups.items():
        seconds = sum(samples[t["sample"]]["seconds"] for t in trials)
        rates[source] = (
            min(t["vmaf"] for t in trials),
            math.fsum(t["encode_seconds"] for t in trials) / seconds,
            sum(t["bytes"] for t in trials) * 3600 / (seconds * _GIB),
        )
    return rates


def _timing_noise(row: Row) -> Row:
    cvs = []
    count = 0
    for trial in row["trials"]:
        repeats = trial.get("timings")
        if (
            isinstance(repeats, list)
            and len(repeats) >= 2
            and all(_finite(n) and n > 0 for n in repeats)
        ):
            cvs.append(statistics.stdev(repeats) / statistics.fmean(repeats))
            count += len(repeats)
    return {
        "repeated_sections": len(cvs),
        "timings": count,
        "median_cv_pct": 100 * statistics.median(cvs) if cvs else None,
    }


def _paired(a: Row, b: Row) -> Row:
    """Invert a two-sided binomial sign test for a distribution-free median interval."""
    left, right = a["_sources"], b["_sources"]
    n = len(left)
    if not n or left.keys() != right.keys():
        return {"sources": 0, "reason": "Missing matching source identities."}
    if n < 6:
        return {
            "sources": n,
            "reason": "At least six independent sources are needed for 95% intervals.",
        }
    # Use the largest 1-based rank k with P(Binomial(n, 1/2) < k) <= 1/40.
    k = tail = 0
    while 40 * (tail + math.comb(n, k)) <= 2**n:
        tail += math.comb(n, k)
        k += 1
    out = {"sources": n, "reason": None}
    for i, metric in enumerate(("weakest_vmaf", "hours_per_source_hour", "gib_per_source_hour")):
        values = sorted(right[s][i] - left[s][i] for s in left)
        low, high = values[k - 1], values[-k]
        out[metric] = {
            "median": statistics.median(values),
            "ci95": [low, high],
            "inconclusive": low <= 0 <= high,
        }
    return out


def _minutes_per_gib(dt: float, db: float) -> float | None:
    return -dt * _GIB / (60 * db) if db < 0 else None


def _delta(a: Row, b: Row) -> Row:
    """Signed changes from a to b, with no rounding before ratios or gates."""
    dt = b["encode_seconds"] - a["encode_seconds"]
    db = b["bytes"] - a["bytes"]
    dv = b["vmaf"] - a["vmaf"]
    size_pct = 100 * db / a["bytes"]
    time_pct = 100 * dt / a["encode_seconds"]
    return {
        "delta_vmaf": dv,
        "delta_bytes": db,
        "delta_encode_seconds": dt,
        "delta_size_pct": size_pct,
        "delta_time_pct": time_pct,
        "vmaf_per_second": dv / dt if dt else None,
        "vmaf_per_gib": dv * _GIB / db if db else None,
        "vmaf_per_10pct_size": dv * 10 / size_pct if size_pct else None,
        "vmaf_per_10pct_time": dv * 10 / time_pct if time_pct else None,
        "minutes_per_gib_saved": _minutes_per_gib(dt, db),
        **({"uncertainty": _paired(a, b)} if "_sources" in a else {}),
    }


def _curve(rows: list[Row], cost: str, domain: str) -> Row:
    """Maximum positive distance above the normalized endpoint chord."""
    other = "bytes" if cost == "encode_seconds" else "encode_seconds"
    ordered = sorted(rows, key=lambda r: (r[cost], -r["vmaf"], r[other]))
    efficient: list[Row] = []
    for row in ordered:
        if not efficient or row["vmaf"] > efficient[-1]["vmaf"]:
            efficient.append(row)
    frontier = [_point(row) for row in efficient]
    label = "storage" if cost == "bytes" else "time"
    reason = "Fewer than three efficient settings."
    knee = None
    for i, point in enumerate(frontier):
        x, y = (
            (point[k] - frontier[0][k]) / (frontier[-1][k] - frontier[0][k])
            if len(frontier) > 1
            else 0.0
            for k in (cost, "vmaf")
        )
        point.update(normalized_cost=x, normalized_vmaf=y, chord_distance=(y - x) / math.sqrt(2))
        if i:
            point.update(_delta(efficient[i - 1], efficient[i]))
    if len(frontier) >= 3:
        peak = max(p["chord_distance"] for p in frontier)
        # Differences within 1% of the normalized chart are not a distinct bend.
        peaks = [i for i, p in enumerate(frontier) if peak - p["chord_distance"] <= 0.01]
        if peak <= 0.01:
            reason = "No clear diminishing returns above the straight line."
        elif len(peaks) != 1:
            reason = "Several possible bends are too close to distinguish."
        else:
            i = peaks[0]
            knee = frontier[i]
            nxt = frontier[i + 1]
            summary = (
                f"{domain} {label} bend at {_name(knee)} (VMAF {knee['vmaf']:.2f}). "
                f"The next setting, {_name(nxt)}, changes weakest VMAF by "
                f"{_number(nxt['delta_vmaf'], signed=True)}, sample size by "
                f"{_number(nxt['delta_size_pct'], signed=True)}% and sample encoding time by "
                f"{duration_text(nxt['delta_encode_seconds'], signed=True)}."
            )
    if not knee:
        summary = f"{domain} {label} curve has no clear bend. {reason}"
    return {
        "frontier": frontier,
        "knee": knee,
        "reason": None if knee else reason,
        "summary": summary,
    }


def _checked_curve(curve: Row) -> Row:
    """A partial holdout cannot establish a different bend or adjacent tradeoff."""
    if all(p["evidence_status"] == "validated" for p in curve["frontier"]):
        return curve
    reason = "Some points on the tuning curve lack passing fresh evidence."
    return {"frontier": [], "knee": None, "reason": reason, "summary": reason}


def storage_summary(
    rows: list[Row],
    config: Row | None = None,
    quality_floor: float | None = None,
    *,
    status: str | None = None,
) -> Row:
    """Compact compatibility view for the Preset Pack and scoring callers."""
    config = config or {}
    floor = _floor(config, quality_floor)
    if len({r.get("variant") for r in rows}) > 1:
        return {
            "frontier": [],
            "knee": None,
            "reason": "Mixed formats.",
            "summary": "Compare each format separately to find a storage bend.",
        }
    matched, note = matched_scoring(rows, config, status=status)
    eligible = _eligible([{"variant": "legacy", "effort": "balanced", **r} for r in matched], floor)
    domain = "Measured tuning"
    if floor:
        domain += f" (floor {floor:g} VMAF)"
    curve = _curve(eligible, "bytes", domain)
    if any(r["evidence_status"] not in ("measured", "measured starting point") for r in eligible):
        curve = _checked_curve(curve)
    if note:
        curve["summary"] += f" {note}"
    return curve


def nondominated(rows: list[Row]) -> list[Row]:
    """Compare single-scene trials or same-coverage aggregates, retaining exact ties."""
    return [
        row
        for row in rows
        if not any(
            other["variant"] == row["variant"]
            and other.get("sample") == row.get("sample")
            and other.get("subsample", 1) == row.get("subsample", 1)
            and vmaf_backend(other) == vmaf_backend(row)
            and other["bytes"] <= row["bytes"]
            and other["encode_seconds"] <= row["encode_seconds"]
            and other["vmaf"] >= row["vmaf"]
            and any(other[k] != row[k] for k in ("bytes", "encode_seconds", "vmaf"))
            for other in rows
        )
    ]


def _fastest(row: Row) -> tuple:
    return row["encode_seconds"], row["bytes"], -row["vmaf"]


def _smallest(row: Row) -> tuple:
    return row["bytes"], row["encode_seconds"], -row["vmaf"]


def _rank(options: list[Row], priority: str) -> list[Row]:
    if priority == "time":
        return sorted(options, key=_fastest)
    if priority == "storage":
        return sorted(options, key=_smallest)
    if priority == "quality":
        return sorted(options, key=lambda r: (-r["vmaf"], _smallest(r)))
    # Equal weight to the fraction of each available range sacrificed.
    ideal = {
        "vmaf": max(r["vmaf"] for r in options),
        "bytes": min(r["bytes"] for r in options),
        "encode_seconds": min(r["encode_seconds"] for r in options),
    }
    spans = {k: max(abs(r[k] - v) for r in options) for k, v in ideal.items()}

    def regret(row: Row) -> tuple:
        loss = sum(abs(row[k] - v) / spans[k] for k, v in ideal.items() if spans[k])
        return loss, -row["vmaf"], _smallest(row)

    return sorted(options, key=regret)


def _choices(picks: Row, priority: str, reason: str, *, validated: bool) -> Row:
    """Gate the frozen tuning picks without ever promoting a different setting."""
    choices = {}
    withheld: dict[str, list[str]] = {}
    for key, row in picks.items():
        if row:
            status = row["evidence_status"]
            if status in ("failed", "incomplete") or (validated and status != "validated"):
                withheld.setdefault(status, []).append(key)
                row = None
        choices[key] = _point(row) if row else None
    if picks["personal"]:
        reason = " ".join(
            f"Withheld {', '.join(names)} ({status})." for status, names in withheld.items()
        )
    if not choices["personal"]:
        if choices["alternative"]:
            reason += " The alternative needs a personal choice for comparison."
        return {
            **choices,
            "alternative": None,
            "reason": reason,
            "summary": f"No winner for {priority} priority. {reason}",
        }
    pick = picks["personal"]
    summary = (
        f"{priority.capitalize()} priority gives {_name(pick)} "
        f"({pick['evidence_status']}, weakest VMAF {pick['vmaf']:.3f}, "
        f"{duration_text(pick['encode_seconds'])} and {size_text(pick['bytes'])} on tuning samples)."
    )
    if choices["alternative"]:
        second = picks["alternative"]
        alternative = choices["alternative"]
        alternative.update(_delta(pick, second))
        summary += (
            f" Next is {_name(second)} ({second['evidence_status']}) at "
            f"{_number(alternative['delta_vmaf'], signed=True)} VMAF, "
            f"{duration_text(alternative['delta_encode_seconds'], signed=True)} and "
            f"{size_text(alternative['delta_bytes'], signed=True)}."
        )
    elif not picks["alternative"]:
        summary += " No other eligible setting is within tolerance of the best VMAF."
    return {**choices, "reason": reason or None, "summary": f"{summary} {reason}".rstrip()}


def _domains(rows: list[Row], preferences: Row, reason: str) -> Row:
    hours, saving, cap = (
        preferences[k] for k in ("max_hours_per_hour", "min_saving_pct", "max_minutes_per_gib")
    )
    if rows and hours is not None:
        rows = [r for r in rows if r["hours_per_source_hour"] <= hours]
        reason = "No setting meets the encoding time limit."
    if rows and saving is not None:
        reason = (
            "Missing original video rates for the savings check."
            if rows[0]["saving_pct"] is None
            else "No setting meets the minimum video savings."
        )
        rows = [r for r in rows if r["saving_pct"] is not None and r["saving_pct"] >= saving]
    baseline = min(rows, key=_fastest, default=None)
    affordable = []
    if baseline:
        for row in rows:
            extra = row["encode_seconds"] - baseline["encode_seconds"]
            rate = _minutes_per_gib(extra, row["bytes"] - baseline["bytes"])
            if cap is None or not extra or (rate is not None and rate <= cap):
                affordable.append({**row, "extra_minutes_per_gib": rate})
    options = nondominated(affordable)
    best = max((r["vmaf"] for r in options), default=None)
    near = [r for r in options if best is not None and r["vmaf"] >= best - preferences["tolerance"]]
    priority = preferences["priority"]
    ranked = _rank(near, priority) if near else []
    picks = {
        "personal": ranked[0] if ranked else None,
        "fastest": min(near, key=_fastest, default=None),
        "smallest": min(near, key=_smallest, default=None),
        "alternative": ranked[1] if len(ranked) > 1 else None,
    }
    references = {"best_vmaf": best, "baseline": _point(baseline) if baseline else None}
    points = [_point(r) for r in options]
    time = _curve(options, "encode_seconds", "Tuning only")
    storage = _curve(options, "bytes", "Tuning only")
    return {
        "exploration": {
            "options": points,
            "time": time,
            "storage": storage,
            "choices": {**references, **_choices(picks, priority, reason, validated=False)},
        },
        "validated": {
            "options": [p for p in points if p["evidence_status"] == "validated"],
            "time": _checked_curve(time),
            "storage": _checked_curve(storage),
            "choices": {**references, **_choices(picks, priority, reason, validated=True)},
        },
    }


def _payback_change(first: Row, winner: Row) -> Row | None:
    """How consistent was the observed speed gain, and what did it cost in video bytes?"""
    if _key(first) == _key(winner):
        return None
    baseline = {t["sample"]: t["encode_seconds"] for t in first["trials"]}
    faster = sum(t["encode_seconds"] < baseline[t["sample"]] for t in winner["trials"])
    size_pct = 100 * (winner["bytes"] - first["bytes"]) / first["bytes"]
    summary = (
        f"The winner was faster in {faster} of {len(baseline)} tuning sections. "
        f"Video size changed by {_number(size_pct, signed=True)}%. "
    )
    # Savings are baseline minus winner. Give each independent source equal weight
    # here, separately from the duration-weighted project estimate.
    paired = _paired(winner, first)
    sources = paired["sources"]
    saving = paired.get("hours_per_source_hour")
    if saving:
        low, high = saving["ci95"]
        summary += (
            f"Median saving across {sources} sources was {_number(saving['median'] * 60)} "
            f"min per source hour (95% interval {_number(low * 60)} to {_number(high * 60)} min)."
        )
        if saving["inconclusive"]:
            summary += " The interval includes zero, so the speed difference is inconclusive."
    else:
        if sources:
            count = "one source" if sources == 1 else f"{sources} sources"
            summary += f"These sections cover {count}. "
        summary += paired["reason"]
    return {
        "faster_sections": faster,
        "sections": len(baseline),
        "size_change_pct": size_pct,
        "gib_change_per_hour": winner["gib_per_source_hour"] - first["gib_per_source_hour"],
        "sources": sources,
        "hours_saved_per_source_hour": saving,
        "summary": summary,
    }


def _search_payback(result: Row, candidates: list[Row], selected: Row | None) -> Row | None:
    """Compare a fresh-checked Fastest choice with the first complete tuning pass."""
    decision = result.get("discovery", {})
    if not selected or result.get("status") != "completed" or not decision.get("frozen"):
        return None
    timing = result.get("session_timing", {})
    # A replay can have an almost free search but historical encode durations.
    if timing.get("trial_counts") != {"miss": len(result.get("trials", []))}:
        return None
    start = timing.get("first_provisional_seconds")
    end = timing.get("search_finished_seconds")
    pack = timing.get("pack_seconds")
    fresh = timing.get("validation_seconds")
    if not all(_finite(t) and t >= 0 for t in (start, pack, fresh)):
        return None
    includes_pack = "search_finished_seconds" not in timing
    if includes_pack:
        end = pack - fresh
    if not _finite(end) or not 0 < start <= end <= pack - fresh:
        return None

    def measured(attempt: Row) -> Row | None:
        for row in candidates:
            if not all(row[k] == attempt.get(k) for k in ("encoder", "effort", "quality")):
                continue
            if (
                row["evidence_status"] not in ("provisional", "validated")
                or any(t.get("subsample", 1) != 1 for t in row["trials"])
                or attempt.get("scores") != {t["sample"]: t["vmaf"] for t in row["trials"]}
                or attempt.get("bytes") != row["bytes"]
                or not _finite(attempt.get("encode_seconds"))
                or not math.isclose(attempt["encode_seconds"], row["encode_seconds"])
            ):
                return None
            return row
        return None

    passed = [a for a in decision.get("attempts", []) if a.get("status") == "passed tuning"]
    winner = decision["winner"]
    if not passed or winner not in passed:
        return None
    first, final = measured(passed[0]), measured(winner)
    if not first or not final or _key(final) != _key(selected):
        return None
    limit = result["config"].get("max_gib_hour")
    if limit is not None and first["bytes"] * 3600 / first["sample_seconds"] / _GIB > limit:
        return None
    margin = (first["encode_seconds"] - final["encode_seconds"]) / first["sample_seconds"]
    if margin < 0 or not math.isfinite(margin * 3600):
        return None
    cost = end - start
    break_even = cost / margin if margin else None
    if break_even is not None and not math.isfinite(break_even):
        return None
    return {
        "first": _point(first),
        "winner": _point(final),
        "extra_search_seconds": cost,
        "includes_pack": includes_pack,
        "seconds_saved_per_hour": 3600 * margin,
        "break_even_source_seconds": break_even,
        "change": _payback_change(first, final),
    }


def analyze(
    result: Row,
    *,
    quality_floor: float | None = None,
    tolerance: float = 0.5,
    priority: str = "balanced",
    max_hours_per_hour: float | None = None,
    min_saving_pct: float | None = None,
    max_minutes_per_gib: float | None = None,
) -> Row:
    """Rebuild both domains from canonical trials, never a saved pack or recommendation."""
    from .core import source_aliases
    from .progressive import aggregate_configs, saved_floor

    preferences = {
        "quality_floor": quality_floor,
        "tolerance": tolerance,
        "priority": priority,
        "max_hours_per_hour": max_hours_per_hour,
        "min_saving_pct": min_saving_pct,
        "max_minutes_per_gib": max_minutes_per_gib,
    }
    _check_preferences(preferences)
    config = result.get("config", {})
    if quality_floor is None and config.get("strategy") == "progressive":
        quality_floor = saved_floor(result)
    floor = _floor(config, quality_floor)
    frozen = bool(config.get("goal"))
    size_limit = config.get("max_gib_hour")
    if size_limit is not None and not (_finite(size_limit) and size_limit > 0):
        raise ValueError("Invalid run GiB per source hour limit")
    winner = result.get("discovery", {}).get("winner")
    aliases = result.get("source_aliases") or source_aliases(result.get("source_fingerprints", {}))
    samples = {
        s["id"]: s for s in result.get("samples", []) if s.get("stage", "tuning") == "tuning"
    }
    original = None
    if samples and all(
        _finite(s.get("original_bps")) and s["original_bps"] > 0 and _finite(s.get("seconds"))
        for s in samples.values()
    ):
        original = sum(s["original_bps"] * s["seconds"] / 8 for s in samples.values())
    groups: dict[str, list[Row]] = {v["id"]: [] for v in config.get("variants", [])}
    for row in aggregate_configs(result):
        groups.setdefault(row["variant"], []).append(row)
    if not groups:
        groups["legacy"] = []
    variants = {}
    scoring_notes = {}
    payback = None
    for variant, rows in groups.items():
        if not isinstance(variant, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", variant):
            raise ValueError("Invalid format id")
        matched, scoring_notes[variant] = matched_scoring(rows, config, status=result.get("status"))
        candidates = _eligible(matched, floor)
        eligible = candidates
        reason = "No complete tuning measurements meet the quality floor."
        if frozen:
            reason = "The frozen setting is missing, incomplete or below the quality floor."
            eligible = [
                r
                for r in candidates
                if winner
                and variant == winner.get("variant", variant)
                and all(r[k] == winner.get(k) for k in ("encoder", "effort", "quality"))
            ]
        for row in candidates:
            row["_sources"] = _source_rates(row, samples, aliases)
            row["timing_noise"] = _timing_noise(row)
            row["hours_per_source_hour"] = row["encode_seconds_per_second"]
            row["gib_per_source_hour"] = row["bytes"] * 3600 / row["sample_seconds"] / _GIB
            row["saving_pct"] = 100 * (original - row["bytes"]) / original if original else None
        if size_limit is not None and eligible:
            eligible = [r for r in eligible if r["gib_per_source_hour"] <= size_limit]
            reason = "No setting meets the run's GiB per source hour limit."
        variants[variant] = _domains(eligible, preferences, reason)
        if config.get("goal") == "fastest" and len(groups) == 1:
            selected = variants[variant]["validated"]["choices"]["personal"]
            payback = _search_payback(result, candidates, selected)
    return {
        "quality_floor": floor,
        "max_gib_hour": size_limit,
        "preferences": preferences,
        "basis": (
            "Measured tuning samples only. Savings use duration-weighted original video rates. "
            "The fastest setting meeting the other limits is the tuning baseline. Slower settings "
            "must save space against it when extra minutes per GiB are capped. All choices stay "
            "within tolerance of the best tuning VMAF after these limits. "
            "The baseline and best VMAF remain references even without fresh evidence. "
            "Fresh checks can withhold a choice but never replace it. Balanced priority "
            "weights the observed quality, time and size ranges equally."
        ),
        "frozen": frozen,
        "variants": variants,
        "scoring_notes": scoring_notes,
        "search_payback": payback,
        "uncertainty": {
            "method": "Paired median change across sources, exact two-sided sign intervals (at least 95%).",
            "units": "Weakest tuning VMAF within each source, encoding hours and video GiB per source hour.",
            "limits": "Assumes independent representative sources. Pointwise only. No inference about a global minimum, future footage or model predictions.",
            "timing_noise": "Median within-section coefficient of variation (%) across sections with repeated encodes. Repeats never increase the source count.",
        },
    }


def _minutes(seconds: float) -> str:
    if 0 < seconds < 0.6:
        return "under 0.01"
    return f"{seconds / 60:.2f}".rstrip("0").rstrip(".")


def describe(analysis: Row) -> str:
    lines = [analysis["basis"], f"Minimum VMAF {analysis['quality_floor']:g}."]
    if analysis["max_gib_hour"] is not None:
        lines.append(f"Run limit {analysis['max_gib_hour']:g} GiB per source hour.")
    if analysis["frozen"]:
        lines.append("Only the frozen selection can qualify.")
    if payoff := analysis.get("search_payback"):
        first, final = payoff["first"], payoff["winner"]
        inclusion = " including pack assembly" if payoff["includes_pack"] else ""
        lines.append(
            f"After the first tuning pass ({_name(first)}, VMAF {first['vmaf']:.3f}), "
            f"extra testing took {_minutes(payoff['extra_search_seconds'])} min{inclusion}, "
            f"excluding fresh checks. The validated choice was {_name(final)} "
            f"(tuning VMAF {final['vmaf']:.3f})."
        )
        if payoff["break_even_source_seconds"] is None:
            lines.append("No measured encoding time gain over the first tuning pass.")
        else:
            lines.append(
                f"Projected saving on similar footage is {_minutes(payoff['seconds_saved_per_hour'])} "
                f"min per source hour. Break-even at {_minutes(payoff['break_even_source_seconds'])} "
                "min of footage. The baseline is tuning only. One timing can be noisy."
            )
        if change := payoff.get("change"):
            lines.append(change["summary"])
    for variant, domains in analysis["variants"].items():
        if note := analysis.get("scoring_notes", {}).get(variant):
            lines.append(f"{variant} · {note}")
        for key, title in (("exploration", "Exploration only"), ("validated", "Validated")):
            domain = domains[key]
            choices = domain["choices"]
            lines.extend([f"{variant} / {title}", choices["summary"]])
            if domain["options"]:
                lines.extend(domain[axis]["summary"] for axis in ("time", "storage"))
            available = [
                f"{role} is {_name(point)} ({point['evidence_status']})"
                for role in ("fastest", "smallest")
                if (point := choices[role])
            ]
            if available:
                lines.append(
                    f"Within {analysis['preferences']['tolerance']:g} VMAF of {choices['best_vmaf']:g}, "
                    + " and ".join(available)
                    + "."
                )
            if other := choices["alternative"]:
                paired = other["uncertainty"]
                if paired["reason"]:
                    lines.append(paired["reason"])
                else:
                    change = paired["weakest_vmaf"]
                    low, high = change["ci95"]
                    lines.append(
                        f"Median weakest VMAF change across {paired['sources']} sources "
                        f"{_number(change['median'], signed=True)} (95% interval "
                        f"{_number(low, signed=True)} to {_number(high, signed=True)})."
                        + (" Inconclusive." if change["inconclusive"] else "")
                    )
    return "\n".join(lines)
