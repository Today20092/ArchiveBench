"""Adds up the archive folders a person names, from their saved records only.

Read only. It opens no media, so it repeats what the manifests, problem reports and recorded file
checks say and never checks, approves or deletes a file. Money belongs to `ownership.py`.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .acceptance import saved_acceptance
from .archive import read_manifest, safe
from .contents import _line, _size
from .core import fingerprint
from .evidence import _number, _scope_name
from .health import READ, _records
from .problems import list_reports
from .recovery import ARCHIVED, _load, _saved_path
from .timing import storage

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
# Below this many copies made with one setting, its reports say nothing about the setting.
MIN_COPIES = 5
NOT_RECORDED = "not recorded"
# Older archive records hold no date, camera or footage format.
GROUPS = {
    "client": "client",
    "archive_date": "archive date",
    "drive_kind": "drive kind (of the folders given, read now)",
    "camera": "camera",
    "footage_format": "footage format",
}
CHECKS_CAVEAT = (
    "From recorded file checks. Restore rehearsals are not saved, so no restore result is shown."
)
CAVEAT = (
    "From saved records; no media was checked. Backup copies of an archive count once, so the "
    "disk space they take is not included. A clip without a problem report is unknown, not good."
)


def _bytes(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _labels(record: dict[str, Any]) -> dict[str, str]:
    """The group names a record holds; a missing or invalid value gives none."""
    found = {}
    for name, field in (("camera", "camera"), ("footage_format", "footage_format")):
        value = record.get(field)
        if isinstance(value, str) and value.strip() and value.isprintable():
            found[name] = value.strip()
    try:
        found["archive_date"] = datetime.fromisoformat(record["archived_at"]).strftime("%Y-%m")
    except KeyError, TypeError, ValueError:
        pass
    return found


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
        settings = record.get("settings") or manifest.get("settings") or {}
        rows[record["source"]] = {
            "settings": settings,
            "labels": _labels(record),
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


def _setting(settings: dict[str, Any]) -> str:
    """The parts of a setting that decide the picture, as one label."""
    names = ("encoder", "effort", "quality", "pixel_format", "resolution")
    return ", ".join(f"{key} {settings[key]}" for key in names if key in settings) or NOT_RECORDED


def _score(settings: dict[str, Any]) -> float | None:
    """The weakest VMAF the preset measured on its test footage, never one of this copy."""
    if settings.get("evidence_status") == "unmeasured-resolution":
        return None
    scores = [_number(settings.get(key)) for key in ("vmaf", "validation_vmaf")]
    return min((score for score in scores if score is not None), default=None)


def load_clients(path: Path) -> dict[Path, str]:
    """`{"folder": "client name"}`; relative folders start beside the file."""
    try:
        document = json.loads(path.read_bytes())
        if not isinstance(document, dict) or not all(
            isinstance(name, str) for name in document.values()
        ):
            raise ValueError("it needs one object of folder and client name")
        named: dict[Path, str] = {}
        for folder, name in document.items():
            where = (path.parent / folder).resolve()
            shown = _scope_name(name)[0]
            if named.setdefault(where, shown) != shown:
                raise ValueError("one folder has two client names")
    except ValueError as error:
        raise ValueError(f"The clients file cannot be used: {error}") from error
    return named


def _client_of(folder: Path, named: dict[Path, str]) -> str | None:
    where = folder.resolve()
    for listed, name in named.items():
        # `samefile` for a disk that ignores letter case.
        if listed == where or (where.exists() and listed.exists() and where.samefile(listed)):
            return name
    return None


def client_folders(
    folders: list[Path], named: dict[Path, str], client: str | None
) -> tuple[list[Path], str]:
    """Only one client's folders, so that no other client's records are ever read."""
    owners = [(folder, _client_of(folder, named)) for folder in folders]
    if client is None:
        found = {name for _, name in owners}
        if len(found) != 1 or None in found:
            raise ValueError("The folders are not all one client's; name one with --client")
        client = next(name for name in found if name)
    wanted = _scope_name(client)[1]
    chosen = [f for f, name in owners if name is not None and _scope_name(name)[1] == wanted]
    if not chosen:
        raise ValueError("No folder given is named for that client in the clients file")
    return chosen, client


def _checks(bundle: Path) -> tuple[str, list[dict[str, Any]], dict[str, str]]:
    """One recovery folder's recorded checks, and which original each listed file replaces."""
    data = _load(bundle)
    replaces = {
        f"files/{row['output']}": row["source_hash"] for row in data["files"] if "output" in row
    }
    return fingerprint(data), _records(bundle, fingerprint(data)), replaces


