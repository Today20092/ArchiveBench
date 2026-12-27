"""Replay saved results: would a client's earlier projects have ordered the settings well?

It asks `suggest.order` for each project with that project and everything later hidden, and looks
the answer up in the project's own saved measurements. It encodes nothing and changes nothing.
"""

from collections import Counter
from datetime import datetime, timezone
from statistics import fmean
from typing import Any

from . import core, suggest
from .discovery import validate_limits

Row = dict[str, Any]
# shortcut: a fixed bar for saying anything at all, not a statistical test.
MINIMUM_PROJECTS = 10
NOTES = [
    "Best measured there is not the true best: only the settings that project tested are known.",
    "A test is one setting. Without history, and after the suggestions, the settings are taken in "
    "random order, so `tests` is the expected number.",
    "`none` is that random order, not what `bench` does without history.",
    "Projects are ordered by import time, the only time the index has; records imported in the "
    "same second are no history for each other.",
    "Footage counts as the same when a source file, run or encode is shared. A trimmed or "
    "re-encoded copy is not recognised.",
    "This measures an order on saved results. It shows no speed-up.",
]


def _key(setting: Row) -> tuple:
    return tuple(setting[name] for name in suggest.SETTING)


def _projects(documents: list[Row]) -> list[list[Row]]:
    """Documents grouped by shared footage, the earliest project first."""
    numbers = suggest._projects(documents)
    groups: dict[int, list[Row]] = {}
    for document in documents:
        number = numbers[document["document"]][0]
        groups.setdefault(number, []).append(document)
    return sorted(groups.values(), key=_started)


def _started(project: list[Row]) -> datetime:
    return min(datetime.fromisoformat(document["imported_at"]) for document in project)


def _proven(project: list[Row]) -> bool:
    """Whether every section names its source file, so a shared one would have been seen."""
    sections = [d["facts"].get("sections", {}) for d in project]
    return all(found and all(s.get("source") for s in found.values()) for found in sections)


def _measure(rows: list[Row], goal: str) -> float | None:
    values: list[float] = []
    for row in rows:
        section, found = row["section"], row["values"]
        seconds, rate = section.get("seconds"), section.get("original_bits_per_second")
        used = found.get("bytes") if goal == "smallest" else found.get("encode_seconds")
        if not seconds or used is None or (goal == "smallest" and not rate):
            return None
        values.append(used * 8 / seconds / rate if goal == "smallest" else used / seconds)
    return fmean(values)


def _measured(trials: list[Row], goal: str, floor: float) -> tuple[Row, int, list, str | None]:
    """Whether each setting reached the floor, the partly measured ones and the best passing."""
    sections = {row["section"].get("identity") for row in trials}
    grouped: dict[tuple, list[Row]] = {}
    for row in {r["event"] or (r["document"], r["reference"]): r for r in trials}.values():
        grouped.setdefault(_key(row["setting"]), []).append(row)
    reached, partly = {}, 0
    for key, rows in grouped.items():
        if any(row["values"]["vmaf"] < floor for row in rows):
            reached[key] = False
        elif {row["section"].get("identity") for row in rows} == sections:
            reached[key] = True
        else:
            partly += 1
    measured = {key: _measure(grouped[key], goal) for key, met in reached.items() if met}
    passed = {key: value for key, value in measured.items() if value is not None}
    if not measured:
        return reached, partly, [], "no setting reached the floor on every section there"
    if len(passed) < len(measured):
        return reached, partly, [], "a passing setting lacks the goal's measurement"
    # Times from two machines or FFmpeg builds do not compare.
    identities = {(row["machine"], row["build"]) for row in trials}
    one_run = len({row["document"] for row in trials}) == 1
    if goal == "fastest" and not (
        len(identities) == 1
        and all(machine and (build or one_run) for machine, build in identities)
    ):
        return reached, partly, [], "encode times there come from several or unknown setups"
    least = min(passed.values())
    return reached, partly, [key for key, value in passed.items() if value == least], None


def _clip(trial: Row) -> Row:
    """What `suggest` would have read from this project's clip, as its run recorded it."""
    section = trial["section"]
    names = ("width", "height", "fps", "pixel_format", "codec", "source")
    return {
        **{name: section.get(name) for name in names},
        "bits_per_second": section.get("original_bits_per_second"),
        "rec709": trial["rec709_policy"] == core.REC709_POLICY,
    }


