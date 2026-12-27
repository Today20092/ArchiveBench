"""Read-only project projections. Never used to decide which files to encode or delete."""

import math
import stat
from pathlib import Path
from typing import Any

from .archive import EXTENSIONS, MINIMUM_SAVING, meets_minimum_saving, retained_audio
from .estimates import duration_label
from .formats import retention
from .mux import camera_data


def _positive(value: Any) -> float | None:
    try:
        number = float(value)
    except TypeError, ValueError, OverflowError:
        return None
    return number if not isinstance(value, bool) and math.isfinite(number) and number > 0 else None


def file_estimates(info: dict, settings: dict, evidence: dict, size: int) -> dict[str, Any]:
    duration = _positive(info["format"].get("duration"))
    policy = retention(settings)
    streams = retained_audio(info, policy) + camera_data(info, settings)
    streams.extend(
        s
        for s in info["streams"]
        if s["codec_type"] in ("subtitle", "attachment") and policy[s["codec_type"] + "s"] == "copy"
    )
    known = 0
    unknown = []
    for stream in streams:
        kind = stream["codec_type"]
        if kind == "attachment":
            length = _positive(stream.get("extradata_size"))
        else:
            rate = _positive(stream.get("bit_rate"))
            if kind == "audio" and policy["audio_mode"] == "aac":
                channels = _positive(stream.get("channels"))
                rate = channels and channels * policy["audio_kbps_per_channel"] * 1000
            seconds = _positive(stream.get("duration")) or duration
            length = rate * seconds / 8 if rate and seconds else None
        if length and math.isfinite(length):
            known += round(length)
        else:
            unknown.append(kind)
    result: dict[str, Any] = {
        "status": "unknown",
        "known_retained_bytes": known,
        "retained_bytes": None if unknown else known,
        "unknown_streams": unknown,
    }
    if duration and isinstance(evidence, dict) and evidence.get("basis") == "measured":
        for key in ("video_bytes", "encode_seconds", "verification_seconds"):
            rate = evidence.get(key + "_per_second")
            if (
                isinstance(rate, (float, int))
                and _positive(rate)
                and math.isfinite(duration * rate)
            ):
                result[key] = duration * rate
        if "video_bytes" in result and "encode_seconds" in result:
            result.update(
                status="historical-video-only",
                coverage=evidence.get("coverage", []),
                exclusions=["retained streams", "verification", "untested footage"],
            )
    if "video_bytes" in result and not unknown:
        output = round(result["video_bytes"]) + known
        result["output_bytes"] = output
        result["likely_small_saving"] = not meets_minimum_saving(
            size, output, settings.get("minimum_saving", MINIMUM_SAVING)
        )
    return result


ASSETS = set(
    """
    .cube .3dl .lut .look .dctl .cdl .drx .xmp .xml .bim .cpi .thm .srt .vtt .scc
    .drp .drt .prproj .aep .fcpxml .edl .aaf .veg .kdenlive .otio .psd .ai .svg
    .wav .flac .mp3 .aac .m4a .aif .aiff .ogg .png .jpg .jpeg .tif .tiff .dng .exr
""".split()
)
MARKERS = {"archive-manifest.json", "archive-job.json", ".archive-reencoder.json", "results.json"}
IGNORED = {"proxy", "proxies", "archivedfootage", "archives", "git", "nodemodules"}
RECOGNIZED = ASSETS | EXTENSIONS


def _inventory(source: Path, output: Path, rows: list[dict]) -> dict:
    selected = set()
    seen = set()
    errors = []
    originals = kept = linked = 0
    for row in sorted(rows, key=lambda row: row["action"] == "encode"):
        path = Path(row["source"])
        selected.add(path)
        try:
            entry = path.lstat()
        except OSError as error:
            errors.append(error)
            continue
        identity = entry.st_dev, entry.st_ino
        if entry.st_nlink > 1 and row["action"] == "encode":
            linked += 1
        if identity in seen:
            continue
        seen.add(identity)
        originals += row["source_bytes"]
        if row["action"] != "encode":
            kept += row["source_bytes"]
    assets = other = count = 0
    for folder, dirs, files in source.walk(on_error=errors.append):
        if folder == output or MARKERS.intersection(name.lower() for name in files):
            dirs.clear()
            continue
        children = set(dirs)
        dirs.clear()
        for name in (*children, *files):
            path = folder / name
            if path in selected or (name not in children and path.suffix.lower() not in RECOGNIZED):
                continue
            normalized = "".join(c for c in name.lower() if c.isalnum())
            if (
                name.startswith(".")
                or normalized in IGNORED
                or ".archive." in name.lower()
                or ".partial." in name.lower()
            ):
                continue
            try:
                entry = path.lstat()
                if (
                    stat.S_ISLNK(entry.st_mode)
                    or (name in children and path.is_junction())
                    or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN
                ):
                    continue
            except OSError as error:
                errors.append(error)
                continue
            if stat.S_ISDIR(entry.st_mode):
                dirs.append(name)
                continue
            identity = entry.st_dev, entry.st_ino
            if not stat.S_ISREG(entry.st_mode) or identity in seen:
                continue
            seen.add(identity)
            if path.suffix.lower() in EXTENSIONS:
                other += entry.st_size
            else:
                count += 1
                assets += entry.st_size
    return {
        "source_bytes": originals,
        "kept_original_bytes": kept,
        "hardlinked_encodes": linked,
        "asset_files": count,
        "asset_bytes": assets,
        "unselected_video_bytes": other,
        "scan_errors": len(errors),
    }


