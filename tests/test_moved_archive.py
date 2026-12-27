"""Archives really written on the other system, checked here. See create_moved_archive.py."""

import json
import os
import unicodedata
import zipfile
from pathlib import Path

import pytest

from archivebench.archive import cleanup
from archivebench.jobs import discover_job, run_job
from archivebench.problems import add_report
from archivebench.recovery import export_inventory, recheck

KEPT, PAIR = "Day 1/Kept.mkv", ["Clip.mkv", "clip.mkv"]


@pytest.fixture(params=["windows", "linux"])
def moved(request, tmp_path):
    with zipfile.ZipFile(Path(__file__).parent / "moved_archives" / f"{request.param}.zip") as file:
        file.extractall(tmp_path)
    return request.param, tmp_path / "Archived", tmp_path / "Bundle"


def names(folder):
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def test_moved_archive_matches_or_names_the_lost_file(moved, tmp_path):
    system, archive, bundle = moved
    manifest = json.loads((archive / "archive-manifest.json").read_text(encoding="utf-8"))
    assert (
        manifest["source_root"]
        == {
            "windows": "C:\\Footage\\Originals",
            "linux": "/tmp/Footage/Originals",
        }[system]
    )
    sources = {
        row["source"]
        for row in json.loads((bundle / "inventory.json").read_text(encoding="utf-8"))["files"]
    }
    assert {"Day 1/Gr\u00fc\u00dfe.mkv", "Day 1/Cafe\u0301.mkv", "\u6771\u4eac.mkv"} < sources
    assert (PAIR[1] in sources) == (system == "linux")
    saved = recheck(bundle, archive)
    # The same evidence can be read from the moved archive itself, without its old folders.
    again = export_inventory(archive, tmp_path / "again", "Moved")
    assert again["counts"] == saved["counts"] and again["results"] == saved["results"]
    assert saved["originals_needed"] == [KEPT]
    both = sum(name.casefold() == "clip.mkv.archive.mkv" for name in names(archive)) == 2
    if system == "windows" or both:
        assert saved["ok"] and saved["counts"] == {"match": len(sources) - 1, "keep_original": 1}
    else:
        # This disk merged the pair: the later file replaced the content under the first name.
        assert not saved["ok"]
        lost = {row["output"]: row["status"] for row in saved["results"] if "output" in row}
        assert lost.pop("Clip.mkv.archive.mkv") == "changed"
        assert lost.pop("clip.mkv.archive.mkv") == "missing"
        assert set(lost.values()) == {"match"}


@pytest.mark.parametrize("moved", ["windows"], indirect=True)
@pytest.mark.parametrize("form", ["NFC", "NFD", "upper"])
def test_names_changed_by_the_copy_still_match_by_content(moved, form):
    _, archive, bundle = moved
    for path in sorted(archive.rglob("*.mkv")):
        name = path.name.upper() if form == "upper" else unicodedata.normalize(form, path.name)
        path.rename(path.with_name(name))
    result = recheck(bundle, archive)
    assert result["ok"] and "missing" not in result["counts"]
    renamed = {row["output"]: row["found_as"] for row in result["results"] if "found_as" in row}
    assert renamed and all(
        (archive / name).name in os.listdir((archive / name).parent) for name in renamed.values()
    )
    # A changed name never excuses changed content.
    (archive / next(iter(renamed.values()))).write_bytes(b"other")
    assert recheck(bundle, archive)["counts"]["changed"] == 1


def test_two_files_with_similar_names_are_not_guessed(moved):
    _, archive, bundle = moved
    path = archive / "\u6771\u4eac.mkv.archive.mkv"
    for name in ("\u6771\u4eac.MKV.archive.mkv", "\u6771\u4eac.mkv.ARCHIVE.mkv"):
        path.with_name(name).write_bytes(path.read_bytes())
    if len(names(archive)) < 3 + len(list(archive.rglob("*.mkv"))):
        pytest.skip("This disk ignores letter case")
    path.unlink()
    statuses = {row.get("output"): row["status"] for row in recheck(bundle, archive)["results"]}
    assert statuses[path.name] == "missing"


def test_job_commands_refuse_a_moved_archive_and_change_nothing(moved, monkeypatch, tmp_path):
    _, archive, _ = moved
    monkeypatch.chdir(tmp_path)
    before = {name: (archive / name).read_bytes() for name in names(archive)}
    with pytest.raises(ValueError, match="roots"):
        cleanup(archive, True, True)
    with pytest.raises(ValueError, match="destination differs"):
        discover_job(archive)
    with pytest.raises(ValueError, match="Invalid job roots"):
        run_job(archive / "archive-job.json", True, accept_uncertain_suitability=True)
    assert before == {name: (archive / name).read_bytes() for name in names(archive)}
    assert sorted(os.listdir(tmp_path)) == ["Archived", "Bundle"]


def test_a_problem_can_be_reported_in_an_archive_from_another_system(moved):
    _, archive, _ = moved
    clip = PAIR[0] + ".archive.mkv"
    report = add_report(archive, clip, time=0, reason="banding")
    # A disk that ignores letter case holds only one file of the pair.
    assert report["clip"] == clip and report["copy_at_report"] != "missing"
