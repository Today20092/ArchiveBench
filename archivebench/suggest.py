"""Order one client's past settings for one clip and one goal, as a list to test afresh.

It extends the rule of `progressive.prior_suggestion` (reach the floor, then the goal's measure)
to the evidence index. It reads only: it qualifies nothing, lowers no floor and starts no run.
"""

import json
import shlex
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from statistics import fmean
from typing import Any

from . import core, evidence, programs
from .archive import DetailedError
from .discovery import validate_limits
from .formats import PIXEL_FORMATS
from .hardware import inventory, probe_encode
from .presets import resolve_settings
from .progressive import fast_source_fingerprint

Row = dict[str, Any]
SETTING = ("encoder", "effort", "quality", "pixel_format", "resolution")


def clip_facts(clip: Path, ffprobe: str) -> Row:
    info = core.probe(clip, ffprobe)
    video = core.primary(info)
    rate = Fraction(video.get("avg_frame_rate", "0/1"))
    return {
        "width": video.get("width"),
        "height": video.get("height"),
        "fps": str(rate) if rate else None,
        "pixel_format": video.get("pix_fmt"),
        "codec": video.get("codec_name"),
        "bits_per_second": float(video.get("bit_rate", 0)) or None,
        "rec709": core.declares_rec709(video),
        "source": f"archivebench-fast-v1:{fast_source_fingerprint(clip)}",
    }


def current_identity(ffmpeg: str, ffprobe: str) -> tuple[str | None, str | None]:
    """This machine and tool build, as runs record them; None where they cannot be read."""
    try:
        machine = core.machine(inventory(ffmpeg, ffprobe))["hardware_identity"]
        build = evidence.build_identity(programs.toolchain(ffmpeg, ffprobe))
    except OSError, ValueError, RuntimeError:
        return None, None
    return machine, build


def _corrected(document: Row) -> Row:
    """The document with its standing corrections put in place of the recorded values."""
    rows = {row["reference"]: row for row in document["observations"]}
    for correction in document["corrections"]:
        node = document if correction["reference"] is None else rows.get(correction["reference"])
        if correction["retracted_at"] or node is None:
            continue
        *parents, name = correction["field"].split(".")
        for part in parents:
            if isinstance(node, list):  # "facts.values.vmaf"
                node = {item["name"]: item for item in node}
            node = node.get(part, {})
        if isinstance(node, list):
            for item in node:
                if item["name"] == name:
                    item["value"] = correction["value"]
        elif name in node:
            node[name] = correction["value"]
    return document


def _history(scope: str, as_of: datetime, kind: str | None = "benchmark") -> list[Row]:
    documents = evidence.usable_documents(scope)
    return [
        _corrected(document)
        for document in documents
        if kind in (None, document["kind"])
        # A record can only be measured before its import, so this never shows a newer result.
        and datetime.fromisoformat(document["imported_at"]) <= as_of
    ]


def _problems(documents: list[Row]) -> list[Row]:
    """Standing problem reports that may be the encode's fault, each in its latest imported state."""
    latest: dict[Any, Row] = {}
    for document in documents:
        for row in document["observations"]:
            if not row["reference"].startswith("reports/"):
                continue
            key = row["event"] or (document["document"], row["reference"])
            if key not in latest or row["facts"]["revision"] > latest[key]["facts"]["revision"]:
                latest[key] = row
    return [
        row["facts"]
        for row in latest.values()
        if row["status"] == "problem"
        and not row["facts"]["retracted"]
        and row["facts"]["attribution"] not in ("already-in-source", "false-technical-flag")
    ]


def _warnings(setting: Row, reports: list[Row]) -> list[Row]:
    """Reports on the same setting, or on the same encoder within two quality steps."""
    found = []
    for report in reports:
        past = report["settings"] or {}
        quality, wanted = past.get("quality"), setting["quality"]
        if past.get("encoder") != setting["encoder"] or None in (quality, wanted):
            continue
        # shortcut: two steps is one fixed distance for every encoder's quality scale.
        if abs(quality - wanted) > 2:
            continue
        defaults = {"effort": "balanced", "resolution": "original"}
        differs = [
            f"{name.replace('_', ' ')} was {value}"
            for name in SETTING[1:]
            if (value := past.get(name) or defaults.get(name)) != setting[name]
            and not (name == "pixel_format" and "source" in (value, setting[name]))
        ]
        date = report["reported_at"]
        warning = {
            "match": "similar" if differs else "same",
            "setting": {name: past.get(name) or defaults.get(name) for name in SETTING},
            "differs": differs,
            "reason": report["reason"],
            "reported_on": date and date[:10],
        }
        if warning not in found:
            found.append(warning)
    return found


