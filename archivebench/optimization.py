"""Read-only comparisons of matched, measured settings. Holdouts only gate validation."""

from collections import Counter
import math
import re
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
)


def _key(row: Row) -> tuple:
    return tuple(row[k] for k in _SETTING)


def _point(row: Row) -> Row:
    return {k: row[k] for k in _FIELDS if k in row}


def _name(row: Row) -> str:
    return f"{row['encoder']} {row['effort']} q{row['quality']}"


def _finite(n: Any) -> bool:
    return type(n) in (int, float) and math.isfinite(n)


def _floor(config: Row, requested: float | None) -> float:
    required = config.get("quality_floor") or config.get("target_vmaf")
    if required is None and config.get("strategy") != "progressive" and config.get("target_vmafs"):
        required = max(config["target_vmafs"])
    for n in (required, requested):
        if n is not None and not (_finite(n) and 0 < n <= 100):
            raise ValueError("Quality floor must be greater than 0 and at most 100")
    if required is None and requested is None and config.get("strategy") == "progressive":
        from .progressive import PACK_SLOTS

        return next(s["target_vmaf"] for s in PACK_SLOTS if s["id"] == "balanced")
    return max(required or 0, requested or 0)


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
        "minutes_per_gib_saved": -dt * _GIB / (60 * db) if db < 0 else None,
    }


def _curve(rows: list[Row], cost: str, domain: str) -> Row:
    """Maximum positive distance above the normalized endpoint chord."""
    other = "bytes" if cost == "encode_seconds" else "encode_seconds"
    ordered = sorted(rows, key=lambda r: (r[cost], -r["vmaf"], r[other]))
    frontier: list[Row] = []
    for row in ordered:
        if not frontier or row["vmaf"] > frontier[-1]["vmaf"]:
            frontier.append(_point(row))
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
            point.update(_delta(frontier[i - 1], point))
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
                f"The next setting, {_name(nxt)}, changes weakest VMAF by {nxt['delta_vmaf']:+.3g}, "
                f"sample size by {nxt['delta_size_pct']:+.3g}% and sample encoding time by "
                f"{nxt['delta_encode_seconds']:+.3g} s."
            )
    if not knee:
        summary = f"{domain} {label} curve has no clear bend. {reason}"
    return {
        "frontier": frontier,
        "knee": knee,
        "reason": None if knee else reason,
        "summary": summary,
    }


def storage_summary(
    rows: list[Row], config: Row | None = None, quality_floor: float | None = None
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
    eligible = _eligible([{"variant": "legacy", "effort": "balanced", **r} for r in rows], floor)
    validated = [r for r in eligible if r["evidence_status"] == "validated"]
    measured = [
        r for r in eligible if r["evidence_status"] in ("measured", "measured starting point")
    ]
    domain = "Validated" if validated else "Measured tuning"
    if floor:
        domain += f" (floor {floor:g} VMAF)"
    return _curve(validated or measured, "bytes", domain)


def nondominated(rows: list[Row]) -> list[Row]:
    """Compare single-scene trials or same-coverage aggregates, retaining exact ties."""
    return [
        row
        for row in rows
        if not any(
            other["variant"] == row["variant"]
            and other.get("sample") == row.get("sample")
            and other["bytes"] <= row["bytes"]
            and other["encode_seconds"] <= row["encode_seconds"]
            and other["vmaf"] >= row["vmaf"]
            and any(other[k] != row[k] for k in ("bytes", "encode_seconds", "vmaf"))
            for other in rows
        )
    ]


def _domain(rows: list[Row], label: str) -> Row:
    options = nondominated(rows)
    return {
        "options": [_point(r) for r in options],
        "time": _curve(options, "encode_seconds", label),
        "storage": _curve(options, "bytes", label),
    }


def analyze(result: Row, *, quality_floor: float | None = None) -> Row:
    """Rebuild both domains from canonical trials, never a saved pack or recommendation."""
    from .progressive import aggregate_configs

    config = result.get("config", {})
    floor = _floor(config, quality_floor)
    frozen = bool(config.get("goal"))
    winner = result.get("discovery", {}).get("winner")
    groups: dict[str, list[Row]] = {v["id"]: [] for v in config.get("variants", [])}
    for row in aggregate_configs(result):
        groups.setdefault(row["variant"], []).append(row)
    variants = {}
    for variant, rows in groups.items():
        if not isinstance(variant, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", variant):
            raise ValueError("Invalid format id")
        eligible = _eligible(rows, floor)
        validated = [
            r
            for r in eligible
            if r["evidence_status"] == "validated"
            and (
                not frozen
                or (winner and all(r[k] == winner.get(k) for k in ("encoder", "effort", "quality")))
            )
        ]
        variants[variant] = {
            "exploration": _domain(eligible, "Tuning only"),
            "validated": _domain(validated, "Validated"),
        }
    return {"quality_floor": floor, "frozen": frozen, "variants": variants}
