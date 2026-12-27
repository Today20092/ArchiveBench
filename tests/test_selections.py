"""Generated files and timelines only. ffprobe results are chosen by each test."""

import json
import shutil
import subprocess
import sys

import pytest

from archivebench import cli, selections
from archivebench.contents import preview_contents
from archivebench.selections import frames, preview_selections, selections_text

NTSC = "30000/1001"


def video(start=None, count=300, rate="25/1"):
    stream = {"codec_type": "video", "codec_name": "hevc", "avg_frame_rate": rate}
    stream |= {"nb_frames": str(count), "tags": {"timecode": start} if start else {}}
    return {"streams": [stream], "format": {}}


class Project:
    def __init__(self, root, add):
        self.root, self.add = root, add

    def __call__(self, *args):
        return self.add(*args)


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    probes = {}

    def add(name, info=None):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
        probes[path] = info or video()
        return path

    def probe(path, ffprobe):
        return probes[path]

    monkeypatch.setattr(selections, "probe", probe)
    return Project(root, add)


def span(start, count, rate):
    def time(value):
        return {"OTIO_SCHEMA": "RationalTime.1", "rate": rate, "value": value}

    return {"OTIO_SCHEMA": "TimeRange.1", "start_time": time(start), "duration": time(count)}


def clip(target=None, media=None, name="", **more):
    reference = {"OTIO_SCHEMA": "MissingReference.1", "name": name}
    if target:
        reference = {
            "OTIO_SCHEMA": "ExternalReference.1",
            "target_url": str(target),
            "available_range": media,
        }
    return {
        "OTIO_SCHEMA": "Clip.2",
        "name": name,
        "media_references": {"DEFAULT_MEDIA": reference},
        "active_media_reference_key": "DEFAULT_MEDIA",
        **more,
    }


@pytest.fixture
def edit(tmp_path):
    def write(*children, **track):
        path = tmp_path / "edit.otio"
        tracks = [{"OTIO_SCHEMA": "Track.1", "children": list(children), **track}]
        stack = {"OTIO_SCHEMA": "Stack.1", "children": tracks}
        path.write_text(json.dumps({"OTIO_SCHEMA": "Timeline.1", "tracks": stack}))
        return path

    return write


@pytest.fixture
def marks(tmp_path):
    def write(rules=None, source="person", **found):
        path = tmp_path / "marks.json"
        rows = [{"path": p, "mark": m, "source": source} for p, m in found.items()]
        document = {"type": "archivebench-selections", "version": 1}
        path.write_text(json.dumps({**document, "rules": rules or {}, "marks": rows}))
        return path

    return write


def used(report):
    return {row["path"]: row["edit"] for row in report["files"]}


def test_only_the_persons_mark_changes_the_plan(project, edit, marks):
    a, _ = project("a.mov"), project("b.mov")
    project("shot.mov")
    rules = {"select": "smaller", "reusable": "fewer-pixels"}
    saved = marks(rules, **{"b.mov": "reusable", "shot.mov": "protected_original"})
    report = preview_selections(project.root, marks=saved, edit=edit(clip(a)))
    # The import suggests `select` for a.mov, and the rule for `select` still leaves it alone.
    assert report["plan"]["picks"] == ["b.mov=fewer-pixels", "shot.mov=keep"]
    suggested = report["decision_list"]["marks"][0]
    assert suggested == {
        "path": "a.mov",
        "mark": "select",
        "source": "imported edit",
        "edit": "edit.otio",
    }
    # Saved again and loaded without the edit, a suggestion stays a suggestion.
    saved.write_text(json.dumps(report))
    assert preview_selections(project.root, marks=saved)["plan"] == report["plan"]
    # The result is an ordinary file choice.
    kept = preview_contents(project.root, file_choices=["shot.mov=keep"], ffprobe="missing")
    assert kept["choices"]["files"] == {"shot.mov": "keep"}


def test_a_mark_without_a_rule_changes_nothing(project, marks):
    project("a.mov")
    report = preview_selections(project.root, marks=marks(**{"a.mov": "can_be_made_again"}))
    assert report["plan"]["picks"] == []


def test_unused_protected_shot_is_unused_only_in_this_edit(project, edit, marks):
    a = project("a.mov")
    project("shot.mov")
    report = preview_selections(
        project.root, marks=marks(**{"shot.mov": "protected_original"}), edit=edit(clip(a))
    )
    assert used(report) == {"a.mov": "used in this edit", "shot.mov": "unused in this edit"}
    assert report["plan"]["picks"] == ["shot.mov=keep"]
    text = selections_text(report)
    assert "never means low value" in text and "shot.mov" in text


