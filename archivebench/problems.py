"""The owner's reports about archived clips, kept in their own file beside the archive.

Nothing that scores, accepts or cleans up reads this file: a report is an observation, never a
verdict or a permission.
"""

import argparse
import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .archive import read_manifest, safe
from .core import save
from .hashes import matches
from .locks import locked
from .recovery import ARCHIVED, _saved_path

FILE = "problem-reports.json"
KINDS = ("problem", "positive", "tie")
REASONS = (
    "banding",
    "blocking",
    "lost-texture",
    "shadow-noise",
    "color",
    "audio",
    "playback",
    "missing-assets",
    "corrupted-media",
)
ATTRIBUTIONS = (
    "already-in-source",
    "added-by-compression",
    "false-technical-flag",
    "editorial-choice",
    "unknown",
)
TEXTS = ("purpose", "display", "player", "look", "note")
CAVEAT = "A clip without a report is unknown, not good. Reports approve and delete nothing."


def _folder(output_root: Path) -> Path:
    """An existing folder, so that a mistyped one is refused rather than created by the lock."""
    root = safe(output_root)
    if not root.is_dir():
        raise ValueError("No such archive folder")
    return root


def load_reports(root: Path) -> list[dict[str, Any]]:
    path = safe(root / FILE, root)
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError(f"Unsupported {FILE}; it was left unchanged")
    return data["reports"]


def _save(root: Path, reports: list[dict[str, Any]]) -> None:
    save(safe(root / FILE, root), {"version": 1, "reports": reports})


def _entry(kind: str, fields: dict[str, Any]) -> dict[str, Any]:
    """One checked state of a report."""
    if unknown := set(fields) - {"time", "reason", "attribution", *TEXTS}:
        raise ValueError(f"Unknown report field: {', '.join(sorted(unknown))}")
    entry = {key: value for key, value in fields.items() if value is not None}
    time, reason = entry.get("time"), entry.get("reason")
    if time is not None and not (math.isfinite(time) and time >= 0):
        raise ValueError("Time must be finite seconds from the start of the clip")
    if kind == "problem":
        if time is None or reason not in REASONS:
            raise ValueError(f"A problem needs a time and one reason: {', '.join(REASONS)}")
        entry.setdefault("attribution", "unknown")
        if entry["attribution"] not in ATTRIBUTIONS:
            raise ValueError(f"Attribution must be one of: {', '.join(ATTRIBUTIONS)}")
    elif reason is not None or "attribution" in entry:
        raise ValueError("Only a problem has a reason and an attribution")
    return {"kind": kind, **entry, "recorded_at": datetime.now(UTC).isoformat()}


def _identity(root: Path, clip: str) -> dict[str, Any]:
    """What the manifest recorded about one archived file, wherever the archive is now."""
    manifest = read_manifest(root)
    if manifest is None:
        raise ValueError("No archive manifest in this destination")
    path = Path(clip)
    name = (path.relative_to(root) if path.is_absolute() else path).as_posix()
    old_root = _saved_path(manifest["output_root"])
    for record in manifest["records"]:
        if record["status"] not in ARCHIVED:
            continue
        if type(old_root)(record["output"]).relative_to(old_root).as_posix() != name:
            continue
        output = safe(root / name, root)
        # A damaged or lost copy is worth reporting; say which state the report was made in.
        state = "missing"
        if output.is_file():
            state = "match" if matches(output, record["output_hash"]) else "changed"
        return {
            "clip": name,
            "output_hash": record["output_hash"],
            "source_hash": record["source_hash"],
            "settings": record.get("settings") or manifest["settings"],
            "copy_at_report": state,
        }
    raise ValueError(f"Not an archived clip in this manifest: {name}")


def add_report(output_root: Path, clip: str, kind: str = "problem", **fields) -> dict[str, Any]:
    if kind not in KINDS:
        raise ValueError(f"Kind must be one of: {', '.join(KINDS)}")
    entry = _entry(kind, fields)
    root = _folder(output_root)
    identity = _identity(root, clip)
    with locked(root):
        reports = load_reports(root)
        report = {"id": len(reports) + 1, **identity, "history": [entry]}
        _save(root, [*reports, report])
    return report


