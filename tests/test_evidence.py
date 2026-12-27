"""The evidence index, fed only with generated records: no footage, FFmpeg or real run."""

import copy
import json
import shutil
import sqlite3
import sys
from contextlib import closing, suppress
from functools import partial

import pytest

from archivebench import cli, evidence
from archivebench.core import fingerprint, save
from archivebench.presets import make_preset
from archivebench.progressive import fast_source_fingerprint

CLIENT_A, CLIENT_B = "Smith Wedding", "Acme Launch"
PRIVATE = r"D:\Clients\SmithSecret"


def sha(text):
    return fingerprint(text)


def trial(name, timing, encoder="libx265", quality=24, **changes):
    return {
        "id": f"match-source-tuning-sample-1-{encoder}-q{quality}",
        "sample": "sample-1",
        "variant": "match-source",
        "variant_label": f"{PRIVATE}\\label",
        "encoder": encoder,
        "effort": "balanced",
        "quality": quality,
        "stage": "tuning",
        "pixel_format": "yuv420p10le",
        "width": 3840,
        "height": 2160,
        "resolution": "original",
        "output": f"{PRIVATE}\\run\\{name}.mkv",
        "sha256": sha(name),
        "bytes": 1000,
        "encode_seconds": timing,
        "timings": [timing],
        "preview": "data:image/jpeg;base64,U21pdGhGcmFtZQ==",
        "cache_hit": "miss",
        "telemetry": {},
        "vmaf": 95.5,
        "vmaf_p5": 91.25,
        "ssim": None,
        "future_field": {"path": f"{PRIVATE}\\future"},
        **changes,
    }


def run_record(trials, footage="card one", build="ffmpeg one", **changes):
    return {
        "version": 1,
        "identity": sha([footage, build]),
        "strategy": "progressive",
        "status": "completed",
        "config": {"samples": [{"path": f"{PRIVATE}\\clip.mov", "start": 3.0}]},
        "tools": {
            name: {
                "version": f"{name} version 8.1.2-full Copyright\n--prefix={PRIVATE}\\build",
                "sha256": sha([build, name]),
                "identity_of": "program",
            }
            for name in ("ffmpeg", "ffprobe")
        },
        "environment": {
            "platform": "Windows-11-10.0.26200-SP0",
            "cpu": "Test CPU",
            "logical_cpus": 8,
            "hardware_identity": sha("one computer"),
            "gpu_names": ["NVIDIA GeForce RTX 4070"],
        },
        "source_fingerprints": {f"{PRIVATE}\\clip.mov": sha(footage)},
        "samples": [
            {
                "id": "sample-1",
                "source_id": "source-1",
                "label": "SmithSecret clip.mov",
                "start": 3.0,
                "seconds": 5.0,
                "source_seconds": 60.0,
                "video": {"width": 3840, "height": 2160, "fps": "25", "time_base": "1/12800"},
            }
        ],
        "trials": trials,
        "screening": [],
        "skipped": [
            {
                "stage": "tuning",
                "sample": "sample-1",
                "variant": "match-source",
                "encoder": "av1_nvenc",
                "quality": 30,
                "reason": f"{PRIVATE}\\clip.mov: Invalid data found when processing input",
            }
        ],
        **changes,
    }


def write_run(folder, record):
    save(folder / "results.json", record)
    return folder


def write_job(folder, statuses, accepted=True):
    settings: dict[str, object] = {
        "type": "archive-settings",
        "version": 2,
        "encoder": "libx265",
        "quality": 24,
    }
    settings |= {"pixel_format": "source", "minimum_saving": 0.1, "audio_mode": "copy"}
    preset = make_preset(settings, "SmithSecret preset", f"note {PRIVATE}")
    preset["evidence"]["estimates"] = {
        "basis": "measured",
        "video_bytes_per_second": 1e6,
        "encode_seconds_per_second": 2.5,
    }
    job = {
        "version": 1,
        "type": "archive-job",
        "source_root": PRIVATE,
        "output_root": str(folder),
        "preset": preset,
        "exceptions": [],
    }
    records = []
    for index, status in enumerate(statuses):
        records.append(
            {
                "source": f"{PRIVATE}\\C{index}.mov",
                "output": str(folder / f"C{index}.mov.mkv"),
                "source_hash": sha(["source", index]),
                "output_hash": sha(["output", index]) if status == "verified" else "",
                "status": status,
                "saving": 0.5 if status == "verified" else 0.0,
                "source_bytes": 2000,
                "settings": settings,
                **({"output_bytes": 1000} if status == "verified" else {}),
                **({"error": f"{PRIVATE}: broken"} if status == "failed" else {}),
                **(
                    {"gaps": ["Timecode requires SmithSecret"]} if status == "keep_original" else {}
                ),
            }
        )
    decision = {
        "kind": "quality-tradeoff",
        "decision": "accept",
        "reviewer": "SmithSecret reviewer",
        "note": "SmithSecret note",
        "binding": sha("binding"),
        "mapping": [{"source": f"{PRIVATE}\\C0.mov"}],
        "recorded_at": "2026-12-26T10:00:00+00:00",
    }
    visual = {**decision, "kind": "visual", "decision": "reject"}
    manifest = {
        "version": 1,
        "source_root": PRIVATE,
        "output_root": str(folder),
        "settings": settings,
        "job": job,
        "records": records,
        "selected_sources": [f"{PRIVATE}\\C{n}.mov" for n in range(len(statuses) + 1)],
        "last_run": f"stopped: {PRIVATE} is gone",
        "replacement_acceptance": {"quality-tradeoff": decision, "visual": visual}
        if accepted
        else {},
        "suitability_acceptance": {
            "status": "accepted-uncertain",
            "binding": sha("b"),
            "scope": [],
        },
    }
    save(folder / "archive-manifest.json", manifest)
    return folder


@pytest.fixture(autouse=True)
def private_folder(tmp_path, monkeypatch):
    folder = tmp_path / "app data"
    monkeypatch.setenv("ARCHIVEBENCH_PROFILE_PATH", str(folder / "eye-profile.json"))
    return folder


@pytest.fixture
def run_a(tmp_path):
    folder = write_run(tmp_path / "run a", run_record([trial("a", 10.125)]))
    review = {
        "trial": trial("a", 0)["id"],
        "decision": "reject",
        "reviewer": "SmithSecret reviewer",
        "note": f"{PRIVATE} looks soft",
        "objections": [1.5],
        "method": "native",
        "interval": {"start": 3.0, "seconds": 5.0},
        "candidate": {"path": f"{PRIVATE}\\a.mkv", "sha256": sha("a")},
        "time": "2026-12-26T09:00:00+00:00",
    }
    save(folder / "visual-reviews.json", [review])
    return folder


def in_index_forget_list():
    """Turn a current index into a version 4 one, which held the forget list itself."""
    listed = evidence.forgotten_path()
    salts = json.loads(listed.read_text(encoding="utf-8"))["salts"]
    with closing(sqlite3.connect(evidence.index_path())) as db, db:
        db.execute("CREATE TABLE forgotten (digest TEXT PRIMARY KEY, what TEXT) WITHOUT ROWID")
        [salt] = db.execute("SELECT salt FROM secret").fetchone()
        db.executemany("INSERT INTO forgotten VALUES (?, ?)", salts[salt.hex()].items())
        db.execute("DROP TABLE correction")
        db.execute("ALTER TABLE secret DROP COLUMN listed")
        db.execute("PRAGMA user_version = 4")
    listed.unlink()


def forget(scope):
    return evidence.forget(scope, evidence.forget(scope)["preview_id"])


def results(value):
    return [document["result"] for document in value["documents"]]


def only_document(scope):
    [document] = evidence.list_documents(scope)["documents"]
    return evidence.inspect_document(scope, document["document"])


def exported(scope):
    [stored] = evidence.export([scope])["scopes"]
    return stored["documents"]


def test_two_projects_with_the_same_ids_stay_apart_and_round_trip(tmp_path, run_a):
    run_b = write_run(tmp_path / "run b", run_record([trial("b", 20.5)], footage="card two"))
    evidence.import_evidence(CLIENT_A, [run_a])
    evidence.import_evidence(CLIENT_B, [run_b])
    a, b = only_document(CLIENT_A), only_document(CLIENT_B)
    assert a["observations"][0]["reference"] == b["observations"][0]["reference"]
    assert a["observations"][0]["event"] != b["observations"][0]["event"]
    exported = evidence.export([CLIENT_A])
    assert [item["scope"] for item in exported["scopes"]] == [CLIENT_A]
    assert CLIENT_B not in json.dumps(exported) and sha("card two") not in json.dumps(exported)
    everything = evidence.export(None)
    assert [item["scope"] for item in everything["scopes"]] == [CLIENT_B, CLIENT_A]
    assert everything["scopes"][1] == exported["scopes"][0]
    with pytest.raises(ValueError, match="No document"):
        evidence.inspect_document(CLIENT_A, b["document"] + "x")
    # An unknown scope never names the other clients.
    with pytest.raises(ValueError) as error:
        evidence.list_documents("Nobody")
    assert CLIENT_A not in str(error.value)


def test_kinds_values_and_unknowns_are_kept_as_recorded(run_a):
    evidence.import_evidence(CLIENT_A, [run_a])
    measured, skipped, review = only_document(CLIENT_A)["observations"]
    assert (measured["kind"], measured["status"]) == ("measured", "measured")
    assert {"name": "vmaf", "value": 95.5, "unit": "VMAF 0-100"} in measured["facts"]["values"]
    assert "ssim" in measured["facts"]["unknown"]
    assert measured["source"] == f"archivebench-fast-v1:{sha('card one')}"
    assert (skipped["status"], skipped["facts"]["reason"]) == ("skipped", "unreadable")
    assert (review["kind"], review["status"]) == ("human-judgment", "reject")
    assert review["facts"]["trial"] == measured["reference"]
    section = only_document(CLIENT_A)["facts"]["sections"]["sample-1"]
    assert (section["start_seconds"], section["time_base"]) == (3.0, "1/12800")


