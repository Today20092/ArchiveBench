"""Which documented recording modes could have made a clip: facts, candidates and the user's word.

Nothing here selects settings, qualifies a preset or changes what is kept.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections import Counter
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from typing import Any

from .core import crop, fingerprint, primary, rotation, run

CATALOG = Path(__file__).with_name("recording_modes.json")
STREAM_FACTS = ("codec_name", "profile", "codec_tag_string", "pix_fmt", "field_order")
STREAM_FACTS += ("avg_frame_rate", "r_frame_rate")
STREAM_FACTS += ("color_range", "color_space", "color_primaries", "color_transfer")
MODEL_TAGS = ("com.apple.quicktime.model", "model")
STATEMENTS = ("camera", "firmware", "recorder", "mode", "log_profile")
NOT_MEASURED = {"kind": "not measured", "reason": "Frame types were not read"}
# A Long GOP can open with one I picture, so a shorter window cannot show ALL-Intra.
INTRA_SECONDS = 2


def catalog() -> dict[str, Any]:
    return json.loads(CATALOG.read_text(encoding="utf-8"))


def _rate(value: Any) -> Fraction | None:
    try:
        return Fraction(value) or None
    except ValueError, ZeroDivisionError, TypeError:
        return None


def read_gop(
    path: Path, stream: int, rate: str | None, seconds: float, ffprobe: str = "ffprobe"
) -> dict[str, Any]:
    """Decode the first seconds of a clip and count its picture types."""
    if not 3 <= seconds <= 10:
        raise ValueError("Read 3 to 10 seconds of frames for GOP evidence")
    command = [ffprobe, "-v", "error", "-read_intervals", f"%+{seconds}"]
    command += ["-select_streams", str(stream), "-show_frames"]
    command += ["-show_entries", "frame=pict_type,key_frame", "-of", "json", str(path)]
    try:
        frames = json.loads(run(command, 60)).get("frames", [])
    except RuntimeError, subprocess.TimeoutExpired, ValueError:
        return {**NOT_MEASURED, "reason": "ffprobe could not read the frames within 60 seconds"}
    types = Counter(frame.get("pict_type", "?") for frame in frames)
    keys = sum(frame.get("key_frame") == 1 for frame in frames)
    fps = _rate(rate)
    covered = round(float(len(frames) / fps), 3) if fps else None
    if types["P"] or types["B"]:
        kind, reason = "long", "P or B pictures found, so not ALL-Intra"
    elif not frames or set(types) != {"I"} or keys != len(frames):
        kind, reason = "unclear", "No P or B picture, but not every frame is an I keyframe"
    elif covered is None or covered < INTRA_SECONDS:
        kind, reason = "unclear", f"Only I keyframes, but under {INTRA_SECONDS} seconds were read"
    else:
        kind, reason = "all-intra", "Every frame read is an I keyframe"
    counts = {"frames": len(frames), "keyframes": keys, "picture_types": dict(types)}
    return {"kind": kind, "reason": reason, **counts, "seconds_read": covered}


def observe(info: dict[str, Any], gop: dict[str, Any] | None = None) -> dict[str, Any]:
    """The facts used here, from `core.probe()` output; null when the file does not report one."""
    video, container = primary(info), info.get("format", {})
    # ffprobe prints colour facts it does not know as "unknown" or leaves them out.
    facts = {key: value for key in STREAM_FACTS if (value := video.get(key)) != "unknown"}
    top, bottom, left, right = crop(video) or (0, 0, 0, 0)
    width, height = video.get("width"), video.get("height")
    tags = {
        str(key).lower(): value
        for part in (video, container)
        for key, value in part.get("tags", {}).items()
    }
    return {
        **dict.fromkeys(STREAM_FACTS),
        **facts,
        "width": width and width - left - right,
        "height": height and height - top - bottom,
        "rotation": rotation(video),
        "bit_rate": video.get("bit_rate"),
        "audio": [
            {key: stream.get(key) for key in ("codec_name", "sample_rate", "channels")}
            for stream in info["streams"]
            if stream["codec_type"] == "audio"
        ],
        "container": container.get("format_name"),
        "major_brand": tags.get("major_brand"),
        "model_tag": next((tags[key] for key in MODEL_TAGS if key in tags), None),
        "gop": dict(gop or NOT_MEASURED),
    }


def _firmware(text: str) -> tuple[int, ...]:
    found = re.fullmatch(r"(?:ver\.?)?\s*(\d+(?:\.\d+)*)", text.strip(), re.IGNORECASE)
    if not found:
        raise ValueError(f"Write the firmware version as a number such as 3.2, not {text!r}")
    return tuple(map(int, found[1].split(".")))


def _camera(name: str | None, cameras: dict[str, Any]) -> str | None:
    wanted = (name or "").strip().casefold()
    for camera, manual in cameras.items():
        if wanted in (camera.casefold(), *(alias.casefold() for alias in manual["aliases"])):
            return camera
    return None


def _compare(entry: dict[str, Any], observed: dict[str, Any]) -> dict[str, list[str]]:
    """Agreements, contradictions and gaps between one entry and the stream facts, GOP apart."""
    row: dict[str, list[str]] = {"fits": [], "against": [], "missing": [], "unchecked": []}
    size = (observed["width"], observed["height"])
    pairs: list[tuple[str, str | None, list]] = [
        ("codec", observed["codec_name"], [entry["codec"]]),
        ("size", "{}x{}".format(*size) if all(size) else None, [_size(entry)]),
        ("pix_fmt", observed["pix_fmt"], entry["pix_fmt"] or [None]),
        ("profile", observed["profile"], [entry["profile"]]),
    ]
    for name, seen, printed in pairs:
        if printed == [None]:
            if name != "profile":
                row["missing" if name == "codec" else "unchecked"].append(
                    f"{name}: the manual does not state it"
                )
        elif seen is None:
            row["missing"].append(f"{name}: the file does not report it")
        elif seen in printed:
            row["fits"].append(f"{name}: {seen}")
        else:
            row["against"].append(f"{name}: file {seen}, manual {' or '.join(printed)}")
    # Average and nominal rates differ when the rate varies; no entry has a variable rate.
    rates = [observed[key] for key in ("avg_frame_rate", "r_frame_rate") if _rate(observed[key])]
    if not rates:
        row["missing"].append("rate: the file does not report it")
    elif wrong := next((rate for rate in rates if _rate(rate) != _rate(entry["rate"])), None):
        row["against"].append(f"rate: file {wrong}, manual {entry['rate']}")
    else:
        row["fits"].append(f"rate: {entry['rate']}")
    if observed["field_order"] not in (None, "progressive"):
        row["against"].append("scan: the file is interlaced, the catalog lists progressive modes")
    return row


def _size(entry: dict[str, Any]) -> str:
    return f"{entry['width']}x{entry['height']}"


def _check_statements(
    entry: dict[str, Any], row: dict[str, list[str]], gop: str, stated: dict[str, Any]
) -> None:
    """Add what the GOP evidence and the user's firmware and recorder say about a candidate."""
    if entry["gop"] is None:
        row["unchecked"].append("GOP: the manual does not state it")
    elif gop == "not measured":
        row["unchecked"].append("GOP was not measured")
    elif gop == "unclear":
        row["unchecked"].append("GOP: the frames read do not settle it")
    elif gop == entry["gop"]:
        row["fits"].append(f"GOP: {gop}")
    else:
        row["against"].append(f"GOP: file {gop}, manual {entry['gop']}")
    added = entry["firmware_added"]
    if added is None:
        row["unchecked"].append("firmware: the manual states no range for this table")
    elif not stated["firmware"]:
        row["unchecked"].append(f"firmware: not stated; this mode needs {added} or later")
    elif _firmware(stated["firmware"]) < _firmware(added):
        row["against"].append(f"firmware: you said {stated['firmware']}, added in {added}")
    else:
        row["fits"].append(f"firmware: {stated['firmware']}, added in {added}")
    if entry["needs"]:
        row["unchecked"].append(f"needs the {entry['needs']}")
    if entry["recording"] == "external" and stated["recorder"] == "card":
        row["against"].append(
            "recorder: you said the camera's card, this signal needs an external recorder"
        )


