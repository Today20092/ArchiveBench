"""Read-only ownership comparison: keep originals, add a viewing copy, or replace originals after approval.

The input is one JSON file of the owner's own assumptions (docs/ownership-costs.md). Field names
carry the unit: `*_gib` is binary (2**30 bytes), `*_gb` is decimal (10**9 bytes, as disk makers and
cloud bills count), `*_mbps` is megabits per second. Money comes only from rates the file gives. A
missing rate or measurement is reported as unknown (null, with a reason in `unknown`), never as zero.
Nothing here reads footage, changes a file or approves a replacement.

`next_hour` adds this computer's recorded encode and verification times from `timing.py`: advice on
what one more hour of work like the most recent run would save, or unknown.
"""

import json
import math
from fractions import Fraction
from itertools import product
from pathlib import Path
from typing import Any

from .timing import MIN_RUNS, PARTS, estimate, history

GIB = 2**30
GB = 10**9
MEGABIT = 10**6
SECONDS_PER_HOUR = 3600
DEFAULT_HOURS_PER_MONTH = 730  # 8760 hours a year divided by 12
MAX_COMBINATIONS = 4096

COPIES = ("originals", "viewing", "backup")
PLANS = {
    "keep": ("originals", "backup"),
    "add": ("originals", "viewing", "backup"),
    "replace": ("viewing", "backup"),
}
TITLES = {
    "keep": "Keep originals",
    "add": "Add viewing copy",
    "replace": "Replace originals after approval",
}
BREAK_EVEN_PLANS = ("add", "replace")
BACKUP_KINDS = ("full", "derivative", "incomplete")
BASIS_KEYS = ("rate_date", "rate_source", "power_measurement", "concurrency", "uncertainty")
TOP_KEYS = {
    "months",
    "hours_per_month",
    "currency",
    "basis",
    "originals",
    "viewing",
    "backup",
    "encode_hours",
    "verify_hours",
    "operator_rate_per_hour",
    "electricity_price_per_kwh",
    "places",
    "restores",
    "footage_hours",
}
PLACE_COMMON = {"cloud", "watts", "write_mbps", "download_mbps"}
PLACE_LOCAL = {"free_gib", "disk_capacity_gb", "disk_price"}
PLACE_CLOUD = {
    "cloud_price_per_gb_month",
    "transfer_price_per_gb",
    "retrieval_price_per_gb",
    "monthly_upload_cap_gb",
}
PLACE_POSITIVE = {"disk_capacity_gb", "write_mbps", "download_mbps", "monthly_upload_cap_gb"}
MONEY_TOP = ("operator_rate_per_hour", "electricity_price_per_kwh")
MONEY_PLACE = (
    "disk_price",
    "cloud_price_per_gb_month",
    "transfer_price_per_gb",
    "retrieval_price_per_gb",
)
RESTORE_SOURCES = COPIES


# --- Reading and checking the assumptions -------------------------------------------------------


def load_assumptions(path: Path) -> dict[str, Any]:
    document = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
    if not isinstance(document, dict):
        raise ValueError("The assumptions file must hold one JSON object")
    validate(document)
    return document


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not allowed in an assumptions file")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_range(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == {"low", "high"}
        and all(_is_number(value[key]) for key in ("low", "high"))
    )


def _check_number(
    value: Any, where: str, *, minimum: float = 0, integer: bool = False, positive: bool = False
) -> None:
    """A number, or a {"low", "high"} range of numbers, as the ticket asks for ranges."""
    if _is_range(value):
        _check_number(value["low"], where, minimum=minimum, integer=integer, positive=positive)
        _check_number(value["high"], where, minimum=minimum, integer=integer, positive=positive)
        if value["low"] > value["high"]:
            raise ValueError(f"{where}: low is above high")
        return
    if not _is_number(value) or value < minimum or (positive and value <= 0):
        raise ValueError(f"{where} must be a finite number of at least {minimum}")
    if integer and value != int(value):
        raise ValueError(f"{where} must be a whole number")


def _only(value: dict[str, Any], allowed: set[str] | tuple[str, ...], where: str) -> None:
    extra = sorted(set(value) - set(allowed))
    if extra:
        raise ValueError(f"{where}: unknown key {extra[0]!r} (check the spelling)")


