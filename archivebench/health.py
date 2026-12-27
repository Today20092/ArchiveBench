"""What is known today about the files of a recovery bundle, and a restore rehearsal.

The inventory and the media are only read. Nothing here approves, repairs or deletes.
"""

import json
import os
import shutil
from datetime import date
from pathlib import Path
from typing import Any

from .archive import safe
from .core import fingerprint, save
from .hashes import check_hash, file_hash
from .locks import locked
from .problems import list_reports
from .recovery import _check, _find, _load, _relative

FILE = "checks.json"
# A recorded result of actually reading a file; "not mounted" and "unknown" are not.
READ = ("match", "changed", "missing")
LABELS = {"match": "verified now", "changed": "changed or corrupt"}


def _records(bundle: Path, binding: str) -> list[dict[str, Any]]:
    path = safe(bundle / FILE, bundle)
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError(f"Unsupported {FILE}; it was left unchanged")
    if any(row["inventory"] != binding for row in data["checks"]):
        raise ValueError(f"{FILE} belongs to another inventory; it was left unchanged")
    return data["checks"]


def _mounted(root: Path) -> str:
    """An unmounted drive is an absent folder or an empty mount point."""
    if not root.is_dir():
        return "not mounted"
    try:
        with os.scandir(root) as entries:
            return "mounted" if any(entries) else "not mounted"
    except OSError:
        return "unknown"


def _reports(root: Path) -> dict[str, list[dict[str, Any]]]:
    """The owner's standing problem reports, by archived file."""
    found: dict[str, list[dict[str, Any]]] = {}
    for report in list_reports(root)["reports"]:
        current = report["history"][-1]
        if not current.get("retracted"):
            found.setdefault(report["clip"], []).append(
                {key: current[key] for key in ("kind", "reason") if key in current}
            )
    return found


def check(
    bundle: Path, archive: Path, record: bool = False, next_review: str | None = None
) -> dict[str, Any]:
    """Read the files now and compare with earlier records. Writes only when `record` is true."""
    bundle, root = safe(bundle), safe(archive)
    if next_review is not None:
        if not record:
            raise ValueError("A review date is kept in the check record; add --record")
        if date.fromisoformat(next_review) <= date.today():
            raise ValueError("Choose a review date after today")
    data = _load(bundle)
    binding = fingerprint(data)
    state = _mounted(root)
    now = _check(data, root, bundle, unreadable=True)
    records = _records(bundle, binding)
    reports = _reports(root) if state == "mounted" else {}

    readings, files = {}, []
    for row in now["results"]:
        if "output" not in row:
            files.append(row)
            continue
        group, name = row["group"], row["output"]
        key = f"{group}/{name}"
        reading = state if group == "files" and state != "mounted" else row["status"]
        readings[key] = reading
        history = [(old["checked_at"], old["files"].get(key)) for old in records]
        history.append((now["checked_at"], reading))
        reads = [item for item in history if item[1] in READ]
        status = LABELS.get(reading, reading)
        if reading not in READ and reads:
            if reads[-1][1] == "match":
                status = "verified earlier"
            elif reads[-1][1] == "changed":
                status = "changed or corrupt"
        found = reports.get(row.get("found_as", name), []) if group == "files" else []
        files.append(
            row
            | {
                "status": status,
                "now": reading,
                "last_verified": next((at for at, s in reversed(reads) if s == "match"), None),
                "changed_on": next((at for at, s in reads if s == "changed"), None),
                "problem_reports": found,
                "playback": "problem reported"
                if any(item.get("reason") == "playback" for item in found)
                else "unknown",
            }
        )

    if record:
        entry = {"checked_at": now["checked_at"], "inventory": binding, "files": readings}
        if next_review:
            entry["next_review"] = next_review
        with locked(bundle):
            # Read again under the lock, so that a second run's record is kept.
            save(
                safe(bundle / FILE, bundle),
                {"version": 1, "checks": [*_records(bundle, binding), entry]},
            )
        records.append(entry)

    listed = [row for row in files if "now" in row]
    reading = [row["now"] for row in listed]
    failed = any(row["status"] == "changed or corrupt" for row in listed)
    unread = any(value in ("not mounted", "unknown") for value in reading)
    if "missing" in reading or now["originals_needed"]:
        completeness = "incomplete"
    elif unread or not now["selection_known"]:
        completeness = "unknown"
    else:
        completeness = "complete"
    matched = all(value == "match" for value in reading)
    review = next((old["next_review"] for old in reversed(records) if "next_review" in old), None)
    return {
        "project": now["project"],
        "checked_at": now["checked_at"],
        "recorded": record,
        "archive": state,
        "ok": now["ok"] and matched,
        "integrity": "failed" if failed else "verified now" if matched else "unknown",
        "completeness": completeness,
        "decoding": "not checked",
        "playback": "problem reported"
        if any(row["playback"] == "problem reported" for row in listed)
        else "unknown",
        "next_review": review,
        "review_due": bool(review) and date.fromisoformat(review) <= date.today(),
        "originals_needed": now["originals_needed"],
        "files": files,
    }


