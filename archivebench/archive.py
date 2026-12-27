"""Optional archival starting point: encode first, review, then separately clean up."""

import json
import os
import shutil
import subprocess
import unicodedata
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path, PurePath
from typing import Any
from collections.abc import Callable

from . import timing
from .budget import capture
from .core import (
    crop,
    color_args,
    encoding_filter,
    fingerprint,
    inspect_source,
    primary,
    probe,
    rotation,
    run,
    save,
    validate_output,
)
from .encoders import EFFORTS, SPECS, options
from .camera_boxes import describe as camera_boxes, restore as restore_camera_boxes
from .mux import camera_data, validate_mux, suffix, mux_args, stream_gaps, timecode
from .formats import output_video, retention, validate_formats
from .hashes import check_hash, file_hash, matches
from .job_summary import refresh_summary
from .locks import locked
from .recording_modes import camera_note
from .hardware_limits import check_capability, require_capability

EXTENSIONS = {".mov", ".mp4", ".mkv", ".mxf", ".avi", ".mts", ".m2ts", ".webm", ".m4v"}


MANIFEST = "archive-manifest.json"
# An archive that saves a smaller share than this is not worth replacing its original.
MINIMUM_SAVING = 0.1


def meets_minimum_saving(
    source_bytes: int, output_bytes: int, minimum: float = MINIMUM_SAVING
) -> bool:
    """Compare byte counts against the configured decimal share without rounding at the limit."""
    return source_bytes > 0 and source_bytes - output_bytes >= source_bytes * Fraction(str(minimum))


def read_manifest(output_root: Path) -> dict[str, Any] | None:
    """The archive checkpoint manifest in `output_root`, or None before the first run."""
    path = safe(output_root / MANIFEST, output_root)
    if not path.exists():
        return None
    manifest = json.loads(path.read_text(encoding="utf-8"))
    # Refuse a hash that cannot be checked here, before a caller changes anything.
    for record in manifest.get("records", []):
        check_hash(record.get("source_hash"))
        # Unfinished and discarded files have an empty output hash.
        if record.get("output_hash") != "" or record.get("status") in (
            "verified",
            "original_deleted",
        ):
            check_hash(record.get("output_hash"))
    return manifest


def manifest_owned(
    manifest: dict[str, Any],
    source_root: PurePath,
    output_root: PurePath,
    settings: dict[str, Any],
    job: dict[str, Any] | None,
) -> bool:
    """True when a manifest records this exact source, destination, settings and job.

    The single ownership rule for resuming, cleanup and acceptance; anything else
    belongs to another archive and must not be resumed or cleaned.
    """
    return (
        manifest.get("version") == 1
        and manifest.get("source_root") == str(source_root)
        and manifest.get("output_root") == str(output_root)
        and fingerprint(manifest.get("settings")) == fingerprint(settings)
        and fingerprint(manifest.get("job")) == fingerprint(job)
    )


def safe(path: Path, root: Path | None = None) -> Path:
    path = path.absolute()
    for parent in (path, *path.parents):
        if parent.is_symlink() or getattr(os.path, "isjunction", lambda value: False)(parent):
            raise ValueError(f"Linked paths are unsupported: {parent}")
    full = path.resolve()
    if root is not None and (full == root.resolve() or not full.is_relative_to(root.resolve())):
        raise ValueError("Path outside selected root")
    return full


def named(path: Path, root: Path) -> bool:
    """True when the folders list this exact name; some disks also open it in other letter case."""
    return all(
        part.name in os.listdir(part.parent)
        for part in (path, *path.parents)
        if part != root and part.is_relative_to(root)
    )


def identity(path: Path) -> tuple[int, int, int, int]:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def shares_file(path: Path, name: str, seen: dict[str, list[Path]]) -> bool:
    """True when `path` is one file with an earlier one whose name differs only by letter case."""
    same = seen.setdefault(name.casefold(), [])
    same.append(path)
    return any(path.samefile(other) for other in same[:-1])


def name_clashes(names: list[str], output_root: Path) -> list[list[str]]:
    """Groups of relative output names that a disk ignoring letter case would merge.

    Refuses when the destination itself merges them. It is tried there, because a disk on Linux
    can ignore letter case and a folder on Windows can respect it.
    """
    from .jobs import preflight_scratch

    alike: dict[str, list[str]] = {}
    for name in names:
        alike.setdefault(unicodedata.normalize("NFC", name).casefold(), []).append(name)
    groups = [group for group in alike.values() if len(group) > 1]
    if groups:
        with preflight_scratch(output_root) as scratch:
            for number, group in enumerate(groups):
                for name in group:
                    trial = scratch / str(number) / name
                    try:
                        # A FAT disk on Linux can refuse even a folder in another letter case.
                        trial.parent.mkdir(parents=True, exist_ok=True)
                        trial.touch(exist_ok=False)
                    except FileExistsError:
                        raise ValueError(
                            "The destination treats these names as one file, so one archive would "
                            f"be lost: {', '.join(group)}. Rename one original or choose another "
                            "destination"
                        ) from None
    # Sharp s and stored accents differ on Windows too, so only letter case earns the warning.
    return [group for group in groups if len({name.lower() for name in group}) < len(group)]


