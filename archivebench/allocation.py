"""Choose one option per group of footage so that everything fits in a number of free bytes.

Pure and read-only: whole bytes in, a proposal out. Nothing here saves a choice, encodes or deletes.
"""

from typing import Any

from .choices import KEEP, OPTIONS, SELECTABLE

GIB = 2**30
# Unknown files stay unchanged until the user picks them, so a budget never changes them.
FITTED = tuple(group for group in SELECTABLE if group != "unknown")


def _ineligible(option: dict[str, Any], floor: float | None) -> str | None:
    if option.get("excluded_because"):
        return option["excluded_because"]
    if option["bytes"] is None:
        return "Its size is unknown"
    if option["option"] == KEEP:
        return None
    scores = option.get("section_scores")
    if scores is not None and None in scores:
        return "A required section failed"
    if floor is not None:
        if not scores:
            return "No section scores show that it meets the floor"
        # Every section, never an average.
        if not min(scores) >= floor:
            return f"A required section is below {floor:g}"
    return None


def allocate(
    groups: dict[str, list[dict[str, Any]]],
    *,
    free_bytes: int,
    protected_bytes: int = 0,
    reserve_bytes: int = 0,
    working_bytes: int = 0,
    floor: float | None = None,
) -> dict[str, Any]:
    """The plan that fits with the fewest steps down, then the fewest bytes.

    `groups` lists each group's options best first: `{"option", "bytes"}` plus, when measured,
    `section_scores` (None for a failed section) or `excluded_because`. A step is one place down
    that list. It is an order, not a quality measurement.
    """
    for value in (free_bytes, protected_bytes, reserve_bytes, working_bytes):
        if type(value) is not int or value < 0:
            raise ValueError("Space must be given in whole bytes, zero or more")
    room = free_bytes - protected_bytes - reserve_bytes - working_bytes

    excluded = []
    eligible: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for name, options in groups.items():
        eligible[name] = []
        for level, option in enumerate(options):
            if reason := _ineligible(option, floor):
                excluded.append(
                    {
                        "group": name,
                        "option": option["option"],
                        "bytes": option["bytes"],
                        "reason": reason,
                    }
                )
            else:
                eligible[name].append((level, option))

    # For each total of steps, the plan with the fewest bytes.
    plans: dict[int, tuple[int, tuple[dict[str, Any], ...]]] = {0: (0, ())}
    for options in eligible.values():
        longer: dict[int, tuple[int, tuple[dict[str, Any], ...]]] = {}
        for steps, (size, picks) in plans.items():
            for level, option in options:
                total = size + option["bytes"]
                if steps + level not in longer or total < longer[steps + level][0]:
                    longer[steps + level] = total, (*picks, option)
        plans = longer

    fitting = [steps for steps, (size, _) in plans.items() if size <= room]
    best = min(fitting, default=None)
    smallest = min(plans.values(), key=lambda plan: plan[0], default=None)
    result = {
        "fits": best is not None,
        "free_bytes": free_bytes,
        "protected_bytes": protected_bytes,
        "reserve_bytes": reserve_bytes,
        "working_bytes": working_bytes,
        "room_bytes": room,
        "chosen": None,
        "plan_bytes": None,
        "spare_bytes": None,
        # None with no plan at all: some group has no option that could prove any size.
        "shortfall_bytes": None if smallest is None else max(0, smallest[0] - room),
        "smallest": None,
        "next": None,
        "excluded": excluded,
    }
    if best is None:
        if smallest:
            result["smallest"] = dict(zip(eligible, smallest[1], strict=True))
        return result
    size, picks = plans[best]
    result.update(
        chosen={name: pick["option"] for name, pick in zip(eligible, picks, strict=True)},
        plan_bytes=size,
        spare_bytes=room - size,
    )
    # The better plan that needs the least extra space.
    if better := [plan for steps, plan in plans.items() if steps < best]:
        bigger, after = min(better, key=lambda plan: plan[0])
        result["next"] = {
            "extra_bytes": bigger - room,
            "within_next_gib": bigger - room <= GIB,
            "changes": [
                {
                    "group": name,
                    "from": old["option"],
                    "to": new["option"],
                    "added_bytes": new["bytes"] - old["bytes"],
                }
                for name, old, new in zip(eligible, picks, after, strict=True)
                if old["option"] != new["option"]
            ],
        }
    return result


