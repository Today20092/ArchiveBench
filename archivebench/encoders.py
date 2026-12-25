"""Known FFmpeg quality controls; presence is followed by an actual encode probe."""

import re

# Higher values request lower quality. Preset names and vendor controls are not equivalent.
SPECS = {
    "libx264": ("h264", 23, 12, 40, ["-preset", "medium", "-crf"]),
    "libx265": ("hevc", 24, 12, 40, ["-preset", "medium", "-crf"]),
    "libsvtav1": ("av1", 35, 16, 55, ["-preset", "6", "-crf"]),
    "libaom-av1": ("av1", 35, 16, 55, ["-cpu-used", "6", "-b:v", "0", "-crf"]),
    "librav1e": ("av1", 100, 40, 180, ["-speed", "8", "-qp"]),
    "libvpx-vp9": ("vp9", 32, 12, 55, ["-deadline", "good", "-cpu-used", "4", "-b:v", "0", "-crf"]),
}
for family in ("h264", "hevc", "av1"):
    SPECS[f"{family}_nvenc"] = (
        family,
        31,
        12,
        48,
        ["-preset", "p5", "-tune", "hq", "-rc", "vbr", "-b:v", "0", "-cq"],
    )
    SPECS[f"{family}_qsv"] = (family, 25, 10, 45, ["-preset", "medium", "-global_quality"])
    SPECS[f"{family}_amf"] = (
        family,
        25,
        10,
        45,
        ["-quality", "quality", "-rc", "cqp", "-qp_i"],
    )
    SPECS[f"{family}_vaapi"] = (family, 25, 10, 45, ["-qp"])
for family in ("h264", "hevc"):
    # VideoToolbox's quality increases with q:v; invert the search direction below.
    SPECS[f"{family}_videotoolbox"] = (family, 65, 20, 95, ["-q:v"])
SPECS["vp9_qsv"] = ("vp9", 25, 10, 45, ["-global_quality"])
SPECS["vp9_vaapi"] = ("vp9", 25, 10, 45, ["-qp"])


EFFORTS: tuple[str, ...] = ("fast", "balanced", "compact")

EFFORT_CONTROLS: dict[str, dict[str, list[str]]] = {
    "libx264": {
        "fast": ["-preset", "fast", "-crf"],
        "balanced": ["-preset", "medium", "-crf"],
        "compact": ["-preset", "slow", "-crf"],
    },
    "libx265": {
        "fast": ["-preset", "fast", "-crf"],
        "balanced": ["-preset", "medium", "-crf"],
        "compact": ["-preset", "slow", "-crf"],
    },
    "libsvtav1": {
        "fast": ["-preset", "8", "-crf"],
        "balanced": ["-preset", "6", "-crf"],
        "compact": ["-preset", "4", "-crf"],
    },
    "libaom-av1": {
        "fast": ["-cpu-used", "8", "-b:v", "0", "-crf"],
        "balanced": ["-cpu-used", "6", "-b:v", "0", "-crf"],
        "compact": ["-cpu-used", "4", "-b:v", "0", "-crf"],
    },
    "librav1e": {
        "fast": ["-speed", "10", "-qp"],
        "balanced": ["-speed", "8", "-qp"],
        "compact": ["-speed", "6", "-qp"],
    },
    "libvpx-vp9": {
        "fast": ["-deadline", "good", "-cpu-used", "5", "-b:v", "0", "-crf"],
        "balanced": ["-deadline", "good", "-cpu-used", "4", "-b:v", "0", "-crf"],
        "compact": ["-deadline", "good", "-cpu-used", "2", "-b:v", "0", "-crf"],
    },
}
for _family in ("h264", "hevc", "av1"):
    EFFORT_CONTROLS[f"{_family}_nvenc"] = {
        "fast": ["-preset", "p4", "-tune", "hq", "-rc", "vbr", "-b:v", "0", "-cq"],
        "balanced": ["-preset", "p5", "-tune", "hq", "-rc", "vbr", "-b:v", "0", "-cq"],
        "compact": [
            "-preset",
            "p6",
            "-tune",
            "hq",
            "-multipass",
            "qres",
            "-rc",
            "vbr",
            "-b:v",
            "0",
            "-cq",
        ],
    }
    EFFORT_CONTROLS[f"{_family}_qsv"] = {
        "fast": ["-preset", "fast", "-global_quality"],
        "balanced": ["-preset", "medium", "-global_quality"],
        "compact": ["-preset", "slow", "-global_quality"],
    }
    EFFORT_CONTROLS[f"{_family}_amf"] = {
        "fast": ["-quality", "speed", "-rc", "cqp", "-qp_i"],
        "balanced": ["-quality", "quality", "-rc", "cqp", "-qp_i"],
        "compact": ["-quality", "quality", "-rc", "cqp", "-qp_i"],
    }


def is_hardware_encoder(encoder: str) -> bool:
    return not encoder.startswith("lib")


def available_efforts(encoder: str) -> list[str]:
    if encoder not in SPECS:
        raise ValueError(f"Unconfigured encoder: {encoder}")
    profiles = EFFORT_CONTROLS.get(encoder)
    if not profiles:
        return ["balanced"]
    balanced = tuple(profiles.get("balanced", SPECS[encoder][4]))
    result: list[str] = []
    seen: set[tuple[str, ...]] = {balanced}
    for effort in EFFORTS:
        if effort == "balanced":
            result.append(effort)
            continue
        controls = profiles.get(effort)
        if controls is None:
            continue
        key = tuple(controls)
        if key not in seen:
            seen.add(key)
            result.append(effort)
    return result


def discover(text: str) -> tuple[list[str], list[str]]:
    names = set(re.findall(r"^\s*V\S{5}\s+(\S+)", text, re.M))
    supported = sorted(names.intersection(SPECS))
    unconfigured = sorted(
        name
        for name in names.difference(SPECS)
        if any(family in name for family in ("264", "265", "hevc", "av1", "vp9"))
    )
    return supported, unconfigured


def options(
    encoder: str,
    quality: int,
    pixel_format: str,
    scale: str = "",
    effort: str = "balanced",
) -> list[str]:
    if encoder not in SPECS:
        raise ValueError(f"Unconfigured encoder: {encoder}")
    if effort not in EFFORTS:
        raise ValueError(f"Unsupported effort profile: {effort}")
    _, _, low, high, controls = SPECS[encoder]
    if not low <= quality <= high:
        raise ValueError(f"Quality outside {encoder} search range {low}..{high}")
    selected = EFFORT_CONTROLS.get(encoder, {}).get(effort, controls)
    args = ["-c:v", encoder, *selected, str(quality)]
    if encoder.endswith("_amf"):
        args += ["-qp_p", str(quality)]
    if encoder.endswith("_vaapi"):
        # Probe the actual device rather than claiming support from the encoder listing.
        if pixel_format not in ("yuv420p", "yuv420p10le"):
            raise ValueError("VAAPI adapter supports only 8/10-bit 4:2:0")
        hardware_format = "p010le" if "10" in pixel_format else "nv12"
        args += [
            "-vaapi_device",
            "/dev/dri/renderD128",
            "-vf",
            (scale + "," if scale else "") + f"format={hardware_format},hwupload",
        ]
    else:
        args += ["-pix_fmt", pixel_format]
        if scale:
            args += ["-vf", scale]
    return args
