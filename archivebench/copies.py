"""Read-only: which files in a folder are identical, and which ones a record shows are copies.

Only a full-file hash relates two files. A file name, size, date, bitrate or picture never does,
so without a matching record the lineage is unknown. Nothing here changes, encodes or removes.
"""

import hashlib
import os
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .archive import EXTENSIONS, MANIFEST, candidates, read_manifest, safe
from .contents import _line, _look, _scan, _size
from .hashes import file_hash
from .recovery import ARCHIVED, _load

NOT_CHECKED = [
    "Near-duplicates: re-encodes, extracts, resized or rotated proxies and similar takes are not "
    "detected. Each has another hash than the file it came from, so nothing is proven about it",
    "Storage that a file system shares between separate files (block cloning, deduplication)",
]


def _read_records(folder: Path, every: bool = False) -> list[dict[str, Any]]:
    """The links one archive or recovery folder records, from its source to each copy.

    `every` also returns files without a finished result, whose source hash is known.
    """
    try:
        identities: dict[str, str] = {}
        if (folder / MANIFEST).exists():
            manifest = read_manifest(folder) or {}
            rows, hash_key = manifest.get("records", []), "output_hash"
            job = manifest.get("job") or {}
            for name, value in job.get("source_identities", {}).items():
                identities[str(Path(job["source_root"]) / name)] = value
        elif (folder / "inventory.json").exists():
            rows, hash_key = _load(safe(folder))["files"], "hash"
        else:
            raise ValueError(f"No {MANIFEST} or inventory.json in {folder}")
        return [
            {
                "record": str(folder),
                "status": row["status"],
                "source": str(row["source"]),
                "source_identity": identities.get(str(row["source"])),
                "output": str(row.get("output", "")),
                "source_hash": row["source_hash"],
                "source_bytes": row.get("source_bytes"),
                "output_hash": row[hash_key] if row["status"] in ARCHIVED else None,
                "output_bytes": row.get("output_bytes") if row["status"] in ARCHIVED else None,
                "saving": row.get("saving"),
            }
            for row in rows
            if every or row["status"] in (*ARCHIVED, "not_worth_encoding")
        ]
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"Malformed records in {folder}") from error


class _Hashes:
    """Whole-file hashes, each file read once. `both` maps SHA-256 to BLAKE3 of the same bytes."""

    def __init__(self, problem: Callable[[Path, str, str], None]) -> None:
        self.problem = problem
        self.both: dict[str, str] = {}
        self._read: dict[tuple[Path, bool], str | None] = {}

    def __call__(self, path: Path, like: str | None = None) -> str | None:
        """The hash in the algorithm of `like`, or None and a problem when it cannot be read."""
        old = like is not None and ":" not in like
        if (path, old) not in self._read:
            self._read[path, old] = None
            before, trouble = _look(path, path.parent)
            try:
                if before:
                    sha = hashlib.sha256() if old else None
                    value = file_hash(path, also=sha)
                    after = path.stat()
                    if (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns):
                        self._read[path, False] = value
                        if sha:
                            self._read[path, True] = sha.hexdigest()
                            self.both[sha.hexdigest()] = value
                    else:
                        trouble = "changed", "Changed while it was read"
            except OSError as error:
                trouble = "unreadable", error.strerror or str(error)
            if trouble:
                self.problem(path, *trouble)
        return self._read[path, old]


class _Lineage:
    """Which record made the source of which other record.

    Records of different hash algorithms join only through a file that was read with both.
    """

    def __init__(self, links: list[dict], both: dict[str, str]) -> None:
        self.both = both
        self.known = both.keys() | set(both.values())
        self.made_from: dict[str, list[dict]] = defaultdict(list)
        self.by_size: dict[tuple[bool, int], list[dict]] = defaultdict(list)
        for link in links:
            if made := link["output_hash"]:
                self.made_from[self.one(made)].append(link)
                if link["output_bytes"] and made not in self.known:
                    self.by_size[":" in made, link["output_bytes"]].append(link)

    def one(self, value: str) -> str:
        """One name for content whose two hashes are both known."""
        return self.both.get(value, value)

    def origins(self, link: dict, seen: frozenset = frozenset()) -> list[list[dict]]:
        """Chains from this record back to sources that no record shows to be copies."""
        made = self.one(link["source_hash"])
        earlier = [
            chain
            for parent in self.made_from.get(made, [])
            if self.one(parent["source_hash"]) not in seen
            for chain in self.origins(parent, seen | {made})
        ]
        return [[link, *chain] for chain in earlier] or [[link]]

    def unproven(self, link: dict) -> list[dict[str, str]]:
        """Records that may name this source as their copy: equal size, but another algorithm."""
        value, size = link["source_hash"], link["source_bytes"]
        if not size or value in self.known or value in self.made_from:
            return []
        return [
            {"record": other["record"], "source": other["source"]}
            for other in self.by_size.get((":" not in value, size), [])
        ]


