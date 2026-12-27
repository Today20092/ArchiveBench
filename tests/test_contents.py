import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from archivebench import cli, contents
from archivebench.contents import contents_text, preview_contents, shorten

GB = 10**9
CAMERA = {"tags": {"com.apple.quicktime.make": "Example Camera"}}
EDITOR = {"tags": {"encoder": "Blackmagic Design DaVinci Resolve Studio"}}


def video(form=None, codec="hevc", pixel="yuv420p10le"):
    stream = {"codec_type": "video", "codec_name": codec, "pix_fmt": pixel}
    stream |= {"width": 3840, "height": 2160}
    return {"streams": [stream], "format": form or {}}


@pytest.fixture
def project(tmp_path, monkeypatch):
    """Tiny real files whose reported sizes and ffprobe results are chosen by the test."""
    root = tmp_path / "project"
    root.mkdir()
    sizes, probes = {}, {}
    real = Path.lstat

    def lstat(path):
        entry = real(path)
        fields = {name: getattr(entry, name) for name in dir(entry) if name.startswith("st_")}
        if path in sizes:
            fields["st_size"] = sizes[path]
        return SimpleNamespace(**fields)

    def probe(path, ffprobe):
        result = probes[path]
        if isinstance(result, BaseException):
            raise result
        return result

    def add(name, size=1, info=None):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" if size else b"")
        sizes[path] = size
        probes[path] = info if info is not None else video()
        return path

    monkeypatch.setattr(Path, "lstat", lstat)
    monkeypatch.setattr(contents, "probe", probe)
    monkeypatch.setattr(contents.shutil, "disk_usage", lambda path: SimpleNamespace(free=200 * GB))
    return SimpleNamespace(root=root, add=add, sizes=sizes, probes=probes)


def groups(report):
    return {row["path"]: row["group"] for row in report["files"]}


@pytest.fixture
def wedding(project):
    project.add("Footage/C0001.MP4", 300 * GB, video(CAMERA))
    project.add("Footage/C0002.MP4", 200 * GB, video(CAMERA))
    project.add("Film.mov", 10 * GB, video(EDITOR))
    return project


def test_extra_copy_adds_space_and_replacement_is_only_potential(wedding, tmp_path):
    report = preview_contents(wedding.root, copy_gb=150, destination=tmp_path)
    storage = report["storage"]
    assert report["project_bytes"] == 510 * GB
    assert storage["extra_copy"] == {
        "projected_project_bytes": 660 * GB,
        "peak_bytes": 660 * GB,
        "actual_reclaimed_bytes": 0,
        "not_applicable_because": None,
    }
    replacement = storage["replacement"]
    assert replacement["projected_project_bytes"] == 160 * GB
    assert replacement["peak_bytes"] == 660 * GB
    assert replacement["potential_savings_bytes"] == 350 * GB
    assert replacement["actual_reclaimed_bytes"] == 0
    assert "separate approval" in replacement["requires"]
    assert (storage["copied_files"], storage["untouched_bytes"]) == (2, 10 * GB)
    [drive] = storage["drives"]
    assert drive["available_after_copy_bytes"] == 50 * GB
    assert drive["available_after_replacement_bytes"] == 550 * GB


def test_unknown_copy_size_is_never_estimated(wedding):
    storage = preview_contents(wedding.root)["storage"]
    assert storage["output_bytes"] is None
    assert storage["extra_copy"]["projected_project_bytes"] is None
    assert storage["extra_copy"]["actual_reclaimed_bytes"] == 0
    assert storage["replacement"]["potential_savings_bytes"] is None
    assert "--copy-gb" in storage["replacement"]["unavailable_because"]


def test_other_drive_keeps_the_copy_and_offline_drive_stays_unknown(wedding, tmp_path, monkeypatch):
    real = Path.stat

    def stat(path, **kwargs):
        entry = real(path, **kwargs)
        return SimpleNamespace(st_dev=99, st_mode=entry.st_mode) if path == other else entry

    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setattr(Path, "stat", stat)
    here, there = preview_contents(wedding.root, copy_gb=150, destination=other)["storage"][
        "drives"
    ]
    assert here["available_after_copy_bytes"] == 200 * GB
    assert here["available_after_replacement_bytes"] == 700 * GB
    assert there["available_after_copy_bytes"] == 50 * GB
    assert there["available_after_replacement_bytes"] == 50 * GB

    def offline(path):
        if path == missing:
            raise FileNotFoundError
        return SimpleNamespace(free=200 * GB)

    missing = tmp_path / "offline"
    monkeypatch.setattr(contents.shutil, "disk_usage", offline)
    report = preview_contents(wedding.root, copy_gb=150, destination=missing)
    here, there = report["storage"]["drives"]
    assert there["status"] == "offline_or_missing" and there["available_bytes"] is None
    assert here["available_after_copy_bytes"] is None
    assert report["storage"]["extra_copy"]["projected_project_bytes"] == 660 * GB
    assert not missing.exists()