def test_archive_jobs_keep_every_outcome_and_separate_approval(tmp_path):
    folder = write_job(tmp_path / "archive", ["verified", "failed", "keep_original"])
    evidence.import_evidence(CLIENT_A, [folder])
    document = only_document(CLIENT_A)
    assert document["status"] == "stopped"
    rows = {row["reference"]: row for row in document["observations"]}
    assert [rows[f"records/{n}"]["status"] for n in (1, 2, 3)] == [
        "verified",
        "failed",
        "keep_original",
    ]
    assert rows["records/3"]["facts"]["reasons"] == ["timecode_policy"]
    assert "saving" in rows["records/2"]["facts"]["unknown"]
    assert rows["selected/4"]["status"] == "pending"
    assert rows["preset/estimates"]["kind"] == "predicted"
    assert rows["acceptance/quality-tradeoff"]["kind"] == "approval"
    assert rows["acceptance/visual"]["kind"] == "human-judgment"
    assert rows["acceptance/visual"]["status"] == "reject"
    assert rows["suitability"]["kind"] == "approval"


def test_saved_job_without_a_run_is_recorded_as_not_started(tmp_path):
    folder = write_job(tmp_path / "archive", ["verified"])
    job = json.loads((folder / "archive-manifest.json").read_text(encoding="utf-8"))["job"]
    (folder / "archive-manifest.json").rename(tmp_path / "later.json")
    save(tmp_path / "job.json", job)
    evidence.import_evidence(CLIENT_A, [tmp_path / "job.json"])
    assert only_document(CLIENT_A)["status"] == "not started"
    (tmp_path / "later.json").rename(folder / "archive-manifest.json")
    again = evidence.import_evidence(CLIENT_A, [tmp_path / "job.json"])
    assert results(again) == ["imported"]
    assert [row["status"] for row in exported(CLIENT_A)] == ["not started", "stopped"]


def test_import_is_idempotent_for_duplicates_moves_and_upgrades(tmp_path, run_a):
    first = evidence.import_evidence(CLIENT_A, [run_a, run_a])
    assert results(first) == ["imported", "unchanged"]
    before = evidence.index_path().read_bytes()
    moved = tmp_path / "another drive" / "renamed"
    moved.parent.mkdir()
    shutil.copytree(run_a, moved)
    assert results(evidence.import_evidence(CLIENT_A.upper(), [moved])) == ["unchanged"]
    assert evidence.index_path().read_bytes() == before
    upgraded = run_record([trial("a", 10.125), trial("deeper", 7.75, quality=30)])
    write_run(moved, upgraded)
    assert results(evidence.import_evidence(CLIENT_A, [moved])) == ["imported"]
    assert results(evidence.import_evidence(CLIENT_A, [run_a])) == ["unchanged"]
    listed = evidence.list_documents(CLIENT_A)["documents"]
    assert [row["observations"] for row in listed] == [3, 4]
    assert set(listed[0]) == {
        "document",
        "kind",
        "status",
        "imported_at",
        "observations",
        "corrections",
    }
    [scope] = evidence.list_scopes()["scopes"]
    assert scope == {"scope": CLIENT_A, "benchmarks": 2, "archive_jobs": 0}


def test_each_observation_keeps_the_identities_that_tell_encodes_apart(tmp_path):
    names = ("event", "source", "section", "setting", "build", "machine")

    def changed(name, record):
        scope = f"Client {name}"
        evidence.import_evidence(scope, [write_run(tmp_path / name, record)])
        row = only_document(scope)["observations"][0]
        return {key for key in names if row[key] != first[key]}

    first = dict.fromkeys(names)
    assert changed("first", run_record([trial("a", 10.125)])) == set(names)
    first = only_document("Client first")["observations"][0]
    assert changed("repeat", run_record([trial("a", 10.25)])) == {"event"}
    cached = run_record([trial("a", 10.125, cache_hit="cache")], status="interrupted")
    assert changed("cached", cached) == set()
    footage = run_record([trial("a", 10.125)], footage="card two")
    assert changed("footage", footage) == {"source", "section"}
    assert changed("setting", run_record([trial("a", 10.125, quality=30)])) == {"setting"}
    assert changed("build", run_record([trial("a", 10.125)], build="ffmpeg two")) == {"build"}


def test_only_proven_programs_name_a_tool_build(tmp_path, monkeypatch):
    def build(scope, note):
        record = run_record([trial("a", 10.125)])
        for tool in record["tools"].values():
            tool["identity_of"] = note
        evidence.import_evidence(scope, [write_run(tmp_path / scope, record)])
        document = only_document(scope)
        [found] = {row["build"] for row in document["observations"][:1]}
        assert ("tool build" in document["facts"]["unknown"]) == (found is None)
        return found

    assert build("Proven", "program")
    assert build("Launcher", "launcher") is build("Older version", None) is None
    assert build("Unknown note", "program (unverified)") is None
    # An index that an older version filled stays readable, without its unproven build.
    with closing(sqlite3.connect(evidence.index_path())) as db, db:
        db.execute("UPDATE observation SET build = ?", ("0" * 64,))
    assert only_document("Older version")["observations"][0]["build"] is None
    assert only_document("Proven")["observations"][0]["build"] == "0" * 64


def test_missing_identities_are_unknown_not_guessed(tmp_path):
    record = run_record([trial("a", 10.125)])
    del record["source_fingerprints"], record["environment"], record["identity"]
    del record["trials"][0]["effort"]
    record["trials"].append({"id": "bare"})
    evidence.import_evidence(CLIENT_A, [write_run(tmp_path / "old", record)])
    document = only_document(CLIENT_A)
    row, bare = document["observations"][:2]
    assert row["source"] is None and row["section"] is None and row["machine"] is None
    assert bare["event"] is None and "vmaf" in bare["facts"]["unknown"]
    assert "source identity" in document["facts"]["unknown"]


def test_newer_result_shapes_import(tmp_path):
    record = run_record([trial("a", 10.125, evidence_status="new")], source_aliases={"x": "y"})
    record["config"]["purpose"] = "client"
    record["discovery"] = {"attempts": [{"prediction": {"vmaf": {"mean": 94.0}}}]}
    evidence.import_evidence(CLIENT_A, [write_run(tmp_path / "new", record)])
    document = only_document(CLIENT_A)
    assert document["facts"]["purpose"] == "client"
    assert [row["status"] for row in document["observations"]] == ["measured", "skipped"]


def test_fixed_comparison_keeps_unfinished_and_failed_work_once(tmp_path):
    work = {"sample": "sample-1", "variant": "match-source", "quality": 30}
    failed = {**work, "id": "f", "encoder": "av1_nvenc", "status": "failed", "reason": PRIVATE}
    pending = {**work, "id": "p", "encoder": "libsvtav1", "status": "pending"}
    record = run_record([trial("a", 10.125)], strategy="fixed", work=[failed, pending])
    record["skipped"] = [{**failed, "stage": "tuning"}]
    evidence.import_evidence(CLIENT_A, [write_run(tmp_path / "fixed", record)])
    rows = [
        (row["reference"], row["kind"], row["status"])
        for row in only_document(CLIENT_A)["observations"][1:]
    ]
    assert rows == [
        ("work/1", "measured", "failed"),
        ("work/2", "measured", "pending"),
    ]


def test_no_path_label_note_or_error_reaches_the_index(tmp_path, private_folder, run_a):
    job = write_job(tmp_path / "archive", ["verified", "failed", "keep_original"])
    record = run_record(
        [trial(PRIVATE, 1.5, encoder=PRIVATE, scoring_backend=PRIVATE, id=PRIVATE)],
        status=PRIVATE,
        validation_status=f"see {PRIVATE}",
    )
    record["environment"]["cpu"] = "/home/SmithSecret/cpu"
    record["samples"][0]["role"] = PRIVATE
    odd = write_run(tmp_path / "odd", record)
    evidence.import_evidence(CLIENT_A, [run_a, job, odd])
    exported = json.dumps(evidence.export(None))
    stored = b"".join(path.read_bytes() for path in private_folder.iterdir())
    for private in ("SmithSecret", "Clients", "clip.mov", "archive\\", "U21pdGh", str(tmp_path)):
        assert private.encode() not in stored and private not in exported, private
        assert private.encode("utf-16-le") not in stored
    for name in (PRIVATE, "a/b", "C:", "", "x" * 81):
        with pytest.raises(ValueError, match="Name the client"):
            evidence.import_evidence(name, [run_a])


def test_sources_stay_byte_identical(tmp_path, run_a):
    job = write_job(tmp_path / "archive", ["verified"])

    def contents():
        folders = (run_a, job)
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) for f in folders for p in f.rglob("*")}

    before = contents()
    evidence.import_evidence(CLIENT_A, [run_a, job])
    evidence.export(None)
    evidence.rebuild(evidence.rebuild()["preview_id"])
    evidence.import_evidence(CLIENT_A, [run_a, job])
    forget(CLIENT_A)
    assert contents() == before


def test_a_failed_import_changes_nothing(tmp_path, run_a, monkeypatch):
    evidence.import_evidence(CLIENT_A, [run_a])
    before = evidence.export(None)
    run_b = write_run(tmp_path / "b", run_record([trial("b", 2.5)]))
    run_c = write_run(tmp_path / "c", run_record([trial("c", 3.5)]))
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "results.json").write_text("{ half", encoding="utf-8")
    with pytest.raises(ValueError, match="Not a readable JSON"):
        evidence.import_evidence(CLIENT_A, [run_b, tmp_path / "bad"])
    store, calls = evidence._store, []

    def interrupted(*args):
        calls.append(store(*args))
        if len(calls) == 2:
            raise KeyboardInterrupt
        return calls[-1]

    monkeypatch.setattr(evidence, "_store", interrupted)
    with pytest.raises(KeyboardInterrupt):
        evidence.import_evidence(CLIENT_A, [run_b, run_c])
    monkeypatch.undo()
    monkeypatch.setenv("ARCHIVEBENCH_PROFILE_PATH", str(tmp_path / "app data" / "p.json"))
    assert evidence.export(None) == before
    assert results(evidence.import_evidence(CLIENT_A, [run_b, run_c])) == ["imported"] * 2


def test_a_running_benchmark_is_not_read(run_a):
    (run_a / ".lock").write_text("1", encoding="utf-8")
    with pytest.raises(FileExistsError):
        evidence.import_evidence(CLIENT_A, [run_a])
    assert evidence.list_scopes()["state"] == "absent"


