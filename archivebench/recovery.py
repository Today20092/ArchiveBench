"""Portable hash evidence. Nothing here imports job or cleanup decisions."""

import hashlib
import json
import ntpath
import os
import shutil
import unicodedata
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Any

from .archive import manifest_owned, read_manifest, safe
from .core import fingerprint
from .formats import retention
from .hashes import check_hash, file_hash
from .jobs import exceptions_by_file, validate_job
from .mux import suffix
from .presets import resolve_settings

ARCHIVED = ("verified", "original_deleted")
UNARCHIVED = ("keep_original", "not_worth_encoding", "pending", "failed", "unarchived")

GUIDE = """DaVinci Resolve recovery
Keep the original project and media. Work only in a separate project copy.
Run archivebench recovery check BUNDLE ARCHIVE against the restored folders.
Use only matching files. Restore missing or changed items from a trusted copy.
Match each Media Pool File Path by its full relative path below. Replace the
clip with the mapped file under ARCHIVE. Folder relinking alone may miss
changed names or containers. Keep originals for items without replacements.
Restore selected project files and sidecars from companions/ separately.
Save, close and reopen the copy. Check paths, online status, edits, duration,
grades, metadata, subclips, multicam, effects, proxies, audio tracks and sync.
These checks grant no editor acceptance or permission to delete originals.

Original -> archive (or recorded status)
"""


def _relative(name: str) -> str:
    if (
        not isinstance(name, str)
        or "\\" in name
        or any(
            part in ("", ".", "..") or ntpath.isreserved(part) or ":" in part
            for part in name.split("/")
        )
    ):
        raise ValueError("Expected a safe relative file name with forward slashes")
    return name


def _settings(settings: dict) -> dict:
    # Exclude arbitrary preset labels, notes, paths and benchmark metadata.
    return retention(settings) | {
        key: settings[key]
        for key in (
            "encoder",
            "quality",
            "pixel_format",
            "resolution",
            "container",
            "effort",
            "data_mode",
            "timecode_mode",
        )
        if key in settings
    }


def _saved_path(value: str) -> PurePath:
    """A folder as the system that wrote the archive names it, which may not be this one."""
    return PurePosixPath(value) if value.startswith("/") else PureWindowsPath(value)


def _find(folder: Path, name: str, taken: set[str]) -> str | None:
    """The name `name` has here. Copying to another system can change its letter case or how its
    accents are stored, so a single file that differs only that way counts unless it is `taken`.
    """

    def alike(part: str) -> str:
        return unicodedata.normalize("NFC", unicodedata.normalize("NFC", part).casefold())

    paths = [PurePosixPath()]
    for part in name.split("/"):
        parents, paths = paths, []
        for parent in parents:
            try:
                names = os.listdir(folder / parent)
            except FileNotFoundError, NotADirectoryError:
                continue
            paths += [parent / other for other in names if alike(other) == alike(part)]
    found = {str(path) for path in paths}
    if name in found:
        return name
    found -= taken
    return found.pop() if len(found) == 1 else None


def _snapshot(root: Path) -> tuple[PurePath, dict]:
    manifest = read_manifest(root)
    if not isinstance(manifest, dict) or "job" not in manifest:
        raise ValueError("Recovery requires a saved archive job manifest")
    job = manifest["job"]
    validate_job(job)
    # The archive may have moved since, even to another system; its records keep the old folders.
    source, saved_root = _saved_path(job["source_root"]), _saved_path(job["output_root"])
    base = resolve_settings(job["preset"])
    if (
        not source.is_absolute()
        or ".." in source.parts
        or source.is_relative_to(saved_root)
        or not manifest_owned(manifest, source, saved_root, base, job)
    ):
        raise ValueError("Job roots or settings differ from the archive manifest")

    def relative(value: str) -> str:
        return _relative(type(source)(value).relative_to(source).as_posix())

    selected = [_relative(name) for name in job.get("selected_files", [])]
    selection = [relative(value) for value in manifest.get("selected_sources", [])]
    if selected and not set(selection).issubset(selected):
        raise ValueError("Checkpoint outside job selection")
    names = selected or selection
    allowed = set(names)
    records = {}
    for record in manifest["records"]:
        name = relative(record["source"])
        if name in records or (allowed and name not in allowed):
            raise ValueError("Duplicate record or file outside selection")
        records[name] = record

    exceptions = exceptions_by_file(job, names or records)
    files = []
    reduction = 0
    known_sizes = True
    seen = set()
    for name in names or records:
        if name in seen:
            raise ValueError("Duplicate source")
        seen.add(name)
        record = records.get(name, {})
        status = record.get("status", "unarchived")
        row = {"source": name, "status": status}
        if status in ARCHIVED:
            exception = exceptions.get(name, {})
            settings = resolve_settings(exception.get("preset", job["preset"]))
            output = _relative(name + suffix(settings))
            safe(root / output, root)
            if (
                exception.get("action") == "keep-original"
                or record.get("settings") != settings
                or record["output"] != str(saved_root / output)
            ):
                raise ValueError("Mapping or settings differ from saved job")
            row.update(
                output=output,
                hash=record["output_hash"],
                source_hash=record["source_hash"],
                settings=_settings(settings),
            )
            before, after = record.get("source_bytes"), record.get("output_bytes")
            if all(type(size) is int and size >= 0 for size in (before, after)):
                reduction += before - after
            else:
                known_sizes = False
        elif status not in UNARCHIVED:
            raise ValueError("Unknown archive status")
        files.append(row)
    return source, {
        "settings": _settings(base),
        "files": files,
        "selection_known": bool(names),
        "saved_bytes": reduction if known_sizes else None,
    }


