"""Added-defect comparison on generated clips. The misses and false alarms asserted here
are the ones listed in docs/added-defects.md."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from archivebench.core import digest
from archivebench.defects import compare

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg is required")

SOURCE = "testsrc2=s=320x240:r=25:d=1"
X264 = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "12"]
FFV1 = ["-c:v", "ffv1"]
# A slow 10-bit ramp, and a filter that leaves it 4-code steps, as an 8-bit copy would.
RAMP = "color=c=black:s=640x360:r=25:d=0.4,format=gray10,geq=lum='300+X/8'"
STEPS = ["-vf", "lutyuv=y=bitand(val\\,1020)"]


def ffmpeg(*args: str | Path) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", *map(str, args)], check=True)


def make(path: Path, graph: str = SOURCE, pix: str = "yuv420p", codec: list[str] = FFV1) -> Path:
    ffmpeg("-f", "lavfi", "-i", graph, "-pix_fmt", pix, *codec, path)
    return path


def encode(source: Path, name: str, *args: str) -> Path:
    path = source.with_name(name)
    ffmpeg("-i", source, *(args or X264), path)
    return path


def signals(source: Path, encoded: Path) -> dict[str, Any]:
    result = compare(source, encoded)
    assert result["comparison"] == "compared", result["reason"]
    return result["signals"]


def test_identical_pair_adds_nothing_and_changes_no_file(tmp_path: Path) -> None:
    source = make(tmp_path / "source.mkv")
    copy = Path(shutil.copy(source, tmp_path / "copy.mkv"))
    before = digest(source), sorted(tmp_path.iterdir())

    measured = signals(source, copy)

    for name, signal in measured.items():
        assert signal["status"] == "measured", name
        assert signal["added"] == 0 and signal["worst"] == [], name
    assert measured["blur"]["sampled_every"] == 12
    assert (digest(source), sorted(tmp_path.iterdir())) == before


def test_existing_banding_and_softness_are_not_blamed_on_the_encode(tmp_path: Path) -> None:
    ramp = make(tmp_path / "ramp.mkv", RAMP, "yuv420p10le")
    banded = encode(ramp, "steps.mkv", *STEPS, *FFV1)
    soft = encode(make(tmp_path / "sharp.mkv"), "soft.mkv", "-vf", "gblur=sigma=3", *FFV1)

    for source, name, key in ((banded, "a.mkv", "banding"), (soft, "b.mkv", "blur")):
        signal = signals(source, encode(source, name, *FFV1))[key]
        assert signal["source"] > 1 and signal["added"] == 0


def test_banding_added_to_a_clean_ramp(tmp_path: Path) -> None:
    source = make(tmp_path / "ramp.mkv", RAMP, "yuv420p10le")
    banded = encode(source, "banded.mkv", *STEPS, *FFV1)

    signal = signals(source, banded)["banding"]

    assert signal["added"] > 5 and signal["worst"][0]["added"] > 5


def test_softening_blocking_and_crushed_shadows_are_located(tmp_path: Path) -> None:
    source = make(tmp_path / "source.mkv")
    cases = {
        "blur": encode(source, "soft.mkv", "-vf", "gblur=sigma=1.5", *FFV1),
        "blocking": encode(source, "blocks.mkv", "-c:v", "mpeg4", "-q:v", "31"),
        "dark_level": encode(source, "crush.mkv", "-vf", "lutyuv=y=val-30", *FFV1),
    }
    for name, encoded in cases.items():
        added = signals(source, encoded)[name]["added"]
        assert added < -10 if name == "dark_level" else added > 0.5, name


def test_lost_grain_and_a_one_frame_freeze_show_as_lost_change(tmp_path: Path) -> None:
    grain = make(tmp_path / "grain.mkv", "color=c=gray:s=320x240:r=25:d=1,noise=alls=30:allf=t")
    smooth = encode(grain, "smooth.mkv", "-vf", "hqdn3d=8:6:12:9", *FFV1)
    change = signals(grain, smooth)["frame_change"]
    assert change["source"] > 3 and change["added"] < -2

    source = make(tmp_path / "source.mkv")
    # Frame 10 is replaced by frame 9.
    graph = "split[a][b];[a][b]freezeframes=first=10:last=10:replace=9"
    frozen = encode(source, "frozen.mkv", "-filter_complex", graph, *FFV1)
    worst = signals(source, frozen)["frame_change"]["worst"][0]
    assert (worst["frame"], worst["source_seconds"], worst["encode"]) == (10, 0.4, 0)


@pytest.mark.parametrize("pix", ["yuv420p", "yuv420p10le", "yuvj420p"])
def test_new_black_and_frozen_frames_are_kept_apart_from_a_fade(tmp_path: Path, pix: str) -> None:
    # Frames 0-3 are black in the source itself: a fade from black.
    source = make(tmp_path / "source.mkv", SOURCE + ",fade=in:3:8", pix)
    same = compare(source, encode(source, "same.mkv", *FFV1))["black_and_frozen"]
    assert same["black"]["source_frames"] == same["black"]["encode_frames"] > 1
    assert same["black"]["only_in_encode"] == same["frozen"]["only_in_encode"] == 0

    graph = "split[a][b];[a][b]freezeframes=first=15:last=16:replace=14,"
    graph += "drawbox=t=fill:c=black:enable='eq(n,20)'"
    broken = encode(source, "broken.mkv", "-filter_complex", graph, *FFV1)
    found = compare(source, broken)["black_and_frozen"]
    assert found["black"]["first_only_in_encode"] == [{"frame": 20, "source_seconds": 0.8}]
    assert [m["frame"] for m in found["frozen"]["first_only_in_encode"]] == [15, 16]
    assert found["frozen"]["only_in_encode"] == 2


def test_section_of_a_longer_source(tmp_path: Path) -> None:
    source = make(tmp_path / "source.mkv", "testsrc2=s=320x240:r=25:d=3")
    excerpt = source.with_name("excerpt.mkv")
    ffmpeg("-ss", "1", "-i", source, "-t", "1", *FFV1, excerpt)

    result = compare(source, excerpt, start=1, seconds=1)

    assert result["comparison"] == "compared", result["reason"]
    assert result["frames"] == 25 and result["signals"]["brightness"]["added"] == 0
    # The wrong section has other timing and picture; a wrong length is refused.
    assert "frame count" in compare(source, excerpt, start=1)["reason"]


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        (["-vf", "scale=160:120"], "geometry"),
        (["-vf", "setsar=4/3"], "geometry"),
        (["-vf", "trim=end_frame=20"], "frame count"),
        (["-vf", "setpts=if(gt(N\\,12)\\,PTS+2/25/TB\\,PTS)", "-fps_mode", "vfr"], "timing"),
        (["-color_range", "pc"], "color_range"),
        (["-vf", "setparams=color_trc=bt709"], "color_transfer"),
    ],
)
def test_unequal_pairs_are_not_compared(tmp_path: Path, args: list[str], reason: str) -> None:
    source = make(tmp_path / "source.mkv")

    result = compare(source, encode(source, "other.mkv", *args, *FFV1))

    assert result["comparison"] == "cannot_compare" and reason in result["reason"]
    assert result["signals"] == {}


def test_matching_variable_timing_is_compared(tmp_path: Path) -> None:
    source = make(tmp_path / "source.mkv")
    gaps = "setpts=if(gt(N\\,12)\\,PTS+2/25/TB\\,PTS)"
    variable = encode(source, "vfr.mkv", "-vf", gaps, "-fps_mode", "vfr", *FFV1)

    result = compare(variable, encode(variable, "copy.mkv", "-fps_mode", "vfr", *FFV1))

    assert result["comparison"] == "compared", result["reason"]


def test_hdr_is_unsupported_and_flat_pictures_have_unknown_blur(tmp_path: Path) -> None:
    hdr = encode(make(tmp_path / "a.mkv"), "hdr.mkv", "-vf", "setparams=color_trc=smpte2084", *FFV1)
    assert compare(hdr, hdr)["comparison"] == "unsupported"

    flat = make(tmp_path / "flat.mkv", "color=c=gray:s=160x120:r=25:d=0.4")
    measured = signals(flat, flat)
    assert measured["blur"]["status"] == "unknown" and "added" not in measured["blur"]
    assert measured["banding"]["status"] == "unsupported" and "216" in measured["banding"]["reason"]


def test_command_prints_one_read_only_document(tmp_path: Path) -> None:
    source = make(tmp_path / "source.mkv")
    run = subprocess.run(
        [sys.executable, "-m", "archivebench.cli", "--json", "defects", source, source],
        capture_output=True,
        text=True,
        check=True,
    )

    result = json.loads(run.stdout)

    assert result["comparison"] == "compared" and "Advisory" in result["advisory"]
    assert sorted(tmp_path.iterdir()) == [source]


def test_lost_detail_is_told_from_a_clean_encode_and_a_soft_source(tmp_path: Path) -> None:
    sharp = make(tmp_path / "sharp.mkv")
    soft = encode(sharp, "soft.mkv", "-vf", "gblur=sigma=3", *FFV1)

    def lost(source: Path, name: str, *args: str) -> float:
        signal = signals(source, encode(source, name, *args))["detail"]
        return signal["added"] / signal["source"]

    assert abs(lost(sharp, "clean.mkv")) < 0.03
    assert lost(sharp, "blurred.mkv", "-vf", "gblur=sigma=1", *FFV1) < -0.2
    assert abs(lost(soft, "softclean.mkv")) < 0.03


def test_views_show_the_damaged_place_and_saved_values_say_what_was_measured(
    tmp_path: Path,
) -> None:
    source = make(tmp_path / "a & 'b'.mkv", "testsrc2=s=1280x720:r=25:d=0.4")
    damaged = encode(
        source,
        "e.mkv",
        "-vf",
        "drawbox=x=1100:y=600:w=80:h=60:c=white:t=fill:enable='eq(n,3)'",
        *FFV1,
    )
    folder, saved = tmp_path / "views", tmp_path / "values.json"

    result = compare(source, damaged, views=folder, save=saved)

    page = (folder / "index.html").read_text(encoding="utf-8")
    assert "A person has to look" in page and "a &amp; &#x27;b&#x27;.mkv" in page
    assert str(tmp_path) not in page and "http://www.w3" not in page.split("<main>")[1]
    # The crop follows the damage into the lower right corner.
    moment = page.split("<h2>Frame 3,")[1].split("</section>")[0]
    assert "Crop 640x360 at x=640, y=360." in moment
    picture = (folder / "0-0-source.png").read_bytes()
    assert (int.from_bytes(picture[16:20]), int.from_bytes(picture[20:24])) == (640, 360)
    assert result["views"]["moments_shown"] >= 1
    record = json.loads(saved.read_text(encoding="utf-8"))
    assert record["source"]["sha256"] == digest(source)
    assert record["encode"]["sha256"] == digest(damaged)
    assert record["method"]["ffprobe"].startswith("ffprobe version")

    before = digest(folder / "index.html"), digest(saved)
    with pytest.raises(FileExistsError):
        compare(source, damaged, views=folder)
    for taken in (saved, source):
        with pytest.raises(FileExistsError):
            compare(source, damaged, save=taken)
    assert (digest(folder / "index.html"), digest(saved)) == before


def test_blocking_covers_the_section_and_names_no_moment(tmp_path: Path) -> None:
    source = make(tmp_path / "source.mkv")

    blocking = signals(source, encode(source, "b.mkv", "-c:v", "mpeg4", "-q:v", "31"))["blocking"]

    # FFmpeg's blockdetect adds every frame to the ones before it.
    assert blocking["added"] > 0.5 and blocking["worst"] == []
    assert blocking["frames_measured"] == 25
