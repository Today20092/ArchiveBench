"""On a disk that keeps letter case, Clip.mkv and clip.mkv are two files with their own fate."""

import json
import os
import shutil
from pathlib import Path

import pytest

from archivebench import archive, jobs, recovery
from archivebench.acceptance import record_acceptance
from archivebench.archive import cleanup
from archivebench.core import run, save
from archivebench.jobs import create_job, inspect_job, plan_report, run_job, summary_text
from archivebench.recovery import export_inventory, recheck

ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
SETTINGS = {
    **{"version": 2, "type": "archive-settings", "encoder": "libx264", "quality": 30},
    "pixel_format": "source",
}
UPPER, LOWER = "Clip.mkv", "clip.mkv"


def keeps_case(folder: Path) -> bool:
    (folder / "Probe").write_bytes(b"")
    found = (folder / "probe").exists()
    (folder / "Probe").unlink()
    return not found


def clip(path, source="testsrc2"):
    path.parent.mkdir(parents=True, exist_ok=True)
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi"]
        + ["-i", f"{source}=size=64x64:rate=10", "-t", "1", "-c:v", "ffv1", str(path)]
    )


@pytest.fixture
def pair(tmp_path):
    if not keeps_case(tmp_path):
        pytest.skip("This disk ignores letter case, so it cannot hold both files")
    source = tmp_path / "source"
    if shutil.which("ffmpeg"):
        clip(source / UPPER)
        clip(source / LOWER, "smptebars")
    return source


def start(source, output, *exceptions, selected=None):
    job = create_job(source, output, SETTINGS, list(exceptions))
    if selected:
        job["selected_files"] = selected
    config = output.with_name(output.name + ".json")
    save(config, job)
    return config, run_job(config, True, accept_uncertain_suitability=True)


def statuses(output):
    manifest = json.loads((output / "archive-manifest.json").read_text(encoding="utf-8"))
    return {Path(record["source"]).name: record["status"] for record in manifest["records"]}


@ffmpeg
@pytest.mark.parametrize("name, other", [(UPPER, LOWER), (LOWER, UPPER)])
def test_only_the_chosen_file_is_archived_and_deleted(pair, tmp_path, name, other):
    output = tmp_path / "out"
    kept = (pair / other).read_bytes()
    start(pair, output, selected=[name])
    record_acceptance(output, "quality-tradeoff", "accept", "Tester", note="Generated clip")
    preview = cleanup(output, False, False)
    assert [file["source"] for file in preview["files"]] == [str(pair / name)]
    cleanup(output, True, True, preview_id=preview["preview_id"])
    assert os.listdir(pair) == [other] and (pair / other).read_bytes() == kept


@ffmpeg
def test_exception_covers_only_the_file_it_names(pair, tmp_path):
    output = tmp_path / "out"
    config, plan = start(pair, output, {"path": LOWER, "action": "keep-original"})
    assert {row["relative"]: row["exception"] for row in plan["files"]} == {
        UPPER: None,
        LOWER: "keep-original",
    }
    assert statuses(output) == {UPPER: "verified", LOWER: "keep_original"}
    assert "name_clashes" not in plan["summary"]
    record_acceptance(output, "quality-tradeoff", "accept", "Tester", note="Generated clip")
    with pytest.raises(ValueError, match="Select only"):
        cleanup(output, True, True, selected_sources=[str(pair / LOWER)])
    cleanup(output, True, True)
    assert os.listdir(pair) == [LOWER]
    # The job still opens, and its exception still means the remaining file.
    assert run_job(config, True, accept_uncertain_suitability=True)["completed_deletions"]
    assert os.listdir(pair) == [LOWER]


@ffmpeg
def test_two_files_have_their_own_settings_approval_and_recovery(pair, tmp_path):
    output, bundle = tmp_path / "out", tmp_path / "bundle"
    stronger = {"path": LOWER, "action": "stronger-setting", "preset": {**SETTINGS, "quality": 20}}
    config, plan = start(pair, output, stronger, selected=[UPPER, LOWER])
    assert {row["relative"]: row["settings"]["quality"] for row in plan["files"]} == {
        UPPER: 30,
        LOWER: 20,
    }
    names = [f"{UPPER}.archive.mkv", f"{LOWER}.archive.mkv"]
    assert plan["summary"]["name_clashes"] == [names]
    assert "Windows" in summary_text(plan["summary"]) and names[1] in summary_text(plan["summary"])
    report = plan_report(json.loads(config.read_text(encoding="utf-8")), plan)
    [advisory] = [item for item in report["advisories"] if item["id"] == "names-differ-by-case"]
    assert names[0] in advisory["message"]
    record_acceptance(output, "quality-tradeoff", "accept", "Tester", note="Generated clips")
    cleanup(output, True, True, selected_sources=[str(pair / LOWER)])
    assert os.listdir(pair) == [UPPER]
    assert statuses(output) == {UPPER: "verified", LOWER: "original_deleted"}
    # The replacement of the deleted file still shares its name on a disk that ignores case.
    assert run_job(config)["summary"]["name_clashes"] == [names]
    assert export_inventory(output, bundle, "Pair")["counts"] == {"match": 2}
    (output / names[1]).unlink()
    assert recheck(bundle, output)["counts"] == {"match": 1, "missing": 1}


