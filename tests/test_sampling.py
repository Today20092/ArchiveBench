import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from archivebench import budget, core, progressive, sampling
from archivebench.cli import main
from archivebench.progressive import suggest_scenes
from archivebench.validation import validation_sections


def _folder(tmp_path, monkeypatch, modes, duration=12):
    for name in modes:
        (tmp_path / name).touch()

    def probe(path, ffprobe):
        fps, fmt = modes[path.name]
        return {
            "format": {"duration": duration},
            "streams": [
                {
                    "codec_type": "video",
                    "avg_frame_rate": fps,
                    "pix_fmt": fmt,
                    "width": 1920,
                    "height": 1080,
                }
            ],
        }

    monkeypatch.setattr(progressive.core, "probe", probe)
    monkeypatch.setattr(progressive, "_thumbnail_data_url", lambda *a: "")


def test_goal_suggestions_leave_a_full_fresh_interval(tmp_path, monkeypatch):
    _folder(tmp_path, monkeypatch, {"clip.mp4": ("24/1", "yuv420p")}, duration=20.016)
    monkeypatch.setattr("archivebench.sampling.observe", lambda *a: None)
    monkeypatch.setattr(progressive.core, "run", lambda *a, **kw: "")
    scenes = suggest_scenes([tmp_path], count=3, sample_seconds=5, reserve_validation=True)
    assert len(scenes) == 2
    fresh = validation_sections(scenes, {str(tmp_path / "clip.mp4"): 20.016})
    assert fresh[0]["seconds"] == 10


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_the_fresh_section_holds_every_frame_it_asks_for(tmp_path):
    """At 29.97 fps, six seconds rounds up to 180 frames; a section ending at the end had 179."""
    clip = tmp_path / "clip.mov"
    make = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x64:r=30000/1001"]
    subprocess.run([*make, "-frames:v", "400", "-c:v", "libx264", str(clip)], check=True)
    duration = float(core.probe(clip, "ffprobe")["format"]["duration"])
    scenes = suggest_scenes([clip], count=3, sample_seconds=3, reserve_validation=True)
    assert len(scenes) == 2
    # The last scene sits right before the fresh section.
    [fresh] = sampling.fresh_sections(scenes, {str(clip.resolve()): duration})
    video = core.inspect_source(clip, fresh["start"], fresh["seconds"], "ffprobe")
    reference = core.sample_reference(tmp_path / "fresh", clip, fresh["start"], video, "ffmpeg", 60)
    count = ["ffprobe", "-v", "error", "-count_frames", "-show_entries", "stream=nb_read_frames"]
    made = subprocess.run(
        [*count, "-of", "csv=p=0", str(reference)], capture_output=True, text=True, check=True
    )
    assert int(made.stdout.strip().strip(",")) == video["frames"] == 180


def test_a_tight_clip_keeps_its_fresh_section():
    clip = str(Path("clip.mov").resolve())
    samples = [{"path": clip, "start": 0, "seconds": 5}]
    assert sampling.fresh_sections(samples, {clip: 15})[0]["start"] == 5
    assert sampling.fresh_sections(samples, {clip: 20})[0]["start"] == pytest.approx(9.9)
    assert "unavailable" in sampling.fresh_sections(samples, {clip: 14})[0]


def test_folder_spreads_groups_before_repeating(tmp_path, monkeypatch):
    modes = {f"{i:02}.mp4": ("24/1", "yuv420p") for i in range(20)}
    modes["20.mp4"] = ("60/1", "yuv420p")
    modes["21.mp4"] = ("24/1", "yuv422p")
    _folder(tmp_path, monkeypatch, modes)
    scenes = suggest_scenes(
        [tmp_path], count=2, sample_seconds=2, ffmpeg="absent", ffprobe="absent"
    )
    assert len({s["group"] for s in scenes}) == 2
    assert all(s["untested_sources"] == 20 and s["untested_groups"] == 1 for s in scenes)
    assert all(s["reason"] and s["selection_method"] == "spacing" for s in scenes)
    assert Path(scenes[0]["path"]).name == "00.mp4"


