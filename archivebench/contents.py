"""Read-only preview of a finished project folder: what it holds and what each choice would free.

Groups are suggestions. Nothing here selects, encodes, approves or deletes a file.
"""

import math
import os
import re
import shutil
import stat
import subprocess
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .allocation import fit_contents, fit_lines
from .archive import EXTENSIONS, MINIMUM_SAVING, candidates, meets_minimum_saving, safe
from .choices import (
    KEEP,
    OPTIONS,
    SELECTABLE,
    decide,
    effects,
    grouped_reasons,
    make_choices,
    options_report,
    other_sizes,
    require_presets,
)
from .core import fingerprint, primary, probe
from .recording_modes import CAMERA_NOTE

GROUPS = {
    "camera_clips": "Camera clips",
    "finished_exports": "Finished exports",
    "proxies": "Proxies",
    "audio": "Audio",
    "subtitles": "Subtitles",
    "project_files": "Project files",
    "luts": "LUTs",
    "unknown": "Unknown",
}
# File types that settle the group without opening the file.
TYPES = {
    "camera_clips": ".braw .r3d .crm",
    "proxies": ".lrv .lrf",
    "audio": ".wav .flac .mp3 .aac .m4a .aif .aiff .ogg",
    "subtitles": ".srt .vtt .scc .ass .itt .ttml",
    "project_files": ".drp .drt .prproj .aep .fcpxml .edl .aaf .veg .kdenlive .otio",
    "luts": ".cube .3dl .lut .look .dctl .cdl",
}
BY_TYPE = {suffix: group for group, types in TYPES.items() for suffix in types.split()}
COMPANIONS = {".thm", ".xml", ".xmp", ".cpi", ".bim"}
ARCHIVE_MARKERS = {
    "archive-manifest.json",
    "archive-job.json",
    ".archive-reencoder.json",
    "results.json",
}
CAMERA_NAME = re.compile(
    r"C\d{4}|IMG_\d{4}|MVI_\d{4}|DJI_\d{4}.*|DJI_\d{14}_\d{4}.*|G[XHL]\d{6}|DSC_?\d{4,5}|P\d{7}|[A-Z]\d{3}_?C\d{3}.*",
    re.IGNORECASE,
)
CAMERA_FOLDERS = {"dcim", "m4root", "xdroot", "avchd"}
CAMERA_DATA = {"rtmd", "gpmd", "ctmd", "djmd", "dbgi"}
CAMERA_TAGS = {"make", "com.apple.quicktime.make", "com.android.manufacturer", CAMERA_NOTE}
EXPORT_FOLDERS = {"export", "exports", "render", "renders", "deliverables", "masters"}
EXPORT_NAME = re.compile(r"(?:^|[^a-z])(?:final|master|export|render)(?:[^a-z]|$)", re.IGNORECASE)
EDITORS = ("DaVinci Resolve", "Premiere", "Final Cut", "Media Encoder")
CONVERTERS = ("lavf", "handbrake")
# FILE_ATTRIBUTE_OFFLINE, RECALL_ON_OPEN and RECALL_ON_DATA_ACCESS: opening one downloads it.
ONLINE_ONLY = 0x1000 | 0x40000 | 0x400000
SHOWN = 20


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _look(path: Path, root: Path) -> tuple[os.stat_result | None, tuple[str, str] | None]:
    """The entry of a regular local file inside `root`, or the problem that stops its use."""
    try:
        entry = path.lstat()
        if stat.S_ISLNK(entry.st_mode) or any(
            _is_link(part) for part in (path, *path.parents) if part.is_relative_to(root)
        ):
            return None, ("link", "Linked file or folder; not followed or counted")
    except OSError as error:
        return None, ("unreadable", error.strerror or str(error))
    if not stat.S_ISREG(entry.st_mode):
        return None, ("not_a_file", "Special file; not counted")
    if getattr(entry, "st_file_attributes", 0) & ONLINE_ONLY:
        return None, ("online_only", "Stored online, not on this drive; not opened")
    return entry, None