def _check(
    data: dict,
    root: Path,
    bundle: Path,
    sums: dict[str, list[str]] | None = None,
    unreadable: bool = False,
) -> dict[str, Any]:
    """Check every listed file. `sums` collects SHA-256 list lines of the matching ones.

    With `unreadable`, a file that the system cannot read is "unknown" instead of an error.
    """
    results = []
    duplicates = []
    originals = set()
    for group, folder in (("files", root), ("companions", bundle / "companions")):
        seen = set()
        hashes = {}
        taken = {row["output"] for row in data[group] if "output" in row}
        for row in data[group]:
            if group == "files":
                original = _relative(row["source"])
                if original in originals:
                    raise ValueError("Duplicate inventory source")
                originals.add(original)
                if row["status"] not in ARCHIVED:
                    if row["status"] not in UNARCHIVED or "output" in row:
                        raise ValueError("Invalid unarchived item")
                    results.append({"source": original, "status": row["status"]})
                    continue
                check_hash(row["source_hash"])
                if row["output"] != original + suffix(row["settings"]):
                    raise ValueError("Invalid inventory mapping")
            name = _relative(row["output"])
            if name in seen:
                raise ValueError("Duplicate inventory path")
            seen.add(name)
            expected = check_hash(row["hash"])
            found = None
            try:
                found = _find(folder, name, taken)
                path = safe(folder / (found or name), folder)
                status = "missing"
                if found and path.is_file():
                    taken.add(found)
                    also = None
                    if sums is not None and expected.startswith("blake3:"):
                        also = hashlib.sha256()
                    actual = file_hash(path, expected, also)
                    status = "match" if actual == expected else "changed"
                    if sums is not None and status == "match":
                        value = also.hexdigest() if also else actual
                        sums.setdefault(group, []).append(f"{value}  {found}\n")
                    # shortcut: equal files hashed with different algorithms are not reported as
                    # duplicates; hash both ways if a mixed archive ever needs that.
                    if actual in hashes:
                        duplicates.append(
                            {"group": group, "first": hashes[actual], "duplicate": name}
                        )
                    hashes.setdefault(actual, name)
            except OSError:
                if not unreadable:
                    raise
                status = "unknown"
            results.append({"group": group, "output": name, "status": status})
            if found not in (None, name):
                results[-1]["found_as"] = found
    counts = Counter(row["status"] for row in results)
    matched = (
        not counts["missing"]
        and not counts["changed"]
        and not counts["unknown"]
        and counts["match"] > len(data["companions"])
    )
    return {
        "project": data["project"],
        "checked_at": datetime.now(UTC).isoformat(),
        "ok": matched,
        "complete": matched and data["selection_known"] and not any(counts[s] for s in UNARCHIVED),
        "originals_needed": [r["source"] for r in results if r["status"] in UNARCHIVED],
        "selection_known": data["selection_known"],
        "counts": dict(counts),
        "duplicates": duplicates,
        "results": results,
    }