def test_render_only_folder_has_nothing_to_replace(project):
    project.add("Exports/Film_master.mov", 10 * GB)
    report = preview_contents(project.root, copy_gb=2)
    assert groups(report) == {"Exports/Film_master.mov": "finished_exports"}
    replacement = report["storage"]["replacement"]
    assert replacement["potential_savings_bytes"] is None
    assert "No video files" in replacement["unavailable_because"]
    chosen = preview_contents(project.root, copy_gb=2, copy_of=["finished_exports"])
    assert chosen["storage"]["replacement"]["potential_savings_bytes"] == 8 * GB


def test_mixed_card_groups_every_file_with_a_reason(project):
    project.add("DCIM/C0001.MP4", 5)
    project.add("DCIM/C0001M01.XML")
    project.add("DCIM/GL010001.LRV")
    project.add("Proxy/C0001.mov")
    project.add("sound.wav")
    project.add("film.srt")
    project.add("film.drp")
    project.add("look.cube")
    project.add("notes.txt")
    report = preview_contents(project.root)
    assert groups(report) == {
        "DCIM/C0001.MP4": "camera_clips",
        "DCIM/C0001M01.XML": "camera_clips",
        "DCIM/GL010001.LRV": "proxies",
        "Proxy/C0001.mov": "proxies",
        "sound.wav": "audio",
        "film.srt": "subtitles",
        "film.drp": "project_files",
        "look.cube": "luts",
        "notes.txt": "unknown",
    }
    assert all(row["reason"] for row in report["files"])
    assert report["storage"]["copied_files"] == 1
    assert sum(g["bytes"] for g in report["groups"].values()) == report["project_bytes"]


@pytest.mark.parametrize(
    ("name", "info"),
    [
        ("Unused/clip.mp4", video()),
        ("final.mp4", video()),
        ("C0001.MP4", video()),
        ("Proxies/only-copy.mov", video()),
        ("Exports/C0001_final.mov", video(CAMERA)),
        ("DCIM/C0001.MP4", video({"tags": {"encoder": "Lavf62.1"}})),
        ("DCIM/notvideo.mp4", {"streams": [], "format": {}}),
        ("broken.mp4", RuntimeError("invalid data")),
    ],
)
def test_weak_or_mixed_signs_go_to_the_review_list(project, name, info):
    project.add(name, 5, info)
    report = preview_contents(project.root)
    [row] = report["review"]
    assert (row["path"], row["group"], row["review"]) == (name, "unknown", "ambiguous")
    assert report["project_bytes"] == 5


def test_a_lumix_clip_is_known_by_its_cameras_own_note(project):
    note = {"tags": {"com.panasonic.Semi-Pro.metadata.xml": "<ClipMain/>"}}
    project.add("P1000001.MOV", 5, video(note))
    assert preview_contents(project.root)["groups"]["camera_clips"]["files"] == 1


def test_earlier_archive_output_is_counted_but_not_offered(project):
    project.add("Archive/archive-manifest.json")
    project.add("Archive/C0001.mov", 5, video(CAMERA))
    report = preview_contents(project.root)
    assert set(groups(report).values()) == {"unknown"}
    assert report["storage"]["copied_files"] == 0 and report["project_bytes"] == 6


def test_inaccessible_path_makes_totals_unknown(wedding, monkeypatch):
    blocked = wedding.add("private/C0003.MP4", 5)
    current = Path.lstat

    def lstat(path):
        if path == blocked:
            raise PermissionError(13, "Access is denied", str(path))
        return current(path)

    monkeypatch.setattr(Path, "lstat", lstat)
    report = preview_contents(wedding.root, copy_gb=150)
    assert report["status"] == "incomplete" and report["project_bytes"] is None
    assert report["known_bytes"] == 510 * GB
    assert report["problems"][0]["path"] == "private/C0003.MP4"
    assert report["storage"]["extra_copy"]["projected_project_bytes"] is None
    assert report["storage"]["replacement"]["potential_savings_bytes"] is None
    text = contents_text(report)
    assert "INCOMPLETE" in text and "510.00 GB in 3 files seen during the scan" in text