def test_duplicate_names_need_the_exact_path(project, edit):
    first = project("day1/C0001.mov", video("10:00:00:00"))
    project("day2/C0001.mov", video("10:00:00:00"))
    exact = preview_selections(project.root, edit=edit(clip(first), clip(first)))
    assert used(exact)["day2/C0001.mov"] == "unused in this edit"
    assert exact["files"][0]["clips"] == 2 and not exact["unresolved"]

    media = span(900000, 300, 25)
    moved = preview_selections(project.root, edit=edit(clip("/old/C0001.mov", media)))
    [item] = moved["unresolved"]
    assert item["candidates"] == ["day1/C0001.mov", "day2/C0001.mov"]
    assert moved["plan"]["picks"] == ["day1/C0001.mov=keep", "day2/C0001.mov=keep"]


def test_moved_file_needs_name_timecode_and_duration(project, edit):
    project("C0001.mov", video("10:00:00:00"))

    def result(media):
        report = preview_selections(project.root, edit=edit(clip("D:\\Old\\C0001.mov", media)))
        return used(report)["C0001.mov"]

    assert result(span(900000, 300, 25)) == "used in this edit"
    assert result(span(900001, 300, 25)) == "possibly used; unresolved"
    assert result(span(900000, 299, 25)) == "possibly used; unresolved"
    assert result(None) == "possibly used; unresolved"
    # The same numbers at another frame rate are another moment.
    assert result(span(900000, 300, 24)) == "possibly used; unresolved"
    assert result(span(float("nan"), 300, 25)) == "possibly used; unresolved"
    assert result(span(10**400, 300, 25)) == "possibly used; unresolved"


def test_drop_frame_timecode(project, edit):
    assert frames("01:00:00;00", 30000 / 1001) == 107892
    assert frames("01:00:00:00", 30000 / 1001) == 108000
    assert frames("00:10:00;00", 60000 / 1001) == 35964
    for wrong, rate in (("00:01:00;00", 30000 / 1001), ("01:00:00;00", 25), ("00:00:00:25", 25)):
        with pytest.raises(ValueError):
            frames(wrong, rate)

    project("C0001.mov", video("01:00:00;00", rate=NTSC))
    for start, state in ((107892, "used in this edit"), (108000, "possibly used; unresolved")):
        timeline = edit(clip("/old/C0001.mov", span(start, 300, 29.97)))
        assert used(preview_selections(project.root, edit=timeline)) == {"C0001.mov": state}


def test_mixed_frame_rates_in_one_edit(project, edit):
    project("a.mov", video("01:00:00:00"))
    project("b.mov", video("01:00:00:00", rate="24000/1001"))
    timeline = edit(
        clip("/old/a.mov", span(90000, 300, 25)), clip("/old/b.mov", span(86400, 300, 23.976))
    )
    report = preview_selections(project.root, edit=timeline)
    assert set(used(report).values()) == {"used in this edit"}


def test_missing_external_sound_is_reported_and_never_opened(project, edit):
    a = project("a.mov")
    timeline = edit(clip(a), clip("file://server/share/Song%20one.wav", name="Song"))
    report = preview_selections(project.root, edit=timeline)
    [item] = report["unresolved"]
    assert item["target"] == "file://server/share/Song%20one.wav"
    assert item["candidates"] == [] and "not in this project" in item["reason"]
    assert "may be incomplete" in selections_text(report)


def test_offline_clip_protects_files_with_its_name(project, edit):
    project("C0001.mov")
    report = preview_selections(project.root, edit=edit(clip(name="C0001.mov")))
    assert report["plan"]["picks"] == ["C0001.mov=keep"]


@pytest.mark.parametrize("schema", ["LinearTimeWarp.1", "FreezeFrame.1"])
@pytest.mark.parametrize("where", ["clip", "track"])
def test_retime_stays_unresolved_even_against_a_rule(project, edit, marks, schema, where):
    a = project("a.mov")
    effects = {"effects": [{"OTIO_SCHEMA": schema, "time_scalar": 2.0}]}
    timeline = edit(clip(a, **effects)) if where == "clip" else edit(clip(a), **effects)
    saved = marks({"reusable": "smaller"}, **{"a.mov": "reusable"})
    report = preview_selections(project.root, marks=saved, edit=timeline)
    assert report["plan"]["picks"] == ["a.mov=keep"]
    assert "speed" in report["unresolved"][0]["reason"]