def _narrow_by_audio(rows: list[tuple[dict, dict]], observed: dict[str, Any]) -> None:
    """Untouched audio can separate candidates; it never rules out all of them."""
    codecs = [track["codec_name"] or "" for track in observed["audio"]]
    fits = [
        any(codec.startswith(kind) for codec in codecs for kind in entry["audio"] or [])
        for entry, _ in rows
    ]
    if len(rows) < 2 or not any(fits):
        return
    for (entry, row), fit in zip(rows, fits):
        note = f"audio: file {', '.join(codecs)}, manual {' or '.join(entry['audio'] or [])}"
        if fit:
            row["fits"].append(f"{note}, if the audio is the original")
        elif entry["audio"]:
            row["against"].append(f"{note}, if the audio is the original")


def _candidate(
    entry: dict[str, Any], row: dict[str, list[str]], manual: dict[str, Any]
) -> dict[str, Any]:
    kept = (
        "id",
        "camera",
        "label",
        "recording",
        "container",
        "gop",
        "nominal_mbps",
        "v_log_in_manual",
    )
    return {
        **{key: entry[key] for key in (*kept, "firmware_added", "status")},
        "manual": {
            **{key: manual[key] for key in ("document", "revision", "url")},
            "page": entry["page"],
        },
        "fits": row["fits"],
        "against": row["against"],
        "unchecked": row["missing"] + row["unchecked"],
    }


