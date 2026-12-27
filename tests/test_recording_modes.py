"""Every camera case here is constructed. The Lumix note copies the shape of a real one."""

import copy
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from archivebench import cli, recording_modes
from archivebench.core import fingerprint, run
from archivebench.recording_modes import catalog, identify, observe, read_gop

NOTE = Path(__file__).parents[1] / "docs/research/2026-12-26-lumix-recording-modes.md"
LONG = {"kind": "long", "reason": "constructed"}
INTRA = {"kind": "all-intra", "reason": "constructed"}
UHD_422 = ("h264", 3840, 2160, "30000/1001", "yuv422p10le")


def facts(codec, width, height, rate, pixel=None, *, gop=None, audio=None, tags=None, **video):
    """Constructed ffprobe output, passed through the same reader as a real probe."""
    stream = {
        "codec_type": "video",
        "codec_name": codec,
        "width": width,
        "height": height,
        "avg_frame_rate": rate,
        "r_frame_rate": rate,
        **({"pix_fmt": pixel} if pixel else {}),
        **video,
    }
    streams = [stream] + ([{"codec_type": "audio", "codec_name": audio}] if audio else [])
    return observe({"streams": streams, "format": {"tags": tags or {}}}, gop)


def modes(observed, camera=None, **stated):
    found = identify(observed, {"camera": camera, **stated})["possible_modes"]
    return found["result"], [row["id"] for row in found["candidates"]]


def test_case_1_bitrate_never_decides_and_gop_does():
    clip = facts(*UHD_422, bit_rate="230000000")
    assert modes(clip, "S5M2X") == ("ambiguous", ["B2", "B4"])
    assert modes(facts(*UHD_422, gop=LONG), "S5M2X") == ("match", ["B2"])
    assert modes(facts(*UHD_422, gop=INTRA), "S5M2X") == ("match", ["B4"])
    found = identify(clip, {"camera": "S5M2X"})["possible_modes"]
    assert all("GOP was not measured" in row["unchecked"] for row in found["candidates"])
    without = facts(*UHD_422)
    assert identify(without, {"camera": "S5M2X"})["possible_modes"] == found


def test_case_2_rates_compare_as_fractions():
    clip = ("hevc", 3840, 2160)
    assert modes(facts(*clip, "24/1", "yuv420p10le", gop=LONG), "S5M2") == ("match", ["C1"])
    assert modes(facts(*clip, "24000/1001", "yuv420p10le"), "S5M2") == ("ambiguous", ["A3", "B7"])
    assert modes(facts(*clip, "48000/2002", "yuv420p10le"), "S5M2") == ("ambiguous", ["A3", "B7"])
    assert modes(facts(*clip, "23976/1000", "yuv420p10le"), "S5M2") == ("unknown", [])
    ruled_out = identify(facts(*clip, "24/1", "yuv420p10le"), {"camera": "S5M2"})
    reasons = {row["id"]: row["against"] for row in ruled_out["possible_modes"]["ruled_out"]}
    assert reasons["B7"] == ["rate: file 24/1, manual 24000/1001"]


def test_case_3_two_all_intra_bitrates_stay_ambiguous():
    clip = facts("h264", 3840, 2160, "60000/1001", "yuv422p10le", gop=INTRA, bit_rate="690000000")
    assert modes(clip, "S5M2X") == ("ambiguous", ["B10", "B11"])


@pytest.mark.parametrize("transfer", [{}, {"color_transfer": "bt709"}, {"color_transfer": "log"}])
def test_cases_4_and_5_no_tag_proves_nothing_about_log(transfer):
    # 5a (V-Log) and 5b (a baked LUT) are the same facts, so one case covers both.
    result = identify(facts(*UHD_422, gop=LONG, **transfer), {"camera": "S5M2"})
    assert result["possible_modes"]["result"] == "match"
    assert result["possible_modes"]["candidates"][0]["id"] == "B2"
    assert (result["log_profile"]["name"], result["log_profile"]["source"]) == (None, "unknown")