UNPROVEN = (
    " It is not proven whether that source was itself a compressed copy: another record names a "
    "file of its size, but with another hash algorithm, and no file is left or was read that has "
    "both hashes."
)


def _read_shared(links: list[dict], hashed: _Hashes) -> None:
    """Read the files, at the paths records name, that can join records of two algorithms."""
    ends = {
        side: {
            (link[f"{side}_hash"], link[f"{side}_bytes"], link[side])
            for link in links
            if link[f"{side}_hash"]
        }
        for side in ("source", "output")
    }
    for side, other in (("source", "output"), ("output", "source")):
        sizes = {(":" in value, size) for value, size, _ in ends[other]}
        for value, size, name in sorted(ends[side], key=str):
            new, path = ":" in value, Path(name)
            if (
                ((not new, size) in sizes or (not new, None) in sizes or size is None)
                and any(algorithm != new for algorithm, _ in sizes)
                and path.is_absolute()
                and path.is_file()
                and size in (None, path.stat().st_size)
            ):
                hashed(path, "sha256")  # Reads both hashes.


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

    hashed = _Hashes(
        lambda path, *trouble: problem(path.name if path.parent == root else str(path), *trouble)
    )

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
        # SHA-256 first, because that read gives both hashes.
        algorithms = sorted({":" in value: value for value in recorded}.items())
        for name, names in stored.items():
            size = names[0]["bytes"]
            video = Path(name).suffix.lower() in EXTENSIONS
            if size and (size in known or unsized and video):
                for _, like in algorithms:
                    value = hashed(root / name, like)
                    if value and value in recorded:
                        here[value].append(name)
                if value := hashed(root / name):
                    hashes[name] = value

    _read_shared(links, hashed)
    lineage = _Lineage(links, hashed.both)
    for value in [value for value in here if lineage.one(value) != value]:
        same = here.pop(value)
        here[lineage.one(value)] = list(dict.fromkeys([*here[lineage.one(value)], *same]))

    def holding(link: dict) -> list[str]:
        """Where the record's source content still is: here, or at the path it names."""
        if names := here.get(lineage.one(link["source_hash"])):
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
    warnings: list[dict[str, Any]] = []
    for value, names in here.items():
        paths = sorted(row["path"] for name in names for row in stored[name])
        for link in lineage.made_from.get(value, []):
            better: list[str] = []
            chains = lineage.origins(link)
            unproven = [item for chain in chains for item in lineage.unproven(chain[-1])]
            # The oldest source that still exists, from the longest chain of records.
            for chain in sorted(chains, key=len, reverse=True):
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
                    earlier = {"path": path, "better_source": better, "of": link["source"]}
                    warnings.append(earlier)
                if unproven:
                    earlier["unproven"] = [*earlier.get("unproven", []), *unproven]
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
        if "unproven" in warning:
            warning["message"] += "." + UNPROVEN
    for link in links:
        if link["status"] == "not_worth_encoding":
            saving = "" if link["saving"] is None else f" ({link['saving']:.0%})"
            for name in here.get(lineage.one(link["source_hash"]), []):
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
            "warnings[].unproven[].source",
            "problems[].path",
            "problems[].detail",
        ],
    }


