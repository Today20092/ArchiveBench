"""Dated check records, per-file status and restore rehearsal beside a recovery bundle."""

import json
import shutil
import sys

import pytest

from archivebench.cli import main
from archivebench.health import check, rehearse
from archivebench.problems import add_report
from archivebench.recovery import export_inventory

from test_recovery import archive  # noqa: F401  (pytest fixture)

FIRST, SECOND = "cam/0.mov.archive.mkv", "cam/1.mov.archive.mkv"


@pytest.fixture
def bundle(archive, tmp_path):  # noqa: F811
    (tmp_path / "edit.drp").write_bytes(b"project")
    export_inventory(archive, tmp_path / "bundle", "Project", tmp_path, ["edit.drp"])
    return tmp_path / "bundle"


def rows(result):
    return {row.get("output", row.get("source")): row for row in result["files"]}


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_only_the_flag_writes_and_earlier_records_stay(archive, bundle):  # noqa: F811
    before = tree(bundle), tree(archive)
    result = check(bundle, archive)
    assert result["ok"] and not result["recorded"]
    assert (tree(bundle), tree(archive)) == before
    assert rows(result)[FIRST]["status"] == "verified now"
    assert result["integrity"] == "verified now" and result["completeness"] == "incomplete"
    assert result["decoding"] == "not checked" and result["playback"] == "unknown"
    assert result["next_review"] is None

    check(bundle, archive, record=True, next_review="2999-01-02")
    first = json.loads((bundle / "checks.json").read_text())["checks"]
    later = check(bundle, archive, record=True)
    saved = json.loads((bundle / "checks.json").read_text())["checks"]
    assert saved[:1] == first and len(saved) == 2
    assert later["next_review"] == "2999-01-02" and not later["review_due"]
    assert tree(bundle)["inventory.json"] == before[0]["inventory.json"]


@pytest.mark.parametrize("date", ["2000-01-01", "soon"])
def test_refuses_a_review_date_that_is_not_ahead(archive, bundle, date):  # noqa: F811
    with pytest.raises(ValueError):
        check(bundle, archive, record=True, next_review=date)
    with pytest.raises(ValueError):
        check(bundle, archive, next_review="2999-01-01")  # nothing would keep it
    assert not (bundle / "checks.json").exists()


def test_moved_unmounted_missing_and_changed(archive, bundle, tmp_path):  # noqa: F811
    check(bundle, archive, record=True)
    moved = tmp_path / "other drive"
    archive.rename(moved)
    assert check(bundle, moved)["ok"]

    for gone in (archive, tmp_path / "empty mount point"):
        (tmp_path / "empty mount point").mkdir(exist_ok=True)
        result = check(bundle, gone)
        row = rows(result)[FIRST]
        assert result["archive"] == "not mounted" and not result["ok"]
        assert (row["status"], row["now"]) == ("verified earlier", "not mounted")
        assert row["last_verified"] and result["integrity"] == "unknown"
        # A kept original has no replacement, mounted or not.
        assert result["completeness"] == "incomplete"
    fresh = tmp_path / "fresh"
    shutil.copytree(bundle, fresh, ignore=shutil.ignore_patterns("checks.json"))
    assert rows(check(fresh, archive))[FIRST]["status"] == "not mounted"

    (moved / FIRST).write_bytes(b"damaged")
    (moved / SECOND).unlink()
    for _ in range(2):
        result = check(bundle, moved, record=True)
        assert rows(result)[FIRST]["status"] == "changed or corrupt"
        assert rows(result)[SECOND]["status"] == "missing"
        assert result["integrity"] == "failed" and result["completeness"] == "incomplete"
    # Unplugging the drive does not bring back an older success.
    away = rows(check(bundle, archive, record=True))
    assert away[FIRST]["status"] == "changed or corrupt"
    assert away[SECOND]["status"] == "not mounted"
    assert rows(check(bundle, moved))[FIRST]["changed_on"]