def test_proxy_in_the_edit_protects_the_full_size_clip(project, edit):
    proxy = project("Proxy/C0001.mov")
    project("C0001.mp4")
    report = preview_selections(project.root, edit=edit(clip(proxy)))
    assert report["plan"]["picks"] == ["C0001.mp4=keep", "Proxy/C0001.mov=keep"]


def test_nested_edits_old_clips_and_file_urls(project, edit):
    a = project("day 1/a.mov")
    old = clip()
    del old["media_references"], old["active_media_reference_key"]
    old["OTIO_SCHEMA"] = "Clip.1"
    old["media_reference"] = {"OTIO_SCHEMA": "ExternalReference.1", "target_url": a.as_uri()}
    nested = {"OTIO_SCHEMA": "Stack.1", "children": [old, {"OTIO_SCHEMA": "Gap.1"}]}
    unknown = {"OTIO_SCHEMA": "PluginThing.3", "name": "?"}
    report = preview_selections(project.root, edit=edit(nested, unknown))
    assert used(report) == {"day 1/a.mov": "used in this edit"}
    assert "PluginThing" in report["unresolved"][0]["reason"]


def test_an_incomplete_scan_cannot_prove_that_a_name_is_unique(project, edit, monkeypatch):
    project("C0001.mov", video("10:00:00:00"))
    real = selections._scan

    def scan(root, rows, problems):
        real(root, rows, problems)
        problems.append({"path": "locked", "problem": "unreadable", "detail": "denied"})

    monkeypatch.setattr(selections, "_scan", scan)
    timeline = edit(clip("/old/C0001.mov", span(900000, 300, 25)))
    report = preview_selections(project.root, edit=timeline)
    assert report["status"] == "incomplete" and report["unresolved"]


@pytest.mark.parametrize(
    "text",
    ["", "<fcpxml/>", "[]", '{"OTIO_SCHEMA": "Clip.2"}', "[" * 200_000, '{"OTIO_SCHEMA": 5}'],
)
def test_bad_edit_files_are_refused(project, tmp_path, text):
    project("a.mov")
    path = tmp_path / "bad.otio"
    path.write_text(text)
    with pytest.raises(ValueError, match="OpenTimelineIO"):
        preview_selections(project.root, edit=path)


def test_malformed_parts_stay_unresolved(project, edit):
    project("a.mov")
    broken = [
        clip("/x/a.mov", {"start_time": 5}),
        {"OTIO_SCHEMA": "Clip.2", "media_references": []},
        {"OTIO_SCHEMA": "Clip.2", "media_references": {"X": 3}, "effects": 7, "name": 4},
        "text",
    ]
    report = preview_selections(project.root, edit=edit(*broken))
    assert sum(item["clips"] for item in report["unresolved"]) == 4


def test_large_edit_file_is_refused(project, edit, monkeypatch):
    project("a.mov")
    monkeypatch.setattr(selections, "MAX_BYTES", 10)
    with pytest.raises(ValueError, match="larger than"):
        preview_selections(project.root, edit=edit())


@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {"rules": {"protected_original": "smaller"}},
        {"rules": {"select": "delete"}},
        {"rules": {"select": []}},
        {"marks": [{"path": "a.mov", "mark": "junk", "source": "person"}]},
        {"marks": [{"path": "a.mov", "mark": "select", "source": "classifier"}]},
        {"marks": [{"path": "a.mov", "mark": "select", "source": "person"}] * 2},
        {"marks": [{"path": "a.mov", "mark": "select"}]},
    ],
)
def test_bad_decision_lists_are_refused(project, marks, change):
    project("a.mov")
    path = marks()
    path.write_text(json.dumps(json.loads(path.read_text()) | change))
    with pytest.raises(ValueError):
        preview_selections(project.root, marks=path)


def test_mark_for_a_missing_file_is_kept_and_reported(project, marks):
    project("a.mov")
    report = preview_selections(project.root, marks=marks(**{"gone.mov": "protected_original"}))
    assert report["marks_without_file"] == ["gone.mov"]
    assert report["decision_list"]["marks"][0]["path"] == "gone.mov"
    # `contents` refuses a pick for a file that is not there.
    assert report["plan"]["picks"] == []