def clash_warning(clashes: list[list[str]]) -> str:
    return (
        "These archive names differ only by letter case. You cannot copy them to Windows, or to "
        "another disk that ignores letter case, without losing one: "
        + "; ".join(", ".join(group) for group in clashes)
    )


def candidates(root: Path) -> list[Path]:
    if "".join(c for c in root.name.lower() if c.isalnum()) in (
        "archivedfootage",
        "archives",
        "proxy",
        "proxies",
    ) or any(
        (ancestor / marker).exists()
        for ancestor in (root, *root.parents)
        for marker in (
            "archive-manifest.json",
            "archive-job.json",
            ".archive-reencoder.json",
            "results.json",
        )
    ):
        return []
    found = []
    for folder, directories, files in os.walk(root, followlinks=False):
        directories[:] = [
            name
            for name in sorted(directories)
            if "".join(c for c in name.lower() if c.isalnum())
            not in ("proxy", "proxies", "archivedfootage", "archives", "git", "node_modules")
            and not Path(folder, name).is_symlink()
            and not (Path(folder, name) / "archive-manifest.json").exists()
            and not (Path(folder, name) / "archive-job.json").exists()
            and not (Path(folder, name) / ".archive-reencoder.json").exists()
            and not (Path(folder, name) / "results.json").exists()
        ]
        for name in sorted(files):
            path = Path(folder, name)
            if (
                path.suffix.lower() in EXTENSIONS
                and ".archive." not in name.lower()
                and ".partial." not in name.lower()
                and not path.is_symlink()
            ):
                try:
                    found.append(safe(path, root))
                except ValueError:
                    continue
    return found


def validate_settings(settings: dict[str, Any]) -> None:
    if settings.get("version") not in (1, 2) or settings.get("type") != "archive-settings":
        raise ValueError("Export archive settings from a benchmark report")
    if settings.get("encoder") not in SPECS:
        raise ValueError("Unsupported archive format")
    validate_formats(settings)
    validate_mux(settings)
    if "effort" in settings and settings["effort"] not in EFFORTS:
        raise ValueError("Unsupported effort profile")
    options(
        settings["encoder"],
        int(settings["quality"]),
        "yuv420p" if settings["pixel_format"] == "source" else settings["pixel_format"],
        effort=settings.get("effort", "balanced"),
    )
    if not MINIMUM_SAVING <= float(settings.get("minimum_saving", MINIMUM_SAVING)) < 1:
        raise ValueError(f"Minimum saving must be at least {MINIMUM_SAVING:.0%}")


def retained_audio(info: dict[str, Any], policy: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        s
        for i, s in enumerate((s for s in info["streams"] if s["codec_type"] == "audio"), 1)
        if policy["audio_mode"] != "none" and i not in policy["drop_audio_tracks"]
    ]


def encode_command(
    ffmpeg: str,
    source: Path,
    info: dict[str, Any],
    video: dict[str, Any],
    settings: dict[str, Any],
    output: Path,
    limit: tuple[str, ...] = (),
) -> list[str]:
    """The one ffmpeg command that turns a source into an archive copy.

    `info` is the source probe, `video` its inspected primary stream. `limit` (e.g.
    ["-frames:v", "1"]) shortens the same command for preflight probes, so a probe
    exercises exactly the stream mapping, metadata and muxing the full encode uses.
    """
    policy = retention(settings)
    target = output_video(video, settings)
    # Keep the stored frame: -noautorotate keeps display-matrix rotation (vertical clips) and
    # -apply_cropping codec skips the container crop box, which restore_boxes() copies back.
    args = [ffmpeg, "-hide_banner", "-nostdin", "-v", "warning", "-y", "-noautorotate"]
    args += ["-apply_cropping", "codec", "-i", str(source), "-map", f"0:{video['index']}"]
    retained = retained_audio(info, policy)
    for stream in retained:
        args += ["-map", f"0:{stream['index']}"]
    for kind, spec in (("subtitles", "s"), ("attachments", "t")):
        if policy[kind] == "copy":
            args += ["-map", f"0:{spec}?", f"-c:{spec}", "copy"]
    if policy["metadata"] == "drop":
        for spec in ("v", "a", "s"):
            args += [f"-map_metadata:s:{spec}", "-1"]
    data = camera_data(info, settings)
    for stream in data:
        args += ["-map", f"0:{stream['index']}"]
    if data:
        args += ["-c:d", "copy"]
    mapped = [video, *retained]
    for kind in ("subtitle", "attachment"):
        if policy[kind + "s"] == "copy":
            mapped += [s for s in info["streams"] if s["codec_type"] == kind]
    mapped += data
    for i, stream in enumerate(mapped):
        flags = "+".join(k for k, v in stream.get("disposition", {}).items() if v)
        args += [f"-disposition:{i}", flags or "0"]
    keep = "0" if policy["metadata"] == "copy" else "-1"
    args += [
        "-map_metadata",
        keep,
        "-map_chapters",
        keep,
        "-fps_mode",
        "passthrough",
        *options(
            settings["encoder"],
            settings["quality"],
            target["pix_fmt"],
            encoding_filter(video, SPECS[settings["encoder"]][0], target),
            effort=settings.get("effort", "balanced"),
        ),
        "-g",
        str(round(float(Fraction(video["fps"])) * 8)),
        *color_args(video, SPECS[settings["encoder"]][0]),
        "-c:a",
        "aac" if policy["audio_mode"] == "aac" else "copy",
    ]
    if policy["audio_mode"] == "aac":
        for i, stream in enumerate(retained):
            args += [f"-b:a:{i}", f"{stream['channels'] * policy['audio_kbps_per_channel']}k"]
    return [*args, *limit, *mux_args(settings, info), str(output)]