def _excluded(
    row: Row, clip: Row | None, ten_bit: bool, hardware: Row | None, purpose: str | None, seen: Row
) -> list[str]:
    """Why the person's filters leave this setting out; unknown never passes a filter."""
    setting, reasons = row["setting"], []
    pixel = setting["pixel_format"]
    if pixel == "source":
        pixel = clip and clip["pixel_format"]
    if ten_bit:
        if pixel not in PIXEL_FORMATS:
            reasons.append("its bit depth is unknown")
        elif not pixel.endswith("10le"):
            reasons.append(f"writes {pixel}, which is not 10-bit")
    if hardware is not None:
        try:
            probe = probe_encode(
                hardware, setting["encoder"], setting["quality"], {**(clip or {}), "pix_fmt": pixel}
            )
        except (OSError, ValueError, KeyError, RuntimeError, TypeError) as error:
            probe = {"status": "unknown", "reason": str(error)}
        if probe["status"] != "verified":
            why = (probe.get("reason") or probe["status"]).strip().splitlines()[-1]
            reasons.append(f"this computer did not encode it in a short test: {why}")
    # A purpose belongs to past results; a saved setting without any has none to compare.
    if purpose and row["observations"]:
        found = {seen.get(item["document"]) or "unknown" for item in row["observations"]}
        if purpose not in found:
            reasons.append(f"its past results are for purpose {', '.join(sorted(found))}")
    return reasons


def _projects(documents: list[Row]) -> dict[str, tuple[int, bool]]:
    """For each document its project, and whether a source hash proves which footage it is.

    Documents that share a source file, a run or one encode are one project.
    """
    groups: list[tuple[set, set]] = []
    for document in documents:
        sections = document["facts"].get("sections", {}).values()
        keys = {("source", section.get("source")) for section in sections}
        keys.add(("run", document["facts"].get("run_identity")))
        keys |= {("event", row["event"]) for row in document["observations"]}
        keys = {key for key in keys if key[1] is not None}
        names = {document["document"]}
        for group in [group for group in groups if group[0] & keys]:
            groups.remove(group)
            keys |= group[0]
            names |= group[1]
        groups.append((keys, names))
    return {
        name: (number, any(kind == "source" for kind, _ in keys))
        for number, (keys, names) in enumerate(groups)
        for name in names
    }


def _trials(documents: list[Row]) -> list[Row]:
    """Full-precision tuning trials with a score; validation and failed work stay out."""
    found = []
    for document in documents:
        facts = document["facts"]
        if document["status"] not in ("completed", "budget_exhausted"):
            continue
        for row in document["observations"]:
            trial = row["facts"]
            name = trial.get("section") or ""
            section = facts.get("sections", {}).get(name, {})
            values = {item["name"]: item["value"] for item in trial.get("values", [])}
            setting = {key: trial.get("settings", {}).get(key) for key in SETTING}
            if (
                row["kind"] == "measured"
                and row["status"] == "measured"
                and trial.get("stage") == "tuning"
                and section.get("stage") != "validation"
                and not name.startswith("validation")
                and trial.get("score_every_nth_frame") == 1
                and values.get("vmaf") is not None
                and None not in setting.values()
                and "other" not in setting.values()
                # shortcut: fewer pixels is a quality choice of its own, so it is never suggested.
                and setting["resolution"] == "original"
            ):
                found.append(
                    {
                        "document": document["document"],
                        "reference": row["reference"],
                        "setting": setting,
                        "section": section,
                        "values": values,
                        "event": row["event"],
                        "machine": row["machine"],
                        "build": row["build"],
                        "rec709_policy": facts.get("rec709_policy"),
                        "stale": row.get("stale"),
                    }
                )
    return found