def test_short_clip_never_overlaps(tmp_path, monkeypatch):
    _folder(tmp_path, monkeypatch, {"short.mp4": ("24/1", "yuv420p")}, duration=4.2)
    scenes = suggest_scenes(
        [tmp_path], count=6, sample_seconds=2, ffmpeg="absent", ffprobe="absent"
    )
    assert len(scenes) == 2
    first, last = sorted(scenes, key=lambda s: s["start"])
    assert first["start"] + first["seconds"] <= last["start"]
    assert last["start"] + last["seconds"] <= 4.2


def test_sparse_images_find_typical_and_demanding_intervals(tmp_path, monkeypatch):
    _folder(tmp_path, monkeypatch, {"clip.mp4": ("24/1", "yuv420p")})
    starts = []
    grain_frames = []

    def frames(args, **kwargs):
        start = float(args[args.index("-ss") + 1])
        if args[args.index("-frames:v") + 1] == "1":  # the full-size grain frame
            grain_frames.append(start)
            return CompletedProcess(args, 0, b"")
        starts.append(start)
        image = bytes([100]) * 64 * 36
        if start == 6:
            return CompletedProcess(args, 0, bytes([0, 100]) * (64 * 18) + image)
        return CompletedProcess(args, 0, image * 2)

    monkeypatch.setattr("archivebench.sampling.subprocess.run", frames)
    scenes = suggest_scenes([tmp_path], count=2, sample_seconds=2)
    assert len(starts) == 6
    typical, demanding = scenes
    assert typical["role"] == "representative" and typical["observations"]["motion"] == 0
    assert demanding["role"] == "demanding" and demanding["start"] == 6
    assert demanding["selection_method"] == "images"
    assert demanding["observations"] == {
        "brightness": 50,
        "detail": 100,
        "motion": 50,
        "shadow_variation": 50,
    }


def test_packet_fallback_uses_median_and_peak(tmp_path, monkeypatch):
    _folder(tmp_path, monkeypatch, {"clip.mp4": ("24/1", "yuv420p")}, duration=6)
    monkeypatch.setattr("archivebench.sampling.observe", lambda *a: None)
    monkeypatch.setattr(progressive.core, "run", lambda *a, **kw: "0,20\n2,10\n4,90\n0,20\nN/A,2")
    scenes = suggest_scenes([tmp_path], count=2, sample_seconds=2)
    assert all(s["selection_method"] == "packets" for s in scenes)
    assert [s["observations"]["packet_bytes"] for s in scenes] == [20, 90]


def _observed(monkeypatch, windows):
    """Give each window its own (brightness, detail, motion), or None for an unreadable one."""

    def observe(ffmpeg, path, start):
        values = windows[path.name].get(start, (100, 20, 0))
        if values is None:
            return None
        return dict(zip(("brightness", "detail", "motion", "shadow_variation"), (*values, 0)))

    monkeypatch.setattr("archivebench.sampling.observe", observe)


def _starts(scenes, *roles):
    return [s["start"] for s in scenes if s["role"] in roles]


CURRENT = ("representative", "demanding")


def test_the_darkest_window_joins_the_current_picks(tmp_path, monkeypatch):
    _folder(tmp_path, monkeypatch, {"clip.mp4": ("24/1", "yuv420p")}, duration=60)
    dark, flat, busy = 22, 33, 44
    signals = {"clip.mp4": {dark: (10, 2, 0), flat: (200, 3, 0), busy: (100, 30, 30)}}
    _observed(monkeypatch, signals)
    scenes = suggest_scenes([tmp_path], count=3, sample_seconds=5)
    assert _starts(scenes[:3], *CURRENT) == [0, busy, 11]
    [added] = scenes[3:]
    assert (added["start"], added["role"], added["id"]) == (dark, "darkest", "scene-4")
    assert added["label"] == "clip.mp4 (darkest)"
    assert added["reason"] == "Darkest of 6 windows looked at"
    found = {"scene": "scene-4", "reason": added["reason"], "clips_not_measured": 0}
    assert all(s["darkest"] == found for s in scenes)
    again = suggest_scenes([tmp_path], count=3, sample_seconds=5)
    assert [{**s, "scan": None} for s in scenes] == [{**s, "scan": None} for s in again]


