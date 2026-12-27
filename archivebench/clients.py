"""One client's own rules, and what may leave this computer about that client.

A rule only makes a plan stricter. Nothing here runs, approves or deletes: `check` compares a saved
plan with the rules, `bind` makes them part of one job, `deletion_refusal` is why cleanup must stop,
and `share` writes the exact preview a person approved. Evidence is read
through `evidence.export` for one scope, so another client's rows are never loaded.
"""

import argparse
import json
import math
import shlex
from contextlib import suppress
from pathlib import Path
from typing import Any

from . import evidence
from .archive import DetailedError
from .core import fingerprint
from .jobs import validate_job
from .presets import resolve_settings

Row = dict[str, Any]

# Switches, and one number where more is stricter. So the largest of several values is the strictest.
SWITCHES = ("keep_originals", "no_fewer_pixels", "no_sharing")
RULES = (*SWITCHES, "minimum_vmaf")

# Everything a shared observation holds, and where the index keeps it. Left out on purpose: exact
# sizes and times, because they identify an encode as surely as its hash does.
FIELDS = {
    name: f"facts.settings.{name}"
    for name in ("encoder", "effort", "quality", "pixel_format", "resolution", "width", "height")
}
FIELDS |= {name: f"facts.values.{name}" for name in ("vmaf", "vmaf_p5")}
FIELDS |= {name: f"facts.{name}" for name in ("scoring_backend", "score_every_nth_frame")}
LEFT_OUT = (
    "client name",
    "frames and media",
    "file and folder names",
    "notes and reviewer names",
    "hashes and document ids",
    "exact sizes and times, which can identify an encode",
    "footage sections, computer and tool builds",
    "observations without a visual accept or reject",
    "archive jobs",
)
CAVEAT = (
    "Reviewed on one project's footage. Scores are rounded down. A starting point for another "
    "project, not proof for it."
)


# --- The rules file.


def _no_repeats(pairs: list[tuple[str, Any]]) -> Row:
    """JSON readers silently keep the last of two equal keys, which could be the laxer rule."""
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("a name appears twice in one object")
    return dict(pairs)


def _rule(item: Any) -> tuple[str, bool | int | float]:
    if not isinstance(item, dict) or set(item) != {"rule", "value"}:
        raise ValueError("each rule needs exactly `rule` and `value`")
    name, value = item["rule"], item["value"]
    if name not in RULES:
        raise ValueError(f"unknown rule {name!r}; use {', '.join(RULES)}")
    if name in SWITCHES:
        if type(value) is not bool:
            raise ValueError(f"{name} must be true or false")
    elif type(value) not in (int, float) or not 0 <= value <= 100:
        raise ValueError(f"{name} must be a number from 0 to 100")
    return name, value


def load_rules(path: Path) -> Row:
    """The client, each rule's strictest value, and the rules that contradict each other."""
    content = path.read_bytes()
    try:
        # From bytes, because Windows editors and PowerShell write other encodings than UTF-8.
        document = json.loads(content, object_pairs_hook=_no_repeats)
        if not isinstance(document, dict) or set(document) != {
            "type",
            "version",
            "client",
            "rules",
        }:
            raise ValueError("it needs exactly `type`, `version`, `client` and `rules`")
        if document["type"] != "client-rules" or document["version"] != 1:
            raise ValueError('it must have type "client-rules" and version 1')
        if not isinstance(document["client"], str) or not isinstance(document["rules"], list):
            raise ValueError("`client` must be text and `rules` a list")
        client = evidence._scope_name(document["client"])[0]
        given: dict[str, list] = {}
        for item in document["rules"]:
            name, value = _rule(item)
            given.setdefault(name, []).append(value)
    except ValueError as error:
        raise DetailedError(
            f"The client rules cannot be used: {error}. Nothing was checked or shared.",
            cause="client_rules_unreadable",
            rules=str(path),
        ) from error
    return {
        "client": client,
        "rules": {name: max(values) for name, values in given.items()},
        "conflicts": [
            {"rule": name, "values": values, "applied": max(values)}
            for name, values in given.items()
            if len(set(values)) > 1
        ],
    }


