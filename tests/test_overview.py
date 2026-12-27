import json
import shutil

import pytest

from archivebench.acceptance import record_acceptance
from archivebench.cli import main
from archivebench.core import fingerprint
from archivebench.overview import load_clients, overview, overview_text, redacted
from archivebench.problems import add_report, retract_report
from archivebench.recovery import export_inventory
from archivebench.health import rehearse

from test_acceptance import completed_job

HASH = "0" * 64


def record(source, status, source_bytes=1000, output_bytes=400):
    copied = status in ("verified", "original_deleted")
    return {
        "source": source,
        "output": f"/disk/archive/{source.rsplit('/', 1)[-1]}.mkv" if copied else "",
        "source_hash": f"{abs(hash(source)):064x}"[-64:],
        "output_hash": HASH if copied else "",
        "status": status,
        "source_bytes": source_bytes,
        **({"output_bytes": output_bytes} if copied else {}),
    }


def archive(root, records, selected=None, output_root="/disk/archive"):
    """A hand-written manifest as another system saved it."""
    root.mkdir()
    manifest = {
        "version": 1,
        "source_root": "/disk/originals",
        "output_root": output_root,
        "settings": {"encoder": "libx264", "quality": 30},
        "selected_sources": selected or [r["source"] for r in records],
        "records": records,
    }
    (root / "archive-manifest.json").write_text(json.dumps(manifest))
    return root


def total(report, key):
    return report["totals"][key]["bytes"], report["totals"][key]["at_least"]


def test_copy_kept_with_the_original_frees_nothing(tmp_path):
    root = archive(tmp_path / "a", [record("/disk/originals/a.mov", "verified")])
    report = overview([root])
    assert total(report, "freed") == (0, False)
    assert total(report, "input") == (1000, False)
    assert total(report, "copies") == total(report, "extra_storage") == (400, False)
    assert total(report, "potential_saving") == (600, False)
    assert report["files"]["copy_and_original"] == report["files"]["no_acceptance"] == 1


def test_partly_cleaned_job_with_failed_skipped_and_unfinished_files(tmp_path):
    records = [
        record("/disk/originals/a.mov", "original_deleted"),
        record("/disk/originals/b.mov", "verified"),
        record("/disk/originals/c.mov", "failed"),
        record("/disk/originals/d.mov", "keep_original"),
        record("/disk/originals/e.mov", "not_worth_encoding"),
    ]
    selected = [r["source"] for r in records] + ["/disk/originals/f.mov"]
    report = overview([archive(tmp_path / "a", records, selected)])
    assert report["files"] == {
        "original_deleted": 1,
        "copy_and_original": 1,
        "kept": 1,
        "skipped": 1,
        "failed": 1,
        "unfinished": 1,
        "no_acceptance": 1,
    }
    assert total(report, "freed") == (1000, False)
    assert total(report, "extra_storage") == (400, False)
    # f.mov has no record, so its size is unknown.
    assert total(report, "input") == (5000, True)
    assert any("size" in reason for reason in report["incomplete"])


def test_same_archive_twice_backup_and_older_snapshot_count_once(tmp_path):
    a, b = "/disk/originals/a.mov", "/disk/originals/b.mov"
    old = archive(tmp_path / "old", [record(a, "verified"), record(b, "failed")])
    new = archive(tmp_path / "new", [record(a, "original_deleted"), record(b, "verified")])
    backup = tmp_path / "renamed backup"
    shutil.copytree(new, backup)
    report = overview([new, new, old, backup])
    assert (report["folders_given"], report["archives"]) == (4, 1)
    assert total(report, "input") == (2000, False)
    assert total(report, "copies") == (800, False)
    assert total(report, "freed") == (1000, False)
    assert report["files"]["failed"] == 0

    # Another archive of the same original: two copies, but one original.
    other = archive(
        tmp_path / "other", [record(b, "verified", output_bytes=500)], output_root="/other"
    )
    report = overview([new, other])
    assert report["archives"] == 2
    assert total(report, "input") == (2000, False)
    assert total(report, "copies") == (1300, False)
    assert total(report, "potential_saving") == (500, False)


