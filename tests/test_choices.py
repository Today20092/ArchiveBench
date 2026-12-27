import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from archivebench import choices, cli, contents
from archivebench.acceptance import inspect_acceptance, record_acceptance
from archivebench.archive import cleanup
from archivebench.choices import job_parts, kept_facts, make_choices, option_presets
from archivebench.contents import contents_text, preview_contents
from archivebench.core import run, save
from archivebench.jobs import create_job, inspect_job, run_job, validate_job
from archivebench.presets import make_preset
from archivebench.selection import selected_job

GB = 10**9
RATE = 30_000_000  # Measured video bytes per second in the mocked presets.
CAMERA = {"com.apple.quicktime.make": "Example Camera"}
EDITOR = {"encoder": "Blackmagic Design DaVinci Resolve Studio"}


def preset(measured=True, **changes):
    settings = {
        "version": 2,
        "type": "archive-settings",
        "encoder": "libx265",
        "quality": 24,
        "pixel_format": "source",
        "resolution": "original",
        **changes,
    }
    document = make_preset(settings, "Test preset", "For tests")
    if measured:
        document["evidence"]["estimates"] = {
            "basis": "measured",
            "video_bytes_per_second": RATE,
            "encode_seconds_per_second": 1,
        }
    return document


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

    def inspect_source(path, start, seconds, ffprobe):
        return {**probes[path]["streams"][0], "fps": "25"}

    def add(name, size=1, seconds=1.0, tags=None, streams=(), **video):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        sizes[path] = size
        stream = {
            "index": 0,
            "codec_type": "video",
            "codec_name": "h264",
            "pix_fmt": "yuv420p10le",
            "width": 3840,
            "height": 2160,
            "avg_frame_rate": "25/1",
            **video,
        }
        probes[path] = {
            "streams": [stream, *streams],
            "format": {"duration": str(seconds), "tags": tags or {}},
        }
        return path

    monkeypatch.setattr(Path, "lstat", lstat)
    monkeypatch.setattr(contents, "probe", lambda path, ffprobe: probes[path])
    monkeypatch.setattr(choices, "inspect_source", inspect_source)
    monkeypatch.setattr(contents.shutil, "disk_usage", lambda path: SimpleNamespace(free=200 * GB))
    return SimpleNamespace(root=root, add=add)


@pytest.fixture
def wedding(project):
    """The example of issue #69: 500 GB of takes, a 10 GB film, copies measured at 150 GB."""
    project.add("Footage/C0001.MP4", 300 * GB, 90 * GB / RATE, CAMERA)
    project.add("Footage/C0002.MP4", 200 * GB, 60 * GB / RATE, CAMERA)
    project.add("Film.mov", 10 * GB, 2 * GB / RATE, EDITOR)
    return project


def by_path(report):
    return {row["path"]: row for row in report["files"]}


def test_measured_choice_gives_both_storage_scenarios(wedding):
    report = preview_contents(
        wedding.root,
        presets=option_presets(preset(), None),
        prefer="smaller",
        group_choices=["finished_exports=keep"],
    )
    storage = report["storage"]
    assert (storage["copied_files"], storage["copied_source_bytes"]) == (2, 500 * GB)
    assert storage["output_bytes"] == 150 * GB and "measurements" in storage["output_basis"]
    assert storage["extra_copy"]["projected_project_bytes"] == 660 * GB
    assert storage["extra_copy"]["actual_reclaimed_bytes"] == 0
    assert storage["replacement"]["potential_savings_bytes"] == 350 * GB
    assert storage["replacement"]["actual_reclaimed_bytes"] == 0
    assert by_path(report)["Film.mov"]["choice"] == "keep"
    assert storage["untouched_files"] == 1


def test_options_are_separate_and_an_unmeasured_size_stays_unknown(wedding):
    report = preview_contents(wedding.root, presets=option_presets(preset(), "1080p"))
    same, fewer = report["options"]["smaller"], report["options"]["fewer-pixels"]
    assert same["groups"]["camera_clips"]["output_bytes"] == 150 * GB
    assert same["groups"]["camera_clips"]["fewer_pixels_files"] == 0
    assert fewer["resolution"] == "1080p"
    assert fewer["groups"]["camera_clips"]["fewer_pixels_files"] == 2
    assert fewer["groups"]["camera_clips"]["output_bytes"] is None
    assert fewer["groups"]["camera_clips"]["potential_savings_bytes"] is None
    # Looking at the options chooses nothing.
    assert report["choices"] is None
    assert "%" not in contents_text(report).split("Option: ")[2]


def test_preset_measured_at_fewer_pixels_gives_a_size(wedding):
    presets = option_presets(None, preset(resolution="1080p"))
    report = preview_contents(wedding.root, presets=presets, prefer="fewer-pixels")
    assert report["storage"]["output_bytes"] == 152 * GB
    assert list(report["options"]) == ["fewer-pixels"]