def job_copies(job: dict[str, Any], records: list[Path] | None = None) -> dict[str, Any]:
    """Selected files that a record shows are compressed copies, or that are identical.

    A warning only; empty when there is nothing to say. Reads the records inside the project, in
    the job's destination and in `records`. Hashes a whole file only when its size matches a
    recorded copy, or its size and samples match another selected file, and no record holds the
    hash already.
    """
    from .progressive import fast_source_fingerprint

    source, output = safe(Path(job["source_root"])), safe(Path(job["output_root"]))
    unchecked: list[dict[str, str]] = []
    links: list[dict] = []
    named = list(dict.fromkeys(safe(folder) for folder in records or []))
    for folder in named:
        links += _read_records(folder, every=True)
    found = [Path(folder) for folder, _, files in os.walk(source) if MANIFEST in files]
    if (output / MANIFEST).exists():
        found.append(output)
    for folder in dict.fromkeys(found):
        if folder not in named:
            try:
                links += _read_records(folder, every=True)
            except (OSError, ValueError) as error:
                unchecked.append({"record": str(folder), "reason": str(error)})

    names = job.get("selected_files") or [
        path.relative_to(source).as_posix()
        for path in candidates(source)
        if not path.is_relative_to(output)
    ]
    entries = {}
    for name in names:
        if not (source / name).exists():
            continue  # Preflight decides whether a missing file is a finished deletion.
        entry, trouble = _look(source / name, source)
        if entry and entry.st_size:
            entries[name] = entry
        elif trouble:
            unchecked.append({"file": name, "reason": trouble[1]})

    hashed = _Hashes(
        lambda path, _, detail: unchecked.append(
            {"file": path.relative_to(source).as_posix(), "reason": detail}
        )
    )
    samples: dict[str, str | None] = {}

    def sampled(name: str) -> str | None:
        if name not in samples:
            samples[name] = None
            try:
                samples[name] = fast_source_fingerprint(source / name)
            except OSError as error:
                unchecked.append({"file": name, "reason": error.strerror or str(error)})
        return samples[name]

    from_source = defaultdict(list)
    for link in links:
        from_source[link["source"]].append(link)

    def recorded(name: str) -> list[str]:
        """Hashes a record holds for this path, while its size and samples are the recorded ones."""
        return [
            link["source_hash"]
            for link in from_source.get(str(source / name), [])
            if link["source_bytes"] == entries[name].st_size
            and link["source_identity"]
            and link["source_identity"] == sampled(name)
        ]

    def content(name: str, like: str | None) -> str | None:
        new = like is None or ":" in like
        known = [value for value in recorded(name) if (":" in value) == new]
        return known[0] if known else hashed(source / name, like)

    copies = [link for link in links if link["output_hash"]]
    by_size: dict[int, list[dict]] = defaultdict(list)
    for link in copies:
        if link["output_bytes"]:
            by_size[link["output_bytes"]].append(link)
    for folder in sorted({link["record"] for link in copies if not link["output_bytes"]}):
        # Without sizes, every selected file would have to be read.
        reason = "Holds no file sizes; `archivebench copies FOLDER --records RECORD` checks it"
        unchecked.append({"record": folder, "reason": reason})

    matched = []
    for name, entry in entries.items():
        same_size = by_size.get(entry.st_size, [])
        # SHA-256 first, because that read gives both hashes.
        for link in sorted(same_size, key=lambda link: ":" in link["output_hash"]):
            if content(name, link["output_hash"]) == link["output_hash"]:
                matched.append((name, link))
    lineage = _Lineage(copies, hashed.both)
    warnings: list[dict[str, Any]] = []
    for name, link in matched:
        chains = lineage.origins(link)
        original = max(chains, key=len)[-1]["source"]
        unproven = [item for chain in chains for item in lineage.unproven(chain[-1])]
        warnings.append(
            {
                "kind": "compressed_copy",
                "paths": [name],
                "record": link["record"],
                "original": original,
                **({"unproven": unproven} if unproven else {}),
                "message": f"{name} is already a compressed copy of {original}, by the record in "
                f"{link['record']}. Compressing it again loses more quality."
                + (UNPROVEN if unproven else ""),
            }
        )

    sizes: dict[int, list[str]] = defaultdict(list)
    for name, entry in entries.items():
        sizes[entry.st_size].append(name)
    for size, same_size in sizes.items():
        # Different samples prove different files; equal ones only choose what to read.
        alike: dict[str, list[str]] = defaultdict(list)
        for name in same_size if len(same_size) > 1 else []:
            if sample := sampled(name):
                alike[sample].append(name)
        for group in alike.values():
            # Two names of one stored file need no hash.
            stored: dict[tuple[int, int], list[str]] = defaultdict(list)
            for name in group:
                stored[entries[name].st_dev, entries[name].st_ino].append(name)
            equal: dict[str, list[str]] = defaultdict(list)
            if len(stored) == 1:
                equal[""] = group
            else:
                like = next((value for name in group for value in recorded(name)), None)
                for same in stored.values():
                    if value := content(same[0], like):
                        equal[value] += same
            for paths in equal.values():
                if len(paths) > 1:
                    warnings.append(
                        {
                            "kind": "identical",
                            "paths": sorted(paths),
                            "bytes": size,
                            "message": f"{len(paths)} selected files are identical, and each would "
                            f"be compressed: {', '.join(sorted(paths))}.",
                        }
                    )
    if not warnings and not unchecked:
        return {}
    return {
        "warnings": warnings,
        "unchecked": unchecked,
        "basis": "Nothing was skipped or changed. Only equal full-file hashes count, so a file "
        "without a warning has an unknown past, not a proven one.",
    }


def job_copies_lines(found: dict[str, Any]) -> list[str]:
    """What `job_copies` found, one line each."""
    lines = [f"Warning: {_line(item['message'])}" for item in found.get("warnings", [])]
    lines += [
        f"Copies not checked: {_line(item.get('file') or item['record'])}: {_line(item['reason'])}"
        for item in found.get("unchecked", [])
    ]
    return lines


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