def test_damaged_manifest_and_missing_sizes_make_totals_at_least(tmp_path):
    good = archive(
        tmp_path / "good", [record("/disk/originals/a.mov", "verified", output_bytes=None)]
    )
    damaged = tmp_path / "damaged"
    damaged.mkdir()
    (damaged / "archive-manifest.json").write_text("{")
    report = overview([good, damaged, tmp_path / "no-such-folder"])
    assert report["archives"] == 1
    assert total(report, "freed") == (0, True)
    assert total(report, "copies") == (0, True)
    assert len(report["unread"]) == 2
    assert "at least" in overview_text(report)


def test_problem_reports_and_redaction(tmp_path, capsys, monkeypatch):
    root = archive(tmp_path / "Secret Client", [record("/disk/originals/a.mov", "verified")])
    (root / "a.mov.mkv").write_bytes(b"x")
    manifest = json.loads((root / "archive-manifest.json").read_text())
    manifest["output_root"] = str(root)
    manifest["records"][0]["output"] = str(root / "a.mov.mkv")
    (root / "archive-manifest.json").write_text(json.dumps(manifest))
    add_report(root, "a.mov.mkv", time=1.0, reason="banding", note="private remark")
    add_report(root, "a.mov.mkv", time=2.0, reason="blocking")
    retract_report(root, 2)
    backup = tmp_path / "backup"
    shutil.copytree(root, backup)
    broken = tmp_path / "Secret Broken"
    broken.mkdir()

    report = overview([root, backup, broken])
    assert report["open_problem_reports"] == {"count": 1, "at_least": True}
    assert "a.mov.mkv" in overview_text(report)
    short = redacted(report)
    for text in (json.dumps(short), overview_text(short)):
        for private in ("a.mov", "Secret", "private remark", "/disk", str(tmp_path.name)):
            assert private not in text

    monkeypatch.setattr(
        "sys.argv", ["archivebench", "overview", str(root), str(broken), "--redact", "--json"]
    )
    main()
    printed = capsys.readouterr().out
    assert json.loads(printed)["totals"]["input"]["at_least"]
    assert "Secret" not in printed


def test_saved_acceptance_of_a_real_job(tmp_path):
    _, output = completed_job(tmp_path)
    assert overview([output])["files"]["no_acceptance"] == 1
    record_acceptance(output, "quality-tradeoff", "accept", "Test user", note="Accepted")
    moved = tmp_path / "moved"
    output.rename(moved)
    assert overview([moved])["files"]["no_acceptance"] == 0


def test_groups_add_up_to_the_totals(tmp_path, capsys, monkeypatch):
    one = archive(
        tmp_path / "one",
        [record("/disk/originals/a.mov", "verified"), record("/disk/originals/b.mov", "failed")],
    )
    two = archive(
        tmp_path / "two",
        [record("/disk/originals/c.mov", "original_deleted", output_bytes=None)],
        output_root="/other",
    )
    names = tmp_path / "clients.json"
    names.write_text(json.dumps({"one": "Client A"}))

    assert "client" not in overview([one, two])["groups"]
    report = overview([one, two], load_clients(names))
    assert set(report["groups"]["client"]) == {"Client A", "not named"}
    assert set(report["groups"]["camera"]) == {"not recorded"}
    for name, rows in report["groups"].items():
        for key, total_row in report["totals"].items():
            assert sum(r["totals"][key]["bytes"] for r in rows.values()) == total_row["bytes"], name
        assert sum(r["files"] for r in rows.values()) == 3
    assert report["groups"]["client"]["not named"]["totals"]["copies"]["at_least"]
    assert not report["groups"]["client"]["Client A"]["totals"]["copies"]["at_least"]
    assert "By archive date:" in overview_text(report)


