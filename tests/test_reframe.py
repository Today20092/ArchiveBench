"""Generated one-frame clips only; every number below is worked out from the picture sizes."""

import json
import shutil
import struct
import sys
from pathlib import Path

import pytest

from archivebench import cli
from archivebench.core import run
from archivebench.presets import make_preset
from archivebench.reframe import reframe
from test_camera_footage import ROTATE_90, rewrite_moov, set_matrix

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
SIZES = ("2160p", "1440p", "1080p", "720p")


def make(path, size, *extra):
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi"]
        + ["-i", f"color=size={size}:rate=30:duration=1", "-frames:v", "1"]
        + [*extra, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)]
    )
    return path


def one(path, delivery="1080x1920", **options):
    [clip] = reframe(path, delivery, **options)["clips"]
    return clip


def test_uhd_landscape_reframed_to_portrait(tmp_path):
    clip = one(make(tmp_path / "a.mp4", "3840x2160"), compare=SIZES)
    assert clip["status"] == "compared"
    assert [row["size"] for row in clip["sizes"]] == ["source", "1440p", "1080p", "720p"]
    source, qhd, hd, _ = clip["sizes"]
    assert (source["width"], source["height"]) == (3840, 2160)
    assert source["fills"] and source["zoom"] == 1.125
    assert source["crop"] == {"width": 1215, "height": 2160}
    assert source["move"] == {"x": 2760, "y": 240}
    assert source["lost"] == {"pixels": 0, "zoom": 0, "move": {"x": 0, "y": 0}}
    assert (qhd["width"], qhd["zoom"], qhd["fills"], qhd["enlargement"]) == (
        2560,
        0.75,
        False,
        1.3333,
    )
    assert qhd["move"] is None
    assert (hd["width"], hd["height"], hd["zoom"], hd["enlargement"]) == (
        1920,
        1080,
        0.5625,
        1.7778,
    )
    assert hd["lost"] == {"pixels": 0.75, "zoom": 0.5, "move": {"x": 2760, "y": 240}}


def test_no_smaller_size_unless_asked(tmp_path):
    clip = one(make(tmp_path / "a.mp4", "3840x2160"))
    assert [row["size"] for row in clip["sizes"]] == ["source"]


def test_crop_position_near_an_edge(tmp_path):
    path = make(tmp_path / "a.mp4", "3840x2160")
    [source] = one(path, position=(0.1, 0.5))["sizes"]
    # Centred 384 px from the left, the window can be at most 768 px wide.
    assert source["crop"] == {"x": 0, "y": 397, "width": 768, "height": 1365}
    assert (source["zoom"], source["fills"], source["enlargement"]) == (0.7111, False, 1.4062)
    [source] = one(path, position=(0.5, 0.5))["sizes"]
    assert source["crop"] == {"x": 1312, "y": 0, "width": 1215, "height": 2160}


def test_already_small_source_is_carried(tmp_path):
    clip = one(make(tmp_path / "a.mp4", "1280x720"), compare=SIZES)
    assert clip["status"] == "carried" and "smaller than" in clip["reason"]
    assert [row["size"] for row in clip["sizes"]] == ["source"]
    assert clip["sizes"][0]["zoom"] == 0.375


def test_native_portrait_is_carried(tmp_path):
    clip = one(make(tmp_path / "a.mp4", "2160x3840"), compare=SIZES)
    assert clip["status"] == "carried" and "portrait" in clip["reason"]
    [source] = clip["sizes"]
    assert (source["width"], source["height"], source["zoom"]) == (2160, 3840, 2)


def test_rotated_clip_uses_displayed_size(tmp_path):
    path = make(tmp_path / "a.mp4", "3840x2160")
    rewrite_moov(path, lambda moov: set_matrix(moov, ROTATE_90))
    clip = one(path, compare=SIZES)
    assert clip["rotation"] == 90 and clip["status"] == "carried"
    assert (clip["sizes"][0]["width"], clip["sizes"][0]["height"]) == (2160, 3840)


def test_odd_pixel_shape_uses_displayed_size(tmp_path):
    clip = one(make(tmp_path / "a.mp4", "1440x1080", "-vf", "setsar=4/3"), "1080x1080")
    [source] = clip["sizes"]
    assert (source["width"], source["height"]) == (1920, 1080)
    assert source["move"] == {"x": 840, "y": 0}


def test_protected_original_is_carried(tmp_path):
    make(tmp_path / "a.mp4", "3840x2160")
    make(tmp_path / "b.mp4", "3840x2160")
    first, second = reframe(tmp_path, "1080x1920", compare=("1080p",), keep=["a.mp4"])["clips"]
    assert first["status"] == "carried" and "protected" in first["reason"]
    assert len(first["sizes"]) == 1 and len(second["sizes"]) == 2
    with pytest.raises(ValueError, match="nothing.mp4"):
        reframe(tmp_path, "1080x1920", keep=["nothing.mp4"])