def _match(
    observed: dict[str, Any], stated: dict[str, Any], reference: dict[str, Any]
) -> tuple[str, str, list[tuple[dict, dict]], list[tuple[dict, dict]]]:
    """Result, reason, candidates and same-size entries ruled out, before the user's own mode."""
    cameras = reference["cameras"]
    camera = _camera(stated["camera"], cameras)
    if camera is None:
        known = f"The catalog covers {', '.join(cameras)}."
        why = "That camera is not in the catalog" if stated["camera"] else "No camera was stated"
        return "unknown", f"{why}. The same numbers never prove a camera. {known}", [], []
    rows = [
        (entry, _compare(entry, observed))
        for entry in reference["modes"]
        if entry["camera"] == camera
        # The catalog knows external files only by their HDMI RAW signal.
        and (stated["recorder"] != "external" or entry["recording"] == "external")
    ]
    size = f"{observed['width']}x{observed['height']}"
    possible = [pair for pair in rows if not pair[1]["against"]]
    others = [pair for pair in rows if pair[1]["against"] and _size(pair[0]) == size]
    if not possible:
        return "unknown", "No catalog entry for this camera fits the stream facts.", [], others
    for entry, row in possible:
        _check_statements(entry, row, observed["gop"]["kind"], stated)
    left = [pair for pair in possible if not pair[1]["against"]]
    if not left:
        reason = "The stream facts fit, but the GOP evidence or what you stated contradicts it."
        return "conflict", reason, possible, others
    _narrow_by_audio(left, observed)
    others += [pair for pair in possible if pair[1]["against"]]
    left = [pair for pair in left if not pair[1]["against"]]
    if any(row["missing"] for _, row in left):
        reason = "A fact needed to decide is missing, so nothing is confirmed."
        return "unknown", reason, left, others
    if len(left) > 1:
        return "ambiguous", f"{len(left)} entries fit. Bitrate does not decide.", left, others
    return "match", "One catalog entry fits.", left, others


def _log_profile(observed: dict[str, Any], stated: str | None) -> dict[str, Any]:
    transfer = observed["color_transfer"]
    if transfer == "vlog":
        return {"name": "V-Log", "source": "file tag", "reason": "color_transfer is vlog"}
    tag = f"color_transfer {transfer}" if transfer else "A missing color_transfer tag"
    reason = f"{tag} is no evidence for or against Log or a baked-in look."
    return {"name": stated, "source": "user" if stated else "unknown", "reason": reason}


def identify(
    observed: dict[str, Any],
    stated: dict[str, Any] | None = None,
    reference: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare `observe()` facts with the catalog.

    The result copies what it used and names the catalog, so later catalog changes cannot alter it.
    """
    reference = reference or catalog()
    said = {key: (stated or {}).get(key) or None for key in STATEMENTS}
    if said["firmware"]:
        _firmware(said["firmware"])
    result, reason, left, others = _match(observed, said, reference)
    cameras, disagreements = reference["cameras"], []
    camera, tagged = (_camera(name, cameras) for name in (said["camera"], observed["model_tag"]))
    if said["camera"] and tagged and tagged != camera:
        disagreements.append(f"You stated another camera than the file's model tag, {tagged}.")
        result, reason = "conflict", disagreements[-1]
    mode = (said["mode"] or "").casefold()
    if (
        mode
        and left
        and not any(mode in (e["id"].casefold(), e["label"].casefold()) for e, _ in left)
    ):
        disagreements.append("The mode you stated is not among the candidates.")
        if result in ("match", "ambiguous"):
            result, reason = "conflict", disagreements[-1]
    profile = _log_profile(observed, said["log_profile"])
    plain = re.sub(r"[\W_]", "", said["log_profile"] or "").casefold()
    if profile["source"] == "file tag" and plain not in ("", "vlog"):
        disagreements.append("The Log profile you stated differs from the file's tag.")
    return {
        "observed": deepcopy(observed),
        "possible_modes": {
            "result": result,
            "reason": reason,
            "candidates": [_candidate(e, row, cameras[e["camera"]]) for e, row in left],
            "ruled_out": [
                {"id": e["id"], "label": e["label"], "against": row["against"]} for e, row in others
            ],
            "limits": list(reference["limits"]),
            "catalog": {
                "revision": reference["revision"],
                "sha256": fingerprint(reference),
                "source": reference["source"],
            },
        },
        "log_profile": profile,
        "user_states": {**said, "disagreements": disagreements},
    }