def test_problem_reports_per_setting_need_a_minimum(tmp_path):
    root = archive(
        tmp_path / "a", [record(f"/disk/originals/{n}.mov", "verified") for n in range(5)]
    )
    manifest = json.loads((root / "archive-manifest.json").read_text())
    manifest["output_root"] = str(root)
    for row in manifest["records"]:
        row["output"] = str(root / row["source"].rsplit("/", 1)[-1])
    (root / "archive-manifest.json").write_text(json.dumps(manifest))
    add_report(root, "0.mov", time=1.0, reason="banding")
    add_report(root, "0.mov", time=2.0, reason="blocking")
    [row] = overview([root])["problems_by_setting"]
    assert row == {
        "setting": "encoder libx264, quality 30",
        "copies": 5,
        "copies_with_open_reports": 1,
        "enough_to_compare": True,
    }
    manifest["records"] = manifest["records"][:4]
    (root / "archive-manifest.json").write_text(json.dumps(manifest))
    assert "so no conclusion" in overview_text(overview([root]))


def test_client_report_holds_only_that_clients_folders(tmp_path, capsys, monkeypatch):
    # The same file names and originals in both clients' folders.
    records = [record("/disk/originals/a.mov", "verified")]
    mine = archive(tmp_path / "mine", records)
    manifest = json.loads((mine / "archive-manifest.json").read_text())
    manifest["records"][0]["settings"] = {"vmaf": 96.5, "validation_vmaf": 95.5}
    manifest["job"] = {"exceptions": [{"path": "b.mov", "action": "keep-original"}]}
    (mine / "archive-manifest.json").write_text(json.dumps(manifest))
    theirs = archive(
        tmp_path / "Secret Other",
        [*records, record("/disk/originals/z.mov", "failed", source_bytes=999999)],
        output_root="/other",
    )
    damaged = tmp_path / "Secret Damaged"
    damaged.mkdir()
    names = tmp_path / "clients.json"
    names.write_text(
        json.dumps({"mine": "Client A", "Secret Other": "Secret Co", "Secret Damaged": "Secret Co"})
    )
    argv = ["archivebench", "overview", str(mine), str(theirs), str(damaged), "--redact"]
    argv += ["--clients", str(names)]

    monkeypatch.setattr("sys.argv", [*argv, "--client", "client a", "--json"])
    main()
    printed = capsys.readouterr().out
    short = json.loads(printed)
    assert short["totals"]["input"] == {"bytes": 1000, "at_least": False}
    assert short["exceptions"]["keep-original"] == 1
    assert short["measured"]["lowest_preset_vmaf"] == 95.5
    assert short["incomplete"] == [] and short["checks"]["last_check"] is None
    for private in ("Secret", "Other", "999999", "a.mov", "/disk"):
        assert private not in printed
    text = overview_text(short)
    assert "Still kept: 1" in text and "95.5" in text and "none recorded" in text

    # Without a client, mixed folders are refused and the error names nobody.
    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(SystemExit):
        main()
    failed = capsys.readouterr()
    assert "Secret" not in failed.out + failed.err


def test_recorded_checks_of_a_recovery_folder(tmp_path):
    root = archive(tmp_path / "a", [record("/disk/originals/a.mov", "verified")])
    bundle = tmp_path / "recovery"
    bundle.mkdir()
    data = {
        "type": "archive-recovery",
        "version": 2,
        "project": "P",
        "files": [{"source": "a.mov", "output": "a.mov.mkv", "source_hash": HASH}],
        "companions": [],
    }
    (bundle / "inventory.json").write_text(json.dumps({**data, "binding": fingerprint(data)}))
    checks = [
        {"checked_at": at, "inventory": fingerprint(data), "files": {"files/a.mov.mkv": result}}
        for at, result in (("2027-01-02T00:00:00", "match"), ("2027-03-04T00:00:00", "changed"))
    ]
    (bundle / "checks.json").write_text(json.dumps({"version": 1, "checks": checks}))
    report = overview([root, bundle, bundle])
    assert report["checks"] == {
        "recovery_folders": 1,
        "last_check": "2027-03-04T00:00:00",
        "files": {"changed": 1},
    }
    assert report["incomplete"] == []
    assert "Last file check: 2027-03-04 (1 changed)" in overview_text(redacted(report))