# --- Rules that are part of one job.


def _seal(job: Row, rules: Row) -> str:
    return fingerprint([{k: v for k, v in job.items() if k != "client_rules"}, rules])


def bind(job: Row, rules: Row) -> None:
    """Make the rules part of a finished job snapshot; the client's name stays out."""
    job["client_rules"] = {"rules": rules, "seal": _seal(job, rules)}


def validate_bound(job: Row) -> None:
    """Refuse a job whose rules, or anything else in it, changed after `bind`."""
    bound = job["client_rules"]
    if not isinstance(bound, dict) or set(bound) != {"rules", "seal"}:
        raise ValueError("The client rules of this job are not readable; create a new job")
    if not isinstance(bound["rules"], dict):
        raise ValueError("The client rules of this job are not readable; create a new job")
    for name, value in bound["rules"].items():
        _rule({"rule": name, "value": value})
    if bound["seal"] != _seal(job, bound["rules"]):
        raise ValueError(
            "This job was changed after its client rules were set. Restore it or create a new job"
        )


def deletion_refusal(root: Path, manifest: Row) -> str | None:
    """Why this archive's originals must stay, or None when no client rule says so.

    The run saves the job twice. Rules in either copy count, so losing one cannot lift them.
    """
    job = manifest.get("job")
    try:
        copy = json.loads((root / "archive-job.json").read_text(encoding="utf-8"))
    except OSError, ValueError:
        copy = None
    ruled = [item for item in (job, copy) if isinstance(item, dict) and "client_rules" in item]
    if not ruled:
        return None
    if copy is not None and copy != job:
        return (
            "This archive's job has client rules, and its two saved copies differ. Restore "
            "archive-manifest.json and archive-job.json. Nothing was deleted."
        )
    for item in ruled:
        validate_bound(item)
        if item["client_rules"]["rules"].get("keep_originals"):
            return (
                "The client rule keep_originals is part of this job. Originals stay, and no "
                "acceptance or approval changes that. Nothing was deleted."
            )
    return None


def require_deletable(root: Path, manifest: Row) -> None:
    if refusal := deletion_refusal(root, manifest):
        raise DetailedError(refusal, cause="client_rule")


# --- Checking a plan.


def _pixels(settings: Row) -> tuple[str, str]:
    size = settings.get("resolution", "original")
    if size == "original":
        return "met", "Keeps the size in pixels."
    return "broken", f"Limits the picture to {size}."


def _floor(settings: Row, floor: float) -> tuple[str, str]:
    if settings.get("evidence_status") == "unmeasured-resolution":
        return (
            "unknown",
            "This picture size was never measured; the preset's scores are of another.",
        )
    scores = [evidence._number(settings.get(name)) for name in ("vmaf", "validation_vmaf")]
    known = [score for score in scores if score is not None]
    if known and min(known) < floor:
        return "broken", f"The preset's weakest measured VMAF is {min(known):g}, below {floor:g}."
    if len(known) == 2 and settings.get("evidence_status") == "validated":
        return "met", f"Measured at VMAF {min(known):g} or more, on the preset's test footage only."
    return "unknown", f"The preset has no complete, validated measurement against {floor:g}."


def _check_job(plan: Row, rules: Row) -> list[tuple]:
    validate_job(plan)
    presets = [(None, plan["preset"])]
    presets += [(item["path"], item["preset"]) for item in plan["exceptions"] if "preset" in item]
    findings = []
    for file, preset in presets:
        settings = resolve_settings(preset)
        if rules.get("no_fewer_pixels"):
            findings.append(("no_fewer_pixels", file, *_pixels(settings)))
        if "minimum_vmaf" in rules:
            findings.append(("minimum_vmaf", file, *_floor(settings, rules["minimum_vmaf"])))
    if rules.get("keep_originals"):
        why = "A job deletes nothing. Cleanup is a separate step."
        findings.append(("keep_originals", None, "met", why))
    return findings