def test_ambiguous_and_unreadable_takes_stay_unresolved(tmp_path):
    two = tmp_path / "two.mkv"
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi"]
        + ["-i", "color=size=320x180:rate=30:duration=1", "-map", "0", "-map", "0"]
        + ["-frames:v", "1", "-c:v", "libx264", str(two)]
    )
    (tmp_path / "broken.mp4").write_bytes(b"not a video")
    clips = reframe(tmp_path, "1080x1920")["clips"]
    assert [clip["file"] for clip in clips] == ["broken.mp4", "two.mkv"]
    assert [clip["status"] for clip in clips] == ["unresolved", "unresolved"]
    assert all(clip["reason"] and "sizes" not in clip for clip in clips)


@pytest.mark.parametrize(
    "options",
    [
        {"delivery": "vertical"},
        {"delivery": "0x1920"},
        {"delivery": "1080x1920", "position": (0, 0.5)},
        {"delivery": "1080x1920", "compare": ("480p",)},
    ],
)
def test_bad_requests_are_refused(tmp_path, options):
    with pytest.raises(ValueError):
        reframe(tmp_path, **options)


def test_command_reads_only(tmp_path, monkeypatch, capsys):
    path = make(tmp_path / "a.mp4", "3840x2160")
    before = path.read_bytes()
    argv = ["archivebench", "--json", "reframe", str(path), "--delivery", "1080x1920"]
    monkeypatch.setattr(sys, "argv", [*argv, "--position", "0.5", "0.5", "--compare", "1080p"])
    cli.main()
    found = json.loads(capsys.readouterr().out)
    assert [row["size"] for row in found["clips"][0]["sizes"]] == ["source", "1080p"]
    assert path.read_bytes() == before and list(tmp_path.iterdir()) == [path]


def measured_preset(resolution="original", rate=100):
    settings = {
        "version": 2,
        "type": "archive-settings",
        "encoder": "libx264",
        "quality": 23,
        "pixel_format": "source",
        "resolution": resolution,
        "minimum_saving": 0.1,
        "audio_mode": "copy",
        "drop_audio_tracks": [],
        "audio_kbps_per_channel": 192,
        "subtitles": "copy",
        "attachments": "copy",
        "metadata": "copy",
    }
    preset = make_preset(settings)
    preset["evidence"]["estimates"] = {
        "basis": "measured",
        "video_bytes_per_second": rate,
        "encode_seconds_per_second": 1,
    }
    return preset


def test_bytes_saved_show_only_where_a_preset_measured_the_size(tmp_path):
    # The byte forecast runs the job check, which needs more than one frame.
    path = make(tmp_path / "a.mp4", "3840x2160", "-frames:v", "30")
    clip = one(path, compare=("1440p", "1080p"), presets=[measured_preset("1080p")])
    source, qhd, hd = (row["estimate"] for row in clip["sizes"])
    assert source["output_bytes"] is None and qhd["saved_bytes"] is None
    assert hd["output_bytes"] == 100 and hd["saved_bytes"] == path.stat().st_size - 100
    assert hd["measured_footage"] is False
    unmeasured = measured_preset()
    unmeasured["evidence"]["estimates"] = {"basis": "unknown"}
    [source] = one(path, presets=[unmeasured])["sizes"]
    assert source["estimate"]["output_bytes"] is None
    with pytest.raises(ValueError, match="one preset per picture size"):
        one(path, presets=[measured_preset(), measured_preset(rate=200)])


def test_preview_writes_one_still_per_size_and_never_overwrites(tmp_path):
    path = make(tmp_path / "a%d.mp4", "3840x2160")
    before = path.read_bytes()
    folder = tmp_path / "stills"
    found = reframe(path, "1080x1920", (0.2, 0.5), ("1080p",), preview=folder)
    assert [still["size"] for still in found["stills"]] == ["source", "1080p"]
    for still in found["stills"]:
        header = Path(still["path"]).read_bytes()[:24]
        assert struct.unpack(">II", header[16:24]) == (1080, 1920)
    Path(found["stills"][0]["path"]).unlink()
    Path(found["stills"][1]["path"]).write_bytes(b"mine")
    with pytest.raises(ValueError, match="already exists"):
        reframe(path, "1080x1920", (0.2, 0.5), ("1080p",), preview=folder)
    # A refusal writes nothing at all.
    assert [file.read_bytes() for file in folder.iterdir()] == [b"mine"]
    assert path.read_bytes() == before
    with pytest.raises(ValueError, match="No frame"):
        reframe(path, "1080x1920", preview=tmp_path / "late", at=60)
    with pytest.raises(ValueError, match="one clip"):
        reframe(tmp_path, "1080x1920", preview=folder)