def test_case_6_firmware():
    clip = facts("hevc", 3840, 2560, "30000/1001", "yuv420p10le")
    assert modes(clip, "S5M2", firmware="3.1") == ("conflict", ["E1"])
    assert modes(clip, "S5M2", firmware="3.2") == ("match", ["E1"])
    assert modes(clip, "S5M2", firmware="Ver. 3.10") == ("match", ["E1"])
    assert modes(clip, "S5M2X", firmware="2.2") == ("match", ["E1"])
    row = identify(clip, {"camera": "S5M2"})["possible_modes"]["candidates"][0]
    assert any("3.2 or later" in reason for reason in row["unchecked"])
    with pytest.raises(ValueError, match="firmware"):
        modes(clip, "S5M2", firmware="newest")


def test_case_7_external_recorder():
    clip = facts("prores_raw", 5888, 3312, "24000/1001", color_transfer="linear")
    assert modes(clip, "S5M2X", recorder="card") == ("conflict", ["R1"])
    # The manual does not say what the recorder writes, so this never becomes a match.
    assert modes(clip, "S5M2X", recorder="external") == ("unknown", ["R1"])
    internal = facts("hevc", 5888, 3312, "24000/1001", "yuv420p10le", gop=LONG)
    assert modes(internal, "S5M2") == ("unknown", ["R1"])
    prores = facts("prores", 4096, 2160, "24000/1001", "yuv422p10le", profile="HQ")
    assert modes(prores, "S5M2X") == ("match", ["D1"])
    assert modes(prores, "S5M2X", recorder="external") == ("unknown", [])


@pytest.mark.parametrize("camera", ["Other make, model X", "DC-GH6", None])
def test_case_8_a_camera_outside_the_catalog_is_unknown(camera):
    assert modes(facts(*UHD_422, gop=LONG), camera) == ("unknown", [])


def test_case_9_original_audio_can_separate_containers():
    clip = ("h264", 3840, 2160, "30000/1001", "yuv420p")
    assert modes(facts(*clip, gop=LONG), "GH7") == ("ambiguous", ["A2", "B5"])
    assert modes(facts(*clip, gop=LONG, audio="pcm_s24le"), "GH7") == ("match", ["B5"])
    assert modes(facts(*clip, gop=LONG, audio="aac"), "GH7") == ("match", ["A2"])
    assert modes(facts(*clip, gop=LONG, audio="opus"), "GH7") == ("ambiguous", ["A2", "B5"])


def test_case_10_proxy_or_original():
    clip = ("hevc", 1920, 1080, "30000/1001", "yuv420p10le")
    bitrate = {"bit_rate": "14000000"}
    assert modes(facts(*clip, **bitrate), "S5M2X") == ("ambiguous", ["B12", "P1"])
    assert modes(facts(*clip, audio="pcm_s16le"), "S5M2X") == ("match", ["P1"])


def test_converted_audio_cannot_rule_out_the_only_candidate():
    assert modes(facts(*UHD_422, gop=LONG, audio="aac"), "S5M2") == ("match", ["B2"])


def test_measured_gop_can_contradict_the_only_candidate():
    assert modes(facts(*UHD_422, gop=INTRA), "S5M2") == ("conflict", ["B2"])


@pytest.mark.parametrize("missing", ["codec_name", "width", "avg_frame_rate", "pix_fmt"])
def test_a_missing_stream_fact_is_never_filled_in(missing):
    observed = facts(*UHD_422, gop=LONG)
    observed[missing] = None
    if missing == "avg_frame_rate":
        observed["r_frame_rate"] = None
    result, candidates = modes(observed, "S5M2")
    assert result == "unknown" and "B2" in candidates


def test_interlaced_and_variable_rate_files_fit_no_entry():
    assert modes(facts(*UHD_422, field_order="tt"), "S5M2") == ("unknown", [])
    assert modes(facts(*UHD_422, r_frame_rate="60000/1001"), "S5M2") == ("unknown", [])