def validate(doc: dict[str, Any]) -> None:
    _only(doc, TOP_KEYS, "top level")
    for key in ("months", "originals", "viewing", "places"):
        if key not in doc:
            raise ValueError(f"{key} is required")
    _check_number(doc["months"], "months", minimum=1, integer=True)
    if "hours_per_month" in doc and not (
        _is_number(doc["hours_per_month"]) and 0 < doc["hours_per_month"] <= 744
    ):
        raise ValueError("hours_per_month must be a number above 0 and at most 744")

    places = doc["places"]
    if not isinstance(places, dict) or not places:
        raise ValueError("places must name at least one place")
    for name, place in places.items():
        where = f"places.{name}"
        if not isinstance(place, dict) or not isinstance(place.get("cloud"), bool):
            raise ValueError(f"{where}.cloud must be true or false")
        _only(place, PLACE_COMMON | (PLACE_CLOUD if place["cloud"] else PLACE_LOCAL), where)
        for key, value in place.items():
            if key != "cloud":
                _check_number(value, f"{where}.{key}", positive=key in PLACE_POSITIVE)

    for name in COPIES:
        if name not in doc:
            if name == "backup":
                continue
            raise ValueError(f"{name} is required")
        copy = doc[name]
        if not isinstance(copy, dict):
            raise ValueError(f"{name} must be an object with gib and place")
        _only(copy, {"gib", "place"} | ({"kind"} if name == "backup" else set()), name)
        _check_number(copy.get("gib"), f"{name}.gib")
        if not isinstance(copy.get("place"), str) or copy["place"] not in places:
            raise ValueError(f"{name}.place must name a place in places")
        if name == "backup" and copy.get("kind") not in BACKUP_KINDS:
            raise ValueError("backup.kind must be full, derivative or incomplete")

    basis = doc.get("basis", {})
    if not isinstance(basis, dict):
        raise ValueError("basis must be an object")
    _only(basis, BASIS_KEYS, "basis")
    if not all(isinstance(value, str) for value in basis.values()):
        raise ValueError("basis values must be text")

    if "footage_hours" in doc:
        _check_number(doc["footage_hours"], "footage_hours", positive=True)

    for key in ("encode_hours", "verify_hours", *MONEY_TOP):
        if key in doc:
            _check_number(doc[key], key)
    if "currency" in doc and (not isinstance(doc["currency"], str) or not doc["currency"]):
        raise ValueError("currency must be a non-empty text such as a three-letter code")
    money_given = any(key in doc for key in MONEY_TOP) or any(
        key in place for place in places.values() for key in MONEY_PLACE
    )
    if money_given and "currency" not in doc:
        raise ValueError("currency is required when a rate is given")

    if "restores" in doc:
        restores = doc["restores"]
        if not isinstance(restores, dict):
            raise ValueError("restores must be an object")
        _only(restores, {"per_year", "gib_each", "source"}, "restores")
        for key in ("per_year", "gib_each"):
            if key not in restores:
                raise ValueError(f"restores.{key} is required")
            _check_number(restores[key], f"restores.{key}")
        if restores.get("source") not in RESTORE_SOURCES:
            raise ValueError("restores.source must be originals, viewing or backup")


# --- Ranges: every combination of range ends is calculated, then the spread is reported ----------


def _corner_count(node: Any) -> int:
    if _is_range(node):
        return 2
    if isinstance(node, dict):
        return math.prod(_corner_count(value) for value in node.values())
    return 1


def _variants(node: Any) -> list[Any]:
    if _is_range(node):
        return [node["low"], node["high"]]
    if isinstance(node, dict):
        keys = list(node)
        return [dict(zip(keys, combo)) for combo in product(*(_variants(node[k]) for k in keys))]
    return [node]


# --- Exact arithmetic on the owner's numbers -----------------------------------------------------


def _q(value: Any) -> Fraction | None:
    """Exact value of a number from the file: 0.1 is one tenth, not a binary float."""
    return None if value is None else Fraction(repr(value))


def _exact(value: Any) -> Fraction:
    """A required number that validation already checked."""
    return Fraction(repr(value))


def _sum(*values: Fraction | None) -> Fraction | None:
    total = Fraction(0)
    for value in values:
        if value is None:
            return None
        total += value
    return total


def _times(a: Fraction | None, b: Fraction | None) -> Fraction | None:
    """Zero hours or a zero rate costs nothing, even when the other number is unknown."""
    if a == 0 or b == 0:
        return Fraction(0)
    if a is None or b is None:
        return None
    return a * b