def test_a_current_pick_that_is_as_dark_is_not_repeated(tmp_path, monkeypatch):
    _folder(tmp_path, monkeypatch, {"clip.mp4": ("24/1", "yuv420p")}, duration=60)
    _observed(monkeypatch, {"clip.mp4": {22: (98, 19.5, 0)}})
    scenes = suggest_scenes([tmp_path], count=2, sample_seconds=5)
    assert len(scenes) == 2 and {s["role"] for s in scenes} <= set(CURRENT)
    found = scenes[0]["darkest"]
    assert found["scene"] in ("scene-1", "scene-2") and "already" in found["reason"]


def test_missing_images_leave_the_darkest_unmeasured(tmp_path, monkeypatch):
    modes = {"a.mp4": ("24/1", "yuv420p"), "b.mp4": ("60/1", "yuv420p")}
    _folder(tmp_path, monkeypatch, modes, duration=60)
    _observed(monkeypatch, {"a.mp4": {22: None}, "b.mp4": {11: None}})
    monkeypatch.setattr(progressive.core, "run", lambda *a, **kw: "")
    scenes = suggest_scenes([tmp_path], count=3, sample_seconds=5)
    assert len(scenes) == 3 and all(s["selection_method"] == "spacing" for s in scenes)
    found = scenes[0]["darkest"]
    assert found["scene"] is None and "Not measured" in found["reason"]
    assert found["clips_not_measured"] == 2
    # One readable clip still gives an answer, with the gap counted.
    _observed(monkeypatch, {"a.mp4": {22: None}, "b.mp4": {44: (10, 2, 0)}})
    scenes = suggest_scenes([tmp_path], count=2, sample_seconds=5)
    [dark] = [s for s in scenes if s["role"] == "darkest"]
    assert Path(dark["path"]).name == "b.mp4" and dark["start"] == 44
    assert dark["darkest"]["clips_not_measured"] == 1


def test_black_windows_are_not_the_darkest_picture(tmp_path, monkeypatch):
    _folder(tmp_path, monkeypatch, {"clip.mp4": ("24/1", "yuv420p")}, duration=60)
    _observed(monkeypatch, {"clip.mp4": {33: (0, 0, 0), 22: (10, 2, 0)}})
    scenes = suggest_scenes([tmp_path], count=2, sample_seconds=5)
    assert _starts(scenes, "darkest") == [22]
    _observed(monkeypatch, {"clip.mp4": dict.fromkeys(range(0, 56, 11), (0, 0, 0))})
    scenes = suggest_scenes([tmp_path], count=2, sample_seconds=5)
    assert len(scenes) == 2 and scenes[0]["darkest"]["scene"] is None


def test_the_darkest_pick_respects_the_requested_number_and_the_limit(tmp_path, monkeypatch):
    modes = {f"{i}.mp4": ("24/1", "yuv420p") for i in range(6)}
    _folder(tmp_path, monkeypatch, modes, duration=60)
    _observed(monkeypatch, {name: {22: (10, 2, 0)} for name in modes})
    for count, total in ((1, 1), (2, 3), (5, 6), (6, 6)):
        scenes = suggest_scenes([tmp_path], count=count, sample_seconds=5)
        assert len(scenes) == total
        assert len(_starts(scenes, *CURRENT)) == count
    assert "limit" in scenes[0]["darkest"]["reason"]


