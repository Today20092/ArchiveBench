"""Adds up the archive folders a person names, from their saved records only.

Read only. It opens no media, so it repeats what the manifests and problem reports say and never
checks, approves or deletes a file. Money belongs to `ownership.py`.
"""

from pathlib import Path
from typing import Any

from .acceptance import saved_acceptance
from .archive import read_manifest
from .contents import _line, _size
from .core import fingerprint
from .problems import list_reports
from .recovery import ARCHIVED, _saved_path

# Saved record status -> name here. Later ones win when two snapshots of an archive disagree.
STATES = {
    "pending": "unfinished",
    "unarchived": "unfinished",
    "failed": "failed",
    "keep_original": "kept",
    "not_worth_encoding": "skipped",
    "verified": "copy_and_original",
    "original_deleted": "original_deleted",
}
ORDER = list(STATES.values())
FILES = {
    "original_deleted": "Original deleted by cleanup",
    "copy_and_original": "Copy made, original kept",
    "kept": "Original kept, not encoded",
    "skipped": "Skipped, saving too small",
    "failed": "Failed",
    "unfinished": "Unfinished",
    "no_acceptance": "Copies with no saved acceptance",
}
TOTALS = {
    "input": "Input (originals)",
    "copies": "Copies made",
    "extra_storage": "Extra storage used now (copies beside their originals)",
    "potential_saving": "Potential saving if those originals are cleaned up (not approval)",
    "freed": "Freed by cleanup (size of deleted originals)",
}
CAVEAT = (
    "From saved records; no media was checked. Backup copies of an archive count once, so the "
    "disk space they take is not included. A clip without a problem report is unknown, not good."
)