def _hours_to_move(size: Fraction | None, mbps: Fraction | None) -> Fraction | None:
    """Hours to move `size` bytes at `mbps` megabits per second."""
    if size == 0:
        return Fraction(0)
    if size is None or mbps is None:
        return None
    return size * 8 / (mbps * MEGABIT) / SECONDS_PER_HOUR


def _disks(name: str, place: dict[str, Any], stored: Fraction, unknown: list[str]) -> tuple:
    """Discrete disks to buy beyond the free space. Cloud places and empty places need none."""
    if place["cloud"] or stored == 0:
        return Fraction(0), Fraction(0)
    free = _q(place.get("free_gib"))
    if free is None:
        unknown.append(f"{name}: free_gib not given")
        return None, None
    over = stored - free * GIB
    if over <= 0:
        return Fraction(0), Fraction(0)
    capacity = _q(place.get("disk_capacity_gb"))
    if capacity is None:
        unknown.append(f"{name}: disk_capacity_gb not given")
        return None, None
    disks = Fraction(math.ceil(over / (capacity * GB)))
    return disks, disks * capacity * GB


def _place_row(
    name: str,
    place: dict[str, Any],
    stored: Fraction,
    hours_per_month: Fraction,
    electricity: Fraction | None,
    unknown: list[str],
) -> tuple[dict[str, Any], dict[str, Fraction | None]]:
    """Bytes and money for one place. Each place is priced once, however many copies it holds."""
    disks, purchased = _disks(name, place, stored, unknown)
    purchase: Fraction | None
    if disks is None:
        purchase = None
    elif disks == 0:
        purchase = Fraction(0)
    elif _q(place.get("disk_price")) is None:
        unknown.append(f"{name}: disk_price not given")
        purchase = None
    else:
        purchase = disks * _q(place["disk_price"])

    storage: Fraction | None = Fraction(0)
    if place["cloud"] and stored:
        price = _q(place.get("cloud_price_per_gb_month"))
        if price is None:
            unknown.append(f"{name}: cloud_price_per_gb_month not given")
            storage = None
        else:
            storage = stored / GB * price

    energy: Fraction | None = Fraction(0)
    if stored:
        watts = _q(place.get("watts"))
        kwh = None if watts is None else watts * hours_per_month / 1000
        if kwh is None:
            unknown.append(f"{name}: watts not given (energy)")
            energy = None
        elif kwh and electricity is None:
            unknown.append("electricity_price_per_kwh not given")
            energy = None
        else:
            energy = _times(kwh, electricity)

    row: dict[str, Any] = {
        "stored_bytes": stored,
        "stored_gib": stored / GIB,
        "disks_to_buy": disks,
        "purchased_bytes": purchased,
    }
    if place["cloud"]:
        row["billed_gb"] = stored / GB
    money = {"purchase": purchase, "storage": storage, "energy": energy}
    return row, money