def test_the_darkest_pick_never_uses_up_the_fresh_section(tmp_path, monkeypatch):
    clip = str((tmp_path / "clip.mp4").resolve())
    for duration in (20, 25, 30, 40, 60):
        _folder(tmp_path, monkeypatch, {"clip.mp4": ("24/1", "yuv420p")}, duration=duration)
        windows = min(6, duration // 5)
        starts = [round((duration - 5) * i / (windows - 1), 6) for i in range(windows)]
        for dark in starts:
            for busy in starts:
                _observed(monkeypatch, {"clip.mp4": {busy: (100, 30, 30), dark: (10, 2, 0)}})
                scenes = suggest_scenes([tmp_path], count=2, sample_seconds=5)
                before = validation_sections(scenes[:2], {clip: duration})
                after = validation_sections(scenes, {clip: duration})
                if "unavailable" not in before[0]:
                    assert "unavailable" not in after[0]
        scenes = suggest_scenes([tmp_path], count=3, sample_seconds=5, reserve_validation=True)
        assert "start" in validation_sections(scenes, {clip: duration})[0]


def test_footage_with_no_spare_window_keeps_its_exact_picks(tmp_path, monkeypatch):
    """An unfinished single-goal run compares these saved fields when it resumes."""
    _folder(tmp_path, monkeypatch, {"clip.mp4": ("24/1", "yuv420p")}, duration=20)
    _observed(monkeypatch, {"clip.mp4": {0: (10, 2, 0), 5: (200, 3, 0)}})
    scenes = suggest_scenes([tmp_path], count=3, sample_seconds=5, reserve_validation=True)
    saved = [(s["start"], s["label"], s["reason"]) for s in scenes]
    assert saved == [
        (0, "clip.mp4 (representative)", "Near typical brightness, detail and motion"),
        (5, "clip.mp4 (demanding)", "Higher motion, detail or shadow variation"),
    ]


def test_bench_names_its_sections_and_a_rerun_keeps_the_saved_ones(tmp_path, monkeypatch, capsys):
    footage, output = tmp_path / "footage", tmp_path / "run"
    footage.mkdir()
    output.mkdir()
    _folder(footage, monkeypatch, {"clip.mp4": ("24/1", "yuv420p")}, duration=60.1)
    _observed(monkeypatch, {"clip.mp4": {18: (10, 2, 0)}})
    plans = []
    monkeypatch.setattr(progressive, "run_progressive", lambda plan, out: plans.append(plan) or {})
    command = ["archivebench", "--json", "bench", str(footage / "clip.mp4"), "--output"]
    command += [str(output), "--goal", "smallest", "--encoder", "libx264"]
    monkeypatch.setattr(sys, "argv", command)
    main()
    assert len(plans[0]["samples"]) == 4
    shown = capsys.readouterr().err
    assert "Sections to encode for each setting: 4 (20 s of footage)" in shown
    assert "clip.mp4 (darkest) at 18 s: Darkest of 6 windows looked at" in shown
    # A run saved before the darkest pick existed holds three sections.
    saved = {**plans[0], "samples": plans[0]["samples"][:3]}
    results = {"strategy": "progressive", "config": saved}
    (output / "results.json").write_text(json.dumps(results), encoding="utf-8")
    main()
    assert plans[1]["samples"] == saved["samples"]
    assert "for each setting: 3 (15 s" in capsys.readouterr().err


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_grain_finds_the_section_the_thumbnails_miss(tmp_path):
    """Grain averages away at 64x36, so only the full-size frame sees it."""
    clip = tmp_path / "clip.mkv"
    # Six two-second parts: busy at 4 s, dim at 8 s, fine grain at 6 s.
    graph = (
        "testsrc2=s=640x360:r=5:d=1,trim=end_frame=1,loop=loop=-1:size=1,setpts=N/5/TB,"
        "trim=duration=12,"
        "scroll=h=0.2:enable='between(t,4,5.9)',"
        "noise=alls=14:allf=t+u:all_seed=1:enable='between(t,6,7.9)',"
        "lutyuv=y=val*0.4:enable='between(t,8,9.9)',format=yuv420p"
    )
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", graph, "-c:v", "libx264", "-qp", "0", clip],
        check=True,
    )
    scenes = suggest_scenes([clip], count=3, sample_seconds=2)
    assert 6 not in [s["start"] for s in scenes if s["role"] != "grainiest"]
    [grainy] = [s for s in scenes if s["role"] == "grainiest"]
    assert grainy["start"] == 6 and grainy["grainiest"]["scene"] == grainy["id"]
    fresh = validation_sections(scenes, {str(clip.resolve()): 12})[0]
    assert "unavailable" in fresh or all(
        fresh["start"] >= s["start"] + 2 or fresh["start"] + fresh["seconds"] <= s["start"]
        for s in scenes
    )