def project_plan(source: Path, output: Path, plan: dict) -> dict[str, Any]:
    rows = plan["files"]
    assets = _inventory(source, output, rows)
    encoded = [row for row in rows if row["action"] == "encode"]
    estimates = [row["estimates"] for row in encoded]

    def total(key):
        if any(e.get(key) is None for e in estimates):
            return None
        return sum(e[key] for e in estimates)

    deleted = plan["completed_deletions"]
    reclaimed = (
        sum(r["source_bytes"] - r["output_bytes"] for r in deleted)
        if all(type(r.get(k)) is int for r in deleted for k in ("source_bytes", "output_bytes"))
        else None
    )
    baseline = assets["source_bytes"] + assets["asset_bytes"] + assets["unselected_video_bytes"]
    small = [row for row in encoded if row["estimates"].get("likely_small_saving")]
    potential = sum(
        row["source_bytes"] - row["estimates"]["output_bytes"]
        for row in encoded
        if row["estimates"].get("likely_small_saving") is False
    )
    complete = total("output_bytes") is not None and not assets["hardlinked_encodes"]
    return {
        **assets,
        "project_bytes": baseline if not assets["scan_errors"] else None,
        "video_bytes": total("video_bytes"),
        "retained_bytes": total("retained_bytes"),
        "known_retained_bytes": total("known_retained_bytes"),
        "unknown_streams": sum(len(e["unknown_streams"]) for e in estimates),
        "missing_video_rates": sum("video_bytes" not in e for e in estimates),
        "unknown_output_source_bytes": sum(
            row["source_bytes"] for row in encoded if "output_bytes" not in row["estimates"]
        ),
        "output_bytes": total("output_bytes"),
        "likely_small_saving_files": len(small),
        "likely_small_saving_source_bytes": sum(row["source_bytes"] for row in small),
        "potential_savings_bytes": potential if complete else None,
        "projected_project_bytes": baseline - potential
        if complete and not assets["scan_errors"]
        else None,
        "actual_reclaimed_bytes": reclaimed,
        "scratch_bytes": plan["estimates"]["scratch_bytes"],
        "available_bytes": plan["estimates"]["available_bytes"],
        "encode_seconds": total("encode_seconds"),
        "verification_seconds": total("verification_seconds"),
        "basis": "Selected originals plus recognized assets and unselected video under source. "
        "Historical video rates plus copied stream bitrates, attachment sizes or AAC targets. "
        "Excludes mux overhead. Scratch uses source sizes, not guaranteed output sizes. "
        "Below-threshold outputs assumed discarded. Savings require separate cleanup.",
    }


def project_text(p: dict) -> str:
    def size(key):
        value = p[key]
        if value is None:
            return "unknown"
        if value >= 1e9:
            return f"{value / 1e9:,.2f} GB"
        if value >= 1e6:
            return f"{value / 1e6:,.2f} MB"
        return f"{value:,} B"

    def time(key):
        return "unknown" if p[key] is None else duration_label(p[key])

    return (
        f"Project {size('project_bytes')}: selected {size('source_bytes')} (keep {size('kept_original_bytes')}), "
        f"unselected video {size('unselected_video_bytes')}, {p['asset_files']} assets {size('asset_bytes')}.\n"
        f"Estimated outputs {size('output_bytes')}: video {size('video_bytes')} ({p['missing_video_rates']} missing rates), "
        f"retained {size('known_retained_bytes')} known plus {p['unknown_streams']} unknown streams. "
        f"Source with unknown output size {size('unknown_output_source_bytes')}.\n"
        f"Likely below minimum saving: {p['likely_small_saving_files']} files ({size('likely_small_saving_source_bytes')} originals). "
        f"Projected after cleanup {size('projected_project_bytes')}, potential savings {size('potential_savings_bytes')}, "
        f"actually reclaimed {size('actual_reclaimed_bytes')}.\n"
        f"Scratch allowance {size('scratch_bytes')}, available {size('available_bytes')}. "
        f"Encoding {time('encode_seconds')}, verification {time('verification_seconds')}. {p['basis']}"
        + (f" Inventory incomplete ({p['scan_errors']} read errors)." if p["scan_errors"] else "")
        + (" Hard-linked originals make savings uncertain." if p["hardlinked_encodes"] else "")
    )
