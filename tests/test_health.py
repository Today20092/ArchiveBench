"""Dated check records, per-file status and restore rehearsal beside a recovery bundle."""

import json
import shutil
import sys

import pytest

from archivebench.cli import main
from archivebench.core import digest, run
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
    def cli(*args):
        monkeypatch.setattr(sys, "argv", ["archivebench", "--json", "recovery", *args])
        main()
        return json.loads(capsys.readouterr().out)

    assert cli("health", str(bundle), str(archive), "--record", "--copy", "Drive A")["recorded"]
    target = str(tmp_path / "rehearsal")
    assert cli("rehearse", str(bundle), str(archive), target, "--file", "cam/0.mov")["ok"]
    with pytest.raises(SystemExit):
        cli("health", str(bundle), str(tmp_path / "gone"))


def clip(path, color="red"):
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y"]
        + ["-f", "lavfi", "-i", f"color={color}:size=64x64:rate=5:duration=1"]
        + ["-f", "lavfi", "-i", "sine=duration=1"]
        + ["-c:v", "libx264", "-c:a", "aac", str(path)]
    )


@pytest.fixture
def media(archive, tmp_path):  # noqa: F811
    """A bundle of two real clips, the second one already damaged when its hash was recorded."""
    path = archive / "archive-manifest.json"
    manifest = json.loads(path.read_text())
    clip(archive / FIRST)
    (archive / SECOND).write_bytes(b"not a video")
    for record, name in zip(manifest["records"], (FIRST, SECOND)):
        record["output_hash"] = digest(archive / name)
    path.write_text(json.dumps(manifest))
    export_inventory(archive, tmp_path / "bundle", "Project")
    return tmp_path / "bundle"


def test_decode_is_separate_from_the_hash(archive, media, tmp_path):  # noqa: F811
    plain = check(media, archive)
    assert plain["decoding"] == "not checked" and "ffmpeg" not in plain
    assert "decoding" not in rows(plain)[FIRST]

    before = tree(archive)
    result = check(media, archive, decode_files=True)
    assert tree(archive) == before and result["ffmpeg"].startswith("ffmpeg version")
    assert rows(result)[FIRST]["decoding"] == {"result": "decodes now"}
    bad = rows(result)[SECOND]
    assert (bad["status"], bad["decoding"]["result"]) == ("verified now", "fails")
    assert bad["decoding"]["reason"] and str(archive) not in bad["decoding"]["reason"]
    assert result["decoding"] == "fails" and result["integrity"] == "verified now"
    assert not result["ok"]

    clip(archive / FIRST, "blue")
    (archive / SECOND).unlink()
    result = check(media, archive, decode_files=True)
    first, second = rows(result)[FIRST], rows(result)[SECOND]
    assert (first["status"], first["decoding"]["result"]) == ("changed or corrupt", "decodes now")
    assert second["decoding"] == {"result": "not checked"}
    assert result["decoding"] == "not checked"


def test_missing_decoder_is_not_damage(archive, media, monkeypatch):  # noqa: F811
    monkeypatch.setattr("archivebench.health._decodable", lambda ffmpeg: {"aac"})
    row = rows(check(media, archive, decode_files=True))[FIRST]["decoding"]
    assert row["result"] == "cannot check here" and "h264" in row["reason"]

    def no_decoder(path, ffmpeg):
        raise RuntimeError("Decoder (codec av1) not found for input stream #0:0")

    monkeypatch.undo()
    monkeypatch.setattr("archivebench.health.decode", no_decoder)
    assert rows(check(media, archive, decode_files=True))[FIRST]["decoding"]["result"] == (
        "cannot check here"
    )


def test_decode_result_goes_into_the_record(archive, media):  # noqa: F811
    check(media, archive, record=True)
    old = json.loads((media / "checks.json").read_text())["checks"]
    assert "decoding" not in old[0] and "ffmpeg" not in old[0]
    check(media, archive, record=True, decode_files=True)
    saved = json.loads((media / "checks.json").read_text())["checks"]
    assert saved[:1] == old
    assert saved[1]["decoding"][f"files/{FIRST}"] == {"result": "decodes now"}
    assert saved[1]["ffmpeg"].startswith("ffmpeg version")
    assert check(media, archive)["ok"]  # both shapes read


def test_named_copies(archive, bundle, tmp_path):  # noqa: F811
    other = tmp_path / "second"
    shutil.copytree(archive, other)
    check(bundle, archive, record=True, copy="Drive A")
    both = check(bundle, other, record=True, copy="Drive B")
    saved = json.loads((bundle / "checks.json").read_text())["checks"]
    assert [entry["copy"] for entry in saved] == ["Drive A", "Drive B"]
    assert str(tmp_path) not in (bundle / "checks.json").read_text()
    assert list(rows(both)[FIRST]["copies"]) == ["Drive A", "Drive B"]
    assert all(both["copies"][name]["last_verified"] for name in ("Drive A", "Drive B"))
    assert "your own" in both["copies_note"] and "independent" in both["copies_note"]

    (archive / FIRST).write_bytes(b"damaged")
    (archive / SECOND).unlink()
    result = check(bundle, archive, record=True, copy="Drive A")
    for name in (FIRST, SECOND):
        assert rows(result)[name]["last_matched_in"] == ["Drive B"]
    assert result["copies"]["Drive A"]["last_verified"] == saved[0]["checked_at"]

    # Another copy's success is not this copy's, and its damage is not either.
    shutil.rmtree(other)
    away = rows(check(bundle, other, copy="Drive B"))[FIRST]
    assert (away["status"], away["changed_on"]) == ("verified earlier", None)
    assert rows(check(bundle, other, copy="Drive C"))[FIRST]["status"] == "not mounted"


@pytest.mark.parametrize("name", ["", " ", "D:\\Archive", "/mnt/disk"])
def test_refuses_a_copy_name_that_is_empty_or_a_path(archive, bundle, name):  # noqa: F811
    with pytest.raises(ValueError):
        check(bundle, archive, record=True, copy=name)
    assert not (bundle / "checks.json").exists()