def test_forget_survives_rebuild_reimport_and_another_name(tmp_path, private_folder, run_a):
    shared = write_run(tmp_path / "shared", run_record([trial("s", 4.5)]))
    other = write_run(tmp_path / "other", run_record([trial("o", 6.5)], footage="card two"))
    evidence.import_evidence(CLIENT_A, [run_a, shared])
    evidence.import_evidence(CLIENT_B, [shared])
    preview = evidence.forget(CLIENT_A)
    assert (preview["documents"], preview["executed"]) == (2, False)
    assert len(evidence.list_scopes()["scopes"]) == 2
    with pytest.raises(ValueError, match="changed since"):
        evidence.forget(CLIENT_A, "0" * 16)
    forget(CLIENT_A)
    for _ in range(2):
        stored = b"".join(path.read_bytes() for path in private_folder.iterdir())
        for private in (CLIENT_A, CLIENT_A.casefold(), "Smith", sha("a")):
            assert private.encode() not in stored
        with pytest.raises(ValueError, match="asked ArchiveBench to forget"):
            evidence.import_evidence("smith  WEDDING", [run_a])
        with pytest.raises(ValueError, match="forgotten with another scope"):
            evidence.import_evidence(CLIENT_B, [run_a])
        # The other client keeps its copy, but importing shared evidence again needs a decision.
        with pytest.raises(ValueError, match="forgotten with another scope"):
            evidence.import_evidence(CLIENT_B, [shared])
        if not evidence.list_scopes()["scopes"]:
            evidence.import_evidence(CLIENT_B, [other])
        plan = evidence.rebuild()
        assert plan["scopes_removed"] == [{"scope": CLIENT_B, "benchmarks": 1, "archive_jobs": 0}]
        assert evidence.rebuild(plan["preview_id"])["forget_list"] == "kept"
    assert results(evidence.import_evidence(CLIENT_A, [run_a], readd=True)) == ["imported"]
    assert results(evidence.import_evidence(CLIENT_A, [run_a])) == ["unchanged"]


def test_reset_returns_the_same_facts(run_a):
    evidence.import_evidence(CLIENT_A, [run_a])

    def facts():
        document = only_document(CLIENT_A)
        # A new index has a new salt, and the short id comes from it.
        del document["imported_at"], document["document"]
        return document

    before = facts()
    evidence.index_path().unlink()
    assert evidence.list_scopes()["state"] == "absent"
    evidence.import_evidence(CLIENT_A, [run_a])
    assert facts() == before
    plan = evidence.rebuild()
    evidence.rebuild(preview_id=plan["preview_id"])
    assert evidence.list_scopes()["scopes"] == []
    evidence.import_evidence(CLIENT_A, [run_a])
    assert facts() == before


@pytest.mark.parametrize("version, state", [(0, "older"), (99, "newer")])
def test_another_schema_version_is_reported_and_rebuilt(run_a, version, state):
    evidence.import_evidence(CLIENT_A, [run_a])
    forget(CLIENT_A)
    in_index_forget_list()
    with closing(sqlite3.connect(evidence.index_path())) as db, db:
        db.execute(f"PRAGMA user_version = {version}")
    before = evidence.index_path().read_bytes()
    with pytest.raises(evidence.DetailedError) as error:
        evidence.import_evidence(CLIENT_B, [run_a])
    assert error.value.details["cause"] == f"index_{state}"
    assert evidence.index_path().read_bytes() == before
    plan = evidence.rebuild()
    assert (plan["state"], plan["forget_list"]) == (state, "scope names only")
    evidence.rebuild(preview_id=plan["preview_id"])
    with pytest.raises(ValueError, match="asked ArchiveBench to forget"):
        evidence.import_evidence(CLIENT_A, [run_a])


def test_a_damaged_index_is_reported_and_rebuilt(run_a):
    evidence.import_evidence(CLIENT_A, [run_a])
    path = evidence.index_path()
    content = path.read_bytes()
    path.write_bytes(content[:100] + b"\xff" * (len(content) - 100))
    for command in (evidence.list_scopes, lambda: evidence.export(None), lambda: forget(CLIENT_A)):
        with pytest.raises(evidence.DetailedError) as error:
            command()
        assert error.value.details["cause"] == "index_damaged"
    plan = evidence.rebuild()
    assert (plan["state"], plan["forget_list"]) == ("damaged", "missing")
    assert path.read_bytes()[100:104] == b"\xff" * 4
    evidence.rebuild(plan["preview_id"])
    assert results(evidence.import_evidence(CLIENT_A, [run_a])) == ["imported"]


@pytest.mark.parametrize("foreign", ["text", "database"])
def test_a_file_that_is_not_ours_is_never_touched(run_a, foreign):
    path = evidence.index_path()
    path.parent.mkdir()
    if foreign == "text":
        path.write_text("someone's notes", encoding="utf-8")
    else:
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE theirs (value)")
        db.close()
    before = path.read_bytes()
    for command in (
        lambda: evidence.import_evidence(CLIENT_A, [run_a]),
        evidence.rebuild,
        lambda: evidence.rebuild(preview_id="0" * 16),
    ):
        with pytest.raises(evidence.DetailedError) as error:
            command()
        assert error.value.details["cause"] == "index_unrecognized"
    assert path.read_bytes() == before


def test_plain_sqlite_reads_the_same_facts_as_the_export(tmp_path, run_a):
    evidence.import_evidence(CLIENT_A, [run_a, write_job(tmp_path / "archive", ["verified"])])
    db = sqlite3.connect(evidence.index_path())
    rows = db.execute(
        "SELECT s.name, d.key, o.reference, o.kind, o.status, o.source, o.facts "
        "FROM observation o JOIN document d ON d.id = o.document_id "
        "JOIN scope s ON s.id = d.scope_id ORDER BY o.id"
    ).fetchall()
    db.close()
    exported = [
        (scope["scope"], document["document"])
        + tuple(row[key] for key in ("reference", "kind", "status", "source"))
        + (row["facts"],)
        for scope in evidence.export(None)["scopes"]
        for document in scope["documents"]
        for row in document["observations"]
    ]
    assert [(*row[:-1], json.loads(row[-1])) for row in rows] == exported


def cli_json(monkeypatch, capsys, *args):
    monkeypatch.setattr(sys, "argv", ["archivebench", "--json", "evidence", *map(str, args)])
    cli.main()
    return json.loads(capsys.readouterr().out)


def test_commands_print_one_document_and_preview_before_removing(
    tmp_path, run_a, monkeypatch, capsys
):
    imported = cli_json(monkeypatch, capsys, "import", run_a, "--scope", CLIENT_A)
    assert imported["results"] == {"imported": 1}
    [document] = cli_json(monkeypatch, capsys, "list", "--scope", CLIENT_A)["documents"]
    shown = cli_json(
        monkeypatch, capsys, "inspect", "--scope", CLIENT_A, document["document"], "--json"
    )
    assert shown["observations"]
    target = tmp_path / "export.json"
    cli_json(monkeypatch, capsys, "export", "--scope", CLIENT_A, "--output", target)
    exported = json.loads(target.read_text(encoding="utf-8"))
    assert exported == cli_json(monkeypatch, capsys, "export", "--all-scopes")
    preview = cli_json(monkeypatch, capsys, "forget", "--scope", CLIENT_A)
    assert preview["executed"] is False and "next" not in preview
    [command] = preview["next_commands"]
    assert command["irreversible"] and not command["ready"]
    with pytest.raises(SystemExit):
        cli_json(monkeypatch, capsys, "forget", "--scope", CLIENT_A, "--execute")
    capsys.readouterr()
    approve = ("--execute", "--preview-id", preview["preview_id"])
    assert cli_json(monkeypatch, capsys, "forget", "--scope", CLIENT_A, *approve)["executed"]
    with pytest.raises(SystemExit):
        cli_json(monkeypatch, capsys, "import", run_a, "--scope", CLIENT_A)
    error = json.loads(capsys.readouterr().err.splitlines()[-1])
    assert (error["reason"], error["cause"]) == ("invalid_input", "forgotten_scope")


# --- One test per defect found in the independent review of PR #101.


def stored_bytes(folder):
    return b"".join(path.read_bytes() for path in folder.iterdir())


def test_a_query_never_shows_rows_written_after_it_started(tmp_path, run_a, monkeypatch):
    run_b = write_run(tmp_path / "b", run_record([trial("b", 2.5)], footage="card two"))
    evidence.import_evidence(CLIENT_A, [run_a])
    expected = evidence.export([CLIENT_A])
    monkeypatch.setattr(sqlite3, "connect", partial(sqlite3.connect, timeout=0))
    read = evidence._documents

    def another_program_writes(*args):
        documents = read(*args)
        monkeypatch.setattr(evidence, "_documents", read)
        # Forgetting A frees row id 1, and importing B takes it.
        with suppress(OSError, ValueError):
            forget(CLIENT_A)
        with suppress(OSError, ValueError):
            evidence.import_evidence(CLIENT_B, [run_b])
        return documents

    monkeypatch.setattr(evidence, "_documents", another_program_writes)
    exported = evidence.export([CLIENT_A])
    assert exported == expected and sha("card two") not in json.dumps(exported)


@pytest.mark.parametrize("name", ["", ".rebuild", ".rebuild-journal"])
def test_files_beside_or_in_place_of_the_index_are_never_changed(run_a, name):
    path = evidence.index_path()
    path.parent.mkdir()
    foreign = path.with_name(path.name + name)
    foreign.write_bytes(b"" if not name else b"someone's notes")
    before = foreign.read_bytes()
    with suppress(ValueError, OSError):
        evidence.import_evidence(CLIENT_A, [run_a])
    with suppress(ValueError, OSError):
        evidence.rebuild(preview_id=evidence.rebuild()["preview_id"])
    assert foreign.read_bytes() == before


@pytest.mark.parametrize("command", ["forget", "rebuild"])
def test_an_approval_covers_only_what_its_preview_showed(tmp_path, run_a, monkeypatch, command):
    other = write_run(tmp_path / "other", run_record([trial("b", 2.5)]))
    evidence.import_evidence(CLIENT_A, [run_a])
    run = partial(evidence.forget, CLIENT_A) if command == "forget" else evidence.rebuild
    make, written = evidence._preview_id, []
    monkeypatch.setattr(sqlite3, "connect", partial(sqlite3.connect, timeout=0))

    def another_program_writes(*args):
        if not written:
            written.append(True)
            with suppress(OSError):
                evidence.import_evidence(CLIENT_A, [other])
        return make(*args)

    monkeypatch.setattr(evidence, "_preview_id", another_program_writes)
    preview = run()
    monkeypatch.setattr(evidence, "_preview_id", make)
    evidence.import_evidence(CLIENT_A, [other])
    with pytest.raises(ValueError, match="changed since"):
        run(preview_id=preview["preview_id"])
    assert len(evidence.list_documents(CLIENT_A)["documents"]) == 2