@ffmpeg
def test_exception_that_could_mean_two_files_is_refused(pair, tmp_path):
    with pytest.raises(ValueError, match="'CLIP.mkv' could mean"):
        start(pair, tmp_path / "out", {"path": "CLIP.mkv", "action": "keep-original"})
    # The named file exists but was not chosen, so its exception must not move to the other.
    with pytest.raises(ValueError, match="does not match an eligible"):
        keep = {"path": UPPER, "action": "keep-original"}
        start(pair, tmp_path / "out", keep, selected=[LOWER])
    assert not (tmp_path / "out").exists()


@ffmpeg
def test_archive_without_a_job_warns_and_keeps_both(pair, tmp_path):
    settings, lines = tmp_path / "settings.json", []
    save(settings, SETTINGS)
    log = lambda text, **_: lines.append(str(text))  # noqa: E731
    archive.archive(pair, tmp_path / "out", settings, True, log=log)
    assert statuses(tmp_path / "out") == {UPPER: "verified", LOWER: "verified"}
    assert any("Windows" in line for line in lines[: lines.index("File 1/2: Clip.mkv")])


def test_the_destination_decides_whether_names_clash(tmp_path):
    """Windows CI proves the refusal here and Linux CI the warning, each on a real disk."""
    names, output = ["Day/Clip.mkv", "day/clip.mkv"], tmp_path / "new" / "out"
    if keeps_case(tmp_path):
        assert archive.name_clashes([*names, "other.mkv"], output) == [names]
    else:
        with pytest.raises(ValueError, match="Day/Clip.mkv.*day/clip.mkv"):
            archive.name_clashes(names, output)
    assert archive.name_clashes(["Day/a.mkv", "day/b.mkv"], output) == []
    assert not any(tmp_path.iterdir())


def test_names_that_only_look_alike_are_accepted(tmp_path):
    # Python folds sharp s to ss, but neither Windows nor Linux treats these as one name.
    assert archive.name_clashes(["Straße.mkv", "Strasse.mkv"], tmp_path) == []


def test_exception_in_another_case_still_means_the_only_file():
    job = {"exceptions": [{"path": "NIGHT/Take.mkv", "action": "keep-original"}]}
    assert list(jobs.exceptions_by_file(job, ["night/take.mkv"])) == ["night/take.mkv"]
    assert jobs.exceptions_by_file(job, ["other.mkv"]) == {}
    job["exceptions"].append({"path": "Night/take.mkv", "action": "keep-original"})
    with pytest.raises(ValueError, match="could mean"):
        jobs.exceptions_by_file(job, ["night/take.mkv"])


@ffmpeg
@pytest.mark.parametrize("with_job", [True, False])
def test_renamed_original_is_never_deleted(tmp_path, with_job):
    """Windows opens the renamed file under its old name; Linux finds no file."""
    source, output = tmp_path / "source", tmp_path / "out"
    clip(source / "day" / UPPER)
    if with_job:
        start(source, output)
        record_acceptance(output, "quality-tradeoff", "accept", "Tester", note="Generated clip")
    else:
        save(tmp_path / "settings.json", SETTINGS)
        archive.archive(source, output, tmp_path / "settings.json", True)
    (source / "day" / UPPER).rename(source / "day" / "moved")
    (source / "day" / "moved").rename(source / "day" / LOWER)
    with pytest.raises((ValueError, FileNotFoundError)):
        cleanup(output, True, True)
    assert os.listdir(source / "day") == [LOWER]


def test_one_file_cannot_be_the_replacement_for_two_names(tmp_path):
    first, second = tmp_path / UPPER, tmp_path / "x" / LOWER
    second.parent.mkdir()
    first.write_bytes(b"same")
    os.link(first, second)
    seen = {}
    assert not archive.shares_file(first, "Clip.mkv", seen)
    assert archive.shares_file(second, "clip.mkv", seen)
    # Other names may be linked on purpose.
    assert not archive.shares_file(second, "other.mkv", seen)


