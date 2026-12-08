"""Vertical clips and camera data streams archive with verification, never silently lost."""

import json
import struct
import subprocess
from pathlib import Path

import pytest

from archivebench import camera_boxes
from archivebench.archive import archive, verify_archive
from archivebench.core import crop, primary, probe, rotation, run, save
from archivebench.mux import stream_gaps, validate_mux

SETTINGS = {
    "version": 2,
    "type": "archive-settings",
    "encoder": "libx264",
    "quality": 30,
    "pixel_format": "yuv420p",
    "minimum_saving": 0.1,
    "container": "mov",
    "audio_mode": "copy",
    "drop_audio_tracks": [],
    "data_mode": "preserve",
    "timecode_mode": "preserve",
}
RTMD_ENTRY = struct.pack(">I4s6xH", 16, b"rtmd", 1)
SONY_HANDLER = b"\0" * 8 + b"meta" + b"\0" * 12 + b"Timed Metadata Media Handler\0"


def box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", len(payload) + 8, kind) + payload


# tkhd display matrices (16.16 fixed point); FFmpeg reports ROTATE_90 as rotation 90.
ROTATE_90 = struct.pack(">9i", 0, -0x10000, 0, 0x10000, 0, 0, 0, 0, 0x40000000)
IDENTITY = struct.pack(">9i", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)


def set_matrix(moov: list, matrix: bytes) -> None:
    """Write the video track's display matrix directly; FFmpeg 8 ignores -display_rotation
    on generated input, so tests must not depend on it."""
    for trak in moov[1]:
        if trak[0] == b"trak" and camera_boxes._handler(trak) == b"vide":
            tkhd = camera_boxes._child(trak, b"tkhd")
            assert tkhd
            start = 40 if tkhd[1][0] == 0 else 52
            tkhd[1] = tkhd[1][:start] + matrix + tkhd[1][start + 36 :]


def rewrite_moov(path: Path, change) -> None:
    kind, offset, _ = camera_boxes._top_level(path)[-1]
    assert kind == b"moov"
    data = path.read_bytes()
    moov = camera_boxes._parse(data[offset:])[0]
    change(moov)
    path.write_bytes(data[:offset] + camera_boxes._serialize([moov]))


def camera_clip(path: Path, payload: Path) -> None:
    """A vertical clip with a Sony-style rtmd track and NonRealTimeMeta XML box."""
    # FFmpeg reads Sony timecode from rtmd samples; zeros decode to 00:00:00:00, like -timecode.
    payload.write_bytes(bytes(4096))
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi"]
        + ["-i", "testsrc2=size=320x180:rate=30"]
        + ["-f", "data", "-raw_packet_size", "100", "-i", str(payload), "-t", "1"]
        + ["-map", "0:v", "-map", "1:0", "-c:v", "libx264", "-crf", "0", "-pix_fmt", "yuv420p"]
        + ["-c:d", "copy", "-tag:d", "rtmd", "-bsf:d", "setts=ts=N*3:time_base=1/90"]
        + ["-timecode", "00:00:00:00", str(path)]
    )
    # Give FFmpeg's generic data track the description a Sony camera writes.
    kind, offset, _ = camera_boxes._top_level(path)[-1]
    assert kind == b"moov"
    data = path.read_bytes()
    moov = camera_boxes._parse(data[offset:])[0]
    set_matrix(moov, ROTATE_90)
    [trak] = camera_boxes._data_tracks(moov)
    mdia = camera_boxes._child(trak, b"mdia")
    stsd = camera_boxes._path(trak, b"mdia", b"minf", b"stbl", b"stsd")
    assert mdia and stsd
    mdia[1] = [[b"hdlr", SONY_HANDLER] if b[0] == b"hdlr" else b for b in mdia[1]]
    stsd[1] = struct.pack(">II", 0, 1) + RTMD_ENTRY
    xml = b'<?xml version="1.0"?><NonRealTimeMeta lastUpdate="2024-07-10"/>'
    meta = box(
        b"meta",
        b"\0" * 4 + box(b"hdlr", b"\0" * 8 + b"nrtm" + b"\0" * 13) + box(b"xml ", b"\0" * 4 + xml),
    )
    path.write_bytes(data[:offset] + camera_boxes._serialize([moov]) + meta)


def data_hash(path: Path) -> str:
    return run(
        ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", "0:d:0", "-c", "copy"]
        + ["-f", "streamhash", "-hash", "sha256", "-"]
    ).splitlines()[-1]


def test_vertical_camera_clip_keeps_orientation_and_camera_data(tmp_path):
    source_root, output_root = tmp_path / "card", tmp_path / "archive"
    source_root.mkdir()
    source = source_root / "C0001.MOV"
    camera_clip(source, tmp_path / "rtmd.bin")
    assert camera_boxes.describe(source)["data_tracks"][0]["handler"] == "meta"
    settings = tmp_path / "settings.json"
    save(settings, SETTINGS)
    archive(source_root, output_root, settings, True)
    [record] = json.loads((output_root / "archive-manifest.json").read_text())["records"]
    assert record["status"] == "verified", record
    output = Path(record["output"])
    video = primary(probe(output))
    assert (video["width"], video["height"], rotation(video)) == (320, 180, 90)
    assert camera_boxes.describe(output) == camera_boxes.describe(source)
    assert data_hash(output) == data_hash(source)
    tags = {s.get("codec_tag_string") for s in probe(output)["streams"]}
    assert {"rtmd", "tmcd"} <= tags