def verify_retention(
    original: dict[str, Any],
    encoded: dict[str, Any],
    source: Path,
    output: Path,
    policy: dict[str, Any],
    ffmpeg: str,
    settings: dict[str, Any] | None = None,
) -> None:
    def tags(src: dict[str, Any], dst: dict[str, Any]) -> None:
        # Muxers regenerate duration/encoder and bitrate statistics, not user metadata.
        # Brand and vendor keys describe the container/muxer, so they change on any remux.
        ignored = {"encoder", "duration", "bps", "number_of_frames", "number_of_bytes"}
        ignored |= {"major_brand", "minor_version", "compatible_brands", "vendor_id"}
        if settings and settings.get("timecode_mode") in ("drop", "preserve"):
            # preserve is checked once against the file-level timecode below; MOV keeps it per track only.
            ignored.add("timecode")
        actual = {k.lower(): v for k, v in dst.get("tags", {}).items()}
        for key, value in src.get("tags", {}).items():
            if key.lower() in ignored or key.lower().startswith("_statistics_"):
                continue
            # MOV/MP4 muxers omit "und" (undetermined), the default language.
            default = "und" if key.lower() == "language" else None
            got = actual.get(key.lower(), default)
            # ffprobe joins a key stored in both the header and mdta atoms with ";".
            if got != value and not (got and set(got.split(";")) == {value}):
                raise ValueError(f"Archive metadata mismatch: {key}")

    def payloads(path: Path, indexes: list[int]) -> list[str]:
        # One read per file for every copied stream; per-stream passes re-read the whole source.
        maps = [arg for index in indexes for arg in ("-map", f"0:{index}")]
        lines = run(
            [ffmpeg, "-v", "error", "-nostdin", "-i", str(path), *maps, "-c", "copy"]
            + ["-f", "streamhash", "-hash", "sha256", "-"],
            86400,
        ).splitlines()
        # Data lines are "stream#, size, hash" (v2) or "stream#,type,ALGO=hash" (v1); keep size+hash.
        return [line.split(",", 1)[1].strip() for line in lines if line and line[0] != "#"]

    copied_pairs: list[tuple[int, int, str]] = []

    for kind in ("audio", "subtitle", "attachment", "data"):
        source_streams = [s for s in original["streams"] if s["codec_type"] == kind]
        outputs = [s for s in encoded["streams"] if s["codec_type"] == kind]
        if kind == "audio":
            source_streams = retained_audio(original, policy)
        elif kind == "data":
            # Timecode tracks are rewritten by -timecode and checked separately.
            source_streams = camera_data(original, settings or {})
            outputs = [s for s in outputs if s.get("codec_tag_string") != "tmcd"]
        elif policy[kind + "s"] == "drop":
            source_streams = []
        if len(outputs) != len(source_streams):
            raise ValueError(f"Archive {kind} selection mismatch")
        for src, dst in zip(source_streams, outputs):
            copied = kind != "audio" or policy["audio_mode"] == "copy"
            codec = src.get("codec_name") if copied else "aac"
            if dst.get("codec_name") != codec:
                raise ValueError(f"Archive {kind} codec mismatch")
            if any(
                bool(dst.get("disposition", {}).get(k)) != bool(v)
                for k, v in src.get("disposition", {}).items()
            ):
                raise ValueError(f"Archive {kind} disposition mismatch")
            if kind == "audio" and any(
                dst.get(k) != src.get(k) for k in ("channels", "sample_rate")
            ):
                raise ValueError("Archive audio channel/sample-rate mismatch")
            if copied:
                if kind == "attachment":
                    if not src.get("extradata_hash") or src["extradata_hash"] != dst.get(
                        "extradata_hash"
                    ):
                        raise ValueError("Archive attachment content mismatch")
                else:
                    copied_pairs.append((src["index"], dst["index"], kind))
            if policy["metadata"] == "copy":
                tags(src, dst)
    if copied_pairs:
        before = payloads(source, [s for s, _, _ in copied_pairs])
        after = payloads(output, [d for _, d, _ in copied_pairs])
        for (_, _, kind), a, b in zip(copied_pairs, before, after, strict=True):
            if a != b:
                raise ValueError(f"Archive copied {kind} content mismatch")
    if policy["metadata"] == "copy":
        tags(original["format"], encoded["format"])
        tags(primary(original), primary(encoded))
        chapters, outputs = original.get("chapters", []), encoded.get("chapters", [])
        if len(chapters) != len(outputs):
            raise ValueError("Archive chapter count mismatch")
        for src, dst in zip(chapters, outputs):
            if any(abs(float(src[k]) - float(dst[k])) > 0.002 for k in ("start_time", "end_time")):
                raise ValueError("Archive chapter timing mismatch")
            tags(src, dst)