def _check_cleanup(plan: Row, rules: Row) -> list[tuple]:
    files = len(plan["files"])
    findings = []
    if rules.get("keep_originals"):
        status = "broken" if files else "met"
        findings.append(("keep_originals", None, status, f"Would delete {files} originals."))
    why = "A cleanup preview does not hold the settings. Check the job of this archive."
    findings += [
        (name, None, "unknown", why)
        for name in ("no_fewer_pixels", "minimum_vmaf")
        if rules.get(name)
    ]
    return findings


def _result(kind: str, found: list[tuple]) -> Row:
    columns = ("rule", "file", "status", "why")
    findings = [dict(zip(columns, row, strict=True)) for row in found]
    statuses = {row["status"] for row in findings}
    verdict = "refused" if "broken" in statuses else "unknown" if "unknown" in statuses else "fits"
    return {"plan": kind, "verdict": verdict, "ok": verdict == "fits", "findings": findings}


def check_bound(job: Row) -> Row:
    """The result for the rules that are part of this job."""
    validate_bound(job)
    rules = job["client_rules"]["rules"]
    return {"rules": rules, **_result("archive-job", _check_job(job, rules))}


def require_fit(result: Row) -> None:
    """Stop unless every rule is met; an unknown one is not a yes."""
    failed = [row for row in result["findings"] if row["status"] != "met"]
    if failed:
        reasons = [f"{row['rule']} ({row['file'] or 'job preset'}): {row['why']}" for row in failed]
        raise DetailedError(
            "Nothing was encoded, because this job does not prove its client rules. "
            + " ".join(reasons)
            + " Create a new job that fits.",
            cause="client_rule",
            findings=failed,
        )


def check(rules_path: Path, plan_path: Path) -> Row:
    """Compare a saved job or cleanup preview with the client's rules; unknown never passes."""
    rules = load_rules(rules_path)
    try:
        plan = json.loads(plan_path.read_bytes())
    except ValueError as error:
        raise ValueError(f"Not a readable JSON plan: {plan_path}") from error
    if isinstance(plan, dict) and plan.get("type") == "archive-job":
        kind, findings = "archive-job", _check_job(plan, rules["rules"])
    elif (
        isinstance(plan, dict)
        and {"preview_id", "files", "reclaimable_bytes"} <= plan.keys()
        and isinstance(plan["files"], list)
    ):
        kind, findings = "cleanup", _check_cleanup(plan, rules["rules"])
    else:
        raise ValueError("Choose a saved job, or the saved output of `archivebench --json cleanup`")
    return {
        **rules,
        **_result(kind, findings),
        "note": "This only checks, and approves nothing. Only a job created with --client-rules "
        "is held to its rules by `job run` and `cleanup`.",
    }


# --- Sharing.


def _lookup(document: Row, observation: Row, field: str) -> tuple[Any, bool]:
    """A fact as a person corrected it, and whether they did."""
    for row in document["corrections"]:
        named = (row["reference"], row["field"]) == (observation["reference"], field)
        if named and not row["retracted_at"]:
            return row["value"], True
    with suppress(ValueError):
        return evidence._recorded(observation, field), False
    return None, False


def _shared(document: Row, observation: Row) -> Row | None:
    """The fields of one reviewed encode, or None when nobody accepted or rejected it."""
    decisions = {
        _lookup(document, row, "status")[0]
        for row in document["observations"]
        if row["kind"] == "human-judgment" and row["facts"].get("trial") == observation["reference"]
    }
    decisions &= {"accept", "reject"}
    if not decisions:
        return None
    found = {name: _lookup(document, observation, field) for name, field in FIELDS.items()}
    shared = {name: value for name, (value, _) in found.items()}
    for name in ("vmaf", "vmaf_p5"):
        # Every digit of a score would identify the encode; down, so it never claims more.
        if shared[name] is not None:
            shared[name] = math.floor(shared[name] * 10) / 10
    corrected = [name for name, (_, changed) in found.items() if changed]
    return {**shared, "decisions": sorted(decisions), "corrected": corrected}


