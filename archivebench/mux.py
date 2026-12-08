"""Explicit archive container and camera-stream policies, shared by preflight and execution."""

from typing import Any


def validate_mux(settings: dict[str, Any]) -> None:
    if settings.get("container", "mkv") not in ("mkv", "mov", "mp4"):
        raise ValueError("Container must be mkv, mov or mp4")
    if settings.get("data_mode", "reject") not in ("reject", "drop", "preserve"):
        raise ValueError("Data policy must be reject, drop or preserve")
    if settings.get("data_mode") == "preserve" and settings.get("container", "mkv") != "mov":
        raise ValueError(
            "Camera data preservation requires MOV output: MP4 and MKV muxers cannot store "
            "unknown data codecs such as Sony rtmd"
        )
    if settings.get("timecode_mode", "reject") not in ("reject", "preserve", "drop"):
        raise ValueError("Timecode policy must be reject, preserve or drop")
    if settings.get("timecode_mode") == "preserve" and settings.get("container", "mkv") == "mkv":
        raise ValueError("Timecode preservation requires MOV or MP4")


def timecode(info: dict[str, Any]) -> str | None:
    values = {
        str(v)
        for item in [info.get("format", {}), *info.get("streams", [])]
        for k, v in item.get("tags", {}).items()
        if k.lower() == "timecode"
    }
    if len(values) > 1:
        raise ValueError("Conflicting source timecodes")
    return next(iter(values), None)


def _timecode_track(stream: dict[str, Any], info: dict[str, Any], settings: dict[str, Any]) -> bool:
    """A tmcd track the timecode policy already handles (rewritten by -timecode or dropped)."""
    return (
        stream["codec_type"] == "data"
        and stream.get("codec_tag_string") == "tmcd"
        and timecode(info) is not None
        and settings.get("timecode_mode", "reject") in ("preserve", "drop")
    )


def camera_data(info: dict[str, Any], settings: dict[str, Any]) -> list[dict[str, Any]]:
    """Source data streams (e.g. Sony rtmd lens/gyro) copied under the preserve policy."""
    if settings.get("data_mode") != "preserve":
        return []
    return [
        s
        for s in info["streams"]
        if s["codec_type"] == "data" and not _timecode_track(s, info, settings)
    ]


def stream_gaps(info: dict[str, Any], settings: dict[str, Any]) -> list[str]:
    gaps = []
    mode = settings.get("data_mode", "reject")
    if timecode(info) and settings.get("timecode_mode", "reject") == "reject":
        gaps.append("Timecode requires an explicit preservation or drop policy")
    for stream in info["streams"]:
        kind = stream["codec_type"]
        if _timecode_track(stream, info, settings) or mode == "drop":
            continue
        if stream.get("disposition", {}).get("attached_pic"):
            gaps.append(
                "Cover art is not camera data: set data_mode to drop to discard it, or keep the original"
            )
        elif kind == "data" and mode == "preserve":
            continue
        elif kind not in ("video", "audio", "subtitle", "attachment"):
            gaps.append(
                f"{kind.capitalize()} stream {stream['index']} "
                f"({stream.get('codec_tag_string', 'unknown')}) needs a data policy: "
                "preserve (MOV) or drop"
            )
    return gaps


def suffix(settings: dict[str, Any]) -> str:
    return ".archive." + settings.get("container", "mkv")


def mux_args(settings: dict[str, Any], info: dict[str, Any]) -> list[str]:
    container = settings.get("container", "mkv")
    args = []
    if container != "mkv":
        # use_metadata_tags keeps vendor keys (e.g. Panasonic camera XML) that MOV/MP4 otherwise drop.
        # No +faststart: it rewrites the whole output to help web streaming, which local edit copies skip.
        args += ["-movflags", "+use_metadata_tags"]
        if settings["encoder"].startswith("hevc") or settings["encoder"] == "libx265":
            args += ["-tag:v", "hvc1"]
        if settings.get("timecode_mode") == "preserve" and timecode(info):
            args += ["-timecode", str(timecode(info))]
        else:
            args += ["-write_tmcd", "0"]
    return args + ["-f", "matroska" if container == "mkv" else container]