def test_verification_rejects_lost_rotation_and_camera_data(tmp_path):
    source = tmp_path / "C0001.MOV"
    camera_clip(source, tmp_path / "rtmd.bin")
    flat = tmp_path / "flat.mov"
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-noautorotate", "-i", str(source)]
        + ["-map", "0:v", "-c:v", "libx264", "-pix_fmt", "yuv420p"]
        + ["-timecode", "00:00:00:00", str(flat)]
    )
    rewrite_moov(flat, lambda moov: set_matrix(moov, IDENTITY))
    settings = {**SETTINGS, "data_mode": "drop"}
    with pytest.raises(ValueError, match="rotation mismatch"):
        verify_archive(flat, source, settings, "ffmpeg", "ffprobe")
    # A copied data track whose description was not restored must fail verification.
    raw = tmp_path / "raw.mov"
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-noautorotate", "-i", str(source)]
        + ["-map", "0:v", "-map", "0:1", "-c:v", "libx264", "-pix_fmt", "yuv420p"]
        + ["-c:d", "copy", "-timecode", "00:00:00:00", str(raw)]
    )
    rewrite_moov(raw, lambda moov: set_matrix(moov, ROTATE_90))
    with pytest.raises(ValueError, match="camera data descriptions differ"):
        verify_archive(raw, source, SETTINGS, "ffmpeg", "ffprobe")


def test_restore_puts_back_a_dropped_display_matrix(tmp_path):
    # FFmpeg 8 writes an identity matrix with -noautorotate; restore copies the source's.
    source = tmp_path / "C0001.MOV"
    camera_clip(source, tmp_path / "rtmd.bin")
    flat = tmp_path / "flat.mov"
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-noautorotate", "-i", str(source)]
        + ["-map", "0:v", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(flat)]
    )
    rewrite_moov(flat, lambda moov: set_matrix(moov, IDENTITY))
    assert rotation(primary(probe(flat))) == 0
    camera_boxes.restore(source, flat, camera_data=False)
    assert rotation(primary(probe(flat))) == 90


def test_camera_data_policy_reasons_are_specific():
    info = {
        "format": {"tags": {}},
        "streams": [
            {"index": 0, "codec_type": "video"},
            {"index": 1, "codec_type": "data", "codec_tag_string": "rtmd"},
        ],
    }
    assert stream_gaps(info, {"data_mode": "reject"}) == [
        "Data stream 1 (rtmd) needs a data policy: preserve (MOV) or drop"
    ]
    assert stream_gaps(info, {"data_mode": "preserve", "container": "mov"}) == []
    with pytest.raises(ValueError, match="requires MOV output"):
        validate_mux({"data_mode": "preserve", "container": "mp4"})
    art = {"index": 2, "codec_type": "video", "disposition": {"attached_pic": 1}}
    assert "Cover art" in stream_gaps({**info, "streams": [art]}, {"data_mode": "preserve"})[0]


def test_restore_refuses_offsets_into_the_original(tmp_path):
    source, output = tmp_path / "s.mov", tmp_path / "o.mov"
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "testsrc2=size=64x36"]
        + ["-t", "0.2", "-c:v", "libx264", str(source)]
    )
    output.write_bytes(source.read_bytes())
    iloc = box(b"iloc", bytes([0, 0, 0, 0, 0x44, 0x00]) + struct.pack(">H", 0))
    with source.open("ab") as stream:
        stream.write(box(b"meta", b"\0" * 4 + iloc))
    with pytest.raises(ValueError, match="points into the original file"):
        camera_boxes.restore(source, output)
    assert subprocess.run(["ffprobe", "-v", "error", str(output)]).returncode == 0


def cropped_clip(path: Path) -> None:
    """A clip with a container crop box (clap), like Lumix proxies: 320 stored, 270 shown."""
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi"]
        + ["-i", "testsrc2=size=320x180:rate=30", "-t", "1", "-c:v", "libx264", "-crf", "0"]
        + ["-pix_fmt", "yuv420p", str(path)]
    )
    kind, offset, _ = camera_boxes._top_level(path)[-1]
    assert kind == b"moov"
    data = path.read_bytes()
    moov = camera_boxes._parse(data[offset:])[0]
    found = camera_boxes._video_entry(moov)
    assert found
    stsd, children = found
    entry = camera_boxes._parse(stsd[1][8:], set())[0]
    clap = box(b"clap", struct.pack(">8I", 270, 1, 180, 1, 0, 1, 0, 1))
    entry[1] = entry[1][:78] + camera_boxes._serialize(children) + clap
    stsd[1] = stsd[1][:8] + camera_boxes._serialize([entry])
    path.write_bytes(data[:offset] + camera_boxes._serialize([moov]))


@pytest.mark.parametrize("container", ["mov", "mkv"])
def test_container_crop_keeps_stored_frame_and_crop_box(tmp_path, container):
    source_root, output_root = tmp_path / "card", tmp_path / "archive"
    source_root.mkdir()
    source = source_root / "P0001.MOV"
    cropped_clip(source)
    assert crop(primary(probe(source))) == (0, 0, 25, 25)
    settings = tmp_path / "settings.json"
    # MKV cannot store MOV timecode tracks or crop boxes.
    save(
        settings, {**SETTINGS, "container": container, "data_mode": "drop", "timecode_mode": "drop"}
    )
    if container == "mkv":
        with pytest.raises(ValueError, match="crop box differs"):
            archive(source_root, output_root, settings, True)
        return
    archive(source_root, output_root, settings, True)
    [record] = json.loads((output_root / "archive-manifest.json").read_text())["records"]
    assert record["status"] == "verified", record
    video = primary(probe(Path(record["output"])))
    assert (video["width"], video["height"], crop(video)) == (320, 180, (0, 0, 25, 25))