CROP_LOST = "Archive crop box differs from the source; MOV or MP4 output keeps it"


def restore_boxes(source: Path, output: Path, settings: dict[str, Any]) -> None:
    """Copy back what FFmpeg's MOV/MP4 muxer drops: crop box and preserved camera data."""
    if settings.get("container", "mkv") in ("mov", "mp4"):
        restore_camera_boxes(source, output, settings.get("data_mode") == "preserve")


def verify_archive(
    output: Path, source: Path, settings: dict[str, Any], ffmpeg: str, ffprobe: str
) -> None:
    original = probe(source, ffprobe)
    video = primary(original)
    video["fps"] = video["avg_frame_rate"]
    target = output_video(video, settings)
    validate_output(output, target, settings["encoder"], target["pix_fmt"], ffprobe)
    encoded = probe(output, ffprobe)
    if abs(float(original["format"]["duration"]) - float(encoded["format"]["duration"])) > 0.5:
        raise ValueError("Archive duration mismatch")
    if rotation(video) != rotation(primary(encoded)):
        raise ValueError("Archive rotation mismatch")
    if crop(video) != crop(primary(encoded)):
        raise ValueError(CROP_LOST)
    if settings.get("data_mode") == "preserve" and camera_boxes(source) != camera_boxes(output):
        raise ValueError("Archive camera data descriptions differ from the source")
    policy = retention(settings)
    # Existing v1 jobs predate metadata checks; preserve their cleanup contract.
    if settings["version"] == 1:
        policy = {**policy, "metadata": "drop"}
    verify_retention(original, encoded, source, output, policy, ffmpeg, settings)
    if settings.get("timecode_mode") == "preserve" and timecode(original) != timecode(encoded):
        raise ValueError("Archive timecode mismatch")

    def count(path: Path) -> int:
        return int(
            json.loads(
                run(
                    [
                        ffprobe,
                        "-v",
                        "error",
                        "-count_frames",
                        "-select_streams",
                        "v:0",
                        "-show_entries",
                        "stream=nb_read_frames",
                        "-of",
                        "json",
                        str(path),
                    ],
                    86400,
                )
            )["streams"][0]["nb_read_frames"]
        )

    # MOV/MP4 sample tables record exact frame counts; decoding the source only to count is slow.
    indexed = [primary(info).get("nb_frames") for info in (encoded, original)]
    if all(str(n).isdigit() for n in indexed):
        if indexed[0] != indexed[1]:
            raise ValueError("Archive frame count mismatch")
    elif count(output) != count(source):
        raise ValueError("Archive frame count mismatch")
    decode(output, ffmpeg)


def decode(path: Path, ffmpeg: str) -> str:
    """Decode the first video stream and all audio to nowhere. Raises when FFmpeg fails;
    returns the errors it printed and passed over.
    """
    process = capture(
        [
            ffmpeg,
            "-v",
            "error",
            "-xerror",
            "-nostdin",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-f",
            "null",
            os.devnull,
        ],
        86400,
    )
    if process.returncode:
        raise RuntimeError(process.stderr[-3000:] or "Command failed: ffmpeg")
    return process.stderr


def source_facts(info: dict[str, Any]) -> dict[str, str | None]:
    """The camera that a file's own metadata states, and its format as short text, from a probe.

    Archive records keep these to describe a file. Nothing may decide by them.
    """
    video = primary(info)
    tags = {
        str(key).lower(): str(value).strip()
        for part in (info["format"], video)
        for key, value in part.get("tags", {}).items()
    }
    note = camera_note(tags) or {}
    make, model = (
        next((tags[key] for key in keys if tags.get(key)), note.get(name) or "")
        for name, keys in (
            ("make", ("com.apple.quicktime.make", "make", "com.android.manufacturer")),
            ("model", ("com.apple.quicktime.model", "model", "com.android.model")),
        )
    )
    if model.casefold().startswith(make.casefold()):
        make = ""
    try:
        rate = f"{round(float(Fraction(video['avg_frame_rate'])), 3):g}"
    except KeyError, ValueError, ZeroDivisionError:
        rate = "unknown"  # A label must not fail an archive that is already encoded.
    size = f"{video['width']}x{video['height']}"
    return {
        "camera": f"{make} {model}".strip() or None,
        "footage_format": f"{video['codec_name']} {size} {rate} fps {video['pix_fmt']}",
    }