def _append(output_root: Path, number: int, change) -> dict[str, Any]:
    """Add a state to one report; earlier states are never rewritten."""
    root = _folder(output_root)
    with locked(root):
        reports = load_reports(root)
        report = next((item for item in reports if item["id"] == number), None)
        if report is None:
            raise ValueError(f"No report {number} here")
        if report["history"][-1].get("retracted"):
            raise ValueError(f"Report {number} is retracted; add a new one")
        report["history"].append(change(report["history"][-1]))
        _save(root, reports)
    return report


def correct_report(output_root: Path, number: int, **fields) -> dict[str, Any]:
    """Change the named fields; the others carry over."""

    def change(last):
        kept = {k: v for k, v in last.items() if k not in ("kind", "recorded_at")}
        return _entry(last["kind"], kept | {k: v for k, v in fields.items() if v is not None})

    return _append(output_root, number, change)


def retract_report(output_root: Path, number: int, note: str | None = None) -> dict[str, Any]:
    def change(last):
        return {
            **last,
            **({"note": note} if note is not None else {}),
            "retracted": True,
            "recorded_at": datetime.now(UTC).isoformat(),
        }

    return _append(output_root, number, change)


def list_reports(output_root: Path) -> dict[str, Any]:
    """Every report with its history, and how many distinct clips have a standing one."""
    reports = load_reports(_folder(output_root))
    clips = {kind: set() for kind in KINDS}
    for report in reports:
        current = report["history"][-1]
        if not current.get("retracted"):
            clips[current["kind"]].add(report["source_hash"])
    return {
        "reports": reports,
        "clips": {kind: len(found) for kind, found in clips.items()},
        "caveat": CAVEAT,
    }


def recovery_copy(root: Path, files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The reports about the files of a recovery inventory, matched by hash and without typed text.

    A recovery folder holds no notes or labels, so the free text stays beside the archive.
    """
    names: dict[str, str] = {}
    for key in ("source_hash", "hash"):  # an encoded file's own hash wins over its original's
        names |= {row[key]: row["output"] for row in files if key in row}
    kept = []
    for report in load_reports(root):
        clip = names.get(report["output_hash"]) or names.get(report["source_hash"])
        if clip is None:
            continue
        fields = ("id", "output_hash", "source_hash", "copy_at_report")
        history = [
            {key: value for key, value in entry.items() if key not in TEXTS}
            for entry in report["history"]
        ]
        kept.append({key: report[key] for key in fields} | {"clip": clip, "history": history})
    return kept


def save_reports(folder: Path, reports: list[dict[str, Any]]) -> None:
    _save(folder, reports)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "operation", choices=("add", "list", "correct", "retract"), help="What to do"
    )
    parser.add_argument("--output", type=Path, required=True, help="Archive folder")
    parser.add_argument("--clip", help="add: archived file, relative to --output or its full path")
    parser.add_argument("--id", type=int, help="correct, retract: report number from list")
    parser.add_argument("--kind", choices=KINDS, default="problem", help="add: what you report")
    parser.add_argument("--time", type=float, help="Seconds from the start; needed for a problem")
    parser.add_argument("--reason", choices=REASONS, help="Needed for a problem")
    parser.add_argument("--attribution", choices=ATTRIBUTIONS, help="Where it comes from")
    parser.add_argument("--purpose", help="What the clip is for")
    parser.add_argument("--display", help="Screen you saw it on")
    parser.add_argument("--player", help="Program that played it")
    parser.add_argument("--look", help="LUT or grade applied")
    parser.add_argument("--note", help="Your own words")


def run_command(args: argparse.Namespace) -> dict[str, Any]:
    fields = {key: getattr(args, key) for key in ("time", "reason", "attribution", *TEXTS)}
    if args.operation == "list":
        return list_reports(args.output)
    if args.operation == "add":
        if not args.clip:
            raise ValueError("add needs --clip")
        return add_report(args.output, args.clip, args.kind, **fields)
    if args.id is None:
        raise ValueError(f"{args.operation} needs --id")
    if args.operation == "retract":
        return retract_report(args.output, args.id, args.note)
    return correct_report(args.output, args.id, **fields)