def test_links_are_not_followed(wedding, monkeypatch):
    linked = wedding.root / "Footage"
    monkeypatch.setattr(Path, "is_junction", lambda path: path == linked)
    report = preview_contents(wedding.root)
    assert groups(report) == {"Film.mov": "finished_exports"}
    assert report["problems"] == [
        {
            "path": "Footage",
            "problem": "link",
            "detail": "Linked folder; not followed or counted",
        }
    ]
    assert report["project_bytes"] is None


def test_hard_link_counts_once_and_promises_no_saving(project):
    clip = project.add("A/C0001.MP4", 5, video(CAMERA))
    (project.root / "B").mkdir()
    second = project.root / "B" / "C0001.MP4"
    second.hardlink_to(clip)
    project.sizes[second] = 5
    project.probes[second] = video(CAMERA)
    report = preview_contents(project.root, copy_gb=1e-9)
    assert report["project_bytes"] == 5 and report["groups"]["camera_clips"]["files"] == 2
    assert report["files"][1]["same_data_as"] == "A/C0001.MP4"
    assert "share data" in report["storage"]["replacement"]["unavailable_because"]


def test_empty_changing_and_vanishing_files_do_not_crash(project, monkeypatch):
    project.add("empty.mp4", 0)
    growing = project.add("C0001.MP4", 5)
    vanishing = project.add("C0002.MP4", 5)

    def probe(path, ffprobe):
        project.sizes[growing] = 9
        vanishing.unlink(missing_ok=True)
        return video(CAMERA)

    monkeypatch.setattr(contents, "probe", probe)
    report = preview_contents(project.root)
    assert groups(report)["empty.mp4"] == "unknown"
    assert [(p["path"], p["problem"]) for p in report["problems"]] == [
        ("C0002.MP4", "unreadable"),
        ("C0001.MP4", "changed"),
    ]
    assert report["project_bytes"] is None


def test_playback_claims_need_a_device_and_evidence(wedding):
    formats = preview_contents(wedding.root, device="Living-room TV")["playback"]["formats"]
    assert {f["result"] for f in formats} == {"unknown"}
    check = ["hevc/yuv420p10le/mp4/3840x2160=fails"]
    report = preview_contents(
        wedding.root,
        device="Living-room TV",
        playback_checks=check,
        playback_evidence="Black screen, C0001.MP4, 2026-12-26",
    )
    results = {f["container"]: (f["result"], f["evidence"]) for f in report["playback"]["formats"]}
    assert results["mp4"] == ("fails", "Black screen, C0001.MP4, 2026-12-26")
    assert results["mov"] == ("unknown", None)
    assert "hevc/yuv420p10le/mp4/3840x2160: 2 files, fails" in contents_text(report)
    with pytest.raises(ValueError, match="--device"):
        preview_contents(wedding.root, playback_checks=check)
    with pytest.raises(ValueError, match="must be"):
        preview_contents(wedding.root, device="TV", playback_checks=["hevc=plays"])


@pytest.mark.parametrize("size", [0, -1, float("nan"), float("inf"), 1e308, 1e-12])
def test_copy_size_must_be_real(wedding, size):
    with pytest.raises(ValueError, match="--copy-gb"):
        preview_contents(wedding.root, copy_gb=size)


def test_source_tree_is_unchanged(wedding):
    def tree():
        return {
            p.relative_to(wedding.root): (p.stat().st_mtime_ns, p.is_file() and p.read_bytes())
            for p in (wedding.root, *wedding.root.rglob("*"))
        }

    before = tree()
    preview_contents(wedding.root, copy_gb=150, destination=wedding.root)
    assert tree() == before


def run_cli(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["archivebench", *args])
    cli.main()


def test_text_and_json_report_the_same_totals(wedding, monkeypatch, capsys):
    for number in range(25):
        wedding.add(f"extras/{number:02}.txt", 0)
    args = ["contents", str(wedding.root), "--copy-gb", "150"]
    run_cli(monkeypatch, "--json", *args)
    data = json.loads(capsys.readouterr().out)
    run_cli(monkeypatch, *args)
    text = capsys.readouterr().out
    assert data["project_bytes"] == 510 * GB and "Total: 510.00 GB in 28 files" in text
    assert "660.00 GB occupied, peak 660.00 GB, reclaimed 0 B" in text
    assert "160.00 GB occupied, peak 660.00 GB, possible saving 350.00 GB" in text
    for group in data["groups"].values():
        assert contents._size(group["bytes"]) in text
    assert "files" not in data and data["next"][0].endswith("--files")
    assert (data["review_count"], len(data["review"]), data["review_truncated"]) == (25, 20, True)
    assert "5 more" in text
    run_cli(monkeypatch, "--json", *args, "--files")
    assert len(json.loads(capsys.readouterr().out)["files"]) == 28