def test_footage_the_preset_never_saw_is_counted(wedding):
    document = preset()
    document["scope"]["footage"] = [{"width": 1920}]
    report = preview_contents(wedding.root, presets=option_presets(document, None))
    assert report["options"]["smaller"]["groups"]["camera_clips"]["unmeasured_footage_files"] == 2
    assert "do not match footage the preset was measured on" in contents_text(report)


def test_unknown_files_stay_unchanged_until_picked(wedding):
    wedding.add("clip.mp4", 20 * GB, GB / RATE)
    wedding.add("notes.txt", 5)
    presets = option_presets(preset(), None)
    before = by_path(preview_contents(wedding.root, presets=presets, prefer="smaller"))
    assert (before["clip.mp4"]["choice"], before["clip.mp4"]["chosen_by"]) == ("keep", "default")
    picked = preview_contents(
        wedding.root, presets=presets, file_choices=["clip.mp4=smaller", "notes.txt=smaller"]
    )
    rows = by_path(picked)
    assert [name for name, row in rows.items() if row["in_copy"]] == ["clip.mp4"]
    assert "cannot encode" in rows["notes.txt"]["kept_because"]
    assert picked["chosen_but_kept"][0]["files"] == 1


def test_file_choice_wins_over_group_and_project(wedding):
    report = preview_contents(
        wedding.root,
        presets=option_presets(preset(), "1080p"),
        prefer="smaller",
        group_choices=["camera_clips=keep"],
        file_choices=["Footage/C0002.MP4=fewer-pixels"],
    )
    rows = by_path(report)
    assert {name: (row["choice"], row["chosen_by"]) for name, row in rows.items()} == {
        "Film.mov": ("smaller", "project"),
        "Footage/C0001.MP4": ("keep", "group"),
        "Footage/C0002.MP4": ("fewer-pixels", "file"),
    }


def test_render_only_folder_changes_only_the_film(project):
    project.add("Film.mov", 10 * GB, 2 * GB / RATE, EDITOR)
    presets = option_presets(preset(), None)
    report = preview_contents(project.root, presets=presets, prefer="smaller")
    assert report["storage"]["copy_of"] == ["finished_exports"]
    assert report["storage"]["replacement"]["potential_savings_bytes"] == 8 * GB
    kept = preview_contents(project.root, presets=presets, prefer="keep")
    assert kept["storage"]["copied_files"] == 0
    with pytest.raises(ValueError, match="every file unchanged"):
        job_parts(kept, presets)


def test_mixed_card_says_why_each_chosen_file_stays(project):
    project.add("DCIM/C0001.MP4", 10 * GB, 1, CAMERA)
    project.add("DCIM/C0002.MP4", 10 * GB, 1, {**CAMERA, "timecode": "01:00:00:00"})
    project.add("DCIM/C0003.MP4", 10 * GB, 10 * GB / RATE, CAMERA)
    project.add("DCIM/C0004.MP4", 10 * GB, 1, CAMERA, pix_fmt="yuv444p")
    project.add("DCIM/Proxy/C0001.mov", 1 * GB)
    report = preview_contents(
        project.root, presets=option_presets(preset(), None), prefer="smaller"
    )
    assert [row["path"] for row in report["files"] if row["in_copy"]] == ["DCIM/C0001.MP4"]
    reasons = {item["reason"]: item["fix"] for item in report["chosen_but_kept"]}
    assert set(reasons) == {"timecode_policy", "minimum_saving", "pixel_format"}
    assert "--timecode" in reasons["timecode_policy"]
    fixed = preview_contents(
        project.root,
        presets=option_presets(preset(), None, {"container": "mov", "timecode_mode": "preserve"}),
        prefer="smaller",
    )
    assert by_path(fixed)["DCIM/C0002.MP4"]["in_copy"]


def test_reported_playback_failure_excludes_the_option_and_says_why(wedding):
    form = "hevc/yuv420p10le/mkv/3840x2160"
    said: dict[str, Any] = {
        "device": "Living-room TV",
        "playback_checks": [f"{form}=fails"],
        "playback_evidence": "Black screen",
    }
    presets = option_presets(preset(), None)
    report = preview_contents(wedding.root, presets=presets, prefer="smaller", use="watch", **said)
    option = report["options"]["smaller"]
    assert "does not play on Living-room TV: Black screen" in option["excluded_because"]
    assert option["playback"][0]["result"] == "fails"
    assert report["storage"]["copied_files"] == 0
    assert "Excluded:" in contents_text(report)
    stored = preview_contents(wedding.root, presets=presets, prefer="smaller", use="store", **said)
    assert stored["storage"]["copied_files"] == 3
    assert stored["options"]["smaller"]["excluded_because"] is None