def _scan(root: Path, rows: list[dict], problems: list[dict]) -> None:
    """Append every regular file under `root` to `rows`, and everything not counted to `problems`."""

    def problem(path: Path, kind: str, detail: str) -> None:
        problems.append(
            {"path": path.relative_to(root).as_posix(), "problem": kind, "detail": detail}
        )

    def unreadable(error: OSError) -> None:
        problem(Path(error.filename or root), "unreadable", error.strerror or str(error))

    seen: dict[tuple[int, int], str] = {}
    archives: list[Path] = []
    for folder, directories, files in root.walk(on_error=unreadable):
        if ARCHIVE_MARKERS.intersection(name.lower() for name in files):
            archives.append(folder)
        for name in sorted(directories):
            if _is_link(folder / name):
                problem(folder / name, "link", "Linked folder; not followed or counted")
                directories.remove(name)
        directories.sort()
        for name in sorted(files):
            path = folder / name
            entry, trouble = _look(path, root)
            if trouble:
                problem(path, *trouble)
            elif entry:
                relative = path.relative_to(root).as_posix()
                first = seen.setdefault((entry.st_dev, entry.st_ino), relative)
                rows.append(
                    {
                        "path": relative,
                        "bytes": entry.st_size,
                        "group": "unknown",
                        "reason": "Not examined; the scan stopped first",
                        "review": "unrecognized",
                        # A second name for the same data takes no extra space.
                        **({"same_data_as": first} if first != relative else {}),
                        "_links": entry.st_nlink,
                        "_modified": entry.st_mtime_ns,
                        "_archive": any(folder.is_relative_to(a) for a in archives),
                    }
                )


def _tags(info: dict[str, Any]) -> dict[str, str]:
    return {
        str(key).lower(): str(value)
        for part in (*info.get("streams", []), info.get("format", {}))
        for key, value in part.get("tags", {}).items()
    }


def _is_proxy_of(path: Path, usable: list[Path]) -> bool:
    """A readable full-size clip with the same name exists outside any proxy folder."""
    stem = re.sub(r"[ _.-]?proxy$|S\d\d$", "", path.stem, flags=re.IGNORECASE).casefold()
    return any(
        other.stem.casefold() in (stem, path.stem.casefold()) and not _in_proxies(other)
        for other in usable
    )


def _in_proxies(path: Path) -> bool:
    return any(part.casefold() in ("proxy", "proxies") for part in path.parts[:-1])


def _video_group(path: Path, info: dict[str, Any], usable: list[Path]) -> tuple[str, str]:
    """Suggested group and reason. One recorded fact or two agreeing name hints; else unknown."""
    if _in_proxies(path):
        if _is_proxy_of(path, usable):
            return "proxies", "In a proxy folder and named after a readable clip outside it"
        return (
            "unknown",
            "In a proxy folder, but no readable full-size clip with its name was found",
        )
    folders = {part.casefold() for part in path.parts[:-1]}
    camera, export = [], []
    if CAMERA_NAME.fullmatch(path.stem):
        camera.append("camera-style file name")
    if folders & CAMERA_FOLDERS:
        camera.append("camera card folder")
    if folders & EXPORT_FOLDERS:
        export.append("export folder")
    if EXPORT_NAME.search(path.stem):
        export.append("export-style file name")
    recorded_camera = recorded_export = False
    tags = _tags(info)
    written_by = " ".join(
        tags.get(key, "") for key in ("encoder", "software", "com.apple.quicktime.software")
    ).lower()
    data = {s.get("codec_tag_string", "").lower() for s in info["streams"]}
    if CAMERA_TAGS & tags.keys() or data & CAMERA_DATA:
        recorded_camera = True
        camera.append("camera details recorded in the file")
    if editor := next((name for name in EDITORS if name.lower() in written_by), None):
        recorded_export = True
        export.append(f"written by {editor}")
    if camera and export:
        return "unknown", "Mixed signs: " + ", ".join(camera + export)
    if camera and any(name in written_by for name in CONVERTERS):
        return "unknown", "Mixed signs: " + ", ".join([*camera, "written by a converter"])
    if recorded_camera or len(camera) > 1:
        return "camera_clips", ", ".join(camera).capitalize()
    if recorded_export or len(export) > 1:
        return "finished_exports", ", ".join(export).capitalize()
    if hints := camera + export:
        return "unknown", f"Only one weak sign: {hints[0]}"
    return "unknown", "Video with no sign of its role"


def _cache_key(path: Path, row: dict) -> tuple:
    return str(path), row["bytes"], row["_modified"]


def _recall(cache: dict[tuple, dict] | None, path: Path, row: dict) -> Callable[..., Any]:
    """Read a file once per size and modification time, so a new choice needs no second probe.

    Every fact is kept with the identity taken just before it; `forget_replaced` compares that.
    """
    from .progressive import fast_source_fingerprint

    def recall(kind: str, read: Callable[[], Any]) -> Any:
        if cache is None:
            return read()
        key = _cache_key(path, row)
        if key not in cache:
            cache[key] = {"identity": fast_source_fingerprint(path)}
        facts = cache[key]
        if kind not in facts:
            facts[kind] = read()
        return facts[kind]

    return recall