def _overlaps(one: Path, other: Path) -> bool:
    """Whether either folder holds the other, also when the disk ignores letter case."""

    def holds(outer: Path, inner: Path) -> bool:
        return inner.is_relative_to(outer) or (
            outer.exists()
            and any(p.exists() and p.samefile(outer) for p in (inner, *inner.parents))
        )

    return holds(one, other) or holds(other, one)


def rehearse(bundle: Path, archive: Path, target: Path, names: list[str]) -> dict[str, Any]:
    """Copy the chosen files into a new or empty folder and check their hashes there.

    `names` are sources as the inventory lists them, or `companions/NAME`.
    """
    bundle, root, target = safe(bundle), safe(archive), safe(target)
    data = _load(bundle)
    if _overlaps(target, root) or _overlaps(target, bundle):
        raise ValueError("Choose a target outside the archive and the recovery folder")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ValueError("The target must be a new or empty folder")
    if _mounted(root) != "mounted":
        raise ValueError("The archive folder is not mounted or cannot be read")

    choices = {}
    for row in data["files"]:
        if "output" in row:
            choices[row["source"]] = (root, "", row)
    for row in data["companions"]:
        choices[f"companions/{row['output']}"] = (bundle / "companions", "companions/", row)
    if not names or (unknown := [name for name in names if name not in choices]):
        raise ValueError(
            f"No restorable file named: {', '.join(unknown)}"
            if names
            else "Choose at least one file"
        )

    plan = []
    for name in dict.fromkeys(names):
        folder, prefix, row = choices[name]
        output = _relative(row["output"])
        taken = {other["output"] for _, at, other in choices.values() if at == prefix}
        found = _find(folder, output, taken)
        source = safe(folder / found, folder) if found else None
        plan.append((name, source, prefix + (found or output), check_hash(row["hash"])))

    needed = sum(source.stat().st_size for _, source, _, _ in plan if source and source.is_file())
    existing = next(path for path in (target, *target.parents) if path.exists())
    if needed > shutil.disk_usage(existing).free:
        raise ValueError(f"Not enough free space: {needed} bytes are needed")

    target.mkdir(parents=True, exist_ok=True)
    results = []
    for name, source, output, expected in plan:
        status = "missing"
        if source and source.is_file():
            copy = safe(target / output, target)
            if copy.exists():
                status = "name already taken on this disk"
            else:
                copy.parent.mkdir(parents=True, exist_ok=True)
                # An interrupted copy keeps this ending, so it never looks finished.
                partial = copy.with_name(copy.name + ".partial")
                with source.open("rb") as src, partial.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                partial.rename(copy)
                status = (
                    "verified" if file_hash(copy, expected) == expected else "changed or corrupt"
                )
        results.append({"file": name, "copy": output, "status": status})
    return {
        "ok": all(row["status"] == "verified" for row in results),
        "target": str(target),
        "files": results,
        "decoding": "not checked",
        "playback": "unknown",
    }