def test_unknown_device_gets_a_short_check_and_no_claim(wedding):
    report = preview_contents(wedding.root, presets=option_presets(preset(), None))
    assert report["playback"]["use"] == "unknown" and report["playback"]["device"] is None
    [item] = report["options"]["smaller"]["playback"]
    assert item["result"] == "unknown" and item["evidence"] is None
    assert item["short_check"]["play"] is None
    assert "Archive one short clip first" in item["short_check"]["how"]
    wedding.add("old copy.mkv", 1, codec_name="hevc")
    again = preview_contents(wedding.root, presets=option_presets(preset(), None))
    assert again["options"]["smaller"]["playback"][0]["short_check"]["play"] == "old copy.mkv"


def test_incomplete_scan_keeps_totals_unknown_but_still_names_the_files(wedding, monkeypatch):
    linked = wedding.root / "Elsewhere"
    linked.mkdir()
    real = Path.is_junction
    monkeypatch.setattr(Path, "is_junction", lambda path: path == linked or real(path))
    presets = option_presets(preset(), None)
    report = preview_contents(wedding.root, presets=presets, prefer="smaller")
    assert report["status"] == "incomplete" and report["project_bytes"] is None
    assert report["storage"]["replacement"]["potential_savings_bytes"] is None
    assert len(job_parts(report, presets)[1]) == 3


def test_kept_facts_follow_the_retention_rules():
    facts = kept_facts(
        preset(
            container="mov",
            timecode_mode="preserve",
            data_mode="preserve",
            drop_audio_tracks=[3, 4],
            subtitles="drop",
            pixel_format="yuv420p",
        )["settings"]
    )
    assert facts["audio"].startswith("Audio tracks are copied") and "3, 4" in facts["audio"]
    assert "removed" in facts["captions"] and "yuv420p" in facts["color"]
    assert facts["timecode"] == "Timecode is kept" and "copied" in facts["camera_data"]
    default = kept_facts(preset()["settings"])
    assert "stay unchanged" in default["timecode"] and "stay the same" in default["color"]
    assert {"orientation", "timing", "metadata"} <= default.keys()


@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"project": "tiny"}, "Unknown choice"),
        ({"groups": ["proxies=smaller"]}, "No choice for group"),
        ({"groups": ["camera_clips"]}, "NAME=OPTION"),
        ({"files": ["a.mp4=keep", "a.mp4=smaller"]}, "disagree"),
        ({"use": "party"}, "Intended use"),
        ({"playback": [{"format": "a/b/c", "result": "plays", "evidence": "x"}]}, "device"),
    ],
)
def test_invalid_choices_are_refused(arguments, message):
    with pytest.raises(ValueError, match=message):
        make_choices(**arguments)


def test_presets_must_match_their_option():
    with pytest.raises(ValueError, match="--fewer-pixels"):
        option_presets(preset(resolution="1080p"), None)
    with pytest.raises(ValueError, match="keeps the picture size"):
        option_presets(None, preset())
    with pytest.raises(ValueError, match="also needs --preset"):
        option_presets(None, "1080p")


def test_unknown_file_choice_is_refused(wedding):
    with pytest.raises(ValueError, match="No file 'typo.mp4'"):
        preview_contents(wedding.root, file_choices=["typo.mp4=keep"])


def test_choices_change_freely_until_a_job_is_saved(wedding, tmp_path):
    presets, output = option_presets(preset(), "1080p"), tmp_path / "archive"

    def job(**chosen):
        report = preview_contents(wedding.root, presets=presets, **chosen)
        main, files, exceptions = job_parts(report, presets)
        return selected_job(wedding.root, output, main, files, {}, exceptions, report["choices"])

    first = job(prefer="smaller")
    second = job(prefer="smaller", group_choices=["finished_exports=fewer-pixels"])
    assert first["exceptions"] == [] and first["choices"]["project"] == "smaller"
    assert [(e["path"], e["action"]) for e in second["exceptions"]] == [
        ("Film.mov", "other-resolution")
    ]
    assert not output.exists()
    save(Path(f"{output}.job.json"), second)
    with pytest.raises(ValueError, match="settings conflict"):
        job(prefer="smaller")
    with pytest.raises(ValueError, match="selection conflicts"):
        job(prefer="smaller", group_choices=["finished_exports=keep"])
    # The same choices resume the saved job.
    assert job(prefer="smaller", group_choices=["finished_exports=fewer-pixels"]) == second