def forget_replaced(cache: dict[tuple, dict]) -> None:
    """Drop everything known about files whose data changed behind the same size and time."""
    from .progressive import fast_source_fingerprint

    for key, facts in list(cache.items()):
        try:
            same = fast_source_fingerprint(Path(key[0])) == facts["identity"]
        except OSError:
            same = False
        if not same:
            del cache[key]


def _read_video(
    root: Path, row: dict, ffprobe: str, problems: list[dict], cache: dict[tuple, dict] | None
) -> tuple[dict[str, Any] | None, str]:
    """ffprobe's result for a file with one usable video stream, or None and the reason."""
    path = root / row["path"]
    # The scan may have listed this file long ago. A small race remains until ffprobe opens it.
    _, trouble = _look(path, root)
    if trouble:
        problems.append({"path": row["path"], "problem": trouble[0], "detail": trouble[1]})
        return None, trouble[1]
    info = None
    try:
        info = _recall(cache, path, row)("probe", lambda: probe(path, ffprobe))
        video = primary(info)
        size = f"{video['width']}x{video['height']}" if "width" in video else "unknown"
        row["format"] = "/".join(
            (video["codec_name"], video.get("pix_fmt", "unknown"), path.suffix.lower()[1:], size)
        )
        return info, ""
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        row["probe_error"] = (
            "No single video stream"
            if info
            else "ffprobe is missing"
            if isinstance(error, FileNotFoundError)
            else "ffprobe could not read it"
        )
        return None, row["probe_error"]


def _classify(
    root: Path,
    rows: list[dict],
    ffprobe: str,
    problems: list[dict],
    cache: dict[tuple, dict] | None = None,
    progress: Callable[[str, int, int], None] = lambda *_: None,
) -> dict[str, dict[str, Any]]:
    """Group every row; returns ffprobe's result for each readable video."""
    # Proxies are matched against readable clips, so every video is read before any is grouped.
    videos = [
        row
        for row in rows
        if Path(row["path"]).suffix.lower() in EXTENSIONS and row["bytes"] and not row["_archive"]
    ]
    read = {}
    for number, row in enumerate(videos):
        progress("Reading videos", number, len(videos))
        read[row["path"]] = _read_video(root, row, ffprobe, problems, cache)
    usable = [Path(name) for name, (info, _) in read.items() if info]
    clips: dict[tuple[Path, str], dict] = {}
    companions = []
    for row in rows:
        path = Path(row["path"])
        suffix = path.suffix.lower()
        if row["_archive"]:
            group, reason = "unknown", "Inside an ArchiveBench run or archive folder"
        elif row["bytes"] == 0:
            group, reason = "unknown", "Empty file"
        elif suffix in BY_TYPE:
            group, reason = BY_TYPE[suffix], f"{suffix} file type"
        elif row["path"] in read:
            info, failure = read[row["path"]]
            group, reason = _video_group(path, info, usable) if info else ("unknown", failure)
            clips[path.parent, path.stem.casefold()] = row
        else:
            group, reason = "unknown", f"No group for {suffix or 'files without an extension'}"
            if suffix in COMPANIONS:
                companions.append((row, path))
        ambiguous = row["path"] in read
        row.update(
            group=group,
            reason=reason,
            review=None if group != "unknown" else "ambiguous" if ambiguous else "unrecognized",
        )
    for row, path in companions:
        # Sony names the sidecar of C0001.MP4 C0001M01.XML.
        stem = path.stem.casefold()
        clip = clips.get((path.parent, stem)) or clips.get(
            (path.parent, re.sub(r"m\d\d$", "", stem))
        )
        if clip:
            row.update(
                group=clip["group"],
                reason=f"Companion of {Path(clip['path']).name}",
                review=clip["review"],
            )
    # Linked names share one size. Count it under a name with a group, whichever was listed first.
    names: dict[str, list[dict]] = {}
    for row in rows:
        names.setdefault(row.pop("same_data_as", row["path"]), []).append(row)
    for same in names.values():
        counted = next((row for row in same if row["group"] != "unknown"), same[0])
        for row in same:
            if row is not counted:
                row["same_data_as"] = counted["path"]
    return {name: info for name, (info, _) in read.items() if info}


def _choose(rows: list[dict], choices: dict[str, Any], found: dict[str, dict]) -> None:
    """Give each row its option, or the reason it stays unchanged despite the choice."""
    for row in rows:
        option, chosen_by = decide(choices, row["path"], row["group"])
        effect = found.get(row["path"], {}).get(option, {})
        reason = None
        if option != KEEP:
            if first := row.get("same_data_as"):
                reason = f"Shares its data with {first}"
            elif row["path"] not in found:
                reason = f"The archive runner cannot encode it ({row['reason']})"
            else:
                reason = effect.get("kept_because")
        row.update(
            choice=option,
            chosen_by=chosen_by,
            kept_because=reason,
            in_copy=option != KEEP and reason is None,
            copy_bytes=effect.get("output_bytes"),
            copy_format=effect.get("format"),
        )


