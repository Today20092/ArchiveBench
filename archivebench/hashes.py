"""Whole-file hashes in archive records, each stored together with its algorithm.

New hashes are BLAKE3, written "blake3:<hex>". A bare hash is SHA-256, as in every record made
before BLAKE3, and is always checked as SHA-256. Both have 64 hex digits, so never guess.

This is not in core.py because benchmark identities include that file's own hash: changing it
stops runs in progress from resuming. Benchmarks keep `core.digest()`.
"""

import re
from pathlib import Path
from typing import Any

from blake3 import blake3

from .budget import timeout
from .core import digest


def check_hash(recorded: object) -> str:
    """A recorded hash that this version can check; refuses a missing, damaged or unknown one."""
    name, named, _ = str(recorded).partition(":")
    if named and name != "blake3":
        raise ValueError(
            f"Unknown hash algorithm {name!r} in these records; "
            "use the ArchiveBench version that made them, or a newer one"
        )
    if not isinstance(recorded, str) or not re.fullmatch(r"(blake3:)?[0-9a-f]{64}", recorded):
        raise ValueError("Missing or invalid hash in these records")
    return recorded


def file_hash(path: Path, like: str | None = None, also: Any = None) -> str:
    """Hash a file for an archive record, with the algorithm of `like` when a hash exists.

    A BLAKE3 read also feeds `also`, a hashlib object, so both hashes describe the same bytes.
    """
    if like is not None and ":" not in check_hash(like):
        return digest(path)
    # Read in order, since a memory map can make a hard drive seek, and reuse one buffer: a new one
    # for every read made BLAKE3 no faster than SHA-256.
    value, block = blake3(), bytearray(1024 * 1024)
    view = memoryview(block)
    with path.open("rb", buffering=0) as stream:
        while size := stream.readinto(block):
            timeout()
            value.update(view[:size])
            if also:
                also.update(view[:size])
    return f"blake3:{value.hexdigest()}"


def matches(path: Path, recorded: str) -> bool:
    """Whether a file still has its recorded hash."""
    return file_hash(path, recorded) == recorded
