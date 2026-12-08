"""Boxes FFmpeg's MOV muxer cannot write (camera data, crop), restored after muxing.

FFmpeg copies a camera data stream's samples (e.g. Sony rtmd lens/gyro metadata) but writes
its track with an empty sample description and a generic handler, so camera tools no longer
recognise it, and it never copies a file-level `meta` box (Sony NonRealTimeMeta XML). Archive
outputs keep `moov` at the end of the file (no +faststart), so `moov` can be rewritten and
boxes appended without moving media data or changing chunk offsets.
"""

import hashlib
import struct
from pathlib import Path
from typing import Any

# Tracks FFmpeg writes correctly itself; any other handler is a camera data track.
MEDIA_HANDLERS = {b"vide", b"soun", b"tmcd", b"sbtl", b"subt", b"text", b"clcp", b"hint"}
CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"dinf", b"edts"}

Box = list[Any]  # [type: bytes, payload: bytes | list[Box]]


def _parse(data: bytes, containers: set[bytes] = CONTAINERS) -> list[Box]:
    boxes, pos = [], 0
    while pos + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[pos : pos + 8])
        header = 8
        if size == 1:
            size, header = struct.unpack(">Q", data[pos + 8 : pos + 16])[0], 16
        elif size == 0:
            size = len(data) - pos
        if size < header or pos + size > len(data):
            raise ValueError(f"Malformed MP4 box {kind!r}")
        body = data[pos + header : pos + size]
        boxes.append([kind, _parse(body, containers) if kind in containers else body])
        pos += size
    return boxes


def _serialize(boxes: list[Box]) -> bytes:
    out = b""
    for kind, payload in boxes:
        body = _serialize(payload) if isinstance(payload, list) else payload
        if len(body) + 8 > 0xFFFFFFFF:
            out += struct.pack(">I4sQ", 1, kind, len(body) + 16) + body
        else:
            out += struct.pack(">I4s", len(body) + 8, kind) + body
    return out


def _top_level(path: Path) -> list[tuple[bytes, int, int]]:
    """(type, offset, size) of each top-level box, reading headers only."""
    boxes, size = [], path.stat().st_size
    with path.open("rb") as stream:
        pos = 0
        while pos + 8 <= size:
            stream.seek(pos)
            length, kind = struct.unpack(">I4s", stream.read(8))
            if length == 1:
                length = struct.unpack(">Q", stream.read(8))[0]
            elif length == 0:
                length = size - pos
            if length < 8:
                raise ValueError(f"Malformed top-level MP4 box {kind!r}")
            boxes.append((kind, pos, length))
            pos += length
    return boxes


def _read(path: Path, kind: bytes) -> bytes | None:
    for found, offset, length in _top_level(path):
        if found == kind:
            with path.open("rb") as stream:
                stream.seek(offset)
                return stream.read(length)
    return None


def _child(box: Box, kind: bytes) -> Box | None:
    return next((child for child in box[1] if child[0] == kind), None)


def _path(box: Box, *kinds: bytes) -> Box | None:
    for kind in kinds:
        found = _child(box, kind)
        if found is None:
            return None
        box = found
    return box


def _handler(trak: Box) -> bytes:
    hdlr = _path(trak, b"mdia", b"hdlr")
    return hdlr[1][8:12] if hdlr else b""


def _data_tracks(moov: Box) -> list[Box]:
    return [b for b in moov[1] if b[0] == b"trak" and _handler(b) not in MEDIA_HANDLERS]


def _track_id(trak: Box) -> int:
    tkhd = _child(trak, b"tkhd")
    if tkhd is None:
        raise ValueError("Track without a header")
    return struct.unpack(">I", tkhd[1][12:16] if tkhd[1][0] == 0 else tkhd[1][20:24])[0]


