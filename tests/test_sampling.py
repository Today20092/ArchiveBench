from pathlib import Path
from subprocess import CompletedProcess

from archivebench import progressive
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

    def frames(args, **kwargs):
        start = float(args[args.index("-ss") + 1])
        starts.append(start)
        assert args[args.index("-frames:v") + 1] == "2"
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