@pytest.mark.parametrize("stage", ["_scan", "_classify"])
def test_interrupted_scan_reports_what_it_saw(wedding, monkeypatch, capsys, stage):
    real = getattr(contents, stage)

    def stop(root, rows, *rest):
        real(root, rows, *rest)
        raise KeyboardInterrupt

    monkeypatch.setattr(contents, stage, stop)
    with pytest.raises(SystemExit) as stopped:
        run_cli(monkeypatch, "--json", "contents", str(wedding.root), "--copy-gb", "150")
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert stopped.value.code == 130
    assert data["status"] == "interrupted" and data["project_bytes"] is None
    assert data["known_bytes"] == 510 * GB
    assert data["storage"]["extra_copy"]["projected_project_bytes"] is None
    assert "partial" in json.loads(captured.err.splitlines()[-1])["hint"]


def test_missing_folder_is_a_json_error(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit):
        run_cli(monkeypatch, "--json", "contents", str(tmp_path / "nowhere"))
    assert json.loads(capsys.readouterr().err)["reason"] == "file_error"


def test_review_lists_large_uncertain_videos_first(project):
    project.add("a.txt", 9)
    project.add("b.mp4", 1)
    project.add("c.mp4", 5)
    review = preview_contents(project.root)["review"]
    assert [row["path"] for row in review] == ["c.mp4", "b.mp4", "a.txt"]


def test_shorten_keeps_the_full_report_intact(wedding):
    report = preview_contents(wedding.root)
    shorten(report)
    assert len(report["files"]) == 3


@pytest.mark.parametrize("problem", ["empty", "unreadable", "earlier archive"])
def test_proxy_needs_a_usable_full_size_clip(project, problem):
    project.add("Proxy/C0001.mov", 5)
    folder = "Archive" if problem == "earlier archive" else "Footage"
    if problem == "earlier archive":
        project.add("Archive/archive-manifest.json")
    info = RuntimeError("invalid data") if problem == "unreadable" else video(CAMERA)
    project.add(f"{folder}/C0001.MP4", 0 if problem == "empty" else 9, info)
    report = preview_contents(project.root)
    assert groups(report)["Proxy/C0001.mov"] == "unknown"
    assert "Proxy/C0001.mov" in [row["path"] for row in report["review"]]


@pytest.mark.parametrize(
    "info",
    [
        {"streams": [{"codec_type": "audio", "codec_name": "aac"}], "format": CAMERA},
        RuntimeError("invalid data"),
    ],
)
def test_file_without_usable_video_is_never_copied(project, info):
    project.add("DCIM/C0001.MP4", 5, info)
    report = preview_contents(project.root, copy_gb=1e-9)
    [row] = report["files"]
    assert (row["group"], row["review"], row["in_copy"]) == ("unknown", "ambiguous", False)
    assert report["storage"]["replacement"]["potential_savings_bytes"] is None


@pytest.mark.parametrize("change", ["online_only", "link", "linked folder"])
def test_file_is_checked_again_just_before_opening(project, monkeypatch, change):
    project.add("A.MP4", 5)
    later = project.add("Z/C0002.MP4", 5)
    changed, opened = [], []
    current = Path.lstat

    def lstat(path):
        entry = current(path)
        if changed and change == "online_only" and path == later:
            return SimpleNamespace(**{**vars(entry), "st_file_attributes": 0x400000})
        return entry

    def is_junction(path):
        target = {"link": later, "linked folder": later.parent}.get(change)
        return bool(changed) and path == target

    def probe(path, ffprobe):
        opened.append(path.name)
        changed.append(True)
        return video(CAMERA)

    monkeypatch.setattr(Path, "lstat", lstat)
    monkeypatch.setattr(Path, "is_junction", is_junction)
    monkeypatch.setattr(contents, "probe", probe)
    report = preview_contents(project.root)
    assert opened == ["A.MP4"]
    [problem] = report["problems"]
    expected = "online_only" if change == "online_only" else "link"
    assert (problem["path"], problem["problem"]) == ("Z/C0002.MP4", expected)
    assert report["project_bytes"] is None and groups(report)["Z/C0002.MP4"] == "unknown"