def check_unfinished(output: Path, recorded: str) -> None:
    """Refuse an unfinished file's existing output unless it is the one that was verified."""
    if recorded and matches(output, recorded):
        return
    reason = (
        "it is not the file that was verified before the interruption"
        if recorded
        else "no hash was recorded for it, so nothing proves which file it is"
    )
    raise ValueError(
        f"Refusing the existing output {output}: {reason}. It and the original were kept. "
        "Move that output elsewhere and run again to encode the file again."
    )


def discard_partial(temporary: Path) -> None:
    """Delete an interrupted encode, so a left-over FFmpeg cannot write into the new one.

    Windows refuses while a program has the file open. Linux detaches the file from its name.
    """
    try:
        temporary.unlink(missing_ok=True)
    except PermissionError as error:
        raise OSError(
            f"Another program still uses {temporary}, perhaps an FFmpeg left by a stopped run. "
            "Wait for it to end or close it, then run again."
        ) from error


def publish(temporary: Path, output: Path) -> None:
    """Move a verified encode into place, never over a file that appeared there meanwhile."""
    try:
        if os.name == "nt":
            os.rename(temporary, output)  # Windows refuses an existing name; others replace it.
            return
        try:
            os.link(temporary, output)
        except FileExistsError:
            raise
        except OSError:
            # shortcut: without links (exFAT, some network drives) a file that appears between
            # these two lines is replaced; use renameat2 if that ever matters.
            if os.path.lexists(output):
                raise FileExistsError(output) from None
            os.rename(temporary, output)
        else:
            temporary.unlink()
    except FileExistsError as error:
        raise ValueError(
            f"Another file appeared at {output} during the encode. It and the finished encode "
            f"{temporary} were kept. Move the other file elsewhere, then run again."
        ) from error