def _identify(
    root: Path, rows: list[dict], problems: list[dict], cache: dict[tuple, dict] | None
) -> None:
    """Remember which data each chosen file held, so that a job can refuse a replacement."""
    from .progressive import fast_source_fingerprint

    for row in rows:
        if row["in_copy"]:
            try:
                path = root / row["path"]
                row["identity"] = _recall(cache, path, row)(
                    "identity", lambda path=path: fast_source_fingerprint(path)
                )
            except OSError as error:
                detail = error.strerror or str(error)
                problems.append({"path": row["path"], "problem": "unreadable", "detail": detail})


def _recheck(root: Path, rows: list[dict], problems: list[dict]) -> None:
    reported = {problem["path"] for problem in problems}
    for row in rows:
        entry, trouble = _look(root / row["path"], root)
        if entry:
            # A link added during the scan also keeps the original's data in use.
            row["_links"] = entry.st_nlink
            if (entry.st_size, entry.st_mtime_ns) != (row["bytes"], row["_modified"]):
                trouble = "changed", "Changed during the scan; the first size is shown"
        if trouble and row["path"] not in reported:
            problems.append({"path": row["path"], "problem": trouble[0], "detail": trouble[1]})


def _drive(path: Path | None) -> dict[str, Any]:
    """Free space at an existing folder. A missing one is never mapped to a parent drive."""
    if path is None:
        return {"path": None, "status": "not_chosen", "available_bytes": None}
    try:
        return {
            "path": str(path),
            "status": "available",
            "available_bytes": shutil.disk_usage(path).free,
        }
    except OSError:
        return {"path": str(path), "status": "offline_or_missing", "available_bytes": None}


def _storage(
    root: Path,
    rows: list[dict],
    known: int,
    complete: bool,
    output: int | None,
    basis: str,
    copy_of: list[str],
    destination: Path | None,
) -> dict[str, Any]:
    def plus(*values: int | None) -> int | None:
        return None if None in values else sum(value for value in values if value is not None)

    project = known if complete else None
    copied = [row for row in rows if row["in_copy"]]
    source = sum(row["bytes"] for row in copied)
    untouched = [row for row in rows if not row["in_copy"]]
    linked = any(row["_links"] > 1 for row in copied)
    nothing = None if copied else "No video files are in the groups to copy"
    if nothing:
        output = None
    if not complete:
        blocked = "The scan is incomplete"
    elif nothing:
        blocked = nothing
    elif linked:
        blocked = "Some originals share data with another file name; deleting one may free nothing"
    elif output is None:
        blocked = "The size of the smaller copy is unknown; pass --copy-gb"
    elif not meets_minimum_saving(source, output):
        blocked = (
            f"The copy saves less than {MINIMUM_SAVING:.0%} of the originals, so the archive "
            "runner would keep them"
        )
    else:
        blocked = None
    freed = None if blocked else source
    added = 0 if nothing else output
    together = plus(project, added)

    here, there = _drive(root), _drive(destination)
    same = (
        root.stat().st_dev == destination.stat().st_dev
        if destination and there["status"] == "available"
        else None
    )
    less = None if added is None else -added
    if same:
        drives = [
            {
                "holds": "project and copy",
                **here,
                "copy_path": there["path"],
                "available_after_copy_bytes": plus(here["available_bytes"], less),
                "available_after_replacement_bytes": plus(here["available_bytes"], less, freed),
            }
        ]
    else:
        # Until the copy has a known drive, what remains here after it is unknown too.
        free = here["available_bytes"] if same is False or nothing else None
        drives = [
            {
                "holds": "project",
                **here,
                "available_after_copy_bytes": free,
                "available_after_replacement_bytes": plus(free, freed),
            },
            {
                "holds": "copy",
                **there,
                "available_after_copy_bytes": plus(there["available_bytes"], less),
                "available_after_replacement_bytes": plus(there["available_bytes"], less),
            },
        ]
    return {
        "copy_of": copy_of,
        "copied_files": len(copied),
        "copied_source_bytes": source,
        "untouched_files": len(untouched),
        "untouched_bytes": sum(row["bytes"] for row in untouched if "same_data_as" not in row),
        "output_bytes": output,
        "output_basis": "not applicable" if nothing else basis if output is not None else "unknown",
        "extra_copy": {
            "projected_project_bytes": together,
            "peak_bytes": together,
            "actual_reclaimed_bytes": 0,
            "not_applicable_because": nothing,
        },
        "replacement": {
            "requires": "Verified copies, replacement acceptance and separate approval of the exact "
            "deletion list. This preview approves nothing.",
            "unavailable_because": blocked,
            "projected_project_bytes": plus(together, -freed) if freed is not None else None,
            "peak_bytes": together,
            "potential_savings_bytes": plus(freed, less),
            "actual_reclaimed_bytes": 0,
        },
        "drives": drives,
        "basis": "File sizes, not disk allocation. Totals cover every drive together; negative free "
        "space means it does not fit. Peak is the project plus the whole copy, because "
        "originals stay until cleanup is approved; it excludes temporary files.",
    }