def test_a_busy_index_stops_a_rebuild_and_keeps_the_forget_list(run_a, monkeypatch):
    evidence.import_evidence(CLIENT_A, [run_a])
    forget(CLIENT_A)
    preview = evidence.rebuild()
    before = evidence.index_path().read_bytes()

    class Busy(sqlite3.Connection):
        def execute(self, sql, *args):
            if "FROM secret" in sql and "salt" in sql:
                error = sqlite3.OperationalError("database is locked")
                error.sqlite_errorcode = sqlite3.SQLITE_BUSY
                raise error
            return super().execute(sql, *args)

    monkeypatch.setattr(sqlite3, "connect", partial(sqlite3.connect, factory=Busy))
    with pytest.raises(OSError):
        evidence.rebuild(preview_id=preview["preview_id"])
    assert evidence.index_path().read_bytes() == before


def test_forgotten_measurements_do_not_return_through_cached_trials(tmp_path, run_a):
    evidence.import_evidence(CLIENT_A, [run_a])
    forget(CLIENT_A)
    cached = trial("a", 10.125, cache_hit="cache")
    record = run_record([trial("y", 3.5), cached], footage="card two")
    with pytest.raises(ValueError, match="forgotten with another scope"):
        evidence.import_evidence(CLIENT_B, [write_run(tmp_path / "later", record)])


@pytest.mark.parametrize("known_footage", [True, False])
def test_a_forgotten_unfinished_run_does_not_return_once_it_has_an_encode(tmp_path, known_footage):
    unfinished, continued = run_record([], status="interrupted"), run_record([trial("a", 1.5)])
    if not known_footage:
        del unfinished["source_fingerprints"], continued["source_fingerprints"]
    folder = write_run(tmp_path / "run", unfinished)
    evidence.import_evidence(CLIENT_A, [folder])
    forget(CLIENT_A)
    write_run(folder, continued)
    with pytest.raises(ValueError, match="forgotten with another scope"):
        evidence.import_evidence(CLIENT_B, [folder])


def leaves(value, path=()):
    items = value.items() if isinstance(value, dict) else enumerate(value)
    for key, item in items:
        if isinstance(item, (dict, list)):
            yield from leaves(item, (*path, key))
        elif isinstance(item, str):
            yield (*path, key)


def marked(record, path, value):
    record = copy.deepcopy(record)
    parent = record
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = value
    return record


@pytest.mark.parametrize("marker", ["smith-wedding", "Smith Wedding clip.mov"])
def test_no_string_a_person_can_type_reaches_the_index(tmp_path, private_folder, marker):
    work: dict[str, object] = {"id": "w", "sample": "sample-1", "variant": "mine"}
    work |= {"encoder": "libx265"}
    work |= {"quality": 30, "status": "failed", "reason": "why"}
    run = run_record(
        [trial("a", 0.0, scoring_backend="libvmaf")],
        work=[work],
        validation_status="validated",
        screening=[trial("s", 1.0)],
        source_aliases={"source-2": "source-1"},
    )
    run["config"] |= {"purpose": "client", "depth": "scout"}
    run["config"]["variants"] = [{"id": "mine", "label": "Mine", "pixel_format": "source"}]
    run["samples"][0] |= {"stage": "tuning", "role": "representative"}
    run["samples"][0]["video"] |= {"codec_name": "hevc", "pix_fmt": "yuv420p10le"}
    review = {"trial": trial("a", 0)["id"], "decision": "accept", "method": "native"}
    review |= {"time": "2026-12-26T09:00:00+00:00", "candidate": {"sha256": sha("a")}}
    archive = write_job(tmp_path / "archive", ["verified", "failed", "keep_original"])
    manifest = json.loads((archive / "archive-manifest.json").read_text(encoding="utf-8"))
    acceptance = manifest["replacement_acceptance"]
    sources = []

    def add(run=run, review=review, manifest=manifest):
        # A number of its own keeps each copy a separate run and a separate job.
        number = len(sources) + 1
        folder = write_run(tmp_path / f"copy {number}", copy.deepcopy(run))
        copied = json.loads((folder / "results.json").read_text(encoding="utf-8"))
        copied["trials"][0]["timings"] = [float(number)]
        copied["screening"][0]["encode_seconds"] = float(number)
        write_run(folder, copied)
        save(folder / "visual-reviews.json", [review])
        numbered = copy.deepcopy(manifest)
        numbered["job"]["copy"] = number
        save(folder / "archive-manifest.json", numbered)
        sources.append(folder)

    for path in leaves(run):
        add(run=marked(run, path, marker))
    for path in leaves(review):
        add(review=marked(review, path, marker))
    for path in leaves(manifest):
        add(manifest=marked(manifest, path, marker))
    add(manifest={**manifest, "replacement_acceptance": {marker: acceptance["visual"]}})
    add(run={**run, "source_fingerprints": {marker: marker}})
    done = evidence.import_evidence(CLIENT_A.replace("Smith", "Client"), sources)
    assert set(results(done)) == {"imported"}
    exported = json.dumps(evidence.export(None)).casefold()
    stored = stored_bytes(private_folder).lower()
    for part in {marker.casefold(), "smith", "clip.mov"}:
        assert part.encode() not in stored and part not in exported


def test_export_creates_its_file_and_leaves_neighbours_alone(tmp_path, run_a, monkeypatch, capsys):
    evidence.import_evidence(CLIENT_A, [run_a])
    neighbour, target = tmp_path / "client.json.tmp", tmp_path / "client.json"
    neighbour.write_text("mine", encoding="utf-8")
    cli_json(monkeypatch, capsys, "export", "--scope", CLIENT_A, "--output", target)
    assert neighbour.read_text(encoding="utf-8") == "mine"
    late, export = tmp_path / "late.json", evidence.export

    def another_program_writes(scopes):
        late.write_text("theirs", encoding="utf-8")
        return export(scopes)

    monkeypatch.setattr(evidence, "export", another_program_writes)
    with pytest.raises(SystemExit):
        cli_json(monkeypatch, capsys, "export", "--scope", CLIENT_A, "--output", late)
    assert late.read_text(encoding="utf-8") == "theirs"


def test_every_recorded_timing_is_kept(tmp_path):
    record = run_record([trial("a", 11.0, timings=[10.0, 11.0, 12.0])])
    evidence.import_evidence(CLIENT_A, [write_run(tmp_path / "one", record)])
    values = only_document(CLIENT_A)["observations"][0]["facts"]["values"]
    assert {"name": "timings", "value": [10.0, 11.0, 12.0], "unit": "s"} in values


def test_unchecked_media_never_proves_a_match(tmp_path, run_a):
    record = run_record([trial("one", 1.5)], strategy="fixed")
    del record["source_fingerprints"]
    folder = write_run(tmp_path / "one", record)
    save(folder / "sample-1" / "reference.json", {"sha256": sha("stale")})
    evidence.import_evidence(CLIENT_A, [folder])
    [row] = [r for r in only_document(CLIENT_A)["observations"] if r["reference"] == "trials/1"]
    assert row["source"] is None and row["section"] is None
    evidence.import_evidence(CLIENT_B, [run_a])
    [review] = [
        row for row in only_document(CLIENT_B)["observations"] if row["kind"] == "human-judgment"
    ]
    assert "matches_trial" not in review["facts"]
    assert "whether the reviewed media still matches" in review["facts"]["unknown"]


def test_archived_files_do_not_claim_the_latest_tool_build(tmp_path):
    folder = write_job(tmp_path / "archive", ["verified"])
    manifest = json.loads((folder / "archive-manifest.json").read_text(encoding="utf-8"))
    manifest["hardware"] = {"tools": run_record([])["tools"]}
    save(folder / "archive-manifest.json", manifest)
    evidence.import_evidence(CLIENT_A, [folder])
    record = only_document(CLIENT_A)["observations"][0]
    assert record["build"] is None and "tool build" in record["facts"]["unknown"]


def test_a_saved_job_checks_the_lock_before_opening_its_manifest(tmp_path):
    folder = write_job(tmp_path / "archive", ["verified"])
    manifest = json.loads((folder / "archive-manifest.json").read_text(encoding="utf-8"))
    save(folder / "archive-job.json", {**manifest["job"], "progress": True})
    (folder / ".lock").write_text("1", encoding="utf-8")
    with pytest.raises(FileExistsError):
        evidence.import_evidence(CLIENT_A, [folder / "archive-job.json"])


# --- One test per input from the second review of PR #101.


@pytest.mark.parametrize("name", [".lock", ".lock-owner", ".lock-owner.tmp"])
def test_an_unchanged_import_leaves_neighbours_alone(run_a, private_folder, name):
    evidence.import_evidence(CLIENT_A, [run_a])
    (private_folder / name).write_text("someone's notes", encoding="utf-8")
    assert results(evidence.import_evidence(CLIENT_A, [run_a])) == ["unchanged"]
    assert (private_folder / name).read_text(encoding="utf-8") == "someone's notes"


def test_an_index_made_at_the_same_moment_is_kept(tmp_path, run_a, monkeypatch):
    run_b = write_run(tmp_path / "b", run_record([trial("b", 2.5)]))
    make = evidence.secrets.token_bytes

    def another_program_is_first(size):
        monkeypatch.setattr(evidence.secrets, "token_bytes", make)
        evidence.import_evidence(CLIENT_B, [run_b])
        return make(size)

    monkeypatch.setattr(evidence.secrets, "token_bytes", another_program_is_first)
    evidence.import_evidence(CLIENT_A, [run_a])
    assert [row["scope"] for row in evidence.list_scopes()["scopes"]] == [CLIENT_B, CLIENT_A]


def test_footage_of_an_interrupted_preparation_stays_forgotten(tmp_path):
    unprepared = run_record([], status="interrupted", samples=[], skipped=[])
    evidence.import_evidence(CLIENT_A, [write_run(tmp_path / "one", unprepared)])
    forget(CLIENT_A)
    later = run_record([trial("b", 2.5)], build="ffmpeg two")
    with pytest.raises(ValueError, match="forgotten with another scope"):
        evidence.import_evidence(CLIENT_B, [write_run(tmp_path / "two", later)])