def test_the_picture_size_excludes_the_container_crop():
    side = [{"side_data_type": "Frame Cropping", "crop_bottom": 8}]
    clip = facts("h264", 3840, 2168, *UHD_422[3:], gop=LONG, side_data_list=side)
    assert modes(clip, "S5M2") == ("match", ["B2"])


def test_what_the_user_says_stays_marked_and_never_changes_the_facts():
    clip = facts("h264", 3840, 2160, "60000/1001", "yuv422p10le", gop=INTRA)
    plain = identify(clip, {"camera": "S5M2X"})
    said = {"camera": "S5M2X", "mode": "4K/60p/422/10-I(H)", "log_profile": "V-Log"}
    result = identify(clip, said)
    assert result["observed"] == plain["observed"]
    assert result["possible_modes"] == plain["possible_modes"]  # Still ambiguous.
    assert result["user_states"]["mode"] == "4K/60p/422/10-I(H)"
    assert result["user_states"]["disagreements"] == []
    assert result["log_profile"]["name"] == "V-Log"
    assert result["log_profile"]["source"] == "user"

    wrong = identify(facts(*UHD_422, gop=LONG), {"camera": "S5M2", "mode": "C1"})
    assert wrong["possible_modes"]["result"] == "conflict"
    assert [row["id"] for row in wrong["possible_modes"]["candidates"]] == ["B2"]
    assert wrong["user_states"]["mode"] == "C1" and wrong["user_states"]["disagreements"]


def test_a_vlog_tag_is_proof_and_a_different_statement_is_a_disagreement():
    clip = facts("prores_raw", 4096, 2160, "24000/1001", color_transfer="vlog")
    result = identify(clip, {"camera": "GH7"})
    assert (result["log_profile"]["name"], result["log_profile"]["source"]) == ("V-Log", "file tag")
    assert identify(clip, {"log_profile": "v-log"})["user_states"]["disagreements"] == []
    said = identify(clip, {"camera": "GH7", "log_profile": "ARRI LogC3"})
    assert said["log_profile"]["source"] == "file tag"
    assert said["user_states"]["log_profile"] == "ARRI LogC3"
    assert said["user_states"]["disagreements"]


def lumix_note(codec="H264_422_LongGOP", mbps=150, gamma="V-Log", model="DC-S5M2X"):
    """The parts of the camera's note that matter here, with details that must not leak."""
    return {
        "com.panasonic.Semi-Pro.metadata.xml": f"""<?xml version="1.0"?><ClipMain><Video>
        <Codec BitRate="{mbps}">{codec}</Codec></Video><Device>
        <Manufacturer>Panasonic</Manufacturer><ModelName>{model}</ModelName>
        <SerialNo.>SECRET</SerialNo.></Device><Location>SECRET</Location>
        <CaptureGamma>{gamma}</CaptureGamma><CaptureGamut>V-Gamut</CaptureGamut></ClipMain>"""
    }


def test_the_cameras_own_note_names_the_camera_mode_and_log_profile():
    clip = facts(*UHD_422, color_transfer="bt709", audio="pcm_s24be", tags=lumix_note())
    result = identify(clip)
    assert modes(clip) == ("match", ["B2"])  # Its nominal bitrate settles B2 against B4.
    assert (result["log_profile"]["name"], result["log_profile"]["source"]) == (
        "V-Log",
        "camera note",
    )
    assert "not ruled out" in result["log_profile"]["reason"]
    assert "SECRET" not in json.dumps(result)
    assert modes(facts(*UHD_422, tags=lumix_note("H264_422_Intra", 400))) == ("match", ["B4"])
    assert modes(clip, "GH7") == ("conflict", ["B2"])
    assert identify(clip, {"log_profile": "vlog"})["user_states"]["disagreements"] == []
    assert identify(clip, {"log_profile": "ARRI LogC3"})["user_states"]["disagreements"]
    assert identify(clip, {"camera": "S5M2X", "mode": "B4"})["user_states"]["disagreements"]


