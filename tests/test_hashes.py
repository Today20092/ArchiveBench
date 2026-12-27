"""Archive hashes: BLAKE3 for new records, SHA-256 for old ones, and nothing guessed."""

import copy
import hashlib
import json
import subprocess
import time
from pathlib import Path

import pytest

from archivebench import budget, hashes
from archivebench.acceptance import inspect_acceptance, record_acceptance
from archivebench.archive import archive, cleanup, read_manifest
from archivebench.core import fingerprint, save
from archivebench.jobs import completed_deletions

from test_acceptance import completed_job
from test_agent_cli import make_archive


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def edit(output, change):
    """Edit a manifest's records and return the saved manifest."""
    path = output / "archive-manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    change(manifest["records"])
    save(path, manifest)
    return manifest


def as_sha256(records):
    """What a version before BLAKE3 would have recorded for the same files."""
    for record in records:
        record["source_hash"] = sha256(record["source"])
        record["output_hash"] = sha256(record["output"])


def test_each_hash_is_checked_with_its_own_algorithm(tmp_path):
    path = tmp_path / "clip.mov"
    path.write_bytes(b"")
    empty = "af1349b9f5f9a1a6a0404dea36dcc9499bcb25c9adc112b7cc9a93cae41f3262"
    assert hashes.file_hash(path) == f"blake3:{empty}"

    content = bytearray(range(256)) * 5000
    path.write_bytes(content)
    new, old = hashes.file_hash(path), sha256(path)
    assert hashes.file_hash(path, old) == old and hashes.file_hash(path, new) == new
    assert hashes.matches(path, new) and hashes.matches(path, old)
    # Without its name, a BLAKE3 hash is a wrong SHA-256 hash.
    assert not hashes.matches(path, new.removeprefix("blake3:"))
    assert not hashes.matches(path, f"blake3:{old}")
    content[-1] ^= 1
    path.write_bytes(content)
    assert not hashes.matches(path, new) and not hashes.matches(path, old)
    with pytest.raises(ValueError, match="Unknown hash algorithm 'xxh3'"):
        hashes.matches(path, f"xxh3:{old}")


@pytest.mark.parametrize("like", [None, "0" * 64])
def test_a_deadline_stops_both_hashes(tmp_path, like):
    path = tmp_path / "clip.mov"
    path.write_bytes(b"content")
    token = budget.deadline.set(time.monotonic() - 1)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            hashes.file_hash(path, like)
    finally:
        budget.deadline.reset(token)


@pytest.mark.parametrize("old", [(), (0,), (0, 1)])
def test_archives_with_old_new_or_both_hashes_resume_and_clean_up(tmp_path, old):
    source, output, settings = make_archive(tmp_path)
    archive(source, output, settings, True)
    before = edit(output, lambda records: as_sha256([records[index] for index in old]))["records"]
    for index, record in enumerate(before):
        for key in ("source_hash", "output_hash"):
            assert (":" in record[key]) == (index not in old)

    archive(source, output, settings, True)
    assert edit(output, lambda records: None)["records"] == before
    preview = cleanup(output, False, False)
    assert [item["output_hash"] for item in preview["files"]] == [r["output_hash"] for r in before]
    for path in (source / "one.mkv", output / "two.mkv.archive.mkv"):
        good = path.read_bytes()
        path.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
        with pytest.raises(ValueError, match="changed"):
            cleanup(output, True, True, preview_id=preview["preview_id"])
        path.write_bytes(good)
    assert len(list(source.iterdir())) == 2
    assert len(cleanup(output, True, True, preview_id=preview["preview_id"])["deleted"]) == 2


def test_an_unfinished_old_file_keeps_its_source_hash(tmp_path):
    source, output, settings = make_archive(tmp_path)
    archive(source, output, settings, True)

    def unfinished(records):
        as_sha256(records)
        Path(records[1]["output"]).unlink()
        records[1].update(status="pending", output_hash="", saving=0.0)

    before = edit(output, unfinished)["records"]
    archive(source, output, settings, True)
    after = edit(output, lambda records: None)["records"]
    assert after[0] == before[0] and after[1]["status"] == "verified"
    assert after[1]["source_hash"] == before[1]["source_hash"] == sha256(source / "two.mkv")
    assert after[1]["output_hash"] == hashes.file_hash(output / "two.mkv.archive.mkv")
    assert len(cleanup(output, False, False)["files"]) == 2