def _iloc_self_contained(meta: bytes) -> bool:
    """True when every item lives inside the box (construction method 1, idat)."""
    iloc = next((p for k, p in _parse(meta[12:], set()) if k == b"iloc"), None)
    if iloc is None:
        return True
    version = iloc[0]
    if version == 0:
        return False  # version 0 always addresses file offsets
    count_size = 2 if version == 1 else 4
    sizes = iloc[4], iloc[5]
    offset_size, length_size = sizes[0] >> 4, sizes[0] & 15
    base_size, index_size = sizes[1] >> 4, sizes[1] & 15
    pos = 6
    count = int.from_bytes(iloc[pos : pos + count_size], "big")
    pos += count_size
    for _ in range(count):
        pos += count_size  # item_ID
        method = int.from_bytes(iloc[pos : pos + 2], "big") & 15
        if method != 1:
            return False
        pos += 2 + 2 + base_size  # construction method, data_reference_index, base_offset
        extents = int.from_bytes(iloc[pos : pos + 2], "big")
        pos += 2 + extents * (index_size + offset_size + length_size)
    return True


def describe(path: Path) -> dict[str, Any]:
    """Camera data track descriptions and file-level meta digest, for verification."""
    moov = _read(path, b"moov")
    tracks = []
    if moov is not None:
        for trak in _data_tracks(_parse(moov)[0]):
            stsd = _path(trak, b"mdia", b"minf", b"stbl", b"stsd")
            tracks.append(
                {
                    "handler": _handler(trak).decode("latin1"),
                    "sample_description": stsd[1][4:].hex() if stsd else "",
                }
            )
    meta = _read(path, b"meta")
    return {
        "data_tracks": tracks,
        "file_meta_sha256": hashlib.sha256(meta).hexdigest() if meta else None,
    }


def _video_entry(moov: Box) -> tuple[Box, list[Box]] | None:
    """The first video track's stsd box and its first sample entry's child boxes."""
    trak = next((t for t in moov[1] if t[0] == b"trak" and _handler(t) == b"vide"), None)
    stsd = trak and _path(trak, b"mdia", b"minf", b"stbl", b"stsd")
    if not stsd or len(stsd[1]) < 16:
        return None
    entry = _parse(stsd[1][8:], set())[0]
    return stsd, _parse(entry[1][78:], set())  # 78-byte visual sample entry header


def _restore_crop(source_moov: Box, output_moov: Box) -> None:
    """Copy the source's clean-aperture (clap) crop box; FFmpeg's encoders drop it."""
    source = _video_entry(source_moov)
    clap = source and next((b for b in source[1] if b[0] == b"clap"), None)
    if not (source and clap):
        return
    output = _video_entry(output_moov)
    if output is None:
        raise ValueError("Archive has no video sample description; crop box not restored")
    stsd, children = output
    entry = _parse(stsd[1][8:], set())[0]
    if entry[1][24:28] != _parse(source[0][1][8:], set())[0][1][24:28]:
        raise ValueError(
            "Source crop box applies to the original frame size; keep the original resolution"
        )
    children = [b for b in children if b[0] != b"clap"] + [clap]
    entry[1] = entry[1][:78] + _serialize(children)
    stsd[1] = stsd[1][:8] + _serialize([entry])


IDENTITY = struct.pack(">9I", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)


def _video_tkhd(moov: Box) -> Box | None:
    trak = next((t for t in moov[1] if t[0] == b"trak" and _handler(t) == b"vide"), None)
    return trak and _child(trak, b"tkhd")


def _restore_rotation(source_moov: Box, output_moov: Box) -> None:
    """Copy the source's display matrix when the encode wrote none (FFmpeg 8 drops it
    with -noautorotate; later versions keep it). Verification still compares rotation."""
    source, output = _video_tkhd(source_moov), _video_tkhd(output_moov)
    if not (source and output):
        return
    start, out_start = (40 if t[1][0] == 0 else 52 for t in (source, output))
    matrix = source[1][start : start + 36]
    if matrix == IDENTITY or output[1][out_start : out_start + 36] != IDENTITY:
        return
    # A translation is in source pixels; carry it only when the frame size is unchanged.
    if matrix[24:32] != bytes(8) and source[1][-8:] != output[1][-8:]:
        return
    output[1] = output[1][:out_start] + matrix + output[1][out_start + 36 :]