def _playback(
    rows: list[dict], use: str, device: str | None, checks: dict[str, str], evidence: str | None
) -> dict[str, Any]:
    formats = Counter(row["format"] for row in rows if "format" in row)
    return {
        "use": use,
        "device": device,
        "formats": [
            {
                "codec": (parts := name.split("/"))[0],
                "pixel_format": parts[1],
                "container": parts[2],
                "size": parts[3],
                "format": name,
                "files": formats[name],
                "result": checks.get(name, "unknown"),
                "evidence": evidence if name in checks else None,
                "other_sizes": other_sizes(name, checks),
            }
            for name in sorted(formats.keys() | checks.keys())
        ],
        "basis": "Your own checks on this device. A result does not cover another device, "
        "resolution, frame rate or bitrate.",
    }


def preview_contents(
    source: Path,
    *,
    copy_gb: float | None = None,
    copy_of: list[str] | None = None,
    destination: Path | None = None,
    device: str | None = None,
    playback_checks: list[str] | None = None,
    playback_evidence: str | None = None,
    use: str | None = None,
    prefer: str | None = None,
    group_choices: list[str] | None = None,
    file_choices: list[str] | None = None,
    presets: dict[str, dict[str, Any]] | None = None,
    fit_reserve_bytes: int | None = None,
    fit_floor: float | None = None,
    fit_delivery: str | None = None,
    fit_position: tuple[float, float] | None = None,
    ffprobe: str = "ffprobe",
    cache: dict[tuple, dict] | None = None,
    progress: Callable[[str, int, int], None] = lambda *_: None,
) -> dict[str, Any]:
    """Every file under `source` with a suggested group, and what each storage choice would leave.

    `prefer` is the project's option, `group_choices` and `file_choices` its NAME=OPTION
    exceptions, and `presets` one preset per option (`choices.option_presets`). Without them
    the copy covers `copy_of`. The choices stay in the result until a job is created.
    `cache` keeps what was read from unchanged files for the next call. `progress` gets a stage,
    the files done and their total.
    `fit_reserve_bytes` also proposes one option per group that fits on `destination`.
    Ctrl+C returns what was seen so far with `status` "interrupted" and unknown totals.
    """
    output = None if copy_gb is None else copy_gb * 1e9
    if output is not None and not (math.isfinite(output) and output >= 1):
        raise ValueError("--copy-gb must be a positive number of GB (1 GB = 1,000,000,000 bytes)")
    checks = {}
    for check in playback_checks or []:
        name, _, result = check.partition("=")
        if not re.fullmatch(r"[^/]+/[^/]+/[^/]+/\d+x\d+", name.lower()) or result not in (
            "plays",
            "fails",
        ):
            raise ValueError(
                f"Playback check {check!r} must be CODEC/PIXEL_FORMAT/CONTAINER/WIDTHxHEIGHT=plays "
                "or =fails, for example hevc/yuv420p10le/mov/3840x2160=fails; `playback.formats` "
                "lists this folder's"
            )
        if checks.setdefault(name.lower(), result) != result:
            raise ValueError(f"Playback checks disagree about {name}")
    if checks and not (device and playback_evidence):
        raise ValueError("A playback check needs --device and --playback-evidence")
    chosen = bool(prefer or group_choices or file_choices)
    if chosen and copy_of:
        raise ValueError("Use --copy-of or the --prefer, --group and --pick choices, not both")
    if fit_reserve_bytes is None and (fit_floor, fit_delivery, fit_position) != (None,) * 3:
        raise ValueError("--fit-floor, --fit-delivery and --fit-position need --fit-reserve-bytes")
    if fit_position and not fit_delivery:
        raise ValueError("--fit-position needs --fit-delivery")
    if fit_reserve_bytes is not None:
        if chosen:
            raise ValueError("The fit proposes the choices; leave out --prefer, --group and --pick")
        if not (destination and presets):
            raise ValueError("A fit needs --destination and a preset for the smaller files")
        if fit_reserve_bytes < 0:
            raise ValueError("--fit-reserve-bytes must be zero or more")
    choices = make_choices(
        prefer,
        group_choices,
        file_choices,
        use=use,
        device=device,
        playback=[
            {"format": name, "result": result, "evidence": str(playback_evidence)}
            for name, result in sorted(checks.items())
        ],
    )
    # A copy that is only stored does not have to play on the device.
    failed = {
        name: f"{name} does not play on {device}: {playback_evidence}"
        for name, result in checks.items()
        if result == "fails" and choices["use"] != "store"
    }
    presets = presets or {}
    require_presets(choices, presets)
    copy_of = list(dict.fromkeys(copy_of or ["camera_clips"]))
    root = safe(source)
    if not root.is_dir():
        raise NotADirectoryError(20, "Not a folder", str(source))

    rows: list[dict] = []
    problems: list[dict] = []
    # What each option would do to every video the archive runner accepts.
    found: dict[str, dict[str, dict[str, Any]]] = {}
    interrupted = False
    try:
        _scan(root, rows, problems)
        videos = _classify(root, rows, ffprobe, problems, cache, progress)
        eligible = {path.relative_to(root).as_posix() for path in candidates(root)}
        for number, row in enumerate(rows):
            progress("Checking what can become smaller", number, len(rows))
            name = row["path"]
            if (
                name in videos
                and name in eligible
                and row["group"] in SELECTABLE
                and "same_data_as" not in row
            ):
                found[name] = effects(
                    root / name,
                    row["bytes"],
                    videos[name],
                    presets,
                    failed,
                    ffprobe,
                    _recall(cache, root / name, row),
                )
        if chosen:
            _choose(rows, choices, found)
            _identify(root, rows, problems, cache)
        _recheck(root, rows, problems)
    except KeyboardInterrupt:
        interrupted = True
    if cache is not None and not interrupted:
        for key in cache.keys() - {_cache_key(root / row["path"], row) for row in rows}:
            del cache[key]
    complete = not interrupted and not problems
    if unknown := set(choices["files"]) - {row["path"] for row in rows}:
        if not interrupted:
            raise ValueError(f"No file {sorted(unknown)[0]!r} in this folder; see --files")
    rounded = None if output is None else round(output)
    basis = "given with --copy-gb"
    if chosen:
        _choose(rows, choices, found)
        copied = [row for row in rows if row["in_copy"]]
        copy_of = [group for group in GROUPS if any(row["group"] == group for row in copied)]
        sizes = [row["copy_bytes"] for row in copied]
        if rounded is None and None not in sizes:
            rounded = sum(sizes)
            basis = "estimated from the presets' own measurements, not from this footage"
    else:
        for row in rows:
            # Only formats the archive runner accepts can be copied smaller.
            row["in_copy"] = (
                row["group"] in copy_of
                and Path(row["path"]).suffix.lower() in EXTENSIONS
                and row["bytes"] > 0
                and not row["_archive"]
                and "same_data_as" not in row
            )
    counted = [row for row in rows if "same_data_as" not in row]
    known = sum(row["bytes"] for row in counted)
    report = {
        "source": str(root),
        "status": "interrupted" if interrupted else "complete" if complete else "incomplete",
        "files_seen": len(rows),
        "project_bytes": known if complete else None,
        "known_bytes": known,
        "groups": {
            group: {
                "files": sum(row["group"] == group for row in rows),
                "bytes": sum(row["bytes"] for row in counted if row["group"] == group),
            }
            for group in GROUPS
        },
        "groups_note": "Suggestions only. A group, or the lack of one, never means a file is unused or unwanted.",
        "review": sorted(
            (row for row in rows if row["review"]),
            key=lambda row: (row["review"] != "ambiguous", -row["bytes"]),
        ),
        "problems": problems,
        "probe_errors": sum("probe_error" in row for row in rows),
        "storage": _storage(
            root,
            rows,
            known,
            complete,
            rounded,
            basis,
            copy_of,
            destination,
        ),
        # Nothing saves these; creating a job from the same options does.
        "choices": choices if chosen else None,
        "chosen_but_kept": grouped_reasons(
            [
                (0 if "same_data_as" in row else row["bytes"], row["kept_because"])
                for row in rows
                if row.get("kept_because")
            ]
        ),
        "selection_id": fingerprint(
            {
                "files": sorted([r["path"], r["choice"], r.get("identity")] for r in copied),
                # The same presets that `job_parts` puts into the job.
                "settings": {r["choice"]: presets[r["choice"]]["settings"] for r in copied},
            }
        )[:16]
        if chosen
        else None,
        "options": options_report(rows, found, presets, choices),
        "playback": _playback(rows, choices["use"], device, checks, playback_evidence),
        "files": rows,
        # Names come from the folder, which anyone could have written.
        "untrusted_fields": [
            *("files[].path", "files[].reason", "review[].path", "review[].reason"),
            *("problems[].path", "files[].kept_because", "chosen_but_kept[].example"),
            *("options.*.excluded_because", "options.*.groups.*.stay_unchanged[].example"),
            "options.*.playback[].short_check",
        ],
    }
    if fit_reserve_bytes is not None:
        drive = _drive(destination)
        unknown = (
            "The scan is incomplete"
            if not complete
            else "The destination folder is offline or missing"
            if drive["available_bytes"] is None
            else None
        )
        report["fit"] = (
            {"fits": None, "unknown_because": unknown}
            if unknown
            else fit_contents(
                rows,
                found,
                presets or {},
                free_bytes=drive["available_bytes"],
                reserve_bytes=fit_reserve_bytes,
                floor=fit_floor,
                delivery=fit_delivery,
                position=fit_position,
                videos=videos,
            )
        )
        report["untrusted_fields"].append("fit.excluded[].reason")
    for row in rows:
        for key in ("_links", "_modified", "_archive"):
            del row[key]
    return report


