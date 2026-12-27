"""One chain on a source and its encode, on generated clips."""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from archivebench.core import digest
from archivebench.looks import STEPS, check

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg is required")

TAGS = "setparams=range=tv:colorspace=bt709:color_trc=bt709:color_primaries=bt709"
# A slow 10-bit ramp, and a filter that leaves it 4-code steps, as an 8-bit copy would.
RAMP = "color=c=black:s=320x240:r=25:d=0.2,format=yuv420p10le,geq=lum='300+X/8':cb=512:cr=512"
STEPPED = "lutyuv=y=bitand(val\\,1020)"
NEAR_BLACK = (
    "color=c=black:s=320x240:r=25:d=0.2,format=yuv420p,geq=lum='16+trunc(X/80)':cb=128:cr=128"
)
SATURATED = "rgbtestsrc=s=320x240:r=25:d=0.2,scale=out_color_matrix=bt709:out_range=tv"


def ffmpeg(*args: str | Path) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", *map(str, args)], check=True)


def make(path: Path, graph: str, pix: str = "yuv420p", tags: str = TAGS) -> Path:
    ffmpeg("-f", "lavfi", "-i", f"{graph},{tags}", "-pix_fmt", pix, "-c:v", "ffv1", path)
    return path


def copy_with(source: Path, name: str, vf: str = "null") -> Path:
    path = source.with_name(name)
    ffmpeg("-i", source, "-vf", vf, "-c:v", "ffv1", path)
    return path


def cube(path: Path, curve: float = 1.0) -> Path:
    size = 17
    rows = [
        " ".join(f"{(i / (size - 1)) ** curve:.6f}" for i in (r, g, b))
        for b in range(size)
        for g in range(size)
        for r in range(size)
    ]
    path.write_text("\n".join([f"LUT_3D_SIZE {size}", *rows]) + "\n", encoding="utf-8")
    return path


def differences(result: dict[str, Any]) -> dict[str, float]:
    assert result["comparison"] == "compared", result["reason"]
    return {name: step["rms_difference"] for name, step in result["steps"].items()}


@pytest.mark.parametrize("graph", [NEAR_BLACK, SATURATED], ids=["near_black", "saturated"])
def test_identical_pair_differs_nowhere_and_changes_no_file(tmp_path: Path, graph: str) -> None:
    source = make(tmp_path / "source.mkv", graph)
    encoded = Path(shutil.copy(source, tmp_path / "copy.mkv"))
    lut = cube(tmp_path / "my look, v2.cube", 0.8)
    before = digest(source), sorted(tmp_path.iterdir())

    result = check(source, encoded, lut=lut, lut_kind="look")

    assert differences(result) == dict.fromkeys(STEPS, 0)
    assert all(step["worst"] == [] for step in result["steps"].values())
    assert result["chain"]["lut"]["sha256"] == digest(lut)
    assert result["colour"]["transfer"] == {"value": "bt709", "from": "file tag"}
    assert (result["source"]["bit_depth"], result["source"]["chroma"]) == (8, "4:2:0")
    assert (digest(source), sorted(tmp_path.iterdir())) == before


def test_ten_bit_steps_survive_and_a_shadow_lift_shows_them_more(tmp_path: Path) -> None:
    source = make(tmp_path / "source.mkv", RAMP, "yuv420p10le")
    encoded = copy_with(source, "stepped.mkv", STEPPED)

    lut = cube(tmp_path / "identity.cube")

    found = differences(check(source, encoded, lut=lut, lut_kind="look"))

    # Under 4 codes of 10-bit: an 8-bit pass anywhere in the chain would read 0.
    assert 0 < found["look"] < 8
    assert found["contrast"] > found["look"] * 1.3
    assert found["exposure"] > found["look"] * 1.8


def test_near_black_loss_grows_under_shadow_lift_with_source_times(tmp_path: Path) -> None:
    source = make(tmp_path / "source.mkv", NEAR_BLACK)
    encoded = copy_with(source, "crushed.mkv", "lutyuv=y=16:enable='eq(n\\,3)'")

    result = check(source, encoded)

    found = differences(result)
    assert found["shadow_lift"] > found["look"] > 0
    assert [w["frame"] for w in result["steps"]["shadow_lift"]["worst"]] == [3]
    assert result["steps"]["shadow_lift"]["worst"][0]["source_seconds"] == pytest.approx(0.12)


