"""Whole-file hashes in archive records, each stored together with its algorithm.

New hashes are BLAKE3, written "blake3:<hex>". A bare hash is SHA-256, as in every record made
before BLAKE3, and is always checked as SHA-256. Both have 64 hex digits, so never guess.

This is not in core.py because benchmark identities include that file's own hash: changing it
stops runs in progress from resuming. Benchmarks keep `core.digest()`.
"""

from pathlib import Path

from blake3 import blake3

from .budget import timeout
from .core import digest


def check_algorithm(recorded: object) -> None:
    """Refuse a recorded hash that names an algorithm this version cannot check."""
    name, named, _ = str(recorded).partition(":")
    if named and name != "blake3":
        raise ValueError(
            f"Unknown hash algorithm {name!r} in these records; "
            "use the ArchiveBench version that made them, or a newer one"
        )


def file_hash(path: Path, like: str | None = None) -> str:
    """Hash a file for an archive record, with the algorithm of `like` when a hash exists."""
    if like is not None:
        check_algorithm(like)
        if ":" not in like:
            return digest(path)
    # One thread reads the file in order; a memory map would make a hard drive seek.
    value = blake3()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            timeout()
            value.update(block)
    return f"blake3:{value.hexdigest()}"


def matches(path: Path, recorded: str) -> bool:
    """Whether a file still has its recorded hash."""
    return file_hash(path, str(recorded)) == recorded