def test_the_scan_stops_at_its_limit_and_names_what_it_left_out(tmp_path, monkeypatch):
    _folder(tmp_path, monkeypatch, {"clip.mp4": ("24/1", "yuv420p")}, duration=60)
    monkeypatch.setattr(sampling, "SCAN_LIMIT_SECONDS", -1)
    monkeypatch.setattr(progressive.core, "run", lambda *a, **kw: "")
    scenes = suggest_scenes([tmp_path], count=3, sample_seconds=5)
    scan = scenes[0]["scan"]
    assert [w["start"] for w in scan["not_looked_at"]] == [0, 11, 22, 33, 44, 55]
    assert {w["signal"] for w in scan["not_looked_at"]} == {"images"}
    assert all(s["selection_method"] == "spacing" for s in scenes)
    assert scan["seconds"] >= 0


def test_looks_run_together_in_order_and_keep_the_benchmark_deadline():
    together, limits = threading.Barrier(sampling.LOOKS_AT_ONCE, timeout=10), []

    def read(number):
        together.wait()
        limits.append(budget.deadline.get())
        return number

    token = budget.deadline.set(123.0)
    try:
        jobs = [(number,) for number in range(sampling.LOOKS_AT_ONCE)]
        assert sampling.look(time.monotonic(), read, jobs) == [0, 1, 2, 3]
    finally:
        budget.deadline.reset(token)
    assert limits == [123.0] * 4


def test_the_scan_names_what_no_section_covers(tmp_path, monkeypatch):
    modes = {"a.mp4": ("24/1", "yuv420p"), "b.mp4": ("24/1", "yuv420p")}
    _folder(tmp_path, monkeypatch, modes, duration=20)
    _observed(monkeypatch, {name: {} for name in modes})
    [scene] = suggest_scenes([tmp_path], count=1, sample_seconds=5)
    [part] = scene["scan"]["uncovered"]
    assert part["gaps"] == [[5, 20]] and part["uncovered_seconds"] == 15
    missed = scene["scan"]["files_without_a_section"]
    assert missed["count"] == 1 and Path(missed["first"][0]).name == "b.mp4"
    assert "one section" in scene["grainiest"]["reason"]


def test_outliers_say_why_and_stay_within_a_recording_mode():
    def window(path, start, group, brightness, detail=10):
        values = {"brightness": brightness, "detail": detail, "motion": 1, "shadow_variation": 0}
        return {
            "path": path,
            "start": start,
            "group": group,
            "selection_method": "images",
            "observations": values,
        }

    same = [window("a", s, "log", 100) for s in range(3)]
    dark = window("b", 0, "log", 20)
    other_mode = window("c", 0, "standard", 220)
    [section] = sampling.outliers([*same, dark, other_mode])
    assert (section["path"], section["start"]) == ("b", 0)
    assert section["reasons"] == ["brightness 20, below the group's middle of 100"]
    files = [window(name, 0, "log", 100) for name in "ad"] + [dark]
    assert sampling.outliers(files)[0] == {**section, "start": None}