def _mismatches(clip: Row, trial: Row, machine: str | None, build: str | None) -> list[str]:
    """What differs in the footage first, then in how it was measured."""
    past, found = trial["section"], []
    size = (past.get("width"), past.get("height"))
    if size != (clip["width"], clip["height"]):
        found.append(f"frame size was {size[0]}x{size[1]}" if all(size) else "frame size unknown")
    if past.get("fps") is None or clip["fps"] is None:
        found.append("frame rate unknown")
    elif Fraction(past["fps"]) != Fraction(clip["fps"]):
        found.append(f"frame rate was {past['fps']}")
    for name, label in (("pixel_format", "pixel format"), ("codec", "source codec")):
        if past.get(name) != clip[name]:
            found.append(f"{label} was {past.get(name) or 'unknown'}")
    old, new = past.get("original_bits_per_second"), clip["bits_per_second"]
    if not old or not new:
        found.append("source bitrate unknown")
    elif not 0.5 <= old / new <= 2:
        found.append(f"source bitrate was {old / 1e6:.0f} Mb/s")
    if clip["rec709"] and trial["rec709_policy"] != core.REC709_POLICY:
        found.append("scored with another or unrecorded Rec.709 handling")
    if machine is None or trial["machine"] != machine:
        found.append("measured on another or unknown machine")
    if build is None or trial["build"] != build:
        found.append("measured with another or unknown FFmpeg build")
    return found


def _summary(
    setting: Row, trials: list[Row], projects: dict, clip: Row, floor: float, identity: tuple
) -> Row:
    # One encode, copied into a deeper run or another document, is one observation.
    unique = {row["event"] or (row["document"], row["reference"]): row for row in trials}
    trials = list(unique.values())
    worst: dict[int, float] = {}
    for row in trials:
        project = projects[row["document"]][0]
        worst[project] = min(row["values"]["vmaf"], worst.get(project, 100))
    proven = {project for project, known in projects.values() if known and project in worst}
    sizes, times = [], []
    for row in trials:
        seconds, rate = (
            row["section"].get("seconds"),
            row["section"].get("original_bits_per_second"),
        )
        if seconds and rate and row["values"].get("bytes"):
            sizes.append(row["values"]["bytes"] * 8 / seconds / rate)
        # Time carries over only from the same machine and tool.
        same = None not in identity and (row["machine"], row["build"]) == identity
        if seconds and same and row["values"].get("encode_seconds") is not None:
            times.append(row["values"]["encode_seconds"] / seconds)
    differences = [_mismatches(clip, row, *identity) for row in trials]
    nearest = min(differences, key=len)
    mismatches = list(dict.fromkeys(text for found in differences for text in found))
    weak = ["the index records no camera, so it may differ"]
    if len(proven) < 3:
        weak.append(f"{len(proven)} project(s) with proven separate footage; fewer than 3")
    if unproven := len(set(worst) - proven):
        weak.append(f"{unproven} project(s) do not record which footage they used")
    if nearest:
        weak.append("even the closest past section differs: " + "; ".join(nearest))
    if stale := [why for row in trials if (why := row.get("stale"))]:
        found = ", ".join(sorted({item for why in stale for item in why}))
        weak.append(f"{len(stale)} result(s) are stale ({found})")
    if any(row["section"].get("source") == clip["source"] is not None for row in trials):
        weak.append("part of it is this same file, which was not validated on fresh sections here")
    return {
        "from": "past results",
        "setting": setting,
        "independent_projects": len(proven),
        "projects": len(worst),
        "met_floor_in": sum(score >= floor for score in worst.values()),
        "worst_vmaf": min(worst.values()),
        "size_of_original": fmean(sizes) if sizes else None,
        "timing_seconds_per_source_second": fmean(times) if times else None,
        "observations": [
            {
                "document": row["document"],
                "reference": row["reference"],
                "vmaf": row["values"]["vmaf"],
            }
            for row in trials
        ],
        "differences_of_closest": len(nearest),
        "mismatches": mismatches,
        "weak_because": weak,
    }