MISSING = object()


BAD_HASHES = [
    ("output_hash", "verified", "xxh3:" + "0" * 64, "Unknown hash algorithm 'xxh3'"),
    ("source_hash", "pending", "xxh3:" + "0" * 64, "Unknown hash algorithm 'xxh3'"),
    ("output_hash", "failed", "xxh3:" + "0" * 64, "Unknown hash algorithm 'xxh3'"),
    ("source_hash", "pending", MISSING, "Missing or invalid hash"),
    ("source_hash", "keep_original", None, "Missing or invalid hash"),
    ("source_hash", "verified", "", "Missing or invalid hash"),
    ("output_hash", "verified", MISSING, "Missing or invalid hash"),
    ("output_hash", "original_deleted", "", "Missing or invalid hash"),
    ("output_hash", "verified", "blake3:bad", "Missing or invalid hash"),
    ("output_hash", "verified", "A" * 64, "Missing or invalid hash"),
    # Every version writes an empty text for an unfinished file, so nothing else counts as empty.
    *(
        ("output_hash", "pending", value, "Missing or invalid hash")
        for value in (MISSING, None, False, 0, [], {})
    ),
]


def test_a_bad_hash_is_refused_before_anything_changes(tmp_path):
    source, output, settings = make_archive(tmp_path)
    archive(source, output, settings, True)

    # The first file is new again, so a resume that only checks as it goes would encode it.
    [first, good] = edit(output, lambda records: None)["records"]
    Path(first["output"]).unlink()
    for field, status, value, message in BAD_HASHES:
        bad = {**good, "status": status, field: value}
        if value is MISSING:
            del bad[field]
        edit(output, lambda records: records.__setitem__(slice(None), [bad]))
        before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
        for command in (
            lambda: archive(source, output, settings, True),
            lambda: cleanup(output, False, False),
            lambda: cleanup(output, True, True),
        ):
            with pytest.raises(ValueError, match=message):
                command()
            after = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
            assert after == before, (field, status, value)


def test_every_record_an_older_version_writes_is_accepted(tmp_path):
    old, records = "0" * 64, []
    for status in ("pending", "failed", "not_worth_encoding", "keep_original"):
        records.append({"status": status, "source_hash": old, "output_hash": ""})
    for status in ("verified", "original_deleted"):
        records.append({"status": status, "source_hash": old, "output_hash": old})
    save(tmp_path / "archive-manifest.json", {"records": records})
    manifest = read_manifest(tmp_path)
    assert manifest is not None and manifest["records"] == records


def test_cleanup_without_a_manifest_says_so(tmp_path):
    for execute in (False, True):
        with pytest.raises(ValueError, match="No archive manifest"):
            cleanup(tmp_path, execute, True)


def test_an_old_job_keeps_its_approval_preview_and_deleted_originals(tmp_path):
    source, output = completed_job(tmp_path, 2)
    manifest = edit(output, as_sha256)
    record_acceptance(output, "quality-tradeoff", "accept", "Test user", note="Accept")
    state = inspect_acceptance(output)
    records = manifest["records"]
    # The binding and preview ID are the values that the older version computed.
    mapping = [
        {**item, "source_hash": record["source_hash"], "output_hash": record["output_hash"]}
        for item, record in zip(copy.deepcopy(state["mapping"]), records)
    ]
    assert state["binding"] == fingerprint({"job": manifest["job"], "mapping": mapping})
    files = [
        {key: record[key] for key in ("source", "output", "source_hash", "output_hash")}
        | {key: record[key] for key in ("source_bytes", "output_bytes")}
        for record in records
    ]
    preview_id = fingerprint([str(output), files])[:16]
    assert cleanup(output, False, False)["preview_id"] == preview_id
    assert len(cleanup(output, True, True, preview_id=preview_id)["deleted"]) == 2

    assert len(completed_deletions(manifest["job"])) == 2
    replacement = Path(records[1]["output"])
    good = replacement.read_bytes()
    replacement.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
    with pytest.raises(ValueError, match="replacement changed/missing"):
        completed_deletions(manifest["job"])