def archive(
    source_root: Path,
    output_root: Path,
    settings_path: Path,
    execute: bool,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
    *,
    job: dict[str, Any] | None = None,
    plan: dict[str, Any] | None = None,
    stop_requested: Callable[[], bool] | None = None,
    log: Callable[..., None] = print,
    size_limit: int | None = None,
) -> list[Path]:
    """Encode a batch, or only list it without `execute`; returns the selected files.

    A job with a `size_limit` stops before the first file with which it is forecast to pass it.
    """
    source_root, output_root = safe(source_root), safe(output_root)
    if (
        not source_root.is_dir()
        or source_root == output_root
        or source_root.is_relative_to(output_root)
    ):
        raise ValueError("Choose distinct source/output folders; output cannot contain source")
    from .presets import resolve_settings

    settings = resolve_settings(
        job["preset"] if job else json.loads(settings_path.read_text(encoding="utf-8"))
    )
    validate_settings(settings)
    files = [path for path in candidates(source_root) if not path.is_relative_to(output_root)]
    if job is not None and "selected_files" in job:
        # Exact names: on Linux, another letter case is another file.
        selected = set(job["selected_files"])
        files = [p for p in files if p.relative_to(source_root).as_posix() in selected]
    planned = {row["source"]: row for row in (plan or {}).get("files", [])}
    if job is not None and set(planned) != {str(path) for path in files}:
        raise ValueError("Job preflight does not match current source selection")
    log(
        f"Review list: {len(files)} files. Encoder: {settings['encoder']}; originals remain intact."
    )
    policy = retention(settings)
    log(
        json.dumps(
            {
                "pixel_format": settings["pixel_format"],
                "resolution": settings.get("resolution", "original"),
                "container": settings.get("container", "mkv"),
                **policy,
            }
        )
    )
    for path in files:
        log(path.relative_to(source_root))
    if job is None:  # A job's preflight already did this.
        outputs = [path.relative_to(source_root).as_posix() + suffix(settings) for path in files]
        try:
            if clashes := name_clashes(outputs, output_root):
                log(f"Warning: {clash_warning(clashes)}")
        except OSError as error:
            if execute:
                raise
            log(
                "Warning: some archive names are nearly the same, and the destination could not be "
                f"tried, so it may treat them as one file: {error}"
            )
    if not execute:
        log("Add --execute after reviewing this list to encode.")
        return files
    from .hardware import inventory

    # Preflight listed the hardware moments ago, and listing it takes seconds.
    hardware = (plan or {}).get("hardware") or {}
    if "configured" not in hardware:
        hardware = inventory(ffmpeg, ffprobe)
    if job is not None:
        from .jobs import suitability_decision

        suitability = suitability_decision(job, plan or {"files": []})
        if suitability["status"] == "acceptance-required":
            raise ValueError("Accept uncertain preset suitability explicitly before encoding")
    output_root.mkdir(parents=True, exist_ok=True)
    manifest_path = output_root / MANIFEST
    with locked(output_root):
        # Read under the lock, or this run could write old records over another run's new ones.
        manifest: dict[str, Any] = read_manifest(output_root) or (
            {
                "version": 1,
                "source_root": str(source_root),
                "output_root": str(output_root),
                "settings": settings,
                "records": [],
                **({"job": job} if job is not None else {}),
            }
        )
        if not manifest_owned(manifest, source_root, output_root, settings, job):
            raise ValueError(
                "Existing archive belongs to another source/settings; choose another output"
            )
        try:
            if job is not None:
                from .jobs import completed_deletions

                completed_deletions(job)
                manifest["suitability_acceptance"] = suitability
            manifest["selected_sources"] = list(
                dict.fromkeys(
                    [*manifest.get("selected_sources", []), *(str(path) for path in files)]
                )
            )
            if job is not None:
                local_job = output_root / "archive-job.json"
                save(local_job, manifest["job"])
                manifest["job_path"] = str(local_job)
            manifest["last_run"] = "running"
            manifest["hardware"] = hardware
            save(manifest_path, manifest)
            observed = timing.history()
            for file_number, path in enumerate(files, 1):
                if stop_requested and stop_requested():
                    raise KeyboardInterrupt
                if size_limit is not None:
                    from .jobs import stop_over_limit

                    rest = [planned[str(later)] for later in files[file_number - 1 :]]
                    stop_over_limit(size_limit, rest, manifest["records"])
                log(f"File {file_number}/{len(files)}: {path.name}", flush=True)
                settings = (
                    planned[str(path)]["settings"] if job is not None else manifest["settings"]
                )
                policy = retention(settings) if settings is not None else {}
                output = safe(
                    output_root
                    / (
                        str(path.relative_to(source_root))
                        + suffix(settings or manifest["settings"])
                    ),
                    output_root,
                )
                record = next((r for r in manifest["records"] if r["source"] == str(path)), None)
                original_hash = file_hash(path, record["source_hash"] if record else None)
                if (
                    job is not None
                    and record
                    and record["status"] != "keep_original"
                    and (
                        record["output"] != str(output)
                        or fingerprint(record.get("settings")) != fingerprint(settings)
                    )
                ):
                    raise ValueError("Saved record mapping/settings do not match job snapshot")
                if job is not None and planned[str(path)]["action"] == "keep-original":
                    if record and record["source_hash"] != original_hash:
                        raise ValueError("Original changed since saved job")
                    if not record:
                        manifest["records"].append(
                            {
                                "source": str(path),
                                "output": "",
                                "source_hash": original_hash,
                                "status": "keep_original",
                                "output_hash": "",
                                "saving": 0.0,
                                "source_bytes": path.stat().st_size,
                                "settings": settings,
                                "gaps": planned[str(path)]["gaps"],
                            }
                        )
                        save(manifest_path, manifest)
                    continue
                if record:
                    record.setdefault("source_bytes", path.stat().st_size)
                    if original_hash != record["source_hash"]:
                        raise ValueError("Original changed since saved job")
                    if record["status"] == "verified" and not meets_minimum_saving(
                        record["source_bytes"],
                        record.get("output_bytes", 0),
                        settings.get("minimum_saving", MINIMUM_SAVING),
                    ):
                        # An older version was interrupted while it discarded this result.
                        if output.exists():
                            record["status"] = "pending"
                        else:
                            record.update(status="not_worth_encoding", output_hash="")
                    if record["status"] in ("verified", "not_worth_encoding"):
                        if record["status"] == "verified" and (
                            not output.exists() or not matches(output, record["output_hash"])
                        ):
                            raise ValueError("Verified archive changed/missing")
                        log(f"Skip completed: {path.name}")
                        continue
                elif output.exists():
                    raise ValueError("Output exists without a manifest record; refusing overwrite")
                temporary = safe(
                    output.with_name(output.name + ".partial." + settings.get("container", "mkv")),
                    output_root,
                )
                unknown_partial = (
                    f"{temporary} exists, but no record shows that ArchiveBench made it. "
                    "It was kept. Move it elsewhere, then run again."
                )
                resumed = record is not None
                if not resumed and temporary.exists():
                    raise ValueError(unknown_partial)
                if job is not None:
                    from .jobs import require_same_sources

                    require_same_sources(job, [path])
                if not record:
                    record = {
                        "source": str(path),
                        "output": str(output),
                        "source_hash": original_hash,
                        "status": "pending",
                        "output_hash": "",
                        "saving": 0.0,
                        "source_bytes": path.stat().st_size,
                        **({"settings": settings} if job is not None else {}),
                    }
                    manifest["records"].append(record)
                    save(manifest_path, manifest)
                info = probe(path, ffprobe)
                video = inspect_source(path, 0, min(1, float(info["format"]["duration"])), ffprobe)
                target = output_video(video, settings)  # rejects unsupported targets first
                record["capability"] = check_capability(
                    hardware, settings["encoder"], target["pix_fmt"]
                )
                save(manifest_path, manifest)
                require_capability(hardware, settings["encoder"], target["pix_fmt"])
                gaps = stream_gaps(info, settings)
                if gaps:
                    raise ValueError("; ".join(gaps))
                length = timing.clip_seconds(info)
                facts = timing.context(video, settings, hardware, path, output_root)
                output.parent.mkdir(parents=True, exist_ok=True)

                def check_storage() -> None:
                    if not source_root.is_dir() or not path.is_file() or not output_root.is_dir():
                        raise OSError("Source or destination disconnected; stopping batch")
                    if shutil.disk_usage(output_root).free < 1024**3:
                        raise OSError("Low disk space (less than 1 GiB free); stopping batch")

                check_storage()
                finished = str(record["output_hash"])
                if (
                    finished
                    and not output.exists()
                    and temporary.exists()
                    and matches(temporary, finished)
                ):
                    publish(temporary, output)  # Interrupted just before this move.
                encode = not output.exists()
                if encode:
                    if finished:
                        record["output_hash"] = ""
                        save(manifest_path, manifest)
                    if resumed:
                        discard_partial(temporary)
                    elif temporary.exists():
                        # Without its record, or the next run would take the file for its own.
                        manifest["records"].remove(record)
                        raise ValueError(unknown_partial)
                    args = encode_command(ffmpeg, path, info, video, settings, temporary)
                    log(timing.prediction_text(timing.predict(observed, facts, length)), flush=True)
                    log(f"Encoding: {path.name}", flush=True)
                    try:
                        from .progress import encode_progress

                        with timing.measured("encode", facts, length, log, observed):
                            encode_progress(
                                args,
                                float(info["format"]["duration"]),
                                stop_requested,
                                check_storage=check_storage,
                                visible=bool(job and job.get("progress")),
                                log=log,
                            )
                        restore_boxes(path, temporary, settings)
                        log("Verifying complete output...", flush=True)
                        with timing.measured("verification", facts, length, log, observed):
                            verify_archive(temporary, path, settings, ffmpeg, ffprobe)
                    except (RuntimeError, ValueError) as error:
                        record.update(status="failed", error=str(error))
                        save(manifest_path, manifest)
                        if not job or not job.get("continue_on_error"):
                            raise
                        check_storage()
                        log(f"Failed; original kept: {error}", flush=True)
                        continue
                else:
                    check_unfinished(output, finished)
                    verify_archive(output, path, settings, ffmpeg, ffprobe)
                    if temporary.exists() and temporary.samefile(output):
                        temporary.unlink()  # publish() was interrupted between link and unlink.
                if not matches(path, original_hash):
                    raise ValueError("Source changed during encoding")
                result = temporary if encode else output
                source_bytes = path.stat().st_size
                output_bytes = result.stat().st_size
                record["saving"] = (source_bytes - output_bytes) / source_bytes
                record["source_bytes"] = source_bytes
                record["output_bytes"] = output_bytes
                record.update(source_facts(info))
                if meets_minimum_saving(
                    source_bytes, output_bytes, settings.get("minimum_saving", MINIMUM_SAVING)
                ):
                    if encode:
                        # Saved before the move, so a restart can tell this file from any other.
                        record["output_hash"] = file_hash(temporary)
                        save(manifest_path, manifest)
                        publish(temporary, output)
                    record["status"] = "verified"
                    record["archived_at"] = datetime.now(UTC).isoformat()
                else:
                    if not encode:
                        check_unfinished(output, finished)  # Verifying took a while.
                    # Still pending until it is gone, so an interruption here can resume.
                    result.unlink()
                    record["status"] = "not_worth_encoding"
                    record["output_hash"] = ""
                save(manifest_path, manifest)
                log(f"{record['status']}: {record['saving']:.1%} saved")
            manifest["last_run"] = "finished; inspect per-file outcomes"
            save(manifest_path, manifest)
        except (Exception, KeyboardInterrupt) as error:
            manifest["last_run"] = (
                "interrupted" if isinstance(error, KeyboardInterrupt) else f"stopped: {error}"
            )
            try:
                save(manifest_path, manifest)
            except OSError:
                log("Could not save final run status; existing checkpoint retained.", flush=True)
            raise
        finally:
            refresh_summary(output_root)
    return files