@pytest.mark.parametrize("size", [(4096, 2160), (1920, 1080)])
def test_the_modes_found_in_real_projects_are_listed(size):
    c4k = size[0] == 4096
    clip = facts("h264", *size, *UHD_422[3:], tags=lumix_note(mbps=150 if c4k else 100))
    assert modes(clip) == ("match", ["B18" if c4k else "B19"])
    if not c4k:
        intra = facts("h264", *size, *UHD_422[3:], tags=lumix_note("H264_422_Intra", 200))
        assert modes(intra) == ("match", ["B20"])


@pytest.mark.parametrize(
    "text", ["", "not xml", "<ModelName></ModelName>", f"<ModelName>{'x' * 99}</ModelName>"]
)
def test_an_unusable_camera_note_supplies_nothing(text):
    clip = facts(*UHD_422, tags={"com.panasonic.Semi-Pro.metadata.xml": text})
    assert clip["camera_note"] is None and modes(clip) == ("unknown", [])


def test_a_model_tag_names_the_camera_and_can_contradict_the_stated_one():
    tags = {"com.apple.quicktime.model": "DC-GH7"}
    clip = facts(*UHD_422, gop=LONG, tags=tags)
    assert modes(clip, "S5M2") == ("conflict", ["B2"])
    assert modes(clip, "GH7") == modes(clip) == ("match", ["B2"])


def test_a_catalog_change_leaves_an_old_result_alone():
    clip, first = facts(*UHD_422, gop=LONG), catalog()
    old = identify(clip, {"camera": "S5M2"}, first)
    before = json.dumps(old)
    assert old["possible_modes"]["catalog"]["revision"] == first["revision"]
    assert old["possible_modes"]["catalog"]["sha256"] == fingerprint(first)

    changed = copy.deepcopy(first)
    changed["revision"] = "later"
    for table in (first, changed):
        for entry in table["modes"]:
            entry.update(label="renamed", status="checked", page=1)
        table["cameras"]["DC-S5M2"]["document"] = "replaced"
        table["limits"].clear()
    new = identify(clip, {"camera": "S5M2"}, changed)
    assert json.dumps(old) == before
    assert new["possible_modes"]["catalog"] != old["possible_modes"]["catalog"]
    assert new["possible_modes"]["candidates"][0]["label"] == "renamed"


def test_catalog_revision_changes_with_its_content():
    # Changing the catalog must also change `revision`; then update both values here.
    assert (catalog()["revision"], fingerprint(catalog())[:16]) == (
        "2026-12-27.2",
        "85637f0b32a55e85",
    )


def test_catalog_agrees_with_the_research_note():
    documents = {"DC-S5M2": "S2", "DC-S5M2X": "SX", "DC-GH7": "G7"}
    text = NOTE.read_text(encoding="utf-8")
    rows = {}
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) == 13 and re.fullmatch(r"[A-EPR]\d+", cells[0]):
            rows[cells[0]] = cells
    seen = {}
    for entry in catalog()["modes"]:
        _, pages, name, container, codec, size, rate, system, bits, chroma, mbps, gop, _ = rows[
            entry["id"]
        ]
        manual = catalog()["cameras"][entry["camera"]]
        key = documents[entry["camera"]]
        assert f"{key} {entry['page']}" in pages
        assert f"| {manual['document']} |" in text and manual["sha256"] in text
        assert f"{entry['width']}x{entry['height']}" == size
        assert entry["id"] == "P1" or entry["label"] == name.split("`")[1]
        assert entry["id"] == "P1" or entry["rate"] == rate.split(", ")[1]
        assert (entry["system_hz"] or "not stated") in system
        assert str(entry["bits"] or "not stated") == bits
        assert (entry["chroma"] or "not stated") == chroma
        assert {"long": "Long", "all-intra": "All-I", None: "not stated"}[entry["gop"]] == gop
        printed: dict[str | None, str] = {
            "hevc": "HEVC",
            "h264": "AVC",
            "prores": "Apple ProRes 422",
        }
        printed |= {"prores_raw": "Apple ProRes RAW", None: "RAW signal"}
        assert codec.startswith(printed[entry["codec"]])
        assert {"HQ": True, "Standard": False}.get(entry["profile"]) in (None, "HQ" in codec)
        assert entry["container"] in (None, container.rstrip("²"))
        assert entry["nominal_mbps"] in (None, 1100) or str(entry["nominal_mbps"]) == mbps
        assert entry["status"] in (
            "from the manual, not checked against a real file",
            "from the manual, agrees with original camera files; their firmware is not recorded",
        )
        seen.setdefault(entry["id"], []).append(key)
    assert {key: sorted(set(re.findall("S2|SX|G7", row[1]))) for key, row in rows.items()} == {
        key: sorted(value) for key, value in seen.items()
    }
    assert sum(entry["id"][0] in "ABCDE" for entry in catalog()["modes"]) == 73