def _plan(
    name: str,
    doc: dict[str, Any],
    copies: dict[str, dict[str, Any]],
    months: Fraction,
    hours_per_month: Fraction,
    electricity: Fraction | None,
    operator: Fraction | None,
    work_hours: Fraction | None,
    restores: dict[str, Any] | None,
) -> dict[str, Any]:
    places = doc["places"]
    members = [copy for copy in PLANS[name] if copy in copies]
    unknown: list[str] = []

    stored = {place: Fraction(0) for place in places}
    for copy in members:
        stored[copies[copy]["place"]] += copies[copy]["bytes"]
    rows: dict[str, dict[str, Any]] = {}
    money_rows: list[dict[str, Any]] = []
    for place_name, place in places.items():
        row, money = _place_row(
            place_name, place, stored[place_name], hours_per_month, electricity, unknown
        )
        rows[place_name] = row
        money_rows.append(money)
    purchase = _sum(*(money["purchase"] for money in money_rows))
    storage = _sum(*(money["storage"] for money in money_rows))
    energy = _sum(*(money["energy"] for money in money_rows))

    builds = "viewing" in members
    work = work_hours if builds else Fraction(0)
    if builds and work_hours is None:
        unknown.append("encode_hours and verify_hours must both be given")
    if work != 0 and operator is None:
        unknown.append("operator_rate_per_hour not given")
    operator_money = _times(work, operator)

    transfer_hours: Fraction | None = Fraction(0)
    transfer_money: Fraction | None = Fraction(0)
    transferred = Fraction(0)
    result_bytes: dict[str, Any] = {}
    if builds:
        viewing = copies["viewing"]
        target = places[viewing["place"]]
        transferred = viewing["bytes"]
        transfer_hours = _hours_to_move(transferred, _q(target.get("write_mbps")))
        if transfer_hours is None:
            unknown.append(f"{viewing['place']}: write_mbps not given (transfer time)")
        if target["cloud"] and transferred:
            price = _q(target.get("transfer_price_per_gb"))
            if price is None:
                unknown.append(f"{viewing['place']}: transfer_price_per_gb not given")
                transfer_money = None
            else:
                transfer_money = transferred / GB * price
            cap = _q(target.get("monthly_upload_cap_gb"))
            result_bytes["transfer_months_under_monthly_cap"] = (
                "no cap given" if cap is None else transferred / GB / cap
            )

    restore_status = "not assumed: no restores given"
    restore_money: Fraction | None = Fraction(0)
    restore_hours: Fraction | None = Fraction(0)
    restored_per_month: Fraction | None = Fraction(0)
    if restores is not None:
        source = restores["source"]
        if source not in members:
            restore_status = f"unavailable: {source} is not kept in this plan"
            unknown.append(restore_status)
            restore_money = restore_hours = restored_per_month = None
        else:
            restore_status = "counted"
            source_place = places[copies[source]["place"]]
            restored_per_month = (
                _exact(restores["per_year"]) / 12 * _exact(restores["gib_each"]) * GIB
            )
            if source_place["cloud"] and restored_per_month:
                price = _q(source_place.get("retrieval_price_per_gb"))
                if price is None:
                    unknown.append(f"{copies[source]['place']}: retrieval_price_per_gb not given")
                    restore_money = None
                else:
                    restore_money = restored_per_month / GB * price
            restore_hours = _hours_to_move(
                restored_per_month, _q(source_place.get("download_mbps"))
            )
            if restore_hours is None:
                unknown.append(f"{copies[source]['place']}: download_mbps not given (restore time)")

    one_off = _sum(purchase, operator_money, transfer_money)
    monthly = _sum(storage, energy, restore_money)
    total = _sum(one_off, _times(months, monthly))

    notes = []
    full = any(copies[copy]["kind"] == "full" for copy in members)
    if not full:
        notes.append("no full copy of the originals is kept in this plan")
    if restores is None:
        notes.append("no restores given: restore cost is not counted")

    result_bytes.update(
        stored=sum(stored.values(), Fraction(0)),
        purchased=_sum(*(row["purchased_bytes"] for row in rows.values())),
        transferred=transferred,
        restored_over_horizon=_times(restored_per_month, months),
    )
    return {
        "copies": members,
        "full_originals_kept": full,
        "restore": restore_status,
        "places": rows,
        "bytes": result_bytes,
        "hours": {
            "work": work,
            "transfer": transfer_hours,
            "restore_over_horizon": _times(restore_hours, months),
        },
        "money": {
            "purchase": purchase,
            "operator": operator_money,
            "transfer": transfer_money,
            "one_off_total": one_off,
            "storage_per_month": storage,
            "energy_per_month": energy,
            "restore_per_month": restore_money,
            "per_month_total": monthly,
            "total_over_horizon": total,
        },
        "unknown": _union([unknown]),
        "notes": notes,
    }


def _break_even(plan: dict[str, Any], keep: dict[str, Any], months: int) -> tuple[str, int | None]:
    """First month in which the plan's cumulative money is no higher than keeping the originals."""
    upfront_plan, monthly_plan = plan["one_off_total"], plan["per_month_total"]
    upfront_keep, monthly_keep = keep["one_off_total"], keep["per_month_total"]
    if None in (upfront_plan, monthly_plan, upfront_keep, monthly_keep):
        return ("unknown", None)
    extra_now = upfront_plan - upfront_keep
    saving_per_month = monthly_keep - monthly_plan
    if saving_per_month - extra_now >= 0:
        return ("month", 1)
    if saving_per_month <= 0:
        return ("none", None)
    month = math.ceil(extra_now / saving_per_month)
    return ("month", month) if month <= months else ("none", None)