def shorten(report: dict[str, Any]) -> dict[str, Any]:
    """The report without its file list, and with long lists cut to the first few."""
    short = {key: value for key, value in report.items() if key != "files"}
    for key in ("review", "problems"):
        short[f"{key}_count"] = len(report[key])
        short[f"{key}_truncated"] = len(report[key]) > SHOWN
        short[key] = report[key][:SHOWN]
    return short


def _size(value: int | None) -> str:
    if value is None:
        return "unknown"
    for unit, scale in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6)):
        if abs(value) >= scale:
            return f"{value / scale:,.2f} {unit}"
    return f"{value:,} B"


def _line(text: str) -> str:
    """A file name on one terminal line; names may hold control characters."""
    return "".join(c if c.isprintable() else "?" for c in text)


def _choices_text(report: dict[str, Any]) -> list[str]:
    """Each option on its own, then the user's choices."""
    lines = []
    for option in report["options"].values():
        lines.append(f"\nOption: {option['label']} (preset {_line(option['preset'])})")
        if option["excluded_because"]:
            lines.append(f"  Excluded: {_line(option['excluded_because'])}")
        for group, value in option["groups"].items():
            if value["files"]:
                lines.append(
                    f"  {GROUPS[group]}: {value['files']} files, {_size(value['source_bytes'])} -> "
                    f"{_size(value['output_bytes'])}, possible saving "
                    f"{_size(value['potential_savings_bytes'])}; "
                    f"{value['fewer_pixels_files']} files lose pixels"
                )
                if value["output_bytes"] is not None and value["unmeasured_footage_files"]:
                    lines.append(
                        f"    {value['unmeasured_footage_files']} of these files do not match "
                        "footage the preset was measured on"
                    )
            for kept in value["stay_unchanged"]:
                fix = f" Fix: {kept['fix']}." if kept["fix"] else ""
                lines.append(
                    f"  {GROUPS[group]}: {kept['files']} files, {_size(kept['bytes'])} would stay "
                    f"unchanged: {_line(kept['example'])}.{fix}"
                )
        lines += [
            f"  {name.replace('_', ' ').capitalize()}: {fact}."
            for name, fact in option["keeps"].items()
        ]
        for item in option["playback"]:
            device = _line(item["device"] or "unknown device")
            lines.append(
                f"  Plays as {item['format']} on {device}: {item['result']}"
                + (f" ({item['other_sizes']})" if item["other_sizes"] else "")
            )
            if item["short_check"]:
                lines.append(
                    f"    Short check: {_line(item['short_check']['how'])} "
                    f"Then add {item['short_check']['record']}"
                )
        lines += [f"  Note: {note['message']} {note['action']}" for note in option["editor_notes"]]
        lines.append(f"  {option['basis']}")
    choices = report["choices"]
    if choices:
        lines.append("\nYour choices (not saved; change them freely until you create a job):")
        lines.append(f"  Project: {OPTIONS[choices['project']]}")
        lines += [
            f"  {GROUPS[group]}: {OPTIONS[option]}" for group, option in choices["groups"].items()
        ]
        lines += [
            f"  {_line(name)}: {OPTIONS[option]}" for name, option in choices["files"].items()
        ]
        lines += [
            f"  {kept['files']} chosen files, {_size(kept['bytes'])}, stay unchanged: "
            f"{_line(kept['example'])}"
            for kept in report["chosen_but_kept"]
        ]
    return lines