def _ask(history: list[list[Row]], first: Row, reached: Row, best: list, asked: Row) -> Row:
    documents = [document for project in history for document in project]
    ranked = suggest.order(
        documents,
        _clip(first),
        asked["goal"],
        asked["floor"],
        (first["machine"], first["build"]),
    )
    order = [_key(row["setting"]) for row in ranked]
    known = [key for key in order if key in reached]
    hit = next((place for place, key in enumerate(known, 1) if key in best), None)
    # The rest in random order: the expected place of the first of `len(best)` among them.
    tests = hit or len(known) + (len(reached) - len(known) + 1) / (len(best) + 1)
    ahead = order if hit is None else order[: order.index(known[hit - 1])]
    found = {
        "history_projects": len(history),
        "abstained": not ranked,
        "tests": tests,
        "unmeasured_suggestions_skipped": sum(key not in reached for key in ahead),
    }
    if ranked:
        met = reached.get(order[0])
        outcome = {True: "met the floor", False: "missed the floor", None: "not measured there"}
        found["first"] = {"setting": ranked[0]["setting"], "outcome": outcome[met]}
    return found


def _totals(replayed: list[Row], name: str) -> Row:
    found = [project["orders"] for project in replayed]
    used = [orders for orders in found if not orders[name]["abstained"]]
    change = [orders[name]["tests"] - orders["none"]["tests"] for orders in used]
    return {
        "projects_with_suggestions": len(used),
        "abstained": len(found) - len(used),
        "fewer_tests_than_none": sum(value < 0 for value in change),
        "as_many_tests_as_none": sum(value == 0 for value in change),
        "more_tests_than_none": sum(value > 0 for value in change),
        "first_suggestion": dict(Counter(orders[name]["first"]["outcome"] for orders in used)),
        "verdict": "cannot decide"
        if len(used) < MINIMUM_PROJECTS
        else "read the per-project results; no speed-up is claimed",
    }


def replay(scope: str, *, goal: str, floor: float = 93) -> Row:
    """For each saved project, the tests to its best measured setting under three histories."""
    if goal not in ("smallest", "fastest"):
        raise ValueError("Choose smallest or fastest")
    validate_limits(floor, None)
    asked = {"goal": goal, "floor": floor}
    projects = _projects(suggest._history(scope, datetime.now(timezone.utc)))
    rows = []
    for number, project in enumerate(projects, 1):
        trials = suggest._trials(project)
        row: Row = {
            "project": number,
            "documents": [document["document"] for document in project],
            "imported_at": _started(project).isoformat(),
            "failed_or_unfinished": sum(
                found["kind"] == "measured" and found["status"] != "measured"
                for document in project
                for found in document["observations"]
            ),
        }
        rows.append(row)
        if not _proven(project):
            row["cannot_replay"] = "footage not recorded, so it cannot be kept apart"
            continue
        if not trials:
            row["cannot_replay"] = "no full-precision tuning result of a completed run"
            continue
        reached, partly, best, reason = _measured(trials, goal, floor)
        row |= {"candidates": len(reached), "partly_measured": partly}
        if reason:
            row["cannot_replay"] = reason
            continue
        earlier = []
        for other in projects:
            seen = [
                d for d in other if datetime.fromisoformat(d["imported_at"]) < _started(project)
            ]
            if other is not project and seen and _proven(other):
                earlier.append(seen)
        none = {"history_projects": 0, "tests": (len(reached) + 1) / (len(best) + 1)}
        row |= {
            "best_measured_there": [dict(zip(suggest.SETTING, key)) for key in best],
            "orders": {
                "none": none,
                "one": _ask(earlier[-1:], trials[0], reached, best, asked),
                "all": _ask(earlier, trials[0], reached, best, asked),
            },
        }
    replayed = [row for row in rows if "orders" in row]
    return {
        "scope": scope,
        "goal": goal,
        "quality_floor": floor,
        "minimum_independent_projects": MINIMUM_PROJECTS,
        "counts": {
            "projects": len(rows),
            "replayed": len(replayed),
            "cannot_replay": dict(
                Counter(row["cannot_replay"] for row in rows if "cannot_replay" in row)
            ),
        },
        "orders": {name: _totals(replayed, name) for name in ("one", "all")},
        "notes": NOTES,
        "projects": rows,
    }