def export_inventory(
    archive: Path,
    bundle: Path,
    project: str,
    assets_from: Path | None = None,
    assets: tuple[str, ...] | list[str] = (),
    sha256_list: bool = False,
) -> dict[str, Any]:
    """Write only to a new folder. Publish the inventory after companion verification."""
    root, bundle = safe(archive), safe(bundle)
    if not project.strip() or "/" in _relative(project):
        raise ValueError("Use a project label without paths")
    try:
        source, data = _snapshot(root)
    except (KeyError, TypeError, AttributeError, IndexError) as error:
        raise ValueError("Malformed archive job manifest") from error
    if bundle.is_relative_to(root) or bundle.is_relative_to(source):
        raise ValueError("Choose a new folder outside the archive and originals")
    if bool(assets) != (assets_from is not None):
        raise ValueError("Use --assets-from with one --asset per file")
    copies = {}
    if assets_from is not None:
        base = safe(assets_from)
        for name in assets:
            path = safe(base / _relative(name), base)
            if not path.is_file() or name.casefold() in copies:
                raise ValueError("Select distinct regular companion files")
            copies[name.casefold()] = (name, path)
    from . import problems  # here, because problems.py builds on this module

    reports = problems.recovery_copy(root, data["files"])
    data.update(type="archive-recovery", version=2, project=project, companions=[])
    bundle.mkdir(parents=True)
    for name, path in copies.values():
        target = safe(bundle / "companions" / name, bundle)
        target.parent.mkdir(parents=True, exist_ok=True)
        expected = file_hash(path)
        with path.open("rb") as src, target.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        data["companions"].append({"output": name, "hash": expected})
    if reports:
        problems.save_reports(bundle, reports)
    sums = {} if sha256_list else None
    result = _check(data, root, bundle, sums)
    if any(
        row.get("group") == "companions" and row["status"] != "match" for row in result["results"]
    ):
        raise ValueError("Companion verification failed. Discard this incomplete recovery folder.")
    if sha256_list and (result["counts"].get("missing") or result["counts"].get("changed")):
        # A shorter list would pass `sha256sum -c` and hide the damaged file.
        raise ValueError(
            "A listed file is missing or changed, so no complete SHA-256 list is possible. "
            "Discard this recovery folder, then restore the file or export without --sha256-list."
        )
    for group, lines in (sums or {}).items():
        name = "archive.sha256" if group == "files" else "companions.sha256"
        with (bundle / name).open("x", encoding="utf-8", newline="\n") as stream:
            stream.writelines(lines)
    data.update(
        checked_at=result["checked_at"],
        counts=result["counts"],
        ok=result["ok"],
        complete=result["complete"],
    )
    for row, checked in zip(data["files"], result["results"]):
        if "output" in row:
            row["at_export"] = checked["status"]
    with (bundle / "relink.txt").open("x", encoding="utf-8") as stream:
        stream.write(GUIDE)
        for row in data["files"]:
            stream.write(f"{row['source']} -> {row.get('output', row['status'])}\n")
    with (bundle / "inventory.json").open("x", encoding="utf-8") as stream:
        json.dump({**data, "binding": fingerprint(data)}, stream, indent=2)
    return result


def _load(bundle: Path) -> dict:
    data = json.loads(safe(bundle / "inventory.json", bundle).read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or data.get("type") != "archive-recovery"
        or data.get("version") not in (1, 2)
        or data.pop("binding", None) != fingerprint(data)
    ):
        raise ValueError("Unsupported or changed recovery inventory")
    if data["version"] == 1:
        # Version 1 could only hold SHA-256 and named its fields after it.
        for row in (*data.get("files", []), *data.get("companions", [])):
            for old, new in (("sha256", "hash"), ("source_sha256", "source_hash")):
                if old in row:
                    row[new] = row.pop(old)
    return data


def recheck(bundle: Path, archive: Path) -> dict[str, Any]:
    """Read only. Never update an inventory to match changed media."""
    bundle = safe(bundle)
    try:
        return _check(_load(bundle), safe(archive), bundle)
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("Malformed recovery inventory") from error


def history(directory: Path, search: str = "") -> dict[str, Any]:
    """Search dated export snapshots without opening media."""
    entries = []
    for folder in sorted(safe(directory).iterdir()):
        folder = safe(folder)
        if not folder.is_dir() or not safe(folder / "inventory.json", folder).is_file():
            continue
        data = _load(folder)
        entry = {
            key: data.get(key)
            for key in (
                "project",
                "settings",
                "saved_bytes",
                "checked_at",
                "counts",
                "ok",
                "complete",
                "selection_known",
            )
        }
        entry["bundle"] = folder.name
        if search.casefold() in json.dumps(entry, ensure_ascii=False).casefold():
            entries.append(entry)
    return {"entries": entries}