@pytest.mark.parametrize(
    "first, second",
    [
        ({"session_seconds": 81}, {"status": "running"}),
        ({"status": "budget_exhausted"}, {"status": "completed"}),
        (
            {"trials": [trial("a", 10.125, subsample=4, xpsnr_y=38.0)]},
            {"trials": [trial("a", 10.125, subsample=2)]},
        ),
    ],
)
def test_another_copy_of_a_run_replaces_nothing(tmp_path, first, second):
    copies = [{**run_record([trial("a", 10.125)]), **changes} for changes in (first, second)]
    one, two = (write_run(tmp_path / str(n), record) for n, record in enumerate(copies))
    evidence.import_evidence(CLIENT_A, [one])
    before = exported(CLIENT_A)
    assert results(evidence.import_evidence(CLIENT_A, [two, one])) == ["imported", "unchanged"]
    after = exported(CLIENT_A)
    assert after[:1] == before and len(after) == 2


def test_a_continued_archive_job_is_another_document(tmp_path):
    folder = write_job(tmp_path / "archive", ["verified"])
    evidence.import_evidence(CLIENT_A, [folder])
    manifest = json.loads((folder / "archive-manifest.json").read_text(encoding="utf-8"))
    save(folder / "archive-manifest.json", {**manifest, "last_run": "finished"})
    assert results(evidence.import_evidence(CLIENT_A, [folder])) == ["imported"]
    assert [row["status"] for row in exported(CLIENT_A)] == ["stopped", "finished"]


def test_a_selected_file_gains_its_facts_in_a_new_snapshot(tmp_path):
    folder = tmp_path / "archive"
    for statuses, result in (([], "imported"), (["pending"], "imported")):
        done = evidence.import_evidence(CLIENT_A, [write_job(folder, statuses)])
        assert results(done) == [result]
    selected, recorded = (snapshot["observations"][0] for snapshot in exported(CLIENT_A))
    assert (selected["status"], selected["source"]) == ("pending", None)
    assert (recorded["status"], recorded["source"]) == ("pending", f"sha256:{sha(['source', 0])}")
    # The recorded source is now part of what a forget covers.
    forget(CLIENT_A)
    save(folder / "archive-manifest.json", {"version": 1, "records": [{"source_hash": "x"}]})
    evidence.import_evidence(CLIENT_B, [folder])
    record = {"source_hash": sha(["source", 0])}
    save(folder / "archive-manifest.json", {"version": 1, "records": [record]})
    with pytest.raises(ValueError, match="forgotten with another scope"):
        evidence.import_evidence(CLIENT_B, [folder])


def test_a_screen_has_an_identity_apart_from_full_trials(tmp_path):
    screen: dict[str, object] = {
        "sample": "sample-1",
        "encoder": "libx265",
        "quality": 24,
        "variant": "match-source",
    }
    screen |= {"stage": "tuning", "encode_seconds": 2.0, "bytes": 10, "sha256": sha("s")}
    record = run_record([], strategy="tune", screening=[screen])
    evidence.import_evidence(CLIENT_A, [write_run(tmp_path / "run", record)])
    [row] = [r for r in only_document(CLIENT_A)["observations"] if "screen" in r["reference"]]
    assert row["facts"]["stage"] == "screen" and row["section"] is None
    # The same bytes and time as a full trial are still another kind of encode.
    record = run_record([trial("s", 2.0)])
    evidence.import_evidence(CLIENT_B, [write_run(tmp_path / "full", record)])
    full = only_document(CLIENT_B)["observations"][0]
    assert None not in (row["event"], full["event"]) and row["event"] != full["event"]


def test_another_fingerprint_version_never_passes_as_a_kept_forget_list(tmp_path, run_a):
    evidence.import_evidence(CLIENT_A, [run_a])
    forget(CLIENT_A)
    in_index_forget_list()
    with closing(sqlite3.connect(evidence.index_path())) as db, db:
        db.execute("PRAGMA user_version = 3")
    with pytest.raises(evidence.DetailedError) as error:
        evidence.import_evidence(CLIENT_B, [run_a])
    assert error.value.details["cause"] == "index_older"
    plan = evidence.rebuild()
    assert plan["forget_list"] == "scope names only"
    evidence.rebuild(plan["preview_id"])
    with pytest.raises(ValueError, match="asked ArchiveBench to forget"):
        evidence.import_evidence(CLIENT_A, [run_a])


# --- Forgetting covers every hash in a record, whatever field it is in (third review of PR #101).


def blocked(folder, record):
    save(folder / "results.json", {"version": 1, "trials": [], **record})
    try:
        evidence.import_evidence(CLIENT_B, [folder])
    except evidence.DetailedError as error:
        assert error.details["cause"] == "forgotten_evidence"
        return True
    return False


def test_a_copy_with_one_more_fingerprint_is_stored_and_forgotten(tmp_path):
    record = run_record([], status="interrupted", samples=[], skipped=[])
    more = copy.deepcopy(record)
    more["source_fingerprints"]["second.mov"] = sha("card two")
    one, two = write_run(tmp_path / "one", record), write_run(tmp_path / "two", more)
    done = evidence.import_evidence(CLIENT_A, [one, two])
    assert results(done) == ["imported", "imported"]
    forget(CLIENT_A)
    later = run_record([trial("b", 2.5)], footage="card two", build="ffmpeg two")
    assert blocked(tmp_path / "later", later)


@pytest.mark.parametrize("carrier", ["preset", "review"])
def test_an_experiment_named_by_a_related_record_stays_forgotten(tmp_path, run_a, carrier):
    if carrier == "preset":
        folder, name = write_job(tmp_path / "archive", ["verified"]), "archive-manifest.json"
        record = json.loads((folder / name).read_text(encoding="utf-8"))
        record["job"]["preset"]["evidence"]["benchmark_identity"] = sha("earlier")
    else:
        folder, name = run_a, "visual-reviews.json"
        record = json.loads((folder / name).read_text(encoding="utf-8"))
        record[0]["benchmark_identity"] = sha("earlier")
    save(folder / name, record)
    evidence.import_evidence(CLIENT_A, [folder])
    forget(CLIENT_A)
    other = run_record([trial("b", 2.5)], footage="card two", identity=sha("earlier"))
    assert blocked(tmp_path / "later", other)


def containers(value, path=()):
    yield path
    for key, item in value.items() if isinstance(value, dict) else enumerate(value):
        if isinstance(item, (dict, list)):
            yield from containers(item, (*path, key))


def test_every_hash_outside_the_skip_list_blocks_a_later_record(tmp_path, monkeypatch):
    # Hundreds of imports; the deliberately slow hash of the scope name is not under test.
    monkeypatch.setattr(evidence.hashlib, "scrypt", lambda key, **_: key.ljust(32)[:32])
    folder = write_job(tmp_path / "both", ["verified", "failed"])
    write_run(folder, run_record([trial("a", 1.5)], screening=[trial("s", 2.5)]))
    save(folder / "visual-reviews.json", [{"trial": "x", "candidate": {"sha256": sha("a")}}])
    save(folder / "job.json", {"type": "archive-job", "output_root": "nowhere", "preset": {}})
    job = folder / "job.json"
    kept, skipped, sources = {}, {}, [folder, job]
    for name in ("results.json", "visual-reviews.json", "archive-manifest.json", "job.json"):
        record = json.loads((folder / name).read_text(encoding="utf-8"))
        for path in list(containers(record)):
            inside = record
            for key in path:
                inside = inside[key]
            # Every value, and a new entry, a new key and a deeper value in every container.
            spots = list(inside) if isinstance(inside, dict) else list(range(len(inside)))
            found = skipped if evidence.SHARED_KEYS & {*path} else kept
            for spot in [*spots, "new", "key", "deep"]:
                item = inside.get(spot) if isinstance(inside, dict) else None
                # A container has spots of its own, and the importer refuses another version or type.
                if isinstance(item, (dict, list)) or not path and spot in ("version", "type"):
                    continue
                value = sha([name, *path, spot, "position"])
                target = skipped if spot in evidence.SHARED_KEYS else found
                target[value] = (name, *path, spot)
                entry = {"deep": {"er": [value]}}.get(spot, value)
                if isinstance(inside, list):
                    inside.append({value: 1} if spot == "key" else entry)
                elif spot == "key":
                    inside[value] = 1
                else:
                    inside[spot] = entry
        save(folder / name, record)
    evidence.import_evidence(CLIENT_A, sources)
    forget(CLIENT_A)
    assert len(kept) > 200 and skipped
    escaped = [path for value, path in kept.items() if not blocked(tmp_path / "x", {"x": value})]
    assert escaped == []
    # Tool and machine hashes are the same for every client.
    assert not any(blocked(tmp_path / "x", {"x": value}) for value in list(skipped)[:5])


# --- No fact is tied to a file, trial or section against an identity in the record (fourth review).


def archive_rows(folder, change):
    """The observations of one imported archive folder after `change` edits its manifest."""
    manifest = json.loads((folder / "archive-manifest.json").read_text(encoding="utf-8"))
    change(manifest)
    save(folder / "archive-manifest.json", manifest)
    evidence.import_evidence(CLIENT_A, [folder])
    return {row["reference"]: row for row in only_document(CLIENT_A)["observations"]}


def run_rows(folder, record, reviews=()):
    save(write_run(folder, record) / "visual-reviews.json", list(reviews))
    evidence.import_evidence(CLIENT_A, [folder])
    return {row["reference"]: row for row in only_document(CLIENT_A)["observations"]}