def restore(source: Path, output: Path, camera_data: bool = True) -> None:
    """Restore what FFmpeg's MOV/MP4 muxer drops: the source's crop box, its display
    matrix when the encode wrote none, and, with
    `camera_data`, data track descriptions and file-level meta.

    Raises ValueError naming why it cannot be carried; callers keep the original.
    """
    source_moov_bytes = _read(source, b"moov")
    layout = _top_level(output)
    if not layout or layout[-1][0] != b"moov":
        raise ValueError("Archive index is not at the end of the file; camera data not restored")
    moov_offset = layout[-1][1]
    with output.open("rb") as stream:
        stream.seek(moov_offset)
        output_moov = _parse(stream.read())[0]
    if source_moov_bytes is None:
        if camera_data and _data_tracks(output_moov):
            raise ValueError("Source has no MP4/MOV index; camera data cannot be carried")
        return  # e.g. MKV/AVI source: nothing MOV-specific to restore
    source_moov = _parse(source_moov_bytes)[0]
    _restore_crop(source_moov, output_moov)
    _restore_rotation(source_moov, output_moov)
    if not camera_data:
        _write_tail(output, moov_offset, _serialize([output_moov]))
        return
    wanted, written = _data_tracks(source_moov), _data_tracks(output_moov)
    if len(wanted) != len(written):
        raise ValueError(
            f"Archive wrote {len(written)} camera data tracks for {len(wanted)} in the source"
        )
    source_ids = {_track_id(t): t for t in source_moov[1] if t[0] == b"trak"}
    output_traks = [t for t in output_moov[1] if t[0] == b"trak"]
    for src, dst in zip(wanted, written):
        mdia, src_mdia = _child(dst, b"mdia"), _child(src, b"mdia")
        stsd = _path(dst, b"mdia", b"minf", b"stbl", b"stsd")
        src_stsd = _path(src, b"mdia", b"minf", b"stbl", b"stsd")
        if not (mdia and src_mdia and stsd and src_stsd):
            raise ValueError("Camera data track structure is incomplete")
        mdia[1] = [_child(src_mdia, b"hdlr") if b[0] == b"hdlr" else b for b in mdia[1]]
        stsd[1] = stsd[1][:4] + src_stsd[1][4:]
        minf, src_minf = _child(mdia, b"minf"), _child(src_mdia, b"minf")
        headers = (b"vmhd", b"smhd", b"nmhd", b"gmhd")
        if minf and src_minf and not any(_child(minf, h) for h in headers):
            media_header = next((_child(src_minf, h) for h in headers if _child(src_minf, h)), None)
            if media_header:
                minf[1].insert(0, media_header)
        src_tref = _child(src, b"tref")
        if src_tref and not _child(dst, b"tref"):
            dst[1].insert(1, [b"tref", _remap_references(src_tref, source_ids, output_traks)])
        dst[1] += [b for b in src[1] if b[0] == b"uuid" and b not in dst[1]]
    output_moov[1] += [b for b in source_moov[1] if b[0] == b"uuid" and b not in output_moov[1]]
    tail = _serialize([output_moov])
    meta = _read(source, b"meta")
    if meta is not None:
        if not _iloc_self_contained(meta):
            raise ValueError("Source file-level metadata points into the original file")
        tail += meta
    _write_tail(output, moov_offset, tail)


def _write_tail(output: Path, offset: int, tail: bytes) -> None:
    with output.open("r+b") as stream:
        stream.seek(offset)
        stream.write(tail)
        stream.truncate()


def _remap_references(tref: Box, source_ids: dict[int, Box], output_traks: list[Box]) -> bytes:
    """Track references by source ID, rewritten to the output track with the same role."""

    def role(trak: Box, traks: list[Box]) -> tuple[bytes, int]:
        same = [t for t in traks if _handler(t) == _handler(trak)]
        return _handler(trak), same.index(trak)

    source_traks = list(source_ids.values())
    out = b""
    for kind, payload in _parse(tref[1], set()):
        ids = struct.unpack(f">{len(payload) // 4}I", payload)
        mapped = []
        for track_id in ids:
            if track_id not in source_ids:
                raise ValueError("Camera data references a missing source track")
            wanted = role(source_ids[track_id], source_traks)
            match = [t for t in output_traks if role(t, output_traks) == wanted]
            if not match:
                raise ValueError("Camera data references a track the archive does not keep")
            mapped.append(_track_id(match[0]))
        out += _serialize([[kind, struct.pack(f">{len(mapped)}I", *mapped)]])
    return out