def clip(path, *codec, seconds="3"):
    source = ["-f", "lavfi", "-i", "testsrc2=size=64x36:rate=30000/1001", "-t", seconds]
    run(["ffmpeg", "-v", "error", "-nostdin", "-y", *source, *codec, str(path)])
    return path


def test_gop_is_read_from_frames_of_a_bounded_window(tmp_path, monkeypatch):
    long = clip(tmp_path / "long.mov", "-c:v", "libx264", "-g", "15")
    intra = clip(tmp_path / "intra.mov", "-c:v", "libx264", "-g", "1")
    short = clip(tmp_path / "short.mov", "-c:v", "libx264", "-g", "1", seconds="1")
    assert read_gop(long, 0, "30000/1001", 3)["kind"] == "long"
    assert read_gop(intra, 0, "30000/1001", 3)["kind"] == "all-intra"
    assert read_gop(short, 0, "30000/1001", 3)["kind"] == "unclear"
    for seconds in (0, 2.9, 11, float("nan")):
        with pytest.raises(ValueError, match="3 to 10"):
            read_gop(long, 0, "30000/1001", seconds)

    def slow(args, timeout):
        raise subprocess.TimeoutExpired(args, timeout)

    monkeypatch.setattr(recording_modes, "run", slow)
    assert read_gop(long, 0, "30000/1001", 3)["kind"] == "not measured"


def test_intra_pictures_that_are_not_keyframes_stay_unclear(monkeypatch):
    frames = [{"pict_type": "I", "key_frame": int(i % 30 == 0)} for i in range(90)]
    monkeypatch.setattr(recording_modes, "run", lambda *_: json.dumps({"frames": frames}))
    gop = read_gop(Path("clip.mov"), 0, "30/1", 3)
    assert gop["kind"] == "unclear"
    assert modes(facts(*UHD_422, gop=gop), "S5M2X") == ("ambiguous", ["B2", "B4"])


def test_scan_identify_prints_one_document(tmp_path, monkeypatch, capsys):
    path = clip(tmp_path / "clip.mov", "-c:v", "libx264", "-g", "15")

    def scan(*args):
        monkeypatch.setattr(sys, "argv", ["archivebench", "--json", "scan", *args])
        cli.main()
        return json.loads(capsys.readouterr().out)

    value = scan(str(path), "--identify", "--camera", "S5M2")
    assert value["file"] == str(path)
    assert value["observed"]["gop"]["kind"] == "not measured"
    assert value["possible_modes"]["result"] == "unknown"
    value = scan(str(path), "--identify", "--gop-seconds", "3")
    assert value["observed"]["gop"]["kind"] == "long"
    for wrong in (
        [str(tmp_path), "--identify"],
        [str(path), "--camera", "S5M2"],
        [str(path), "--identify", "--limit", "3"],
    ):
        with pytest.raises(SystemExit):
            scan(*wrong)
        assert json.loads(capsys.readouterr().err.splitlines()[-1])["reason"] == "invalid_input"