@pytest.mark.parametrize("listed_by", ["selected_sources", "selected_files"])
@pytest.mark.parametrize(
    "exception, quality",
    [
        (None, 24),
        ({"path": "c0.MOV", "action": "stronger-setting", "preset": "stronger"}, 20),
        ({"path": "c0.MOV", "action": "other-resolution", "preset": "smaller"}, 20),
        ({"path": "C0.mov", "action": "keep-original"}, None),
        ({"path": "C0.mov", "action": "stronger-setting"}, None),
        ({"path": "C0.mov", "action": "future-action"}, None),
        ("not an exception", None),
        ({"path": "other.mov", "action": "keep-original"}, 24),
    ],
)
def test_a_waiting_file_has_its_own_exception_settings(tmp_path, exception, quality, listed_by):
    def change(manifest):
        job = manifest["job"]
        if isinstance(exception, dict) and "preset" in exception:
            stronger = make_preset({**manifest["settings"], "quality": 20}, "Stronger", "note")
            job["exceptions"] = [{**exception, "preset": stronger}]
        elif exception:
            job["exceptions"] = [exception]
        if listed_by == "selected_files":
            del manifest["selected_sources"]
            job["selected_files"] = ["C0.mov"]

    row = archive_rows(write_job(tmp_path / "archive", []), change)["selected/1"]
    assert (row["facts"]["settings"] or {}).get("quality") == quality
    assert (row["setting"] is None) == (quality is None)
    keeps = exception == {"path": "C0.mov", "action": "keep-original"}
    assert row["facts"]["reasons"] == (["job_exception"] if keeps else [])
    assert ("settings" in row["facts"]["unknown"]) == (quality is None and not keeps)


def test_a_recorded_file_is_not_waiting_under_another_spelling(tmp_path):
    def change(manifest):
        del manifest["selected_sources"]
        manifest["job"]["selected_files"] = ["c0.MOV"]

    rows = archive_rows(write_job(tmp_path / "archive", ["verified"]), change)
    assert "records/1" in rows and "selected/1" not in rows


def test_a_kept_original_names_an_exception_only_when_the_job_has_it(tmp_path):
    def change(manifest):
        for record in manifest["records"]:
            record.update(gaps=[], settings=None)
        manifest["job"]["exceptions"] = [{"path": "C0.mov", "action": "keep-original"}]

    folder = write_job(tmp_path / "archive", ["keep_original", "keep_original"])
    rows = archive_rows(folder, change)
    assert rows["records/1"]["facts"]["reasons"] == ["job_exception"]
    assert rows["records/2"]["facts"]["reasons"] == ["not-recorded"]
    assert rows["records/1"]["facts"]["settings"] is None


def test_archive_settings_that_contradict_each_other_are_unknown(tmp_path):
    folder = write_job(tmp_path / "archive", [])
    rows = archive_rows(folder, lambda manifest: manifest["settings"].update(quality=30))
    assert rows["selected/1"]["facts"]["settings"] is None
    # The estimates belong to the preset, not to the manifest.
    assert rows["preset/estimates"]["facts"]["settings"]["quality"] == 24


def test_estimates_of_an_edited_preset_have_unknown_settings(tmp_path):
    def change(manifest):
        manifest["job"]["preset"]["settings"]["quality"] = 30

    rows = archive_rows(write_job(tmp_path / "archive", []), change)
    assert rows["preset/estimates"]["facts"]["settings"] is None
    assert rows["preset/estimates"]["setting"] is None


def test_a_record_without_a_job_keeps_its_own_settings(tmp_path):
    def change(manifest):
        del manifest["job"]
        manifest["records"][0]["settings"] = {**manifest["settings"], "quality": 20}
        del manifest["records"][1]["settings"]

    rows = archive_rows(write_job(tmp_path / "archive", ["verified", "verified"]), change)
    found = [rows[f"records/{n}"]["facts"]["settings"]["quality"] for n in (1, 2)]
    assert found == [20, 24]


def test_a_decision_filed_under_another_kind_is_not_stored_as_that_kind(tmp_path):
    def change(manifest):
        manifest["replacement_acceptance"]["visual"]["kind"] = "editor"

    folder = write_job(tmp_path / "archive", ["verified"])
    rows = archive_rows(folder, change)
    assert "acceptance/visual" not in rows and "acceptance/quality-tradeoff" in rows
    unknown = only_document(CLIENT_A)["facts"]["unknown"]
    assert "a decision of an unrecognized kind" in unknown


@pytest.mark.parametrize(
    "changes, attached",
    [
        ({}, True),
        ({"benchmark_identity": sha(["card one", "ffmpeg one"])}, True),
        ({"candidate": {"sha256": sha("older encode")}}, False),
        ({"candidate": {}}, False),
        ({"benchmark_identity": sha("another experiment")}, False),
    ],
)
def test_a_review_belongs_to_a_trial_only_by_its_encode(tmp_path, changes, attached):
    review = {"trial": trial("a", 0)["id"], "decision": "accept", "candidate": {"sha256": sha("a")}}
    rows = run_rows(tmp_path / "run", run_record([trial("a", 1.5)]), [{**review, **changes}])
    [row] = [row for row in rows.values() if row["kind"] == "human-judgment"]
    assert (row["facts"]["trial"], row["status"]) == ("trials/1" if attached else None, "accept")
    assert ("which trial was reviewed" in row["facts"]["unknown"]) == (not attached)


def test_reordered_source_fingerprints_are_another_record(tmp_path):
    record = run_record([trial("a", 1.5)])
    prints = {f"{PRIVATE}\\clip.mov": sha("card one"), f"{PRIVATE}\\two.mov": sha("card two")}
    # Without a planned path, only the order says which file the section came from.
    record["config"]["samples"] = [{"start": 3.0}]
    one = write_run(tmp_path / "one", {**record, "source_fingerprints": prints})
    turned = dict(reversed(prints.items()))
    two = write_run(tmp_path / "two", {**record, "source_fingerprints": turned})
    assert results(evidence.import_evidence(CLIENT_A, [one, two])) == ["imported", "imported"]
    sources = [document["observations"][0]["source"] for document in exported(CLIENT_A)]
    assert sources == [f"archivebench-fast-v1:{sha(card)}" for card in ("card one", "card two")]


def test_a_section_whose_planned_file_contradicts_its_source_is_unknown(tmp_path):
    record = run_record([trial("a", 1.5)])
    other = {f"{PRIVATE}\\two.mov": sha("card two")}
    record["source_fingerprints"] = {**other, **record["source_fingerprints"]}
    del record["samples"][0]["start"]
    row = run_rows(tmp_path / "run", record)["trials/1"]
    assert row["source"] is None and row["section"] is None
    section = only_document(CLIENT_A)["facts"]["sections"]["sample-1"]
    assert section["start_seconds"] is None


def test_two_sections_with_one_id_describe_no_trial(tmp_path):
    record = run_record([trial("a", 1.5)])
    record["samples"].append({**record["samples"][0], "start": 30.0})
    row = run_rows(tmp_path / "run", record)["trials/1"]
    assert row["source"] is None and row["section"] is None


def test_defaults_do_not_fill_in_what_the_run_contradicts(tmp_path):
    skipped = {"stage": "capability", "variant": "match-source", "encoder": "av1_nvenc"}
    checked = trial("v", 2.5, sample="validation-1")
    del checked["stage"]
    record = run_record([trial("a", 1.5, resolution="1080p"), checked], skipped=[skipped])
    record["config"]["efforts"] = ["fast", "quality"]
    variant = {"id": "match-source", "label": "x", "pixel_format": "source"}
    record["config"]["variants"] = [{**variant, "resolution": "720p"}]
    rows = run_rows(tmp_path / "run", record)
    settings = rows["skipped/1"]["facts"]["settings"]
    # One effort was not recorded, and the variant meant another format when it was measured.
    assert (settings["effort"], settings["resolution"]) == (None, None)
    assert rows["trials/2"]["facts"]["stage"] is None


def test_a_skip_at_another_quality_is_not_the_unfinished_work(tmp_path):
    work = {"sample": "sample-1", "variant": "match-source", "encoder": "av1_nvenc"}
    skips = [{**work, "quality": 30}, {**work, "quality": 28}, work]
    record = run_record([], strategy="fixed", skipped=skips)
    record["work"] = [{**work, "quality": 28, "status": "failed", "reason": "why"}]
    assert set(run_rows(tmp_path / "run", record)) == {"work/1", "skipped/1"}


@pytest.mark.parametrize("field", ["source_hash", "output_hash"])
@pytest.mark.parametrize("name", ["", "blake3:", "BLAKE3:", "future-hash:"])
def test_a_forgotten_archived_file_stays_forgotten_with_any_algorithm(tmp_path, field, name):
    folder = write_job(tmp_path / "archive", ["verified"])
    value = name + sha("footage")

    def change(manifest):
        manifest["records"][0][field] = value

    row = archive_rows(folder, change)["records/1"]
    # An unknown algorithm leaves that one hash unknown and keeps the rest of the record.
    assert row["status"] == "verified" and len(row["facts"]["values"]) == 3
    found = {"": f"sha256:{value}", "blake3:": value}.get(name)
    if field == "source_hash":
        assert row["source"] == found
    else:
        algorithm, _, output = (found or "sha256:").partition(":")
        assert row["facts"][f"output_{algorithm}"] == (output or None)
    forget(CLIENT_A)
    assert blocked(tmp_path / "later", {"x": value})
    assert blocked(tmp_path / "later", {"x": sha("footage")})
    assert not blocked(tmp_path / "later", {"x": name + sha("other footage")})


# --- The Rec.709 policy, the forget list in its own file, and corrections (issue #70).


@pytest.mark.parametrize(
    "recorded, stored",
    [("native-samples-v3", "native-samples-v3"), (None, None), (PRIVATE, "other")],
)
def test_each_run_keeps_its_rec709_policy_or_says_unknown(tmp_path, recorded, stored):
    record = run_record([trial("a", 1.5)])
    if recorded:
        record["rec709_policy"] = recorded
    evidence.import_evidence(CLIENT_A, [write_run(tmp_path / "run", record)])
    facts = only_document(CLIENT_A)["facts"]
    assert facts["rec709_policy"] == stored
    assert ("rec709 policy" in facts["unknown"]) == (stored is None)
    # A document that an older version imported has no such fact.
    with closing(sqlite3.connect(evidence.index_path())) as db, db:
        db.execute("UPDATE document SET facts = '{}'")
    assert only_document(CLIENT_A)["facts"]["rec709_policy"] is None


@pytest.mark.parametrize("lose", ["delete", "rebuild"])
def test_the_forget_list_outlives_the_index(run_a, lose):
    evidence.import_evidence(CLIENT_A, [run_a])
    forget(CLIENT_A)
    if lose == "delete":
        evidence.index_path().unlink()
    else:
        evidence.rebuild(evidence.rebuild()["preview_id"])
    with pytest.raises(ValueError, match="asked ArchiveBench to forget"):
        evidence.import_evidence(CLIENT_A, [run_a])
    with pytest.raises(ValueError, match="forgotten with another scope"):
        evidence.import_evidence(CLIENT_B, [run_a])
    assert results(evidence.import_evidence(CLIENT_A, [run_a], readd=True)) == ["imported"]
    evidence.index_path().unlink()
    assert results(evidence.import_evidence(CLIENT_A, [run_a])) == ["imported"]


