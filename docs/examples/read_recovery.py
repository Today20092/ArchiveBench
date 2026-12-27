"""Read a recovery inventory and check an archive against it, without ArchiveBench.

    python read_recovery.py BUNDLE ARCHIVE

Needs Python 3.13 or newer, and the `blake3` package for "blake3:" hashes. It only reads. It prints
the same conclusions as `archivebench recovery check`, without the time of the check. Exit codes:
0 ok, 1 a file is missing or changed or none matched, 2 the inventory is refused.
The format is described in ../recovery-inventory.md.
"""

import contextlib
import hashlib
import json
import ntpath
import os
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path, PurePosixPath

ARCHIVED = ("verified", "original_deleted")
UNARCHIVED = ("keep_original", "not_worth_encoding", "pending", "failed", "unarchived")


def load(bundle: Path) -> dict:
    data = json.loads(inside(bundle, "inventory.json").read_text(encoding="utf-8"))
    if data.get("type") != "archive-recovery" or data.get("version") not in (1, 2):
        raise ValueError("Unsupported inventory")
    # The binding detects accidental edits. It is not a signature.
    binding = data.pop("binding", None)
    if binding != hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest():
        raise ValueError("Changed inventory")
    return data


def relative(name: str) -> str:
    if "\\" in name or any(
        part in ("", ".", "..") or ":" in part or ntpath.isreserved(part)
        for part in name.split("/")
    ):
        raise ValueError(f"Unsafe file name: {name!r}")
    return name


def inside(folder: Path, name: str) -> Path:
    """The file below `folder`; refuses links, which could lead anywhere."""
    path = (folder / relative(name)).absolute()
    if any(part.is_symlink() or os.path.isjunction(part) for part in (path, *path.parents)):
        raise ValueError(f"Linked path: {path}")
    if not path.resolve().is_relative_to(folder.resolve()):
        raise ValueError(f"Outside the chosen folder: {name!r}")
    return path


def alike(part: str) -> str:
    """A name without its letter case and the way its accents are stored."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", part).casefold())


def find(folder: Path, name: str, taken: set[str]) -> str | None:
    """The name `name` has here: itself, or else the only file that is alike and not `taken`."""
    paths = [PurePosixPath()]
    for part in name.split("/"):
        parents, paths = paths, []
        for parent in parents:
            with contextlib.suppress(FileNotFoundError, NotADirectoryError):
                names = os.listdir(folder / parent)
                paths += [parent / other for other in names if alike(other) == alike(part)]
    found = {str(path) for path in paths}
    if name in found:
        return name
    found -= taken
    return found.pop() if len(found) == 1 else None


def parse(recorded: str) -> tuple[str, str]:
    """Algorithm and hex digits. A hash without a name is SHA-256."""
    found = re.fullmatch(r"(blake3:)?([0-9a-f]{64})", recorded)
    if not found:
        raise ValueError(f"Missing, damaged or unknown hash: {recorded!r}")
    return ("blake3" if found[1] else "sha256"), found[2]


def hash_file(path: Path, algorithm: str) -> str:
    if algorithm == "blake3":
        from blake3 import blake3 as new
    else:
        new = hashlib.sha256
    value = new()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            value.update(block)
    return value.hexdigest()


def check(bundle: Path, archive: Path) -> dict:
    data = load(bundle)
    old = data["version"] == 1
    results, duplicates = [], []
    for group, folder in (("files", archive), ("companions", bundle / "companions")):
        sources, outputs, hashes = set(), set(), {}
        taken = {row["output"] for row in data[group] if "output" in row}
        for row in data[group]:
            if group == "files":
                source = relative(row["source"])
                if source in sources:
                    raise ValueError("Duplicate source")
                sources.add(source)
                if row["status"] not in ARCHIVED:
                    if row["status"] not in UNARCHIVED or "output" in row:
                        raise ValueError("Invalid unarchived item")
                    results.append({"source": source, "status": row["status"]})
                    continue
                parse(row["source_sha256" if old else "source_hash"])
                if row["output"] != f"{source}.archive.{row['settings'].get('container', 'mkv')}":
                    raise ValueError("Invalid mapping")
            name = relative(row["output"])
            if name in outputs:
                raise ValueError("Duplicate path")
            outputs.add(name)
            algorithm, expected = parse(row["sha256" if old else "hash"])
            found = find(folder, name, taken)
            path = inside(folder, found or name)
            status = "missing"
            if found and path.is_file():
                taken.add(found)
                actual = hash_file(path, algorithm)
                status = "match" if actual == expected else "changed"
                first = hashes.setdefault((algorithm, actual), name)
                if first != name:
                    duplicates.append({"group": group, "first": first, "duplicate": name})
            results.append({"group": group, "output": name, "status": status})
            if found not in (None, name):
                results[-1]["found_as"] = found
    counts = Counter(row["status"] for row in results)
    ok = (
        not counts["missing"]
        and not counts["changed"]
        and counts["match"] > len(data["companions"])  # at least one archived file matched
    )
    return {
        "project": data["project"],
        "ok": ok,
        "complete": ok and data["selection_known"] and not any(counts[s] for s in UNARCHIVED),
        "originals_needed": [r["source"] for r in results if r["status"] in UNARCHIVED],
        "selection_known": data["selection_known"],
        "counts": dict(counts),
        "duplicates": duplicates,
        "results": results,
    }


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit("usage: read_recovery.py BUNDLE ARCHIVE")
    try:
        result = check(Path(sys.argv[1]).absolute(), Path(sys.argv[2]).absolute())
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as error:
        print(f"Refused: {error!r}", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