@ffmpeg
def test_preflight_of_a_folder_without_clashes_writes_no_warning(tmp_path):
    clip(tmp_path / "source" / UPPER)
    job = create_job(tmp_path / "source", tmp_path / "out", SETTINGS)
    assert "name_clashes" not in inspect_job(job, hardware={}, alternatives=[])["summary"]


@ffmpeg
def test_original_replaced_during_the_last_check_is_kept(tmp_path, monkeypatch):
    source, output = tmp_path / "source", tmp_path / "out"
    clip(source / UPPER)
    start(source, output)
    record_acceptance(output, "quality-tradeoff", "accept", "Tester", note="Generated clip")
    real = archive.matches

    def matches(path, expected):
        # The original already passed its check when its archive is hashed.
        if path.is_relative_to(output):
            (tmp_path / "new").write_bytes(b"new footage")
            (tmp_path / "new").replace(source / UPPER)
        return real(path, expected)

    monkeypatch.setattr(archive, "matches", matches)
    with pytest.raises(archive.DetailedError, match="changed"):
        cleanup(output, True, True)
    assert (source / UPPER).read_bytes() == b"new footage"


@ffmpeg
def test_new_file_cannot_take_the_exception_of_a_kept_one(pair, tmp_path):
    output, added = tmp_path / "out", (pair / UPPER).read_bytes()
    (pair / UPPER).unlink()
    config, _ = start(pair, output, {"path": UPPER, "action": "keep-original"})
    assert statuses(output) == {LOWER: "keep_original"}
    before = (output / "archive-manifest.json").read_bytes()
    (pair / UPPER).write_bytes(added)
    with pytest.raises(ValueError, match="'clip.mkv'.*new job"):
        run_job(config, True, accept_uncertain_suitability=True)
    assert (output / "archive-manifest.json").read_bytes() == before
    assert not list(output.glob("*.mkv"))


@ffmpeg
def test_alternatives_after_cleanup_ignore_the_exception_of_a_deleted_file(tmp_path):
    source, output = tmp_path / "source", tmp_path / "out"
    clip(source / LOWER)
    clip(source / "other.mkv")
    stronger = {"path": UPPER, "action": "stronger-setting", "preset": {**SETTINGS, "quality": 20}}
    config, _ = start(source, output, stronger)
    record_acceptance(output, "quality-tradeoff", "accept", "Tester", note="Generated clips")
    cleanup(output, True, True, selected_sources=[str(source / LOWER)])
    (source / "other.xmp").write_bytes(b"sidecar")
    save(tmp_path / "other.json", SETTINGS)
    job = json.loads(config.read_text(encoding="utf-8"))
    plan = inspect_job(job, hardware={}, alternatives=[tmp_path / "other.json"])
    assert [row["relative"] for row in plan["alternatives"][0]["files"]] == ["other.mkv"]


@ffmpeg
def test_preview_works_on_a_read_only_destination(pair, tmp_path):
    settings, folder, lines = tmp_path / "settings.json", tmp_path / "locked", []
    save(settings, SETTINGS)
    folder.mkdir()
    folder.chmod(0o555)
    if os.access(folder, os.W_OK):
        pytest.skip("This user can write everywhere")
    log = lambda text, **_: lines.append(str(text))  # noqa: E731
    try:
        assert len(archive.archive(pair, folder / "out", settings, False, log=log)) == 2
        assert any("could not be tried" in line for line in lines)
        with pytest.raises(PermissionError):
            archive.archive(pair, folder / "out", settings, True, log=log)
        assert not os.listdir(folder)
    finally:
        folder.chmod(0o755)


def test_one_full_path_is_found_among_alike_folders(tmp_path):
    if not keeps_case(tmp_path):
        pytest.skip("This disk ignores letter case, so it cannot hold both folders")
    for name in ("Day/a.mkv", "day/b.mkv"):
        (tmp_path / name).parent.mkdir()
        (tmp_path / name).touch()
    assert recovery._find(tmp_path, "DAY/a.mkv", set()) == "Day/a.mkv"
    (tmp_path / "day/A.mkv").touch()
    assert recovery._find(tmp_path, "DAY/a.mkv", set()) is None
    assert recovery._find(tmp_path, "Day/a.mkv", set()) == "Day/a.mkv"


def test_many_exceptions_do_not_scan_every_name():
    folded = []

    class Name(str):
        def casefold(self):
            folded.append(self)
            return super().casefold()

    names = [Name(f"clip{number}.mkv") for number in range(50)]
    items = [{"path": f"CLIP{number}.mkv", "action": "keep-original"} for number in range(50)]
    assert len(jobs.exceptions_by_file({"exceptions": items}, names)) == 50
    assert len(folded) == 50