def test_an_existing_index_moves_its_forget_list_without_losing_it(tmp_path, run_a):
    other = write_run(tmp_path / "other", run_record([trial("o", 6.5)], footage="card two"))
    evidence.import_evidence(CLIENT_A, [run_a])
    evidence.import_evidence(CLIENT_B, [other])
    forget(CLIENT_A)
    kept = exported(CLIENT_B)
    in_index_forget_list()
    assert exported(CLIENT_B) == kept
    with closing(sqlite3.connect(evidence.index_path())) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (evidence.SCHEMA_VERSION,)
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'forgotten'").fetchone()
    evidence.index_path().unlink()
    with pytest.raises(ValueError, match="asked ArchiveBench to forget"):
        evidence.import_evidence(CLIENT_A, [run_a])


@pytest.mark.parametrize("damaged", [False, True])
def test_a_rebuild_of_an_older_layout_moves_or_reports_the_forget_list(run_a, damaged):
    evidence.import_evidence(CLIENT_A, [run_a])
    forget(CLIENT_A)
    in_index_forget_list()
    path = evidence.index_path()
    if damaged:
        content = path.read_bytes()
        path.write_bytes(content[:100] + b"\xff" * (len(content) - 100))
    plan = evidence.rebuild()
    assert plan["forget_list"] == ("unreadable" if damaged else "kept")
    evidence.rebuild(plan["preview_id"])
    path.unlink()
    if damaged:
        assert results(evidence.import_evidence(CLIENT_A, [run_a])) == ["imported"]
    else:
        with pytest.raises(ValueError, match="asked ArchiveBench to forget"):
            evidence.import_evidence(CLIENT_A, [run_a])