def contents_text(report: dict[str, Any]) -> str:
    """The same report for a person. Shows every file when the report still has its file list."""
    storage = report["storage"]
    extra, replacement = storage["extra_copy"], storage["replacement"]
    lines = [f"Project: {report['source']}"]
    if report["status"] == "complete":
        lines.append(f"Total: {_size(report['project_bytes'])} in {report['files_seen']} files")
    else:
        lines.append(
            f"INCOMPLETE ({report['status']}): total unknown, "
            f"{_size(report['known_bytes'])} in {report['files_seen']} files seen during the scan"
        )
    lines.append("\nSuggested groups (check them; a group never means unused):")
    lines += [
        f"  {GROUPS[group]:<17}{value['files']:>6} files  {_size(value['bytes']):>12}"
        for group, value in report["groups"].items()
    ]

    def listing(title: str, key: str, describe) -> None:
        total = report.get(f"{key}_count", len(report[key]))
        if total:
            lines.append(f"\n{title}: {total}")
            lines.extend(f"  {_line(describe(item))}" for item in report[key])
            if total > len(report[key]):
                lines.append(f"  ... {total - len(report[key])} more; add --files to list all")

    listing("Not fully counted", "problems", lambda p: f"{p['path']}: {p['detail']}")
    listing(
        "Review these yourself",
        "review",
        lambda r: f"{r['path']} ({_size(r['bytes'])}): {r['reason']}",
    )
    if report["probe_errors"]:
        lines.append(f"\nffprobe gave no video details for {report['probe_errors']} files.")
    lines += _choices_text(report)
    if "fit" in report:
        lines += fit_lines(report["fit"], _size, GROUPS)
    names = ", ".join(GROUPS[group].lower() for group in storage["copy_of"]) or "nothing"
    not_applicable = extra["not_applicable_because"]
    lines += [
        "\nStorage choices (nothing has been changed or approved):",
        f"  Smaller copy of: {names}: {storage['copied_files']} files, "
        f"{_size(storage['copied_source_bytes'])}; copy size "
        + (
            "not applicable"
            if not_applicable
            else f"{_size(storage['output_bytes'])} ({storage['output_basis']})"
            if storage["output_bytes"] is not None
            else "unknown"
        ),
        f"  Left untouched: {storage['untouched_files']} files, {_size(storage['untouched_bytes'])}",
        f"  1. Keep everything and add the copy: {_size(extra['projected_project_bytes'])} "
        f"occupied, peak {_size(extra['peak_bytes'])}, reclaimed "
        f"{_size(extra['actual_reclaimed_bytes'])}",
        *([f"     Not applicable: {not_applicable}"] if not_applicable else []),
        f"  2. Replace originals later: {_size(replacement['projected_project_bytes'])} occupied, "
        f"peak {_size(replacement['peak_bytes'])}, possible saving "
        f"{_size(replacement['potential_savings_bytes'])}, reclaimed so far "
        f"{_size(replacement['actual_reclaimed_bytes'])}",
        f"     Requires: {replacement['requires']}",
    ]
    if replacement["unavailable_because"]:
        lines.append(f"     Not available: {replacement['unavailable_because']}")
    for drive in storage["drives"]:
        where = drive["path"] or "no folder chosen"
        lines.append(
            f"  Free space for {drive['holds']} ({where}, {drive['status'].replace('_', ' ')}): "
            f"now {_size(drive['available_bytes'])}, "
            f"after 1 {_size(drive['available_after_copy_bytes'])}, "
            f"after 2 {_size(drive['available_after_replacement_bytes'])}"
        )
    lines.append(f"  {storage['basis']}")
    playback = report["playback"]
    lines.append(
        f"\nPlayback on {_line(playback['device'] or 'unknown device')} "
        f"(intended use: {playback['use']}):"
    )
    lines += [
        f"  {item['format']}: {item['files']} files, {item['result']}"
        + (f" ({_line(item['evidence'])})" if item["evidence"] else "")
        + (f" ({item['other_sizes']})" if item["other_sizes"] else "")
        for item in playback["formats"]
    ] or ["  unknown"]
    if "files" in report:
        lines.append("\nFiles:")
        lines += [
            _line(
                f"  {r['path']} | {r['bytes']} B | {GROUPS[r['group']]} | {r['reason']}"
                + (f" | same data as {r['same_data_as']}" if "same_data_as" in r else "")
                + (f" | {OPTIONS[r['choice'] if r['in_copy'] else KEEP]}" if "choice" in r else "")
                + (f": {r['kept_because']}" if r.get("kept_because") else "")
            )
            for r in report["files"]
        ]
    return "\n".join(lines)