class DetailedError(ValueError):
    """A refusal whose `details` name the cause and the files, so callers need not parse prose."""

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.details = details


def _legacy_replacements(
    manifest: dict[str, Any], output_root: Path, ffmpeg: str, ffprobe: str
) -> list[dict[str, Any]]:
    """Check every verified record of an archive made without a job, as deletion requires."""
    settings = manifest["settings"]
    validate_settings(settings)
    if manifest["version"] != 1 or manifest["output_root"] != str(output_root):
        raise ValueError("Invalid cleanup manifest")
    source_root = safe(Path(manifest["source_root"]))
    if source_root == output_root or source_root.is_relative_to(output_root):
        raise ValueError("Invalid cleanup source root")
    items, blocked = [], []
    seen: dict[str, list[Path]] = {}
    for record in manifest["records"]:
        if record["status"] != "verified":
            continue
        try:
            source = safe(Path(record["source"]), source_root)
            output = safe(Path(record["output"]), output_root)
            expected = output_root / (str(source.relative_to(source_root)) + suffix(settings))
            if (
                output != expected
                or not matches(source, record["source_hash"])
                or not matches(output, record["output_hash"])
                or not named(Path(record["source"]), source_root)
                or shares_file(output, str(output), seen)
            ):
                raise ValueError("Source/output changed or path mismatch; cleanup refused")
            if not meets_minimum_saving(
                source.stat().st_size,
                output.stat().st_size,
                settings.get("minimum_saving", MINIMUM_SAVING),
            ):
                raise ValueError("Insufficient actual savings")
            verify_archive(output, source, settings, ffmpeg, ffprobe)
        except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            blocked.append({"source": record["source"], "reason": str(error)})
            continue
        items.append(
            {key: record[key] for key in ("source", "output", "source_hash", "output_hash")}
        )
    if blocked:
        raise DetailedError(
            f"{blocked[0]['reason']} ({len(blocked)} of {len(items) + len(blocked)} files failed "
            f"their checks, first {blocked[0]['source']}). Nothing was deleted.",
            cause="checks_failed",
            blocked=blocked,
            untrusted_fields=["message", "blocked[].reason"],
        )
    return items