@pytest.mark.parametrize("step", ["fsync", "replace"])
@pytest.mark.parametrize("command", ["forget", "migrate"])
def test_an_interrupted_write_of_the_forget_list_loses_nothing(
    tmp_path, private_folder, run_a, monkeypatch, step, command
):
    other = write_run(tmp_path / "other", run_record([trial("o", 6.5)], footage="card two"))
    evidence.import_evidence(CLIENT_A, [run_a])
    evidence.import_evidence(CLIENT_B, [other])
    forget(CLIENT_A)
    if command == "migrate":
        in_index_forget_list()
        interrupted = evidence.list_scopes
    else:
        preview = evidence.forget(CLIENT_B)["preview_id"]
        interrupted = partial(evidence.forget, CLIENT_B, preview)

    def stop(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(evidence.os, step, stop)
    with pytest.raises(KeyboardInterrupt):
        interrupted()
    monkeypatch.undo()
    monkeypatch.setenv("ARCHIVEBENCH_PROFILE_PATH", str(private_folder / "eye-profile.json"))
    assert not list(private_folder.glob("*.new"))
    # Nothing was removed, and the next command completes.
    assert [row["scope"] for row in evidence.list_scopes()["scopes"]] == [CLIENT_B]
    with pytest.raises(ValueError, match="asked ArchiveBench to forget"):
        evidence.import_evidence(CLIENT_A, [run_a])


def test_a_forget_that_stops_before_the_index_changes_refuses_too_much(run_a, monkeypatch):
    evidence.import_evidence(CLIENT_A, [run_a])
    preview = evidence.forget(CLIENT_A)["preview_id"]
    write = evidence._write_forgotten

    def stop_after(salts):
        write(salts)
        raise KeyboardInterrupt

    monkeypatch.setattr(evidence, "_write_forgotten", stop_after)
    with pytest.raises(KeyboardInterrupt):
        evidence.forget(CLIENT_A, preview)
    monkeypatch.setattr(evidence, "_write_forgotten", write)
    with pytest.raises(ValueError, match="asked ArchiveBench to forget"):
        evidence.import_evidence(CLIENT_A, [run_a])
    assert forget(CLIENT_A)["executed"]
    assert evidence.list_scopes()["scopes"] == []


@pytest.mark.parametrize("content", ["someone's notes", '{"type": "other"}', ""])
def test_an_unreadable_forget_list_stops_every_import_and_stays(run_a, content):
    evidence.import_evidence(CLIENT_A, [run_a])
    listed = evidence.forgotten_path()
    listed.write_text(content, encoding="utf-8")
    preview = evidence.forget(CLIENT_A)["preview_id"]
    for command in (
        lambda: evidence.import_evidence(CLIENT_A, [run_a]),
        lambda: evidence.forget(CLIENT_A, preview),
    ):
        with pytest.raises(evidence.DetailedError) as error:
            command()
        assert error.value.details["cause"] == "forget_list_unreadable"
    assert listed.read_text(encoding="utf-8") == content
    assert exported(CLIENT_A)


def test_a_correction_points_at_the_original_and_can_be_retracted(run_a):
    evidence.import_evidence(CLIENT_A, [run_a])
    before = only_document(CLIENT_A)
    key = before["document"]
    sources = {p: p.read_bytes() for p in run_a.iterdir()}
    field, reference = "facts.settings.quality", "trials/1"
    first = evidence.correct(CLIENT_A, key, field, 22, reference)
    assert first["result"] == "corrected"
    assert evidence.correct(CLIENT_A, key, field, 22, reference)["result"] == "unchanged"
    second = evidence.correct(CLIENT_A, key, field, None, reference)
    evidence.correct(CLIENT_A, key, "facts.values.vmaf", 90, reference)
    evidence.correct(CLIENT_A, key, "status", "failed", reference)
    evidence.correct(CLIENT_A, key, "facts.purpose", "client")
    after = only_document(CLIENT_A)
    corrections = after.pop("corrections")
    before.pop("corrections")
    # The recorded facts and the source files are as they were.
    assert after == before and {p: p.read_bytes() for p in run_a.iterdir()} == sources
    assert [(row["reference"], row["field"], row["value"]) for row in corrections] == [
        (reference, field, 22),
        (reference, field, None),
        (reference, "facts.values.vmaf", 90),
        (reference, "status", "failed"),
        (None, "facts.purpose", "client"),
    ]
    # A later value replaces the earlier one, which stays on record.
    assert [bool(row["retracted_at"]) for row in corrections] == [True, False, False, False, False]
    assert evidence.retract(CLIENT_A, key, second["id"])["result"] == "retracted"
    assert evidence.retract(CLIENT_A, key, second["id"])["result"] == "unchanged"
    assert only_document(CLIENT_A)["corrections"][1]["retracted_at"]
    assert exported(CLIENT_A)[0]["corrections"] == only_document(CLIENT_A)["corrections"]


@pytest.mark.parametrize(
    "field, value, reference",
    [
        ("facts.settings.quality", PRIVATE, "trials/1"),
        ("facts.settings.quality", "other", "trials/1"),
        ("facts.settings.quality", float("nan"), "trials/1"),
        ("facts.settings.quality", "libx265", "trials/1"),
        ("facts.settings.encoder", 3, "trials/1"),
        ("facts.encoded_sha256", "libx265", "trials/1"),
        ("facts.settings", 1, "trials/1"),
        ("facts.values.ssim", 1, "trials/1"),
        ("facts.nothing", 1, "trials/1"),
        ("source", "libx265", "trials/1"),
        ("facts.purpose", "client", "trials/9"),
    ],
)
def test_a_correction_stores_only_numbers_and_known_words(run_a, field, value, reference):
    evidence.import_evidence(CLIENT_A, [run_a])
    key = only_document(CLIENT_A)["document"]
    with pytest.raises(ValueError):
        evidence.correct(CLIENT_A, key, field, value, reference)
    assert only_document(CLIENT_A)["corrections"] == []


def test_corrections_stay_with_their_scope_and_document(tmp_path, run_a):
    evidence.import_evidence(CLIENT_A, [run_a])
    evidence.import_evidence(CLIENT_B, [run_a])
    a, b = only_document(CLIENT_A)["document"], only_document(CLIENT_B)["document"]
    made = evidence.correct(CLIENT_A, a, "facts.purpose", "client")
    assert only_document(CLIENT_B)["corrections"] == []
    with pytest.raises(ValueError, match="No correction"):
        evidence.retract(CLIENT_B, b, made["id"])
    # A rebuild keeps them, and they return with the import of their document.
    plan = evidence.rebuild()
    assert plan["corrections_kept"] == 1
    evidence.rebuild(plan["preview_id"])
    assert CLIENT_A.encode() not in evidence.index_path().read_bytes()
    evidence.import_evidence(CLIENT_A, [run_a])
    assert [row["value"] for row in only_document(CLIENT_A)["corrections"]] == ["client"]


@pytest.mark.parametrize("rebuilt_first", [False, True])
def test_forgetting_removes_corrections_and_readd_does_not_bring_them_back(run_a, rebuilt_first):
    evidence.import_evidence(CLIENT_A, [run_a])
    key = only_document(CLIENT_A)["document"]
    preview = evidence.forget(CLIENT_A)["preview_id"]
    evidence.correct(CLIENT_A, key, "facts.purpose", "client")
    with pytest.raises(ValueError, match="changed since"):
        evidence.forget(CLIENT_A, preview)
    if rebuilt_first:
        evidence.rebuild(evidence.rebuild()["preview_id"])
    assert forget(CLIENT_A)["corrections"] == 1
    with closing(sqlite3.connect(evidence.index_path())) as db:
        assert db.execute("SELECT COUNT(*) FROM correction").fetchone() == (0,)
    with pytest.raises(ValueError, match="No document|Nothing is indexed"):
        evidence.correct(CLIENT_A, key, "facts.purpose", "client")
    with pytest.raises(ValueError, match="asked ArchiveBench to forget"):
        evidence.import_evidence(CLIENT_A, [run_a])
    evidence.import_evidence(CLIENT_A, [run_a], readd=True)
    assert only_document(CLIENT_A)["corrections"] == []


def test_correct_and_retract_commands(run_a, monkeypatch, capsys):
    evidence.import_evidence(CLIENT_A, [run_a])
    key = only_document(CLIENT_A)["document"]
    target = ("--scope", CLIENT_A, key)
    change = ("facts.settings.quality", "22", "--reference", "trials/1")
    made = cli_json(monkeypatch, capsys, "correct", *target, *change)
    assert made["value"] == 22
    unknown = cli_json(monkeypatch, capsys, "correct", *target, "facts.purpose", "unknown")
    assert unknown["value"] is None
    removed = cli_json(monkeypatch, capsys, "retract", *target, made["id"])
    assert removed["result"] == "retracted"


# --- Second review of PR #127.


def test_a_readd_that_cannot_commit_keeps_the_client_forgotten(run_a, monkeypatch):
    evidence.import_evidence(CLIENT_A, [run_a])
    forget(CLIENT_A)
    listed = evidence.forgotten_path().read_bytes()
    monkeypatch.setattr(sqlite3, "connect", partial(sqlite3.connect, timeout=0))
    with closing(sqlite3.connect(evidence.index_path(), isolation_level=None)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM scope").fetchall()
        with pytest.raises(OSError):
            evidence.import_evidence(CLIENT_A, [run_a], readd=True)
    assert evidence.forgotten_path().read_bytes() == listed
    with pytest.raises(ValueError, match="asked ArchiveBench to forget"):
        evidence.import_evidence(CLIENT_A, [run_a])


def test_a_readd_shortens_the_list_only_while_the_index_is_locked(run_a, monkeypatch):
    evidence.import_evidence(CLIENT_A, [run_a])
    forget(CLIENT_A)
    write, seen = evidence._write_forgotten, []

    def while_writing(salts):
        with closing(sqlite3.connect(evidence.index_path(), timeout=0)) as other:
            # The import is committed, and no other process can forget until the list is written.
            with pytest.raises(sqlite3.OperationalError):
                other.execute("SELECT * FROM scope").fetchall()
        seen.append(True)
        write(salts)
        raise KeyboardInterrupt

    monkeypatch.setattr(evidence, "_write_forgotten", while_writing)
    with pytest.raises(KeyboardInterrupt):
        evidence.import_evidence(CLIENT_A, [run_a], readd=True)
    assert seen and exported(CLIENT_A)


def test_an_index_rebuilt_by_an_older_version_is_upgraded(run_a):
    evidence.import_evidence(CLIENT_A, [run_a])
    key = only_document(CLIENT_A)["document"]
    evidence.correct(CLIENT_A, key, "facts.purpose", "client")
    forget_me = write_run(run_a.parent / "gone", run_record([trial("g", 8.5)], footage="gone"))
    evidence.import_evidence(CLIENT_B, [forget_me])
    forget(CLIENT_B)
    # An older rebuild leaves the table it does not know, under a new salt.
    with closing(sqlite3.connect(evidence.index_path())) as db, db:
        db.execute("CREATE TABLE forgotten (digest TEXT PRIMARY KEY, what TEXT) WITHOUT ROWID")
        db.execute("ALTER TABLE secret DROP COLUMN listed")
        db.execute("UPDATE secret SET salt = ?", (b"n" * 32,))
        db.execute("PRAGMA user_version = 4")
    assert forget(CLIENT_A)["corrections"] == 0
    with closing(sqlite3.connect(evidence.index_path())) as db:
        assert db.execute("SELECT COUNT(*) FROM correction").fetchone() == (0,)


@pytest.mark.parametrize("index", ["kept", "deleted then used", "upgraded"])
def test_a_missing_forget_list_is_not_an_empty_one(run_a, index):
    other = write_run(run_a.parent / "other", run_record([trial("o", 6.5)], footage="card two"))
    evidence.import_evidence(CLIENT_A, [run_a])
    evidence.import_evidence(CLIENT_B, [other])
    forget(CLIENT_A)
    if index == "upgraded":
        in_index_forget_list()
        evidence.list_scopes()
    elif index == "deleted then used":
        evidence.index_path().unlink()
        evidence.import_evidence(CLIENT_B, [other])
    evidence.forgotten_path().unlink()
    preview = evidence.forget(CLIENT_B)["preview_id"]
    for command in (
        lambda: evidence.import_evidence(CLIENT_A, [run_a]),
        lambda: evidence.forget(CLIENT_B, preview),
    ):
        with pytest.raises(evidence.DetailedError) as error:
            command()
        assert error.value.details["cause"] == "forget_list_missing"
    plan = evidence.rebuild()
    assert plan["forget_list"] == "missing"
    # The approved rebuild is how to go on without it.
    evidence.rebuild(plan["preview_id"])
    assert results(evidence.import_evidence(CLIENT_A, [run_a])) == ["imported"]


def test_list_counts_corrections_and_each_repeats_the_original(run_a):
    evidence.import_evidence(CLIENT_A, [run_a])
    key = only_document(CLIENT_A)["document"]
    made = evidence.correct(CLIENT_A, key, "facts.settings.quality", 22, "trials/1")
    evidence.correct(CLIENT_A, key, "facts.purpose", "client")
    [listed] = evidence.list_documents(CLIENT_A)["documents"]
    assert listed["corrections"] == 2
    evidence.retract(CLIENT_A, key, made["id"])
    assert evidence.list_documents(CLIENT_A)["documents"][0]["corrections"] == 1
    assert [row["original"] for row in exported(CLIENT_A)[0]["corrections"]] == [24, None]
    assert made["original"] == 24


@pytest.mark.parametrize(
    "field, wrong, right, reference",
    [
        ("facts.rec709_policy", "libx265", "native-samples-v3", None),
        ("facts.rec709_policy", 13055551234, None, None),
        ("facts.purpose", "libx265", "client", None),
        ("facts.purpose", 3, "client", None),
        ("facts.logical_cpus", "client", 8, None),
        ("facts.settings.effort", "client", "balanced", "trials/1"),
        ("facts.settings.quality", True, 22, "trials/1"),
        ("facts.run_identity", 3, None, None),
    ],
)
def test_an_unknown_fact_takes_only_its_own_kind(tmp_path, field, wrong, right, reference):
    record = run_record([trial("a", 1.5)])
    del record["environment"]["logical_cpus"], record["trials"][0]["effort"], record["identity"]
    del record["trials"][0]["quality"]
    record["config"]["efforts"] = ["fast", "quality"]
    evidence.import_evidence(CLIENT_A, [write_run(tmp_path / "run", record)])
    key = only_document(CLIENT_A)["document"]
    with pytest.raises(ValueError):
        evidence.correct(CLIENT_A, key, field, wrong, reference)
    assert evidence.correct(CLIENT_A, key, field, right, reference)["original"] is None


def test_a_number_too_large_to_hold_is_an_ordinary_error(run_a, monkeypatch, capsys):
    evidence.import_evidence(CLIENT_A, [run_a])
    key = only_document(CLIENT_A)["document"]
    huge = "9" * 400
    with pytest.raises(SystemExit):
        cli_json(
            monkeypatch,
            capsys,
            "correct",
            "--scope",
            CLIENT_A,
            key,
            "facts.values.vmaf",
            huge,
            "--reference",
            "trials/1",
        )
    error = json.loads(capsys.readouterr().err.splitlines()[-1])
    assert error["reason"] == "invalid_input"


def test_marks_copies_repeats_and_other_setups(tmp_path):
    first = write_run(tmp_path / "first", run_record([trial("a", 1.0)]))
    again = write_run(tmp_path / "again", run_record([trial("b", 2.0)], note="rerun"))
    newer = write_run(tmp_path / "newer", run_record([trial("c", 3.0)], build="ffmpeg two"))
    deeper = write_run(tmp_path / "deeper", run_record([trial("a", 1.0)], note="deeper"))
    evidence.import_evidence(CLIENT_A, [first, again, newer, deeper])
    [scope] = evidence.export([CLIENT_A])["scopes"]
    rows = [scope["marks"][f"{d['document']}/trials/1"] for d in scope["documents"]]
    one, two, other, copied = rows
    assert len(one["copy_of"]) == 1 and len(one["repeat_of"]) == 1
    assert [found["differs"] for found in one["other_setup"]] == [["build"]]
    assert len(two["repeat_of"]) == 2 and "copy_of" not in two
    assert "repeat_of" not in other and len(other["other_setup"]) == 3
    assert not any("stale" in row for row in rows)


def test_a_changed_or_proxy_source_marks_every_observation_of_it(tmp_path):
    clip, proxy = tmp_path / "clip.mov", tmp_path / "Proxies" / "clip.mov"
    proxy.parent.mkdir()
    clip.write_bytes(b"first take")
    proxy.write_bytes(b"small copy")

    def run_of(name, path, **changes):
        prints = {str(path): fast_source_fingerprint(path)}
        record = run_record([trial(name, 1.0)], source_fingerprints=prints, **changes)
        record["config"] = {"samples": [{"path": str(path), "start": 3.0}]}
        return write_run(tmp_path / name, record)

    folder, small = run_of("a", clip), run_of("p", proxy)

    def stale():
        [scope] = evidence.export([CLIENT_A])["scopes"]
        keys = [f"{d['document']}/trials/1" for d in scope["documents"]]
        return [scope["marks"].get(key, {}).get("stale") for key in keys]

    evidence.import_evidence(CLIENT_A, [folder, small])
    assert stale() == [None, ["proxy"]]

    clip.write_bytes(b"second take")
    again = evidence.import_evidence(CLIENT_A, [folder])
    assert again["results"] == {"imported": 1}
    assert stale() == [["source-changed"], ["proxy"], ["source-changed"]]
    assert str(tmp_path).encode() not in evidence.index_path().read_bytes()


def test_explained_run_holds_no_private_word_or_file_hash(tmp_path):
    from archivebench.explain import explain_record

    run = tmp_path / "run"
    run.mkdir()
    save(run / "results.json", run_record([trial("one", 2.0), trial("two", 3.0, quality=28)]))
    told = explain_record(run)
    text = json.dumps(told["records"])
    assert "Smith" not in text and sha("one") not in text and sha("card one") not in text
    [record] = told["records"]
    [first, second] = [o for o in record["observations"] if o["reference"].startswith("trials/")]
    # The same section keeps one id, so a reader can still compare settings on it.
    assert first["section"] == second["section"] and first["setting"] != second["setting"]
    assert first["facts"]["settings"]["quality"] == {"value": 24, "unit": "encoder quality scale"}
    assert {"name": "vmaf", "value": 95.5, "unit": "VMAF 0-100"} in first["facts"]["values"]