def share(rules_path: Path, output: Path | None = None, preview_id: str | None = None) -> Row:
    """Preview what would be shared about one client; with that preview's id, write the file."""
    rules = load_rules(rules_path)
    if rules["rules"].get("no_sharing"):
        raise DetailedError(
            "This client's rules do not allow sharing. Nothing was written.", cause="client_rule"
        )
    [stored] = evidence.export([rules["client"]])["scopes"]
    found, not_reviewed = {}, 0
    for number, document in enumerate(stored["documents"]):
        for row in document["observations"]:
            if row["kind"] != "measured" or not row["reference"].startswith("trials/"):
                continue
            shared = _shared(document, row)
            if shared is None:
                not_reviewed += 1
                continue
            # Snapshots of one run repeat its encodes. Without an identity, none is a repeat.
            text = json.dumps(shared, sort_keys=True)
            found[text, row["event"] or f"{number}/{row['reference']}"] = shared
    # Sorted by content, so that the order says nothing about the runs.
    observations = [found[key] for key in sorted(found)]
    file = {"type": "archivebench-shared-observations", "version": 1, "caveat": CAVEAT}
    file["observations"] = observations
    current = evidence._preview_id("share", evidence._scope_name(rules["client"])[1], file)
    approved = evidence._approved(preview_id, current)
    if approved:
        if not observations:
            raise ValueError("Nothing reviewed to share. Nothing was written.")
        if output is None:
            raise ValueError("Name a new file with --output")
        try:
            stream = output.open("x", encoding="utf-8")
        except FileExistsError:
            raise ValueError("Choose a new --output path") from None
        with stream:
            stream.write(json.dumps(file, indent=2))
    return {
        "client": rules["client"],
        "fields": [*FIELDS, "decisions", "corrected"],
        "left_out": list(LEFT_OUT),
        "not_reviewed": not_reviewed,
        "file": file,
        "preview_id": current,
        "executed": approved,
        "output": str(output) if output else None,
        "undo": "none: a file you gave to someone cannot be taken back",
    }


# --- Commands.


def add_arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="operation", required=True, help="What to do")
    for name, summary in (
        (
            "check",
            "Compare a saved job or cleanup preview with the client's rules; changes nothing",
        ),
        ("share", "Show what would be shared about the client; writes a file only with --execute"),
    ):
        action = actions.add_parser(name, help=summary, description=summary)
        action.add_argument(
            "--json", action="store_true", default=argparse.SUPPRESS, help="Machine output"
        )
        action.add_argument(
            "--rules", type=Path, required=True, help="The rules file you wrote for this client"
        )
        if name == "check":
            action.add_argument("plan", type=Path, help="Saved job, or saved cleanup preview JSON")
        else:
            action.add_argument("--output", type=Path, help="New JSON file to write")
            action.add_argument("--execute", action="store_true", help="Write the approved preview")
            action.add_argument("--preview-id", help="The preview's preview_id; needs --execute")


def run_command(args: argparse.Namespace) -> Row:
    if args.operation == "check":
        return check(args.rules, args.plan)
    if args.execute != bool(args.preview_id):
        raise ValueError("Preview first, then pass --execute with that preview's --preview-id")
    value = share(args.rules, args.output, args.preview_id)
    if not value["executed"] and value["file"]["observations"]:
        command = ["archivebench", "--json", "client", "share", "--rules", str(args.rules)]
        command += ["--output", str(args.output or "NEW_FILE.json")]
        command += ["--execute", "--preview-id", value["preview_id"]]
        value["next_commands"] = [
            {
                "run": shlex.join(command),
                "ready": False,
                "needs": [
                    *([] if args.output else ["a new file name"]),
                    "the owner's approval of this preview",
                ],
                "irreversible": True,
            }
        ]
    return value