def test_exception_with_other_file_policy_is_refused(wedding, tmp_path):
    presets = option_presets(preset(), "1080p")
    report = preview_contents(
        wedding.root, presets=presets, prefer="smaller", file_choices=["Film.mov=fewer-pixels"]
    )
    main, files, exceptions = job_parts(report, presets)
    job = selected_job(
        wedding.root, tmp_path / "out", main, files, {}, exceptions, report["choices"]
    )
    for changed in ({"audio_mode": "none"}, {"container": "mov"}, {"resolution": "original"}):
        exceptions[0]["preset"] = preset(**{"resolution": "1080p", **changed})
        with pytest.raises(ValueError, match="Other-resolution"):
            validate_job({**job, "exceptions": exceptions})


def test_old_job_without_choices_stays_valid(tmp_path):
    source = tmp_path / "project"
    source.mkdir()
    (source / "keep.mov").write_bytes(b"original")
    exceptions = [{"path": "keep.mov", "action": "keep-original"}]
    job = create_job(source, tmp_path / "out", preset(), exceptions)
    assert "choices" not in job
    assert inspect_job(job, hardware={})["files"][0]["action"] == "keep-original"
    with pytest.raises(ValueError, match="Choices need"):
        validate_job({**job, "choices": {}})


def test_cli_preview_and_job_agree(wedding, tmp_path, monkeypatch, capsys):
    path, job = tmp_path / "preset.json", tmp_path / "job.json"
    save(path, preset())

    def command(*args):
        monkeypatch.setattr(sys, "argv", ["archivebench", *args])
        cli.main()
        return capsys.readouterr().out

    chosen = ["--preset", str(path), "--fewer-pixels", "1080p", "--prefer", "smaller"]
    chosen += ["--group", "finished_exports=keep", "--device", "TV", "--use", "watch"]
    folder = str(wedding.root)
    shown = json.loads(command("--json", "contents", folder, *chosen, "--files"))
    text = command("contents", folder, *chosen)
    assert "660.00 GB" in text and "350.00 GB" in text
    assert shown["storage"]["extra_copy"]["projected_project_bytes"] == 660 * GB
    [step] = shown["next_commands"]
    assert (
        step["needs"] == ["JOB.json", "ARCHIVE"] and "--group=finished_exports=keep" in step["run"]
    )
    assert "approves no deletion" in text

    created = json.loads(
        command(
            *("--json", "job", "create", str(job), "--source", folder),
            *("--output", str(tmp_path / "archive"), *chosen),
        )
    )
    saved = json.loads(job.read_text(encoding="utf-8"))
    assert created["resumed"] is False
    assert saved["selected_files"] == [row["path"] for row in shown["files"] if row["in_copy"]]
    assert saved["choices"] == shown["choices"] and saved["choices"]["device"] == "TV"
    assert not (tmp_path / "archive").exists()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_job_with_both_options_encodes_and_cleans_up(tmp_path):
    source, output = tmp_path / "project", tmp_path / "archive"
    source.mkdir()
    for name in ("C0001.mkv", "C0002.mkv"):
        run(
            ["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i"]
            + ["testsrc2=size=1920x1080:rate=10", "-t", "0.5", "-c:v", "mpeg2video"]
            + ["-b:v", "40M", str(source / name)]
        )
    presets = option_presets(preset(measured=False, encoder="libx264", quality=30), "720p")
    report = preview_contents(
        source,
        presets=presets,
        group_choices=["unknown=smaller"],
        file_choices=["C0002.mkv=fewer-pixels"],
    )
    assert report["storage"]["copied_files"] == 2 and report["storage"]["output_bytes"] is None
    main, files, exceptions = job_parts(report, presets)
    config = tmp_path / "job.json"
    save(config, selected_job(source, output, main, files, {}, exceptions, report["choices"]))
    run_job(config, True, accept_uncertain_suitability=True)
    mapping = {Path(item["source"]).name: item for item in inspect_acceptance(output)["mapping"]}
    assert mapping["C0001.mkv"]["settings"]["resolution"] == "original"
    assert mapping["C0002.mkv"]["settings"]["resolution"] == "720p"
    # Neither the choices nor the finished job approve a deletion.
    with pytest.raises(ValueError, match="acceptance"):
        cleanup(output, True, True)
    record_acceptance(output, "quality-tradeoff", "accept", "User", note="Accept tradeoff")
    assert len(cleanup(output, True, True)["deleted"]) == 2
    job = json.loads(config.read_text(encoding="utf-8"))
    assert len(inspect_job(job, hardware={})["completed_deletions"]) == 2


def test_second_name_of_the_same_data_holds_no_bytes_of_its_own(project):
    clip = project.add("DCIM/C0001.MP4", 5 * GB, tags=CAMERA)
    link = project.add("DCIM/C0002.MP4", 5 * GB, tags=CAMERA)
    link.unlink()
    link.hardlink_to(clip)
    presets = option_presets(preset(), None)
    [kept] = preview_contents(project.root, prefer="smaller", presets=presets)["chosen_but_kept"]
    assert "Shares its data" in kept["example"]
    assert (kept["files"], kept["bytes"]) == (1, 0)