def test_link_added_during_the_scan_blocks_the_saving(project, tmp_path, monkeypatch):
    clip = project.add("C0001.MP4", 5)

    def probe(path, ffprobe):
        (tmp_path / "outside.mp4").hardlink_to(clip)
        return video(CAMERA)

    monkeypatch.setattr(contents, "probe", probe)
    replacement = preview_contents(project.root, copy_gb=1e-9)["storage"]["replacement"]
    assert replacement["potential_savings_bytes"] is None
    assert "share data" in replacement["unavailable_because"]


def test_replacement_includes_exactly_ten_percent_but_not_one_byte_less(wedding):
    at_limit = preview_contents(wedding.root, copy_gb=450)["storage"]["replacement"]
    assert at_limit["potential_savings_bytes"] == 50 * GB
    below = preview_contents(wedding.root, copy_gb=450 + 1 / GB)["storage"]["replacement"]
    assert below["potential_savings_bytes"] is None


@pytest.mark.parametrize("size", [451, 500, 600])
def test_copy_that_saves_too_little_is_no_replacement(wedding, size):
    report = preview_contents(wedding.root, copy_gb=size, destination=wedding.root)
    storage = report["storage"]
    replacement = storage["replacement"]
    assert replacement["potential_savings_bytes"] is None
    assert replacement["projected_project_bytes"] is None
    assert "less than 10%" in replacement["unavailable_because"]
    assert storage["drives"][0]["available_after_replacement_bytes"] is None
    assert storage["extra_copy"]["projected_project_bytes"] == (510 + size) * GB
    enough = preview_contents(wedding.root, copy_gb=449)["storage"]["replacement"]
    assert enough["potential_savings_bytes"] == 51 * GB


@pytest.mark.parametrize("chosen", [True, False])
def test_copy_size_changes_nothing_when_no_file_can_be_copied(project, chosen):
    project.add("notes.txt", 10 * GB)
    report = preview_contents(
        project.root, copy_gb=150, destination=project.root if chosen else None
    )
    storage = report["storage"]
    extra = storage["extra_copy"]
    assert extra["projected_project_bytes"] == extra["peak_bytes"] == 10 * GB
    assert "No video files" in extra["not_applicable_because"]
    assert storage["output_bytes"] is None
    assert storage["replacement"]["peak_bytes"] == 10 * GB
    assert storage["replacement"]["potential_savings_bytes"] is None
    assert storage["drives"][0]["available_after_copy_bytes"] == 200 * GB
    text = contents_text(report)
    assert "Not applicable: No video files" in text and "150.00 GB" not in text


def test_vanished_files_are_not_a_minimum(project, monkeypatch):
    clip = project.add("C0001.MP4", 5 * GB)

    def probe(path, ffprobe):
        clip.unlink()
        return video(CAMERA)

    monkeypatch.setattr(contents, "probe", probe)
    text = contents_text(preview_contents(project.root))
    assert "5.00 GB in 1 files seen during the scan" in text and "at least" not in text


def test_linked_clip_keeps_its_group_when_an_unclear_name_is_listed_first(project):
    unclear = project.add("a-copy.mp4", 5 * GB)
    clip = project.root / "Footage" / "C0001.MP4"
    clip.parent.mkdir()
    clip.hardlink_to(unclear)
    project.sizes[clip] = 5 * GB
    project.probes[clip] = video(CAMERA)
    report = preview_contents(project.root, copy_gb=1)
    assert report["project_bytes"] == 5 * GB
    assert report["groups"]["camera_clips"] == {"files": 1, "bytes": 5 * GB}
    assert report["groups"]["unknown"] == {"files": 1, "bytes": 0}
    assert report["storage"]["copied_files"] == 1
    assert "share data" in report["storage"]["replacement"]["unavailable_because"]
    assert "same data as Footage/C0001.MP4" in contents_text(report)


def test_same_name_in_another_folder_and_non_english_names_stay_separate(project):
    project.add("DCIM/C0002.MP4", 5)
    project.add("Other/C0002.MP4", 3)
    project.add("مقابلة 日本.mp4", 2)
    report = preview_contents(project.root)
    assert report["project_bytes"] == 10
    assert groups(report) == {
        "DCIM/C0002.MP4": "camera_clips",
        "Other/C0002.MP4": "unknown",
        "مقابلة 日本.mp4": "unknown",
    }
    assert "مقابلة 日本.mp4 (2 B)" in contents_text(report)
