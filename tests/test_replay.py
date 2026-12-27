"""Replay of saved results, fed with made-up index records."""

import shlex
import sqlite3
from contextlib import closing
import json

from test_evidence import private_folder, run_record, trial, write_run  # noqa: F401

from archivebench import cli, evidence, replay


def add(tmp_path, day, qualities, footage=None, name=None, **changes):
    """One project of one day; `qualities` maps a CRF to its (VMAF, encoded bytes)."""
    name = name or f"day {day}"
    rows = [
        trial(f"{name}-{q}", float(q), quality=q, vmaf=vmaf, bytes=size, subsample=1)
        for q, (vmaf, size) in qualities.items()
    ]
    record = run_record(rows, footage=footage or name, **changes)
    record["samples"][0]["original_bps"] = 1e8
    folder = write_run(tmp_path / name, record)
    [document] = evidence.import_evidence("Client A", [folder])["documents"]
    with closing(sqlite3.connect(evidence.index_path())) as db, db:
        db.execute(
            "UPDATE document SET imported_at = ? WHERE key = ?",
            (f"2026-01-{day:02}T00:00:00+00:00", document["document"]),
        )


# CRF 28 is the smallest that passes; in a random order of three it takes 2 tests on average.
USUAL = {20: (97.0, 3000), 24: (95.0, 2000), 28: (94.0, 1000)}


def run():
    return replay.replay("Client A", goal="smallest")


def test_history_that_helps_against_none_and_one(tmp_path):
    for day in (1, 2, 3):
        add(tmp_path, day, USUAL)
    value = run()
    first, last = value["projects"][0], value["projects"][2]
    assert first["orders"]["all"]["abstained"] and first["orders"]["all"]["tests"] == 2
    assert last["orders"]["none"] == {"history_projects": 0, "tests": 2}
    assert last["orders"]["one"]["history_projects"] == 1
    assert last["orders"]["all"]["history_projects"] == 2
    assert last["orders"]["all"]["tests"] == 1
    assert last["orders"]["all"]["first"]["outcome"] == "met the floor"
    assert last["best_measured_there"][0]["quality"] == 28
    totals = value["orders"]["all"]
    assert (totals["fewer_tests_than_none"], totals["abstained"]) == (2, 1)
    assert totals["verdict"] == "cannot decide"
    assert "not the true best" in " ".join(value["notes"])


def test_history_that_misleads(tmp_path):
    add(tmp_path, 1, USUAL)
    add(tmp_path, 2, {20: (97.0, 3000), 24: (94.0, 2000), 28: (90.0, 1000)})
    value = run()
    found = value["projects"][1]["orders"]["all"]
    assert found["first"]["outcome"] == "missed the floor"
    assert found["tests"] == 2  # 28 first, then 24
    assert value["orders"]["all"]["first_suggestion"] == {"missed the floor": 1}


def test_a_duplicate_project_is_one_project_and_never_its_own_history(tmp_path):
    add(tmp_path, 1, USUAL, footage="card", name="first")
    add(tmp_path, 2, USUAL, footage="card", name="again")
    value = run()
    [project] = value["projects"]
    assert len(project["documents"]) == 2 and project["orders"]["all"]["history_projects"] == 0


def test_projects_that_cannot_be_replayed_stay_in_the_counts(tmp_path):
    add(tmp_path, 1, USUAL)
    add(tmp_path, 2, USUAL, status="failed")
    add(tmp_path, 3, {24: (80.0, 2000)})
    add(tmp_path, 4, USUAL, source_fingerprints={})
    # 24 was measured on one of two sections only, so it is neither a pass nor a miss.
    record = run_record([], footage="two sections")
    record["samples"][0]["original_bps"] = 1e8
    second = {**record["samples"][0], "id": "sample-2", "start": 20.0}
    record["samples"].append(second)
    record["trials"] = [
        trial("x", 1.0, quality=28, subsample=1),
        trial("y", 2.0, quality=28, subsample=1, sample="sample-2"),
        trial("z", 3.0, quality=24, subsample=1),
    ]
    evidence.import_evidence("Client A", [write_run(tmp_path / "partial", record)])
    value = run()
    assert value["counts"]["projects"] == 5 and value["counts"]["replayed"] == 2
    assert sum(value["counts"]["cannot_replay"].values()) == 3
    assert value["projects"][-1]["partly_measured"] == 1
    assert value["projects"][-1]["candidates"] == 1
    assert value["projects"][-1]["failed_or_unfinished"] == 1
    # Unproven footage may be the same footage, so it is no history either.
    assert value["projects"][-1]["orders"]["all"]["history_projects"] == 3


def test_fastest_and_the_command_change_nothing(tmp_path, capsys, monkeypatch):
    add(tmp_path, 1, USUAL)
    before = evidence.index_path().read_bytes()
    command = 'archivebench --json replay --scope "Client A" --goal fastest'
    monkeypatch.setattr("sys.argv", shlex.split(command))
    cli.main()
    [project] = json.loads(capsys.readouterr().out)["projects"]
    assert project["best_measured_there"][0]["quality"] == 20
    assert evidence.index_path().read_bytes() == before