def overview(folders: list[Path], clients: dict[Path, str] | None = None) -> dict[str, Any]:
    """Totals over the named archive folders; anything unknown makes them "at least".

    A recovery folder among them adds its recorded file checks.
    """
    # Latest recorded reading of each archived file, and the date of the latest check.
    readings: dict[tuple, tuple[str, str]] = {}
    checked: list[str] = []
    recovery_folders = set()
    exceptions: set[tuple] = set()
    unread: list[dict[str, str]] = []
    archives: dict[str, list[dict[str, Any]]] = {}
    reports: dict[tuple, dict[str, Any]] = {}
    unread_reports = 0
    for folder in folders:
        try:
            if (
                not safe(folder / "archive-manifest.json", folder).exists()
                and (folder / "inventory.json").is_file()
            ):
                binding, records, replaces = _checks(safe(folder))
                recovery_folders.add(binding)
                for entry in records:
                    checked.append(str(entry["checked_at"]))
                    for key, reading in entry["files"].items():
                        if key not in replaces:
                            continue
                        item = (replaces[key], key)
                        if entry["checked_at"] >= readings.get(item, ("",))[0]:
                            readings[item] = (entry["checked_at"], reading)
                continue
            found = _read(folder)
            found["client"] = _client_of(folder, clients) if clients else None
            try:
                found["drive"] = storage(folder)["class"]
            except OSError:
                found["drive"] = "unknown"
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            unread.append({"folder": str(folder), "why": f"{type(error).__name__}: {error}"})
            continue
        archives.setdefault(found["identity"], []).append(found)
        for item in found["manifest"].get("job", {}).get("exceptions", []):
            exceptions.add((found["identity"], item.get("path"), item.get("action")))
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
                    {
                        "state": "unfinished",
                        "source_bytes": None,
                        "copies": {},
                        "accepted": False,
                        "settings": {},
                        **{name: set() for name in GROUPS},
                    },
                )
                if snapshot["client"]:
                    item["client"].add(snapshot["client"])
                if snapshot["drive"] != "unknown":
                    item["drive_kind"].add(snapshot["drive"])
                for name, label in row.get("labels", {}).items():
                    item[name].add(label)
                item["state"] = max(item["state"], row["state"], key=ORDER.index)
                if item["source_bytes"] is None:
                    item["source_bytes"] = row.get("source_bytes")
                if row.get("copy"):
                    item["copies"][identity, row["copy"][0]] = row["copy"][1]
                    item["settings"][identity, row["copy"][0]] = row["settings"]
                item["accepted"] |= source in accepted

    totals = dict.fromkeys(TOTALS, 0)
    missing = dict.fromkeys(TOTALS, False)

    partial = len(unread) > unread_reports
    dimensions = [name for name in GROUPS if name != "client" or clients]
    groups: dict[str, dict[str, dict[str, Any]]] = {name: {} for name in dimensions}
    whole: dict[str, Any] = {"bytes": totals, "missing": missing}
    current: list[dict[str, Any]] = []  # The group rows of the original being added.

    def add(key: str, value: int | None) -> None:
        for row in [whole, *current]:
            if value is None:
                row["missing"][key] = True
            else:
                row["bytes"][key] += value

    files = dict.fromkeys(FILES, 0)
    no_source = no_copy = 0
    for item in originals.values():
        state, size, copies = item["state"], item["source_bytes"], list(item["copies"].values())
        current = []
        for name in dimensions:
            label = " + ".join(sorted(item.get(name, ()))) or (
                "not named" if name == "client" else NOT_RECORDED
            )
            row = groups[name].setdefault(
                label,
                {
                    "files": 0,
                    "bytes": dict.fromkeys(TOTALS, 0),
                    "missing": dict.fromkeys(TOTALS, False),
                },
            )
            row["files"] += 1
            current.append(row)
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
                add("potential_saving", None)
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
    open_reports = [
        {"clip": report["clip"], **report["history"][-1]}
        for report in reports.values()
        if report["history"][-1]["kind"] == "problem" and not report["history"][-1].get("retracted")
    ]
    # Which copies were made with each setting, and which of those have an open report.
    made: dict[str, set] = {}
    for (_, source_hash), item in originals.items():
        for settings in item["settings"].values():
            made.setdefault(_setting(settings), set()).add(source_hash)
    reported: dict[str, set] = {}
    for report in reports.values():
        last = report["history"][-1]
        if last["kind"] == "problem" and not last.get("retracted"):
            label = _setting(report.get("settings") or {})
            reported.setdefault(label, set()).add(report["source_hash"])
    by_setting = [
        {
            "setting": label,
            "copies": len(made.get(label, set()) | clips),
            "copies_with_open_reports": len(clips),
            "enough_to_compare": len(made.get(label, set()) | clips) >= MIN_COPIES,
        }
        for label, clips in sorted(reported.items())
    ]
    scores = [
        _score(settings) for item in originals.values() for settings in item["settings"].values()
    ]
    known = [score for score in scores if score is not None]
    results: dict[str, int] = {}
    for _, reading in readings.values():
        name = reading if reading in (*READ, "not mounted") else "unknown"
        results[name] = results.get(name, 0) + 1

    return {
        "folders_given": len(folders),
        "archives": len(archives),
        "totals": {
            key: {"bytes": totals[key], "at_least": partial or missing[key]} for key in TOTALS
        },
        "files": files,
        "files_at_least": partial or bool(selection_unknown),
        "groups": {
            name: {
                label: {
                    "files": row["files"],
                    "totals": {
                        key: {
                            "bytes": row["bytes"][key],
                            "at_least": partial or row["missing"][key],
                        }
                        for key in TOTALS
                    },
                }
                for label, row in sorted(rows.items())
            }
            for name, rows in groups.items()
        },
        "exceptions": {
            action: sum(found == action for _, _, found in exceptions)
            for action in ("keep-original", "stronger-setting", "other-resolution")
        },
        "measured": {
            "copies": len(scores),
            "with_preset_score": len(known),
            "lowest_preset_vmaf": min(known, default=None),
        },
        "checks": {
            "recovery_folders": len(recovery_folders),
            "last_check": max(checked, default=None),
            "files": results,
        },
        "problems_by_setting": by_setting,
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


def redacted(report: dict[str, Any], client: str | None = None) -> dict[str, Any]:
    """The report to give a client: only counts, sizes, dates and fixed sentences.

    Pass the client's name only when `report` was made from that client's folders alone.
    """
    keys = (
        "folders_given",
        "archives",
        "totals",
        "files",
        "files_at_least",
        "open_problem_reports",
        "incomplete",
        "caveat",
        "exceptions",
        "measured",
        "checks",
    )
    return {"report": "client", "client": client} | {key: report[key] for key in keys}


def _checks_text(checks: dict[str, Any]) -> list[str]:
    if not checks["last_check"]:
        return ["Last file check: none recorded in the folders given"]
    found = ", ".join(f"{count} {name}" for name, count in sorted(checks["files"].items()))
    return [f"Last file check: {checks['last_check'][:10]} ({found})", CHECKS_CAVEAT]


def _client_text(report: dict[str, Any]) -> str:
    least = "at least " if report["files_at_least"] else ""
    files, measured = report["files"], report["measured"]

    def size(key: str) -> str:
        total = report["totals"][key]
        return ("at least " if total["at_least"] else "") + _size(total["bytes"])

    held = sum(files[key] for key in ORDER if key != "original_deleted")
    lines = [
        "Archive report" + (f" for {report['client']}" if report["client"] else ""),
        "",
        "Originals, as the records say (not looked for now)",
        f"  Still kept: {least}{held}",
        f"  Deleted after copying: {least}{files['original_deleted']}",
        "",
        "Sizes",
        f"  Originals: {size('input')}",
        f"  Archived copies: {size('copies')}",
        f"  Freed by deleting originals: {size('freed')}",
        "",
        "Exceptions",
        f"  Planned to be kept as originals: {report['exceptions']['keep-original']}",
        "  Planned with their own setting: "
        f"{report['exceptions']['stronger-setting'] + report['exceptions']['other-resolution']}",
    ]
    lines += [f"  {FILES[key]}: {files[key]}" for key in ("kept", "skipped", "failed")]
    lines += [f"  {FILES['unfinished']}: {files['unfinished']}"]
    problems = report["open_problem_reports"]
    lines.append(
        f"  Open problem reports: {'at least ' if problems['at_least'] else ''}{problems['count']}"
    )
    lines += ["", "What was measured", f"  Copies made: {measured['copies']}"]
    if measured["lowest_preset_vmaf"] is None:
        lines.append("  Picture quality score: not recorded")
    else:
        lines.append(
            f"  Picture quality (VMAF, 0 to 100): the setting used for "
            f"{measured['with_preset_score']} of {measured['copies']} copies scored "
            f"{measured['lowest_preset_vmaf']:g} or more on test footage. "
            "Your own copies were not scored one by one."
        )
    lines += ["", *_checks_text(report["checks"]), ""]
    lines += [f"Incomplete: {reason}" for reason in report["incomplete"]]
    lines.append(report["caveat"])
    return "\n".join(lines)


def overview_text(report: dict[str, Any]) -> str:
    if report.get("report") == "client":
        return _client_text(report)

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
    for name, rows in report["groups"].items():
        lines.append(f"By {GROUPS[name]}:")
        for label, row in rows.items():
            sizes = "; ".join(
                f"{key.replace('_', ' ')} "
                f"{least(row['totals'][key]['at_least'])}{_size(row['totals'][key]['bytes'])}"
                for key in TOTALS
            )
            lines.append(_line(f"  {label} ({row['files']} files): {sizes}"))
    for item in report["problems_by_setting"]:
        verdict = (
            f"{item['copies_with_open_reports']} of {item['copies']} copies have an open report"
            if item["enough_to_compare"]
            else f"{item['copies_with_open_reports']} reported, {item['copies']} copies; fewer "
            f"than {MIN_COPIES}, so no conclusion"
        )
        lines.append(_line(f"Reports for {item['setting']}: {verdict}"))
    lines += _checks_text(report["checks"])
    lines += [f"Incomplete: {reason}" for reason in report["incomplete"]]
    for item in report.get("unread", []):
        lines.append(_line(f"Not read: {item['folder']}: {item['why']}"))
    for item in report.get("attention", []):
        lines.append(_line(f"{item['state']}: {item['source']}"))
    for item in report.get("problems", []):
        lines.append(_line(f"problem: {item['clip']} at {item['time']} s: {item['reason']}"))
    lines.append(report["caveat"])
    return "\n".join(lines)