def test_command_is_read_only_and_prints_the_next_command(
    project, edit, marks, capsys, monkeypatch
):
    a = project("a b.mov")
    saved, timeline = marks({"reusable": "smaller"}, **{"a b.mov": "reusable"}), edit(clip(a))
    before = {p: p.read_bytes() for p in project.root.parent.rglob("*") if p.is_file()}
    words = ["archivebench", "--json", "selections", str(project.root)]
    monkeypatch.setattr(sys, "argv", [*words, "--marks", str(saved), "--edit", str(timeline)])
    cli.main()
    report = json.loads(capsys.readouterr().out)
    [step] = report["next_commands"]
    assert "a b.mov=smaller" in step["run"] and step["needs"] == ["PRESET.json"]
    assert before == {p: p.read_bytes() for p in project.root.parent.rglob("*") if p.is_file()}


def test_handover_lists_used_parts_sidecars_and_looks(project, edit):
    a = project("Day 1/C0001.MP4")
    project("Day 1/C0001M01.XML"), project("Day 1/C0001.srt"), project("Day 2/C0001.srt")
    project("looks/Warm.cube")
    media = span(90000, 300, 25)
    look = {"OTIO_SCHEMA": "Effect.1", "metadata": {"path": "Z:\\\\luts\\\\warm.cube"}}
    timeline = edit(
        clip(a, media, source_range=span(90050, 100, 25), effects=[look]),
        clip(a, media, source_range=span(90200, 40, 25), metadata={"lut": "Gone.3dl"}),
    )
    report = preview_selections(project.root, edit=timeline)
    row = report["files"][0]
    assert row["used_frames"] == [(50, 150), (200, 240)]
    assert (row["handles"]["before"], row["handles"]["after"]) == (50, 60)
    assert row["sidecars"] == ["Day 1/C0001.srt", "Day 1/C0001M01.XML"]
    looks = {look["name"][-8:]: look["in_project"] for look in report["edit"]["look_files"]}
    assert looks == {"arm.cube": "looks/Warm.cube", "Gone.3dl": None}
    assert "50 before, 60 after" in selections_text(report)


@pytest.mark.parametrize(
    ("used_part", "outside"),
    [(span(90250, 100, 25), 1), (span(0, 100, 25), 1), (span(90000, 100, 24), 0), ("bad", 0)],
)
def test_handles_are_unknown_when_the_used_part_is_unsure(project, edit, used_part, outside):
    a = project("a.mov")
    timeline = edit(clip(a, span(90000, 300, 25), source_range=used_part))
    [row] = preview_selections(project.root, edit=timeline)["files"]
    assert row["edit"] == "used in this edit" and row["handles"] is None
    assert row["clips_outside_media"] == outside and row["clips_without_part"] == 1 - outside


def test_a_long_list_goes_through_the_saved_result(project, marks, capsys, monkeypatch, tmp_path):
    names = [f"Day 1/a long clip name {n:04}.mov" for n in range(300)]
    for name in names:
        project(name)
    saved = marks({"reusable": "keep"}, **dict.fromkeys(names, "reusable"))
    report = preview_selections(project.root, marks=saved)
    words = selections.contents_words(report)
    assert words[-2:] == ["--picks", "SELECTIONS.json"] and len(" ".join(words)) < 1000
    result = tmp_path / "SELECTIONS.json"
    result.write_text(json.dumps(report))
    argv = ["archivebench", "--json", "contents", str(project.root), "--picks", str(result)]
    monkeypatch.setattr(sys, "argv", argv)
    cli.main()
    assert json.loads(capsys.readouterr().out)["choices"]["files"] == dict.fromkeys(names, "keep")
    with pytest.raises(ValueError, match="another folder"):
        selections.load_picks(result, tmp_path)
    with pytest.raises(ValueError, match="needs a saved"):
        selections.load_picks(saved, project.root)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_real_drop_frame_clip_with_several_sound_tracks(tmp_path, edit):
    path = tmp_path / "project" / "C0001.mov"
    path.parent.mkdir()
    sound = ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono"]
    subprocess.run(
        [
            *("ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=64x64:r={NTSC}"),
            *(
                *sound,
                *sound,
                "-map",
                "0",
                "-map",
                "1",
                "-map",
                "2",
                "-frames:v",
                "30",
                "-t",
                "1.001",
            ),
            *("-c:v", "ffv1", "-c:a", "pcm_s16le", "-timecode", "01:00:00;00", str(path)),
        ],
        check=True,
    )
    timeline = edit(clip("/old/C0001.mov", span(107892, 30, 30000 / 1001)))
    report = preview_selections(path.parent, edit=timeline)
    assert used(report) == {"C0001.mov": "used in this edit"}, report["unresolved"]
