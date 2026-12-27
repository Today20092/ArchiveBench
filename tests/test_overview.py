import json
import shutil

from archivebench.acceptance import record_acceptance
from archivebench.cli import main
from archivebench.overview import overview, overview_text, redacted
from archivebench.problems import add_report, retract_report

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