def _bytes(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _read(folder: Path) -> dict[str, Any]:
    """One folder's manifest as rows by recorded source; raises when it cannot be trusted."""
    manifest = read_manifest(folder)
    if manifest is None:
        raise ValueError("No archive manifest in this folder")
    saved_acceptance(manifest)  # a record it cannot read makes the folder unread, not a crash
    source_root = _saved_path(manifest["source_root"])
    selected = manifest.get("selected_sources")
    if selected is None and "selected_files" in manifest.get("job", {}):
        selected = [str(source_root / name) for name in manifest["job"]["selected_files"]]
    rows = {}
    for record in manifest["records"]:
        status = record["status"]
        rows[record["source"]] = {
            "state": STATES[status],
            "source_hash": record["source_hash"],
            "source_bytes": _bytes(record.get("source_bytes")),
            "copy": (record["output_hash"], _bytes(record.get("output_bytes")))
            if status in ARCHIVED
            else None,
        }
    for source in selected or []:
        rows.setdefault(source, {"state": "unfinished", "source_hash": None})
    return {
        "identity": fingerprint(
            [
                manifest["source_root"],
                manifest["output_root"],
                manifest["settings"],
                manifest.get("job"),
            ]
        ),
        "rows": rows,
        "selection_known": selected is not None,
        "manifest": manifest,
    }


def overview(folders: list[Path]) -> dict[str, Any]:
    """Totals over the named archive folders; anything unknown makes them "at least"."""
    unread: list[dict[str, str]] = []
    archives: dict[str, list[dict[str, Any]]] = {}
    reports: dict[tuple, dict[str, Any]] = {}
    unread_reports = 0
    for folder in folders:
        try:
            found = _read(folder)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            unread.append({"folder": str(folder), "why": f"{type(error).__name__}: {error}"})
            continue
        archives.setdefault(found["identity"], []).append(found)
        try:
            for report in list_reports(folder)["reports"]:
                key = (
                    found["identity"],
                    report["source_hash"],
                    report["history"][0]["recorded_at"],
                )
                if len(report["history"]) >= len(reports.get(key, {}).get("history", [])):
                    reports[key] = report
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
            unread_reports += 1
            unread.append({"folder": str(folder), "why": f"Problem reports: {error}"})

    # One original counts once, also when two different archives hold a copy of it.
    originals: dict[tuple, dict[str, Any]] = {}
    hashes: dict[str, set] = {}
    selection_unknown = 0
    for identity, snapshots in archives.items():
        selection_unknown += not any(s["selection_known"] for s in snapshots)
        decisions: dict[str, Any] = {}
        for snapshot in snapshots:
            for kind, decision in snapshot["manifest"].get("replacement_acceptance", {}).items():
                if isinstance(decision, dict) and decision.get("recorded_at", "") >= decisions.get(
                    kind, {}
                ).get("recorded_at", ""):
                    decisions[kind] = decision
        accepted = set()
        for snapshot in snapshots:
            accepted |= saved_acceptance(
                snapshot["manifest"] | {"replacement_acceptance": decisions}
            )
            for source, row in snapshot["rows"].items():
                if row["source_hash"]:
                    hashes.setdefault(source, set()).add(row["source_hash"])
        for snapshot in snapshots:
            for source, row in snapshot["rows"].items():
                # A file that a snapshot only selected is the one another snapshot recorded.
                known = row["source_hash"] or min(hashes.get(source, {""}))
                if not row["source_hash"] and known:
                    continue
                item = originals.setdefault(
                    (source, known),
                    {"state": "unfinished", "source_bytes": None, "copies": {}, "accepted": False},
                )
                item["state"] = max(item["state"], row["state"], key=ORDER.index)
                if item["source_bytes"] is None:
                    item["source_bytes"] = row.get("source_bytes")
                if row.get("copy"):
                    item["copies"][identity, row["copy"][0]] = row["copy"][1]
                item["accepted"] |= source in accepted

    totals = dict.fromkeys(TOTALS, 0)
    missing = dict.fromkeys(TOTALS, False)

    def add(key: str, *values: int | None) -> None:
        if None in values:
            missing[key] = True
        else:
            totals[key] += values[0] or 0

    files = dict.fromkeys(FILES, 0)
    no_source = no_copy = 0
    for item in originals.values():
        state, size, copies = item["state"], item["source_bytes"], list(item["copies"].values())
        files[state] += 1
        files["no_acceptance"] += state == "copy_and_original" and not item["accepted"]
        no_source += size is None
        no_copy += None in copies
        add("input", size)
        for copy in copies:
            add("copies", copy)
        if state == "original_deleted":
            add("freed", size)
        elif copies:
            for copy in copies:
                add("extra_storage", copy)
            if size is None or None in copies:
                missing["potential_saving"] = True
            else:
                add("potential_saving", size - max(copies))

    unread_folders = len(unread) - unread_reports
    incomplete = [
        text.format(count)
        for count, text in (
            (unread_folders, "{} folder(s) could not be read"),
            (unread_reports, "{} problem report file(s) could not be read"),
            (no_source, "{} file(s) have no recorded original size"),
            (no_copy, "{} file(s) have no recorded copy size"),
            (selection_unknown, "{} archive(s) did not record which files were selected"),
        )
        if count
    ]
    partial = bool(unread_folders)
    open_reports = [
        {"clip": report["clip"], **report["history"][-1]}
        for report in reports.values()
        if report["history"][-1]["kind"] == "problem" and not report["history"][-1].get("retracted")
    ]
    return {
        "folders_given": len(folders),
        "archives": len(archives),
        "totals": {
            key: {"bytes": totals[key], "at_least": partial or missing[key]} for key in TOTALS
        },
        "files": files,
        "files_at_least": partial or bool(selection_unknown),
        "open_problem_reports": {
            "count": len(open_reports),
            "at_least": partial or bool(unread_reports),
        },
        "incomplete": incomplete,
        "caveat": CAVEAT,
        "unread": unread,
        "attention": [
            {"source": source, "state": item["state"]}
            for (source, _), item in originals.items()
            if item["state"] in ("failed", "unfinished")
        ],
        "problems": [
            {key: report.get(key) for key in ("clip", "time", "reason")} for report in open_reports
        ],
    }


def redacted(report: dict[str, Any]) -> dict[str, Any]:
    """The form to show a client: only counts, sizes and fixed sentences, never saved text."""
    return {
        key: report[key]
        for key in (
            "folders_given",
            "archives",
            "totals",
            "files",
            "files_at_least",
            "open_problem_reports",
            "incomplete",
            "caveat",
        )
    }


def overview_text(report: dict[str, Any]) -> str:
    def least(flag: bool) -> str:
        return "at least " if flag else ""

    lines = [f"Archives: {report['archives']} (folders given: {report['folders_given']})"]
    for key, label in TOTALS.items():
        total = report["totals"][key]
        lines.append(f"{label}: {least(total['at_least'])}{_size(total['bytes'])}")
    lines.append("Files:")
    for key, label in FILES.items():
        lines.append(f"  {label}: {least(report['files_at_least'])}{report['files'][key]}")
    problems = report["open_problem_reports"]
    lines.append(f"Open problem reports: {least(problems['at_least'])}{problems['count']}")
    lines += [f"Incomplete: {reason}" for reason in report["incomplete"]]
    for item in report.get("unread", []):
        lines.append(_line(f"Not read: {item['folder']}: {item['why']}"))
    for item in report.get("attention", []):
        lines.append(_line(f"{item['state']}: {item['source']}"))
    for item in report.get("problems", []):
        lines.append(_line(f"problem: {item['clip']} at {item['time']} s: {item['reason']}"))
    lines.append(report["caveat"])
    return "\n".join(lines)