def test_groups_by_the_date_camera_and_format_a_record_holds(tmp_path):
    held = {"archived_at": "2027-03-31T23:00:00+00:00", "camera": "Cam X"}
    records = [
        record("/disk/originals/a.mov", "verified") | held | {"footage_format": "h264 4K"},
        record("/disk/originals/b.mov", "verified") | held | {"camera": None},
        record("/disk/originals/c.mov", "verified")
        | {"archived_at": "soon", "camera": 7, "footage_format": " "},
        record("/disk/originals/d.mov", "verified"),
    ]
    report = overview([archive(tmp_path / "a", records)])
    groups = report["groups"]
    assert {k: r["files"] for k, r in groups["archive_date"].items()} == {
        "2027-03": 2,
        "not recorded": 2,
    }
    assert {k: r["files"] for k, r in groups["camera"].items()} == {"Cam X": 1, "not recorded": 3}
    assert set(groups["footage_format"]) == {"h264 4K", "not recorded"}
    for rows in groups.values():
        for key, row in report["totals"].items():
            assert sum(r["totals"][key]["bytes"] for r in rows.values()) == row["bytes"]
    short = redacted(report)
    for printed in (json.dumps(short), overview_text(short)):
        assert "Cam X" not in printed and "h264" not in printed


def test_empty_history(tmp_path):
    for folders in ([], [archive(tmp_path / "a", [])]):
        report = overview(folders)
        assert all(total == {"bytes": 0, "at_least": False} for total in report["totals"].values())
        assert not any(report["files"].values()) and not any(report["groups"].values())
        short = redacted(report)
        assert short["measured"]["lowest_preset_vmaf"] is None and short["incomplete"] == []
        assert "Still kept: 0" in overview_text(short)


def test_a_rehearsed_restore_adds_no_files_or_bytes(tmp_path):
    _, root = completed_job(tmp_path)
    export_inventory(root, tmp_path / "recovery", "P")
    listed = json.loads((tmp_path / "recovery" / "inventory.json").read_text())["files"]
    name = next(row["source"] for row in listed if "output" in row)
    restored = tmp_path / "restored"
    assert rehearse(tmp_path / "recovery", root, restored, [name])["ok"]

    before, after = overview([root]), overview([root, restored])
    assert after["files"] == before["files"] and after["archives"] == 1
    for key, total_row in before["totals"].items():
        assert after["totals"][key]["bytes"] == total_row["bytes"]
    # A restored folder holds no record, so the report says it could not read it.
    short = redacted(after)
    assert short["totals"]["input"]["at_least"]
    assert short["incomplete"] == ["1 folder(s) could not be read"]
    assert "restored" not in overview_text(short)


def test_preset_from_a_replaced_analyzer(tmp_path):
    old = record("/disk/originals/a.mov", "verified")
    old["settings"] = {
        "encoder": "libx264",
        "quality": 30,
        "scoring_backend": "removed-analyzer",
        "vmaf": "n/a",
        "removed_analyzer_score": 3,
    }
    report = overview([archive(tmp_path / "a", [old])])
    assert total(report, "copies") == (400, False) and report["incomplete"] == []
    short = redacted(report)
    assert short["measured"] == {"copies": 1, "with_preset_score": 0, "lowest_preset_vmaf": None}
    assert "Picture quality score: not recorded" in overview_text(short)