def _evaluate(doc: dict[str, Any]) -> dict[str, Any]:
    """One calculation for scalar inputs (no ranges left)."""
    months = _exact(doc["months"])
    hours_per_month = _exact(doc.get("hours_per_month", DEFAULT_HOURS_PER_MONTH))
    electricity = _q(doc.get("electricity_price_per_kwh"))
    operator = _q(doc.get("operator_rate_per_hour"))
    work_hours = _sum(_q(doc.get("encode_hours")), _q(doc.get("verify_hours")))
    copies: dict[str, dict[str, Any]] = {}
    for name in COPIES:
        if name in doc:
            kind = (
                doc["backup"]["kind"]
                if name == "backup"
                else ("full" if name == "originals" else "derivative")
            )
            copies[name] = {
                "bytes": _exact(doc[name]["gib"]) * GIB,
                "place": doc[name]["place"],
                "kind": kind,
            }
    restores = doc.get("restores")
    plans = {
        name: _plan(
            name, doc, copies, months, hours_per_month, electricity, operator, work_hours, restores
        )
        for name in PLANS
    }
    break_even = {
        name: _break_even(plans[name]["money"], plans["keep"]["money"], doc["months"])
        for name in BREAK_EVEN_PLANS
    }
    return {"plans": plans, "break_even": break_even}


# --- The next hour of encoding ------------------------------------------------------------------


def _recorded_rate(observations: list[dict]) -> tuple[list[Fraction] | None, int]:
    """Low and high hours of footage that one hour of work covers, from runs like the latest one."""
    latest = next((r for r in reversed(observations) if r.get("stage") == "encode"), None)
    facts = None if latest is None else {part: latest.get(part) for part in PARTS}
    stages = [
        estimate(observations, stage, facts, SECONDS_PER_HOUR)
        for stage in ("encode", "verification")
    ]
    runs = min(stage["runs"] for stage in stages)
    if any(stage["status"] != "predicted" for stage in stages):
        return None, runs
    seconds = [sum(stage[key] for stage in stages) for key in ("high_seconds", "low_seconds")]
    return [Fraction(SECONDS_PER_HOUR) / Fraction(value) for value in seconds], runs


def _next_hour(
    doc: dict[str, Any], results: list[dict[str, Any]], observations: list[dict]
) -> dict[str, Any]:
    """What one more hour of work would save by replacing originals instead of keeping them."""
    rate, runs = _recorded_rate(observations)
    reasons = []
    if rate is None:
        reasons.append(f"{runs} of {MIN_RUNS} comparable recorded runs on this computer")
    if "footage_hours" not in doc:
        reasons.append("footage_hours not given (length of the footage behind the sizes)")
    space: Any = None
    money: Any = None
    if rate is not None and "footage_hours" in doc:
        spaces, moneys = [], []
        for variant, result in zip(_variants(doc), results, strict=True):
            keep, replace = (result["plans"][name] for name in ("keep", "replace"))
            saved = keep["bytes"]["stored"] - replace["bytes"]["stored"]
            totals = [plan["money"]["total_over_horizon"] for plan in (keep, replace)]
            for speed in rate:
                share = speed / _exact(variant["footage_hours"])
                spaces.append(saved * share)
                moneys.append(None if None in totals else (totals[0] - totals[1]) * share)
        space, money = _merge(spaces), _merge(moneys)
        if money is None:
            reasons.append("money: a price is missing (see the unknown lines of the plans)")
    return {
        "status": "unknown" if space is None else "estimate",
        "footage_hours": None if rate is None else _merge(rate),
        "bytes_saved": space,
        "money_saved_over_horizon": money,
        "recorded_runs": runs,
        "reasons": reasons,
        "note": "Advice only: assumes the next footage is like this set and like the latest "
        "recorded run, and that you approve replacing its originals.",
    }


# --- Public calculation and output ---------------------------------------------------------------


def calculate(doc: dict[str, Any], observations: list[dict] | None = None) -> dict[str, Any]:
    validate(doc)
    if _corner_count(doc) > MAX_COMBINATIONS:
        raise ValueError(
            f"Too many range combinations (more than {MAX_COMBINATIONS}); narrow a range"
        )
    results = [_evaluate(variant) for variant in _variants(doc)]
    plans = _merge([result["plans"] for result in results])
    break_even = {}
    for name in BREAK_EVEN_PLANS:
        summary = _break_even_summary([result["break_even"][name] for result in results])
        if summary["status"] == "unknown":
            summary["reasons"] = _union([plans[name]["unknown"], plans["keep"]["unknown"]])
        break_even[name] = summary
    basis_in = doc.get("basis", {})
    return {
        "months": doc["months"],
        "currency": doc.get("currency"),
        "basis": {
            **{key: basis_in.get(key) for key in BASIS_KEYS},
            "hours_per_month": doc.get("hours_per_month", DEFAULT_HOURS_PER_MONTH),
        },
        "units": {
            "gib": "2**30 bytes",
            "gb": "10**9 bytes",
            "mbps": "megabits per second (10**6 bits)",
            "money": doc.get("currency", "no currency given"),
        },
        "plans": plans,
        "break_even_vs_keep": break_even,
        "next_hour": _next_hour(doc, results, history() if observations is None else observations),
        "combinations": len(results),
    }


