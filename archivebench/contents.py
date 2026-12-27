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
from pathlib import Path
from typing import Any

from .archive import EXTENSIONS, MINIMUM_SAVING, meets_minimum_saving, safe
from .core import primary, probe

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
CAMERA_TAGS = {"make", "com.apple.quicktime.make", "com.android.manufacturer"}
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


def _read_video(
    root: Path, row: dict, ffprobe: str, problems: list[dict]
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
        info = probe(path, ffprobe)
        video = primary(info)
        row["format"] = "/".join(
            (video["codec_name"], video.get("pix_fmt", "unknown"), path.suffix.lower()[1:])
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


def _classify(root: Path, rows: list[dict], ffprobe: str, problems: list[dict]) -> None:
    # Proxies are matched against readable clips, so every video is read before any is grouped.
    read = {
        row["path"]: _read_video(root, row, ffprobe, problems)
        for row in rows
        if Path(row["path"]).suffix.lower() in EXTENSIONS and row["bytes"] and not row["_archive"]
    }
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
        "output_basis": "not applicable"
        if nothing
        else "given with --copy-gb"
        if output is not None
        else "unknown",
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
    rows: list[dict], device: str | None, checks: dict[str, str], evidence: str | None
) -> dict[str, Any]:
    formats = Counter(row["format"] for row in rows if "format" in row)
    return {
        "device": device,
        "formats": [
            {
                "codec": (parts := name.split("/"))[0],
                "pixel_format": parts[1],
                "container": parts[2],
                "format": name,
                "files": formats[name],
                "result": checks.get(name, "unknown"),
                "evidence": evidence if name in checks else None,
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
    ffprobe: str = "ffprobe",
) -> dict[str, Any]:
    """Every file under `source` with a suggested group, and what each storage choice would leave.

    Ctrl+C returns what was seen so far with `status` "interrupted" and unknown totals.
    """
    output = None if copy_gb is None else copy_gb * 1e9
    if output is not None and not (math.isfinite(output) and output >= 1):
        raise ValueError("--copy-gb must be a positive number of GB (1 GB = 1,000,000,000 bytes)")
    checks = {}
    for check in playback_checks or []:
        name, _, result = check.partition("=")
        if (
            len(name.split("/")) != 3
            or not all(name.split("/"))
            or result not in ("plays", "fails")
        ):
            raise ValueError(
                f"Playback check {check!r} must be CODEC/PIXEL_FORMAT/CONTAINER=plays or =fails, "
                "for example hevc/yuv420p10le/mov=fails; `playback.formats` lists this folder's"
            )
        if checks.setdefault(name.lower(), result) != result:
            raise ValueError(f"Playback checks disagree about {name}")
    if checks and not (device and playback_evidence):
        raise ValueError("A playback check needs --device and --playback-evidence")
    copy_of = list(dict.fromkeys(copy_of or ["camera_clips"]))
    root = safe(source)
    if not root.is_dir():
        raise NotADirectoryError(20, "Not a folder", str(source))

    rows: list[dict] = []
    problems: list[dict] = []
    interrupted = False
    try:
        _scan(root, rows, problems)
        _classify(root, rows, ffprobe, problems)
        _recheck(root, rows, problems)
    except KeyboardInterrupt:
        interrupted = True
    complete = not interrupted and not problems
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
            None if output is None else round(output),
            copy_of,
            destination,
        ),
        "playback": _playback(rows, device, checks, playback_evidence),
        "files": rows,
        # Names come from the folder, which anyone could have written.
        "untrusted_fields": [
            *("files[].path", "files[].reason", "review[].path", "review[].reason"),
            "problems[].path",
        ],
    }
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
    names = ", ".join(GROUPS[group].lower() for group in storage["copy_of"])
    not_applicable = extra["not_applicable_because"]
    lines += [
        "\nStorage choices (nothing has been changed or approved):",
        f"  Smaller copy of: {names}: {storage['copied_files']} files, "
        f"{_size(storage['copied_source_bytes'])}; copy size "
        + ("not applicable" if not_applicable else _size(storage["output_bytes"])),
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
    lines.append(f"\nPlayback on {_line(playback['device'] or 'unknown device')}:")
    lines += [
        f"  {item['format']}: {item['files']} files, {item['result']}"
        + (f" ({_line(item['evidence'])})" if item["evidence"] else "")
        for item in playback["formats"]
    ] or ["  unknown"]
    if "files" in report:
        lines.append("\nFiles:")
        lines += [
            _line(
                f"  {r['path']} | {r['bytes']} B | {GROUPS[r['group']]} | {r['reason']}"
                + (f" | same data as {r['same_data_as']}" if "same_data_as" in r else "")
            )
            for r in report["files"]
        ]
    return "\n".join(lines)