def fit_contents(
    rows: list[dict[str, Any]],
    found: dict[str, dict[str, dict[str, Any]]],
    presets: dict[str, Any],
    *,
    free_bytes: int,
    reserve_bytes: int,
) -> dict[str, Any]:
    """`allocate` for a `contents` preview: a destination that receives every file of the project."""
    counted = [row for row in rows if "same_data_as" not in row]
    groups, working = {}, 0
    for group in FITTED:
        files = [row for row in counted if row["group"] == group]
        if not files:
            continue
        options = [{"option": KEEP, "bytes": sum(row["bytes"] for row in files)}]
        # Best first: the order of `OPTIONS`.
        for name in (name for name in OPTIONS if name in presets):
            sizes, reasons, changed = [], [], 0
            for row in files:
                effect = found.get(row["path"], {}).get(name)
                if effect and not effect["kept_because"]:
                    sizes.append(effect["output_bytes"])
                    changed += 1
                    working = max(working, row["bytes"])
                else:
                    sizes.append(row["bytes"])
                    reasons.append(
                        effect["kept_because"]
                        if effect
                        else "The archive runner cannot encode these files"
                    )
            options.append(
                {
                    "option": name,
                    "bytes": None if None in sizes else sum(sizes),
                    "excluded_because": None if changed else f"It changes no file: {reasons[0]}",
                }
            )
        groups[group] = options
    protected = sum(row["bytes"] for row in counted if row["group"] not in groups)
    space = {"free_bytes": free_bytes, "protected_bytes": protected, "reserve_bytes": reserve_bytes}
    plan = allocate(groups, **space)
    # Keeping every original encodes nothing; any other plan needs the working space.
    if not plan["fits"] or set(plan["chosen"].values()) - {KEEP}:
        plan = allocate(groups, **space, working_bytes=working)
    return {
        **plan,
        "basis": "For a destination that receives every file; the archive job writes only the "
        "smaller copies. Smaller sizes are forecasts from the presets' own measurements and leave "
        "out container overhead, so the margin must cover it. Working space is the largest file "
        "that could be encoded. No quality floor was checked. Nothing is chosen, saved or deleted.",
    }


def fit_lines(fit: dict[str, Any], size, names: dict[str, str]) -> list[str]:
    """The proposal for a person; `size` formats bytes and `names` labels the groups."""
    lines = ["\nFit on the destination (a proposal; nothing is chosen or saved):"]
    if fit["fits"] is None:
        return [*lines, f"  Unknown: {fit['unknown_because']}"]
    lines.append(
        f"  Free {size(fit['free_bytes'])} - carried unchanged {size(fit['protected_bytes'])} - "
        f"margin {size(fit['reserve_bytes'])} - working space {size(fit['working_bytes'])} = "
        f"{size(fit['room_bytes'])} for the groups"
    )
    if fit["fits"]:
        lines.append(
            f"  Fits: {size(fit['plan_bytes'])} for the groups, {size(fit['spare_bytes'])} to spare"
        )
        lines += [
            f"    {names[group]}: {OPTIONS[option]}  (--group={group}={option})"
            for group, option in fit["chosen"].items()
        ]
        if more := fit["next"]:
            changes = "; ".join(
                f"{names[c['group']]} from '{OPTIONS[c['from']]}' to '{OPTIONS[c['to']]}'"
                for c in more["changes"]
            )
            lines.append(f"  Next: {size(more['extra_bytes'])} more would change {changes}")
    else:
        if fit["shortfall_bytes"] is None:
            lines.append("  No plan has a known size, so no fit is proven")
        else:
            lines.append(
                f"  Not enough space: {size(fit['shortfall_bytes'])} short, even with the "
                "smallest options. No file is left out. Free more space, choose another "
                "destination or measure a smaller preset."
            )
        lines += [
            f"    {names[group]}: smallest is {OPTIONS[pick['option']]}, {size(pick['bytes'])}"
            for group, pick in (fit["smallest"] or {}).items()
        ]
    lines += [
        f"  Not eligible: {names[item['group']]}, {OPTIONS[item['option']]}: {item['reason']}"
        for item in fit["excluded"]
    ]
    return [*lines, f"  {fit['basis']}"]