def cleanup(
    output_root: Path,
    execute: bool,
    reviewed: bool,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
    selected_sources: list[str] | None = None,
    preview_id: str | None = None,
) -> dict[str, Any]:
    """Preview or permanently delete originals whose replacements pass every check.

    Preview and deletion run the same checks. `preview_id` names the exact files and contents
    previewed, so a deletion that passes it refuses anything else.
    """
    output_root = safe(output_root)
    path = safe(output_root / MANIFEST, output_root)

    def current() -> dict[str, Any]:
        manifest = read_manifest(output_root)
        if manifest is None:
            raise ValueError(f"No archive manifest in {output_root}")
        from .clients import require_deletable

        require_deletable(output_root, manifest)
        gaps: list[str] = []
        if "job" in manifest:
            from .acceptance import inspect_acceptance

            state = inspect_acceptance(output_root, ffmpeg, ffprobe)
            items, gaps = state["eligible"], state["gaps"]
        elif selected_sources is not None:
            raise ValueError("Selective cleanup requires an ArchiveBench job")
        else:
            items = _legacy_replacements(manifest, output_root, ffmpeg, ffprobe)
        if selected_sources is not None:
            allowed = {item["source"] for item in items}
            if (
                not selected_sources
                or len(set(selected_sources)) != len(selected_sources)
                or not set(selected_sources).issubset(allowed)
            ):
                raise ValueError("Select only currently accepted verified originals")
            items = [item for item in items if item["source"] in selected_sources]
        files = [
            {
                **{key: item[key] for key in ("source", "output", "source_hash", "output_hash")},
                "source_bytes": Path(item["source"]).stat().st_size,
                "output_bytes": Path(item["output"]).stat().st_size,
            }
            for item in items
        ]
        kind = "accepted replacements" if "job" in manifest else "verified originals"
        print(f"Cleanup review: {len(files)} {kind}. Deletion is permanent.")
        for item in files:
            print(item["source"])
        for gap in gaps:
            print(gap)
        return {
            "executed": False,
            "preview_id": fingerprint([str(output_root), files])[:16],
            "files": files,
            "reclaimable_bytes": sum(item["source_bytes"] for item in files),
            "gaps": gaps,
            "acceptance_required": "job" in manifest and not files,
            "undo": "none: deletion is permanent",
            "deleted": [],
        }

    if not execute:
        plan = current()
        print(
            "Nothing was deleted. After replacement acceptance and approval of this exact list, add "
            f"--execute --reviewed --preview-id {plan['preview_id']}."
        )
        return plan
    if not reviewed:
        raise ValueError("Explicit --reviewed is required after approving the cleanup preview")
    with locked(output_root):
        # Everything is checked again under the lock before the first deletion.
        plan = current()
        if preview_id is not None and preview_id != plan["preview_id"]:
            raise DetailedError(
                "The files changed since that preview. Nothing was deleted; preview again.",
                cause="preview_changed",
                preview_id=preview_id,
                current_preview_id=plan["preview_id"],
            )
        if plan["acceptance_required"]:
            raise ValueError("Job cleanup requires current replacement acceptance")
        manifest = json.loads(path.read_text(encoding="utf-8"))
        records = {record["source"]: record for record in manifest["records"]}
        try:
            for item in plan["files"]:
                source, output = Path(item["source"]), Path(item["output"])
                checked = identity(source)
                if not (
                    matches(source, item["source_hash"])
                    and matches(output, item["output_hash"])
                    and named(source, Path(manifest["source_root"]))
                    # Hashing takes time. This leaves only an instant to replace the original.
                    and identity(source) == checked
                ):
                    raise ValueError(f"Files changed during cleanup checks: {source}")
                source.unlink()
                plan["deleted"].append(item["source"])
                records[item["source"]]["status"] = "original_deleted"
                save(path, manifest)
        except (ValueError, OSError) as error:
            raise DetailedError(
                f"Stopped after deleting {len(plan['deleted'])} of {len(plan['files'])}: {error}",
                cause="stopped_midway",
                deleted=plan["deleted"],
                remaining=[
                    item["source"]
                    for item in plan["files"]
                    if item["source"] not in plan["deleted"]
                ],
            ) from error
        finally:
            refresh_summary(output_root)
    return {**plan, "executed": True}