def _break_even_summary(outcomes: list[tuple[str, int | None]]) -> dict[str, Any]:
    if any(kind == "unknown" for kind, _ in outcomes):
        return {"status": "unknown"}
    found: list[int] = []
    for kind, month in outcomes:
        if kind == "month" and month is not None:
            found.append(month)
    if not found:
        return {"status": "none under these inputs"}
    summary: dict[str, Any] = {"status": "month", "low": min(found), "high": max(found)}
    if len(found) < len(outcomes):
        summary["none_under_some_inputs"] = True
    return summary


def _union(lists: list[list[str]]) -> list[str]:
    out: list[str] = []
    for items in lists:
        for item in items:
            if item not in out:
                out.append(item)
    return out


def _plain(value: Fraction) -> int | float:
    return int(value) if value.denominator == 1 else float(value)


def _merge(values: list[Any]) -> Any:
    """Combine one value from each range combination: a single value or a {low, high} span."""
    first = values[0]
    if isinstance(first, dict):
        return {key: _merge([value[key] for value in values]) for key in first}
    if isinstance(first, list):
        return _union(values)
    if any(value is None for value in values):
        return None
    if isinstance(first, Fraction):
        low, high = min(values), max(values)
        return _plain(low) if low == high else {"low": _plain(low), "high": _plain(high)}
    return first


def _show(value: Any) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, dict):
        return f"{_show(value['low'])} to {_show(value['high'])}"
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return f"{value:,.2f}" if abs(value) >= 1 else f"{value:.4g}"
    return str(value)


def _break_text(summary: dict[str, Any]) -> str:
    if summary["status"] == "unknown":
        return "unknown (" + "; ".join(summary["reasons"]) + ")"
    if summary["status"] != "month":
        return summary["status"]
    text = f"month {summary['low']}"
    if summary["low"] != summary["high"]:
        text += f" to {summary['high']}"
    if summary.get("none_under_some_inputs"):
        text += "; none under some of the inputs"
    return text


def format_text(result: dict[str, Any]) -> str:
    basis = "; ".join(
        f"{key} {value if value is not None else 'not given'}"
        for key, value in result["basis"].items()
    )
    lines = [
        f"Ownership comparison over {_show(result['months'])} month(s); money in "
        f"{result['currency'] or 'no currency given'}; 'unknown' means not given, never zero.",
        "Basis: " + basis,
        "Replacing originals happens only after your approval. This command changes nothing.",
    ]
    for name, title in TITLES.items():
        plan = result["plans"][name]
        money = plan["money"]
        lines += [
            "",
            f"{title} [{', '.join(plan['copies']) or 'no copies'}]",
            f"  stored {_show(plan['bytes']['stored'])} bytes; "
            f"purchased {_show(plan['bytes']['purchased'])} bytes",
            f"  hours: work {_show(plan['hours']['work'])}, transfer {_show(plan['hours']['transfer'])}, "
            f"restores over horizon {_show(plan['hours']['restore_over_horizon'])}",
            f"  money: one-off {_show(money['one_off_total'])}, per month "
            f"{_show(money['per_month_total'])}, over horizon {_show(money['total_over_horizon'])}",
            f"  restores: {plan['restore']}",
        ]
        lines += [f"  note: {note}" for note in plan["notes"]]
        if plan["unknown"]:
            lines.append("  unknown: " + "; ".join(plan["unknown"]))
    lines.append("")
    for name in BREAK_EVEN_PLANS:
        lines.append(
            f"Break-even, {TITLES[name].lower()} against keeping: "
            f"{_break_text(result['break_even_vs_keep'][name])}"
        )
    ahead = result["next_hour"]
    text = (
        f"Next hour of encoding: saves {_show(ahead['bytes_saved'])} bytes and "
        f"{_show(ahead['money_saved_over_horizon'])} money over the horizon."
    )
    if ahead["reasons"]:
        text += " Unknown because: " + "; ".join(ahead["reasons"]) + "."
    lines += [text, ahead["note"]]
    return "\n".join(lines)
