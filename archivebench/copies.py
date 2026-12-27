"""Read-only: which files in a folder are identical, and which ones a record shows are copies.

Only a full-file hash relates two files. A file name, size, date, bitrate or picture never does,
so without a matching record the lineage is unknown. Nothing here changes, encodes or removes.
"""

from collections import defaultdict
from pathlib import Path
from typing import Any

from .archive import EXTENSIONS, MANIFEST, read_manifest, safe
from .contents import _line, _look, _scan, _size
from .hashes import file_hash
from .recovery import ARCHIVED, _load

NOT_CHECKED = [
    "Near-duplicates: re-encodes, extracts, resized or rotated proxies and similar takes are not "
    "detected",
    "Storage that a file system shares between separate files (block cloning, deduplication)",
]


def _read_records(folder: Path) -> list[dict[str, Any]]:
    """The links one archive or recovery folder records, from its source to each copy."""
    try:
        if (folder / MANIFEST).exists():
            manifest = read_manifest(folder) or {}
            rows, hash_key = manifest.get("records", []), "output_hash"
        elif (folder / "inventory.json").exists():
            rows, hash_key = _load(safe(folder))["files"], "hash"
        else:
            raise ValueError(f"No {MANIFEST} or inventory.json in {folder}")
        return [
            {
                "record": str(folder),
                "status": row["status"],
                "source": str(row["source"]),
                "source_hash": row["source_hash"],
                "source_bytes": row.get("source_bytes"),
                "output_hash": row[hash_key] if row["status"] in ARCHIVED else None,
                "output_bytes": row.get("output_bytes") if row["status"] in ARCHIVED else None,
                "saving": row.get("saving"),
            }
            for row in rows
            if row["status"] in (*ARCHIVED, "not_worth_encoding")
        ]
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"Malformed records in {folder}") from error