def test_untagged_source_asks_and_the_answer_is_recorded(tmp_path: Path) -> None:
    source = make(tmp_path / "source.mkv", NEAR_BLACK, tags="null")
    encoded = copy_with(source, "copy.mkv")

    asked = check(source, encoded, lut=cube(tmp_path / "a.cube"))

    assert asked["comparison"] == "needs_input" and asked["steps"] == {}
    assert len(asked["questions"]) == 3  # transfer, matrix, LUT kind
    assert asked["colour"]["transfer"] == {"value": "unknown", "from": "unknown"}
    told = check(source, encoded, transfer="vlog", matrix="bt709", color_range="tv")
    assert differences(told)["look"] == 0
    assert told["colour"]["transfer"] == {"value": "vlog", "from": "user"}


def test_a_statement_cannot_overrule_a_tag(tmp_path: Path) -> None:
    source = make(tmp_path / "source.mkv", NEAR_BLACK)

    with pytest.raises(ValueError, match="tagged bt709"):
        check(source, source, transfer="vlog")


def test_graded_source_refuses_a_technical_lut_until_told(tmp_path: Path) -> None:
    graded = make(
        tmp_path / "graded.mkv",
        f"{SATURATED},curves=preset=strong_contrast,scale=out_color_matrix=bt709:out_range=tv",
    )
    lut = cube(tmp_path / "vlog_to_709.cube", 0.5)
    asked: dict[str, Any] = {"lut": lut, "lut_kind": "technical", "source_state": "baked-look"}

    refused = check(graded, graded, **asked)

    assert refused["comparison"] == "refused" and refused["steps"] == {}
    allowed = check(graded, graded, **asked, allow_double_transform=True)
    assert differences(allowed)["look"] == 0
    assert allowed["chain"]["double_transform_allowed"]


def test_hdr_is_refused_by_the_shared_rule(tmp_path: Path) -> None:
    source = make(
        tmp_path / "hdr.mkv",
        NEAR_BLACK,
        tags=TAGS.replace("color_trc=bt709", "color_trc=smpte2084"),
    )

    assert check(source, source)["comparison"] == "unsupported"


def test_a_shorter_encode_cannot_be_compared(tmp_path: Path) -> None:
    source = make(tmp_path / "source.mkv", NEAR_BLACK)
    short = source.with_name("short.mkv")
    ffmpeg("-i", source, "-frames:v", "3", "-c:v", "ffv1", short)

    result = check(source, short)

    assert result["comparison"] == "cannot_compare"
    assert result["reason"].startswith("frame count differs")


def test_views_hold_every_aid_under_the_same_chain(tmp_path: Path) -> None:
    source = make(tmp_path / "source.mkv", NEAR_BLACK)
    encoded = copy_with(source, "crushed.mkv", "lutyuv=y=16:enable='eq(n\\,3)'")
    lut = cube(tmp_path / "look.cube", 0.8)
    folder, saved = tmp_path / "views", tmp_path / "values.json"

    result = check(source, encoded, lut=lut, lut_kind="look", views=folder, save=saved)

    # One row per step that differs: saturation changes nothing on a grey picture.
    assert result["views"]["moments_shown"] == len(STEPS) - 1
    page = (folder / "index.html").read_text(encoding="utf-8")
    for word in ("A person has to look", "false colour", "detail", "histogram", digest(lut)):
        assert word in page
    assert page.count("not a") >= 4 and "shadow_lift: frame 3" in page
    # 4 moments, 4 views, 2 sides.
    assert len(list(folder.glob("*.png"))) == 32
    record = json.loads(saved.read_text(encoding="utf-8"))
    assert record["chain"]["lut"]["sha256"] == digest(lut)
    assert record["source"]["sha256"] == digest(source)
    assert record["views"]["filters"]["picture"] == "null"