def test_unreadable_file_is_unknown(archive, bundle, monkeypatch):  # noqa: F811
    def fail(*args, **kwargs):
        raise PermissionError("no")

    monkeypatch.setattr("archivebench.recovery.file_hash", fail)
    result = check(bundle, archive)
    assert rows(result)[FIRST]["status"] == "unknown" and not result["ok"]
    assert result["integrity"] == "unknown"


def test_playback_report_is_a_separate_fact(archive, bundle):  # noqa: F811
    add_report(archive, FIRST, time=1.0, reason="playback", player="TV")
    result = check(bundle, archive)
    assert rows(result)[FIRST]["playback"] == "problem reported"
    assert rows(result)[FIRST]["status"] == "verified now"
    assert result["playback"] == "problem reported"
    assert rows(result)[SECOND]["playback"] == "unknown"


def test_rehearsal_copies_and_checks_the_chosen_files(archive, bundle, tmp_path):  # noqa: F811
    before = tree(archive), tree(bundle)
    target = tmp_path / "rehearsal"
    result = rehearse(bundle, archive, target, ["cam/0.mov", "companions/edit.drp"])
    assert result["ok"] and [r["status"] for r in result["files"]] == ["verified", "verified"]
    assert sorted(tree(target)) == [FIRST, "companions/edit.drp"]
    assert (tree(archive), tree(bundle)) == before

    (archive / FIRST).write_bytes(b"damaged")
    (archive / SECOND).unlink()
    result = rehearse(bundle, archive, tmp_path / "again", ["cam/0.mov", "cam/1.mov"])
    assert not result["ok"]
    assert [r["status"] for r in result["files"]] == ["changed or corrupt", "missing"]


@pytest.mark.parametrize("where", ["full", "archive", "bundle", "around"])
def test_rehearsal_refuses_a_target(archive, bundle, tmp_path, where):  # noqa: F811
    (tmp_path / "full").mkdir()
    (tmp_path / "full" / "x").write_bytes(b"x")
    target = {
        "full": tmp_path / "full",
        "archive": archive / "new",
        "bundle": bundle / "new",
        "around": tmp_path,
    }[where]
    before = tree(tmp_path)
    with pytest.raises(ValueError):
        rehearse(bundle, archive, target, ["cam/0.mov"])
    assert tree(tmp_path) == before


def test_rehearsal_refuses_before_writing(archive, bundle, tmp_path, monkeypatch):  # noqa: F811
    target = tmp_path / "rehearsal"
    for names, root in ((["kept.mov"], archive), ([], archive), (["cam/0.mov"], tmp_path / "gone")):
        with pytest.raises(ValueError):
            rehearse(bundle, root, target, names)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(1, 1, 0))
    with pytest.raises(ValueError, match="free space"):
        rehearse(bundle, archive, target, ["cam/0.mov"])
    assert not target.exists()


def test_interrupted_rehearsal_leaves_no_file_that_looks_done(
    archive,  # noqa: F811
    bundle,
    tmp_path,
    monkeypatch,
):
    def stop(source, target, *args):
        target.write(source.read(0) + b"half")
        raise KeyboardInterrupt

    monkeypatch.setattr(shutil, "copyfileobj", stop)
    target = tmp_path / "rehearsal"
    with pytest.raises(KeyboardInterrupt):
        rehearse(bundle, archive, target, ["cam/0.mov"])
    assert sorted(tree(target)) == [FIRST + ".partial"]
    monkeypatch.undo()
    with pytest.raises(ValueError, match="empty"):
        rehearse(bundle, archive, target, ["cam/0.mov"])


def test_command_line(archive, bundle, tmp_path, monkeypatch, capsys):  # noqa: F811
    def run(*args):
        monkeypatch.setattr(sys, "argv", ["archivebench", "--json", "recovery", *args])
        main()
        return json.loads(capsys.readouterr().out)

    assert run("health", str(bundle), str(archive), "--record")["recorded"]
    target = str(tmp_path / "rehearsal")
    assert run("rehearse", str(bundle), str(archive), target, "--file", "cam/0.mov")["ok"]
    with pytest.raises(SystemExit):
        run("health", str(bundle), str(tmp_path / "gone"))