def find_copies(source: Path, records: list[Path] | None = None) -> dict[str, Any]:
    """Every file under `source` with its identical files and what archive records say of it.

    `records` are archive output or recovery folders elsewhere; manifests inside `source` are
    read without being named.
    """
    root = safe(source)
    if not root.is_dir():
        raise NotADirectoryError(20, "Not a folder", str(source))
    rows: list[dict] = []
    problems: list[dict] = []
    _scan(root, rows, problems)

    def problem(name: str, kind: str, detail: str) -> None:
        problems.append({"path": name, "problem": kind, "detail": detail})

    links: list[dict] = []
    named = [safe(folder) for folder in records or []]
    for folder in named:
        links += _read_records(folder)
    found = [(root / row["path"]).parent for row in rows if Path(row["path"]).name == MANIFEST]
    for folder in found:
        if folder not in named:
            try:
                links += _read_records(folder)
            except (OSError, ValueError) as error:
                problem((folder / MANIFEST).relative_to(root).as_posix(), "record", str(error))

    cache: dict[tuple[Path, bool], str | None] = {}

    def hashed(path: Path, like: str | None = None) -> str | None:
        """The file's hash, or None and a problem when it cannot be read unchanged."""
        key = path, like is not None and ":" not in like
        if key not in cache:
            cache[key] = None
            before, trouble = _look(path, path.parent)
            try:
                if before:
                    value = file_hash(path, like)
                    after = path.stat()
                    if (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns):
                        cache[key] = value
                    else:
                        trouble = "changed", "Changed while it was read"
            except OSError as error:
                trouble = "unreadable", error.strerror or str(error)
            if trouble:
                problem(path.name if path.parent == root else str(path), *trouble)
        return cache[key]

    # One entry per stored file; its other hard-linked names follow it.
    stored: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        stored[row.get("same_data_as", row["path"])].append(row)
    sizes: dict[int, list[str]] = defaultdict(list)
    for name, names in stored.items():
        if names[0]["bytes"]:
            sizes[names[0]["bytes"]].append(name)

    identical = []
    hashes: dict[str, str] = {}
    for size, same_size in sorted(sizes.items()):
        if len(same_size) < 2:
            continue
        content: dict[str, list[str]] = defaultdict(list)
        for name in same_size:
            if value := hashed(root / name):
                hashes[name] = value
                content[value].append(name)
        identical += [
            {
                "bytes": size,
                "hash": value,
                "paths": sorted(row["path"] for name in group for row in stored[name]),
            }
            for value, group in content.items()
            if len(group) > 1
        ]

    # A recorded size only narrows what to read; recovery inventories hold none, so read all video.
    known = {link[key] for link in links for key in ("source_bytes", "output_bytes")}
    unsized = any(
        link[f"{side}_bytes"] is None and link[f"{side}_hash"]
        for link in links
        for side in ("source", "output")
    )
    recorded = {link[key] for link in links for key in ("source_hash", "output_hash") if link[key]}
    # recorded hash -> stored files here with that content
    here: dict[str, list[str]] = defaultdict(list)
    if recorded:
        algorithms = {":" in value: value for value in recorded}
        for name, names in stored.items():
            size = names[0]["bytes"]
            video = Path(name).suffix.lower() in EXTENSIONS
            if size and (size in known or unsized and video):
                for like in algorithms.values():
                    value = hashed(root / name, like)
                    if value and value in recorded:
                        here[value].append(name)
                if value := hashed(root / name):
                    hashes[name] = value

    made_from: dict[str, list[dict]] = defaultdict(list)
    for link in links:
        if link["output_hash"]:
            made_from[link["output_hash"]].append(link)

    def origins(link: dict, seen: frozenset = frozenset()) -> list[list[dict]]:
        """Chains from this record back to sources that no record shows to be copies."""
        earlier = [
            chain
            for parent in made_from.get(link["source_hash"], [])
            if parent["source_hash"] not in seen
            for chain in origins(parent, seen | {link["source_hash"]})
        ]
        return [[link, *chain] for chain in earlier] or [[link]]

    def holding(link: dict) -> list[str]:
        """Where the record's source content still is: here, or at the path it names."""
        if names := here.get(link["source_hash"]):
            return sorted(row["path"] for name in names for row in stored[name])
        path = Path(link["source"])
        if path.is_absolute() and path.is_file():
            if hashed(path, link["source_hash"]) == link["source_hash"]:
                return [str(path)]
        return []

    files: dict[str, dict[str, Any]] = {
        row["path"]: {
            "path": row["path"],
            "bytes": row["bytes"],
            **({"same_data_as": row["same_data_as"]} if "same_data_as" in row else {}),
            "hash": hashes.get(row.get("same_data_as", row["path"])),
            "lineage": "unknown",
        }
        for row in rows
    }
    warnings = []
    for value, names in here.items():
        paths = sorted(row["path"] for name in names for row in stored[name])
        for link in made_from.get(value, []):
            better: list[str] = []
            # The oldest source that still exists, from the longest chain of records.
            for chain in sorted(origins(link), key=len, reverse=True):
                for step in reversed(chain):
                    if better := holding(step):
                        break
                if better:
                    break
            for path in paths:
                item = files[path]
                item["lineage"] = "compressed_copy"
                item.setdefault("records", []).append(
                    {"record": link["record"], "source": link["source"]}
                )
                earlier = next((w for w in warnings if w["path"] == path), None)
                if earlier:
                    earlier["better_source"] = sorted({*earlier["better_source"], *better})
                else:
                    warnings.append({"path": path, "better_source": better, "of": link["source"]})
            for source_path in better:
                if source_path in files:
                    copies = files[source_path].setdefault("copies", [])
                    copies[:] = sorted({*copies, *paths})
    for warning in warnings:
        original = warning.pop("of")
        warning["message"] = "A record shows this is already a compressed copy. " + (
            f"Compress a better source instead: {', '.join(warning['better_source'])}"
            if warning["better_source"]
            else f"Its recorded source, {original}, was not found"
        )
    for link in links:
        if link["status"] == "not_worth_encoding":
            saving = "" if link["saving"] is None else f" ({link['saving']:.0%})"
            for name in here.get(link["source_hash"], []):
                for row in stored[name]:
                    files[row["path"]]["note"] = (
                        f"An earlier run found that compressing this saved too little{saving}"
                    )

    return {
        "source": str(root),
        "status": "incomplete" if problems else "complete",
        "records": sorted({link["record"] for link in links}),
        "logical_bytes": sum(row["bytes"] for row in rows),
        "disk_bytes": sum(names[0]["bytes"] for names in stored.values()),
        "identical": identical,
        "warnings": sorted(warnings, key=lambda warning: warning["path"]),
        "files": list(files.values()),
        "problems": problems,
        "not_checked": NOT_CHECKED,
        "basis": "Identical means equal full-file hashes. File sizes, not disk allocation; a hard "
        "link is counted once. Lineage comes only from archive records.",
        # Names come from the folder and its records, which anyone could have written.
        "untrusted_fields": [
            "files[].path",
            "files[].records[].source",
            "identical[].paths",
            "warnings[].path",
            "warnings[].message",
            "warnings[].better_source",
            "problems[].path",
            "problems[].detail",
        ],
    }


def copies_text(report: dict[str, Any]) -> str:
    """The same report for a person."""
    files = report["files"]
    lines = [
        f"Folder: {report['source']} ({report['status']})",
        f"{len(files)} files, {_size(report['logical_bytes'])} by path, "
        f"{_size(report['disk_bytes'])} on disk (hard links counted once)",
        f"\nIdentical files (full-file hash): {len(report['identical'])} sets",
    ]
    for group in report["identical"]:
        lines.append(f"  {_size(group['bytes'])} each:")
        lines += [f"    {_line(path)}" for path in group["paths"]]
    lines.append(f"\nAlready compressed copies (from records): {len(report['warnings'])}")
    lines += [f"  {_line(w['path'])}: {_line(w['message'])}" for w in report["warnings"]]
    lines += [f"  {_line(f['path'])}: {f['note']}" for f in files if "note" in f]
    unknown = sum(f["lineage"] == "unknown" for f in files)
    lines.append(f"\nNo record says what {unknown} files were made from: lineage unknown.")
    if report["problems"]:
        lines.append("\nNot fully checked:")
        lines += [f"  {_line(p['path'])}: {_line(p['detail'])}" for p in report["problems"]]
    lines.append("\nNot done:")
    lines += [f"  {item}" for item in report["not_checked"]]
    lines.append(report["basis"] + " Every path is listed; nothing was changed.")
    return "\n".join(lines)