def order(documents: list[Row], clip: Row, goal: str, floor: float, identity: tuple) -> list[Row]:
    """Past settings that reached the floor, in the order to test them on this clip."""
    projects = _projects(documents)
    grouped: dict[tuple, list[Row]] = {}
    for trial in _trials(documents):
        grouped.setdefault(tuple(trial["setting"].values()), []).append(trial)
    ranked = [
        _summary(dict(zip(SETTING, key)), rows, projects, clip, floor, identity)
        for key, rows in grouped.items()
    ]
    ranked = [row for row in ranked if row["met_floor_in"]]
    measure = "size_of_original" if goal == "smallest" else "timing_seconds_per_source_second"
    ranked.sort(
        key=lambda row: (
            row["differences_of_closest"],
            -row["met_floor_in"] / row["projects"],
            -row["independent_projects"],
            row[measure] is None,
            row[measure] or 0,
        )
    )
    return ranked


def suggest(
    clip: str | Path,
    scope: str,
    *,
    goal: str,
    floor: float = 93,
    preset: Path | None = None,
    as_of: str | None = None,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
    ten_bit: bool = False,
    this_computer: bool = False,
    purpose: str | None = None,
) -> Row:
    """Settings to test first, in order. The person's own saved setting always leads."""
    if goal not in ("smallest", "fastest"):
        raise ValueError("Choose smallest or fastest")
    validate_limits(floor, None)
    asked = datetime.fromisoformat(as_of) if as_of else datetime.now(timezone.utc)
    if asked.tzinfo is None:
        raise ValueError("Give --as-of with a time zone, such as 2026-01-31T12:00:00+00:00")
    own = None
    if preset:
        settings = resolve_settings(json.loads(preset.read_text(encoding="utf-8")))
        own = {key: settings.get(key) for key in SETTING}
        own["effort"] = own["effort"] or "balanced"
        own["resolution"] = own["resolution"] or "original"
    command = ["archivebench", "bench", str(clip), "--goal", goal, "--floor", f"{floor:g}"]
    if preset:
        command += ["--preset", str(preset)]
    try:
        everything, history = _history(scope, asked, None), None
    except DetailedError as error:
        if error.details.get("cause") not in ("index_absent", "unknown_scope"):
            raise
        everything, history = [], str(error)
    documents = [document for document in everything if document["kind"] == "benchmark"]
    trials = _trials(documents)
    ranked, facts = [], None
    if trials:
        facts = clip_facts(Path(clip), ffprobe)
        ranked = order(documents, facts, goal, floor, current_identity(ffmpeg, ffprobe))
    if own:
        # Sources keep their own pixel format in a saved preset, so match the encode controls.
        controls = ("encoder", "effort", "quality", "resolution")
        same = [r for r in ranked if all(r["setting"][k] == own[k] for k in controls)]
        ranked = [r for r in ranked if r not in same]
        first = same[0] if same else {"observations": [], "weak_because": ["no past result of it"]}
        ranked.insert(0, {**first, "from": "your saved setting", "setting": own})
    if history is None and not any(row["observations"] for row in ranked):
        history = "Nothing eligible in this scope reached the floor."
    reports = _problems(everything)
    for row in ranked:
        row["problem_reports"] = _warnings(row["setting"], reports)
    filtered = []
    if ranked and (ten_bit or this_computer or purpose):
        if (ten_bit or this_computer) and facts is None:
            facts = clip_facts(Path(clip), ffprobe)
        hardware = inventory(ffmpeg, ffprobe) if this_computer else None
        seen = {d["document"]: d["facts"].get("purpose") for d in documents}
        kept = []
        for row in ranked:
            reasons = _excluded(row, facts, ten_bit, hardware, purpose, seen)
            if reasons:
                shown = {key: row[key] for key in ("setting", "from", "problem_reports")}
                filtered.append({**shown, "reasons": reasons})
            else:
                kept.append(row)
        ranked = kept
        if preset and any(row["from"] == "your saved setting" for row in filtered):
            del command[-2:]
    return {
        "scope": scope,
        "goal": goal,
        "quality_floor": floor,
        "as_of": asked.isoformat(timespec="seconds"),
        "history": history or f"{len(trials)} eligible past measurement(s)",
        "note": "An order for fresh tests only. No setting here is qualified or approved.",
        "clip": facts,
        "suggestions": ranked,
        "filtered_out": filtered,
        "first_test": command,
        "first_test_command": shlex.join(command),
    }
