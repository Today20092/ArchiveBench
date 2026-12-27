"""The evidence index, fed only with generated records: no footage, FFmpeg or real run."""

import copy
import json
import shutil
import sqlite3
import sys

import pytest

from archivebench import cli, evidence
from archivebench.core import fingerprint, save
from archivebench.presets import make_preset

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


def forget(scope):
    return evidence.forget(scope, evidence.forget(scope)["preview_id"])


def results(value):
    return [document["result"] for document in value["documents"]]


def only_document(scope):
    [document] = evidence.list_documents(scope)["documents"]
    return evidence.inspect_document(scope, document["document"])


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
    assert review["facts"]["matches_trial"] is True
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
    assert rows["selected/4"]["status"] == "unfinished"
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
    assert results(again) == ["updated"]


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
    assert results(evidence.import_evidence(CLIENT_A, [moved])) == ["updated"]
    assert results(evidence.import_evidence(CLIENT_A, [run_a])) == ["kept newer"]
    assert evidence.list_documents(CLIENT_A)["comparison"]["measurements"] == 2


def test_repeat_new_footage_new_setting_and_new_build_stay_distinguishable(tmp_path):
    def comparison(name, record):
        evidence.import_evidence(CLIENT_A, [write_run(tmp_path / name, record)])
        counts = evidence.list_documents(CLIENT_A)["comparison"]
        keys = ("measurements", "repeat_timings", "source_files", "settings", "tool_builds")
        return tuple(counts[key] for key in keys)

    assert comparison("first", run_record([trial("a", 10.125)])) == (1, 0, 1, 1, 1)
    # The same bytes at another time are a repeat; a cached copy of a timing is not.
    assert comparison("repeat", run_record([trial("a", 10.25)])) == (2, 1, 1, 1, 1)
    copied = trial("a", 10.125, cache_hit="cache")
    assert comparison("cached", run_record([copied], status="interrupted")) == (2, 1, 1, 1, 1)
    other = run_record([trial("c", 9.5)], footage="card two")
    assert comparison("footage", other) == (3, 1, 2, 1, 1)
    assert comparison("setting", run_record([trial("d", 8.5, quality=30)])) == (4, 1, 2, 2, 1)
    build = run_record([trial("e", 7.5)], build="ffmpeg two")
    assert comparison("build", build) == (5, 1, 2, 2, 2)


def test_missing_identities_are_unknown_not_guessed(tmp_path):
    record = run_record([trial("a", 10.125)])
    del record["source_fingerprints"], record["environment"], record["trials"][0]["effort"]
    record["trials"].append({"id": "bare"})
    evidence.import_evidence(CLIENT_A, [write_run(tmp_path / "old", record)])
    document = only_document(CLIENT_A)
    row, bare = document["observations"][:2]
    assert row["source"] is None and row["section"] is None and row["machine"] is None
    assert bare["event"] is None and "vmaf" in bare["facts"]["unknown"]
    assert "source identity" in document["facts"]["unknown"]
    assert evidence.list_documents(CLIENT_A)["comparison"]["cannot_be_compared"] == 1


def test_newer_result_shapes_import_with_predictions_apart(tmp_path):
    record = run_record([trial("a", 10.125, evidence_status="new")], source_aliases={"x": "y"})
    record["config"]["purpose"] = "client"
    attempt = {"encoder": "libx265", "effort": "balanced", "quality": 26, "status": "below floor"}
    attempt["prediction"] = {"vmaf": {"mean": 94.0, "sd": 1.0}, "other": {"mean": 1}}
    record["discovery"] = {"attempts": [attempt], "winner": None}
    evidence.import_evidence(CLIENT_A, [write_run(tmp_path / "new", record)])
    document = only_document(CLIENT_A)
    assert document["facts"]["purpose"] == "client"
    [guess] = [row for row in document["observations"] if row["kind"] == "predicted"]
    assert [value["name"] for value in guess["facts"]["values"]] == ["vmaf"]


def test_fixed_comparison_keeps_unfinished_and_failed_work_once(tmp_path):
    work = {"sample": "sample-1", "variant": "match-source", "quality": 30}
    failed = {**work, "id": "f", "encoder": "av1_nvenc", "status": "failed", "reason": PRIVATE}
    pending = {**work, "id": "p", "encoder": "libsvtav1", "status": "pending"}
    pending["estimated_seconds"] = 12.5
    record = run_record([trial("a", 10.125)], strategy="fixed", work=[failed, pending])
    record["skipped"] = [{**failed, "stage": "tuning"}]
    evidence.import_evidence(CLIENT_A, [write_run(tmp_path / "fixed", record)])
    rows = [
        (row["reference"], row["kind"], row["status"])
        for row in only_document(CLIENT_A)["observations"][1:]
    ]
    assert rows == [
        ("work/f", "measured", "failed"),
        ("work/p", "predicted", "recorded"),
        ("work/p", "measured", "pending"),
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
    plan = evidence.rebuild(CLIENT_A, [run_a, job])
    evidence.rebuild(CLIENT_A, [run_a, job], plan["preview_id"])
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

    def interrupted(db, scope_id, document):
        calls.append(store(db, scope_id, document))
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
        # The other client's own evidence is untouched and can be imported again.
        evidence.import_evidence(CLIENT_B, [shared])
        plan = evidence.rebuild(CLIENT_B, [shared])
        assert plan["scopes_removed"] == [{"scope": CLIENT_B, "benchmarks": 1, "archive_jobs": 0}]
        assert evidence.rebuild(CLIENT_B, [shared], plan["preview_id"])["forget_list"] == "kept"
        assert evidence.list_scopes()["forgotten"] == 1
    assert results(evidence.import_evidence(CLIENT_A, [run_a], readd=True)) == ["imported"]
    assert results(evidence.import_evidence(CLIENT_A, [run_a])) == ["unchanged"]


def test_reset_returns_the_same_facts(run_a):
    evidence.import_evidence(CLIENT_A, [run_a])

    def facts():
        document = only_document(CLIENT_A)
        document.pop("imported_at")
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
    with sqlite3.connect(evidence.index_path()) as db:
        db.execute(f"PRAGMA user_version = {version}")
    db.close()
    before = evidence.index_path().read_bytes()
    with pytest.raises(evidence.DetailedError) as error:
        evidence.import_evidence(CLIENT_B, [run_a])
    assert error.value.details["cause"] == f"index_{state}"
    assert evidence.index_path().read_bytes() == before
    plan = evidence.rebuild()
    assert (plan["state"], plan["forget_list"]) == (state, "kept")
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
    plan = evidence.rebuild(CLIENT_A, [run_a])
    assert (plan["state"], plan["forget_list"]) == ("damaged", "unreadable")
    assert path.read_bytes()[100:104] == b"\xff" * 4
    done = evidence.rebuild(CLIENT_A, [run_a], plan["preview_id"])
    assert results(done) == ["imported"]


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


def test_diverged_copies_are_kept_apart_without_counting_shared_encodes_twice(tmp_path):
    record = run_record([trial("a", 10.125), trial("b", 5.5, quality=26)])
    other = copy.deepcopy(record)
    other["trials"][1] = trial("c", 6.5, quality=28)
    one, two = write_run(tmp_path / "one", record), write_run(tmp_path / "two", other)
    assert results(evidence.import_evidence(CLIENT_A, [one, two, one])) == [
        "imported",
        "imported",
        "unchanged",
    ]
    assert evidence.list_documents(CLIENT_A)["comparison"]["measurements"] == 3
