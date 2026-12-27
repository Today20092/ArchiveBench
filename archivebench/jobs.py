"""Local project jobs with portable preset snapshots and explicit file exceptions."""

import copy
import json
import shutil
import subprocess
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from fractions import Fraction
from uuid import uuid4
from pathlib import Path
from typing import Any

from .advisories import _advisory, clip_summary, collect_advisories
from .archive import (
    CROP_LOST,
    MINIMUM_SAVING,
    DetailedError,
    archive,
    candidates,
    clash_warning,
    encode_command,
    manifest_owned,
    name_clashes,
    read_manifest,
    restore_boxes,
    safe,
)
from . import timing
from .camera_boxes import describe as camera_boxes
from .core import (
    crop,
    fingerprint,
    inspect_source,
    primary,
    probe,
    rotation,
    run,
    save,
    validate_output,
)
from .formats import output_video, retention
from .hashes import matches
from .planning import file_estimates, project_plan, project_text
from .presets import inspect_preset, make_preset, resolve_settings, starter_paths
from .mux import suffix, stream_gaps
from .hardware import inventory, failure_status
from .hardware_limits import check_capability, require_capability


def discover_job(output: Path) -> dict[str, Any] | None:
    """Find the immutable job beside its outputs, preferring the execution checkpoint."""
    output = safe(output)
    manifest = read_manifest(output)
    if manifest is not None:
        if "job" not in manifest:
            raise ValueError(
                "Destination contains a legacy archive; resume its original settings or choose another destination"
            )
        job = manifest["job"]
    elif (output / "archive-job.json").exists():
        job = json.loads((output / "archive-job.json").read_text(encoding="utf-8"))
    elif Path(str(output) + ".job.json").exists():
        job = json.loads(Path(str(output) + ".job.json").read_text(encoding="utf-8"))
    else:
        return None
    validate_job(job)
    if safe(Path(job["output_root"])) != output:
        raise ValueError(
            "Saved job destination differs; restore its original location or choose another destination"
        )
    return copy.deepcopy(job)


def resume_destination(job: dict[str, Any]) -> dict[str, Any]:
    """Reuse the destination snapshot only when selection and settings agree."""
    saved = discover_job(Path(job["output_root"]))
    if saved is None:
        return job

    def selection(value):
        source, output = Path(value["source_root"]), Path(value["output_root"])
        return set(
            value.get(
                "selected_files",
                [
                    p.relative_to(source).as_posix()
                    for p in candidates(source)
                    if not p.is_relative_to(output)
                ],
            )
        )

    deleted = set(completed_deletions(saved))
    if (
        saved["source_root"] != job["source_root"]
        or selection(saved) - deleted != selection(job) - deleted
    ):
        raise ValueError(
            "Destination job selection conflicts; resume the saved selection or choose another destination"
        )
    if (
        resolve_settings(saved["preset"]) != resolve_settings(job["preset"])
        or saved["exceptions"] != job["exceptions"]
    ):
        raise ValueError(
            "Destination job settings conflict; resume the saved settings or choose another destination"
        )
    if "selected_files" in job and "selected_files" not in saved:
        # The saved job would also encode every video added to the folder later.
        raise ValueError(
            "Destination holds a job without this file selection; resume that job file or choose "
            "another destination"
        )
    if "choices" in job and saved.get("choices") != job["choices"]:
        raise ValueError(
            "Destination job was saved with other choices; resume that job file or choose "
            "another destination"
        )
    if "client_rules" in job and (
        saved.get("client_rules", {}).get("rules") != job["client_rules"]["rules"]
    ):
        raise ValueError(
            "Destination job was saved with other client rules; resume that job file or choose "
            "another destination"
        )
    before = saved.get("source_identities", {})
    refuse_changed(
        [
            name
            for name, seen in job.get("source_identities", {}).items()
            if before.get(name, seen) != seen
        ],
        "the job was created",
    )
    return saved


def refuse_changed(names: list[str], when: str) -> None:
    if names:
        raise ValueError(
            f"Changed since {when}, so the choice may not fit: {', '.join(names)}. "
            "Check these files and create a new job"
        )


def require_same_sources(job: dict[str, Any], paths: list[Path]) -> None:
    """Refuse files that were replaced after they were chosen. Older jobs have no identities."""
    from .progressive import fast_source_fingerprint

    identities = job.get("source_identities", {})
    names = {path.relative_to(job["source_root"]).as_posix(): path for path in paths}
    refuse_changed(
        [
            name
            for name, path in names.items()
            if name in identities and fast_source_fingerprint(path) != identities[name]
        ],
        "the job was created",
    )


def selected_sources(
    job: dict[str, Any], source: Path, available: list[Path], deleted: dict[str, Any]
) -> list[Path]:
    """The job's files by exact name: on Linux, another letter case is another file."""
    if "selected_files" not in job:
        return available
    names = {path.relative_to(source).as_posix(): path for path in available}
    selected = {relative_path(name) for name in job["selected_files"]}
    if missing := sorted(selected - names.keys() - deleted.keys()):
        for name in names:
            if name.casefold() == missing[0].casefold():
                raise ValueError(
                    f"Selected file {missing[0]!r} is not there under that exact name; the folder "
                    f"has {name!r}. Restore the name or create a new job"
                )
        raise ValueError("Selected file missing or excluded")
    return [path for name, path in names.items() if name in selected]


def exceptions_by_file(job: dict[str, Any], names: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The exception of each of `names`, by the file's exact relative name.

    An exact name always wins. Another letter case, which jobs made on Windows may hold, counts
    only when it can mean one file. Exceptions without a file are left out.
    """
    names, alike, found = set(names), {}, {}
    for name in names:
        alike.setdefault(name.casefold(), []).append(name)
    items = [(relative_path(item["path"]), item) for item in job["exceptions"]]
    for path, item in sorted(items, key=lambda pair: pair[0] not in names):
        same = [path] if path in names else alike.get(path.casefold(), [])
        if len(same) > 1 or found.keys() & same:
            raise ValueError(
                f"Exception path {item['path']!r} could mean more than one exception or file; "
                "create a new job with the exact name"
            )
        if same and same != [path] and item["action"] == "other-resolution":
            raise ValueError(
                f"Exception path {item['path']!r} is not the exact name of {same[0]!r}; "
                "create a new job with the exact name"
            )
        found.update(dict.fromkeys(same, item))
    return found


def refuse_moved_exceptions(
    job: dict[str, Any], source: Path, output: Path, exceptions: dict[str, dict[str, Any]]
) -> None:
    """Refuse when a file that this job already listed gained or lost its exception.

    A file added later can have the exact name that an older job wrote for another one.
    """
    manifest = read_manifest(output)
    if manifest is None or manifest.get("job") != job:
        return
    listed = manifest.get("selected_sources", [r["source"] for r in manifest["records"]])
    names = [Path(value).relative_to(source).as_posix() for value in listed]
    before = exceptions_by_file(job, names)
    for name in names:
        if before.get(name) is not exceptions.get(name):
            raise ValueError(
                f"The exceptions of this job no longer fit {name!r}, because a file with nearly "
                "the same name was added or removed. Undo that, or create a new job with exact "
                "names and another destination"
            )


def completed_deletions(job: dict[str, Any]) -> dict[str, dict]:
    """Missing originals are complete only when their checkpoint replacements still match."""
    source, output = safe(Path(job["source_root"])), safe(Path(job["output_root"]))
    manifest = read_manifest(output)
    if manifest is None:
        return {}
    records = [
        record for record in manifest.get("records", []) if record["status"] == "original_deleted"
    ]
    if not records:
        return {}
    if not manifest_owned(manifest, source, output, resolve_settings(job["preset"]), job):
        raise ValueError(
            "Existing archive belongs to another source/settings; choose another output"
        )
    chosen = manifest.get("selected_sources", [record["source"] for record in manifest["records"]])
    exceptions = exceptions_by_file(job, [Path(p).relative_to(source).as_posix() for p in chosen])
    missing = {safe(Path(value), source) for value in chosen if not Path(value).is_file()}
    if missing - {Path(record["source"]) for record in records}:
        raise ValueError("Selected file missing or excluded")
    completed = {}
    for record in records:
        original = safe(Path(record["source"]), source)
        relative = original.relative_to(source).as_posix()
        exception = exceptions.get(relative, {})
        settings = resolve_settings(exception.get("preset", job["preset"]))
        replacement = safe(Path(record["output"]), output)
        if (
            relative in completed
            or original.exists()
            or ("selected_files" in job and relative not in job["selected_files"])
            or exception.get("action") == "keep-original"
            or record.get("settings") != settings
            or replacement != output / (relative + suffix(settings))
        ):
            raise ValueError("Deleted-original record mapping/settings do not match saved job")
        if not replacement.is_file() or not matches(replacement, record["output_hash"]):
            raise ValueError("Deleted-original replacement changed/missing")
        completed[relative] = record
    return completed


@contextmanager
def preflight_scratch(output: Path):
    parent = output
    while not parent.exists():
        parent = parent.parent
    scratch = safe(parent / f".archivebench-preflight-{uuid4().hex}", parent)
    # Inherit workspace permissions; tempfile's private ACL fails under Windows restricted tokens.
    scratch.mkdir()
    try:
        yield scratch
    finally:
        if safe(scratch, parent) != scratch:
            raise ValueError("Preflight scratch path changed")
        shutil.rmtree(scratch)


def relative_path(value: str) -> str:
    path = Path(value)
    if not value or path.is_absolute() or path.drive or ".." in path.parts or value == ".":
        raise ValueError("Exception paths must be relative files within the source root")
    return path.as_posix()


def validate_job(job: dict[str, Any]) -> None:
    if not isinstance(job, dict) or job.get("type") != "archive-job" or job.get("version") != 1:
        raise ValueError("Unsupported archive job")
    if (
        not all(
            isinstance(job.get(key), str) and job[key] for key in ("source_root", "output_root")
        )
        or not isinstance(job.get("preset"), dict)
        or not isinstance(job.get("exceptions"), list)
    ):
        raise ValueError("Job roots, preset and exceptions are required")
    resolve_settings(job["preset"])
    if "selected_files" in job:
        selected = job["selected_files"]
        if (
            not isinstance(selected, list)
            or not selected
            or any(not isinstance(p, str) for p in selected)
        ):
            raise ValueError("Select at least one relative file")
        paths = [relative_path(p) for p in selected]
        if len(set(paths)) != len(paths):
            raise ValueError("Duplicate selected file")
    if "source_identities" in job:
        identities = job["source_identities"]
        if (
            not isinstance(identities, dict)
            or set(identities) != set(job.get("selected_files", []))
            or not all(isinstance(value, str) and value for value in identities.values())
        ):
            raise ValueError("Source identities must cover exactly the selected files")
    for key in ("continue_on_error", "progress"):
        if key in job and type(job[key]) is not bool:
            raise ValueError(f"{key} must be boolean")
    if "choices" in job:
        from .choices import validate_choices

        validate_choices(job["choices"])
    if "client_rules" in job:
        from .clients import validate_bound

        validate_bound(job)
    seen = set()
    for item in job.get("exceptions", []):
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("path"), str)
            or not isinstance(item.get("action"), str)
        ):
            raise ValueError("Exceptions require a path and action")
        key = relative_path(item["path"])
        if key in seen:
            raise ValueError("Duplicate exception path")
        seen.add(key)
        if item["action"] == "other-resolution":
            if not isinstance(item.get("preset"), dict):
                raise ValueError("Other-resolution exceptions require a preset snapshot")
            base, override = resolve_settings(job["preset"]), resolve_settings(item["preset"])
            if any(
                base.get(k, default) != override.get(k, default)
                for k, default in (
                    ("minimum_saving", MINIMUM_SAVING),
                    ("container", "mkv"),
                    ("data_mode", "reject"),
                    ("timecode_mode", "reject"),
                )
            ) or retention(base) != retention(override):
                raise ValueError("Other-resolution exceptions must keep the job's file policy")
            if base.get("resolution", "original") == override.get("resolution", "original"):
                raise ValueError("Other-resolution exceptions must change the resolution")
        elif item["action"] == "stronger-setting":
            if not isinstance(item.get("preset"), dict):
                raise ValueError("Stronger-setting exceptions require a preset snapshot")
            base, override = resolve_settings(job["preset"]), resolve_settings(item["preset"])
            if any(
                base.get(k, default) != override.get(k, default)
                for k, default in (
                    ("version", 2),
                    ("encoder", None),
                    ("effort", "balanced"),
                    ("pixel_format", None),
                    ("resolution", "original"),
                    ("minimum_saving", MINIMUM_SAVING),
                    ("container", "mkv"),
                    ("data_mode", "reject"),
                    ("timecode_mode", "reject"),
                )
            ) or retention(base) != retention(override):
                raise ValueError(
                    "Stronger-setting exceptions must keep the same encoder and policy"
                )
            inverse = base["encoder"].endswith("_videotoolbox")
            if (
                override["quality"] <= base["quality"]
                if inverse
                else override["quality"] >= base["quality"]
            ):
                raise ValueError("Exception must request a stronger quality setting")
        elif item["action"] != "keep-original":
            raise ValueError("Unknown exception action")


def create_job(
    source: Path,
    output: Path,
    preset: Path | dict[str, Any],
    exceptions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    # Validate paths before reading external documents, including malformed exception paths.
    if exceptions is not None and not isinstance(exceptions, list):
        raise ValueError("Exceptions must be a list")
    for item in exceptions or []:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("path"), str)
            or item.get("action") not in ("keep-original", "stronger-setting", "other-resolution")
        ):
            raise ValueError("Exceptions require a relative path and supported action")
        relative_path(item["path"])
    source, output = safe(source), safe(output)
    if not source.is_dir() or source == output or source.is_relative_to(output):
        raise ValueError("Choose distinct source/output folders; output cannot contain source")
    document = (
        preset if isinstance(preset, dict) else json.loads(preset.read_text(encoding="utf-8"))
    )
    snapshot = (
        document
        if document.get("type") == "archive-preset"
        else make_preset(resolve_settings(document))
    )
    resolved = []
    for item in exceptions or []:
        entry = {"path": relative_path(item["path"]), "action": item["action"]}
        if entry["action"] != "keep-original":
            if not isinstance(item.get("preset"), (str, dict)):
                raise ValueError(f"{entry['action']} exceptions require a preset")
            value = item["preset"]
            override = (
                json.loads(Path(value).read_text(encoding="utf-8"))
                if isinstance(value, str)
                else value
            )
            entry["preset"] = (
                override
                if override.get("type") == "archive-preset"
                else make_preset(resolve_settings(override))
            )
        resolved.append(entry)
    job = {
        "version": 1,
        "type": "archive-job",
        "source_root": str(source),
        "output_root": str(output),
        "preset": copy.deepcopy(snapshot),
        "exceptions": resolved,
    }
    validate_job(job)
    return job


# Stable keep-original reason codes: (message fragment, code, fix). First match wins; the
# fix names the `job create` flag or step that resolves it, or None when only keeping fits.
KEEP_REASONS = (
    (
        "needs a data policy",
        "camera_data_policy",
        "--data preserve (with --container mov) or --data drop",
    ),
    ("Cover art", "cover_art", "--data drop"),
    ("Camera data preservation requires MOV", "container", "--container mov"),
    ("Timecode requires", "timecode_policy", "--timecode preserve (MOV/MP4) or --timecode drop"),
    ("Timecode preservation requires", "container", "--container mov"),
    ("Sidecar preservation", "sidecars", None),
    (
        "Variable/unknown frame rate",
        "variable_frame_rate",
        "conform to a constant frame rate first",
    ),
    ("HDR/Dolby Vision", "hdr", None),
    ("Interlaced", "interlaced", None),
    ("No video stream", "audio_only", None),
    ("Exactly one primary video", "multiple_video_streams", None),
    ("is odd;", "odd_frame_size", "choose a preset with a smaller resolution"),
    ("px limit", "encoder_size_limit", "choose a software-encoder preset"),
    (
        "unsupported; select an explicit output format",
        "pixel_format",
        "choose a preset with an explicit pixel format",
    ),
    ("rotation mismatch", "rotation", None),
    ("crop box", "crop_box", "--container mov"),
    # Preview only: the choices report uses these before a job exists.
    ("does not play", "playback", "choose another preset or --container"),
    ("save less than", "minimum_saving", None),
    ("moov atom not found", "unreadable", None),
    ("Invalid data found", "unreadable", None),
)


def keep_reason(message: str) -> dict[str, Any]:
    """Stable code and fix for a keep-original message (see KEEP_REASONS)."""
    for fragment, code, fix in KEEP_REASONS:
        if fragment in message:
            return {"reason": code, "fix": fix}
    return {"reason": "unsupported", "fix": None}


def summarize(plan: dict[str, Any]) -> dict[str, Any]:
    """Counts and GB by outcome, with keep-original files grouped by reason code."""

    def gb(rows: list[dict[str, Any]]) -> float:
        return round(sum(row["source_bytes"] for row in rows) / 1e9, 1)

    encode = [row for row in plan["files"] if row["action"] == "encode"]
    groups: dict[str, list[dict[str, Any]]] = {}
    fixes: dict[str, Any] = {}
    examples: dict[str, str] = {}
    for row in plan["files"]:
        if row["action"] == "encode":
            continue
        if row["gaps"]:
            found = keep_reason(row["gaps"][0])
            examples.setdefault(found["reason"], row["gaps"][0])
        else:
            found = {"reason": "job_exception", "fix": "remove the file from --exceptions"}
            examples.setdefault("job_exception", "Kept by a job exception")
        groups.setdefault(found["reason"], []).append(row)
        fixes[found["reason"]] = found["fix"]
    keep = [
        {
            "reason": code,
            "files": len(rows),
            "gb": gb(rows),
            "fix": fixes[code],
            "example": examples[code],
        }
        for code, rows in sorted(groups.items(), key=lambda item: -len(item[1]))
    ]
    summary: dict[str, Any] = {"encode": {"files": len(encode), "gb": gb(encode)}, "keep": keep}
    conversions: dict[tuple[str, str], int] = {}
    for row in encode:
        source = (row.get("footage") or {}).get("pix_fmt")
        target = (row.get("settings") or {}).get("pixel_format")
        if source and target and target != "source" and source != target:
            conversions[(source, target)] = conversions.get((source, target), 0) + 1
    if conversions:
        summary["pixel_format_changes"] = [
            {"from": a, "to": b, "files": n, "reduces_chroma": _chroma(b) < _chroma(a)}
            for (a, b), n in sorted(conversions.items())
        ]
    estimated = [
        row["estimates"]
        for row in encode
        if row.get("estimates", {}).get("status") == "historical-video-only"
    ]
    if estimated:
        summary["estimates"] = {
            "files": len(estimated),
            "video_gb": round(sum(e["video_bytes"] for e in estimated) / 1e9, 1),
            "encode_hours": round(sum(e["encode_seconds"] for e in estimated) / 3600, 1),
            "basis": "historical preset measurements; excludes retained streams, verification "
            "and untested footage",
        }
    if "timing" in plan:
        summary["timing"] = plan["timing"]
    if "suitability" in plan:
        summary["acceptance_required"] = plan["suitability"]["status"] == "acceptance-required"
    return summary


def size_forecast(limit: int, rows: list[dict], records: list[dict]) -> dict[str, Any]:
    """Finished archive files plus an estimate for `rows` still to encode, against a size limit.

    The estimate is the preset's measurement for that file, else the share that this job's
    finished files reached. A file without either counts as zero and is counted separately.
    """
    archived = [
        (
            record.get("source_bytes") or 0,
            # Records from before output sizes were saved.
            record["output_bytes"]
            if "output_bytes" in record
            else Path(record["output"]).stat().st_size,
        )
        for record in records
        if record["status"] in ("verified", "original_deleted")
    ]
    finished = sum(size for _, size in archived)
    originals = sum(source for source, size in archived if source)
    share = sum(size for source, size in archived if source) / originals if originals else None
    ended = {
        record["source"]
        for record in records
        if record["status"] in ("verified", "original_deleted", "not_worth_encoding")
    }
    left = [row for row in rows if row["action"] == "encode" and row["source"] not in ended]
    measured = [row["estimates"].get("output_bytes") for row in left]
    unknown = [
        row["source_bytes"] for row, size in zip(left, measured, strict=True) if size is None
    ]
    estimated = sum(size for size in measured if size is not None)
    if share is not None:
        estimated += round(sum(unknown) * share)
    total = finished + estimated
    return {
        "limit_bytes": limit,
        "finished_bytes": finished,
        "estimated_bytes": estimated,
        "total_bytes": total,
        "over_bytes": max(0, total - limit),
        "files_left": len(left),
        "files_from_finished_share": 0 if share is None else len(unknown),
        "files_without_estimate": len(unknown) if share is None else 0,
        "basis": "Archive files in the destination only. Estimates come from the preset's "
        "measurements, else from the share this job's finished files reached.",
    }


def size_text(forecast: dict[str, Any]) -> str:
    from .contents import _size

    over = forecast["over_bytes"]
    text = (
        f"Size limit {_size(forecast['limit_bytes'])}: finished files "
        f"{_size(forecast['finished_bytes'])} + estimate {_size(forecast['estimated_bytes'])} for "
        f"{forecast['files_left']} files left = {_size(forecast['total_bytes'])}, "
        + (f"{_size(over)} over the limit." if over else "within the limit.")
    )
    if count := forecast["files_from_finished_share"]:
        text += f" {count} files are estimated from this job's finished files."
    if count := forecast["files_without_estimate"]:
        text += f" {count} files have no estimate and count as zero."
    return text


def stop_over_limit(limit: int, rows: list[dict], records: list[dict]) -> None:
    """Refuse the next file when the job is forecast to pass its size limit."""
    forecast = size_forecast(limit, rows, records)
    if forecast["files_left"] and forecast["over_bytes"]:
        raise DetailedError(
            f"{size_text(forecast)} Stopped before the next file. Finished files and all originals "
            "were kept, and no setting was changed. Choose a larger limit or none and run the same "
            "job again, or create another job with other settings or fewer files.",
            cause="size_limit",
            **forecast,
        )


def _chroma(pixel_format: str) -> int:
    return 444 if "444" in pixel_format else 422 if "422" in pixel_format else 420


def summary_text(summary: dict[str, Any]) -> str:
    lines = [f"Encode: {summary['encode']['files']} files, {summary['encode']['gb']} GB"]
    for group in summary["keep"]:
        fix = f" Fix: {group['fix']}." if group["fix"] else " Keep the original."
        lines.append(
            f"Keep original ({group['reason']}): {group['files']} files, {group['gb']} GB."
            f"{fix} e.g. {group['example']}"
        )
    if not summary["keep"]:
        lines.append("Keep original: 0 files")
    for change in summary.get("pixel_format_changes", []):
        if change["reduces_chroma"]:
            lines.append(
                f"Chroma reduced: {change['files']} files {change['from']} -> {change['to']}"
            )
    if "name_clashes" in summary:
        lines.append(f"Warning: {clash_warning(summary['name_clashes'])}")
    if "copies" in summary:
        from .copies import job_copies_lines

        lines += job_copies_lines(summary["copies"])
    if "size_limit" in summary:
        lines.append(size_text(summary["size_limit"]))
    if "estimates" in summary:
        e = summary["estimates"]
        lines.append(
            f"Estimate ({e['files']} files): about {e['video_gb']} GB video, "
            f"{e['encode_hours']} h encoding; {e['basis']}"
        )
    if "timing" in summary:
        lines.append(timing.project_text(summary["timing"]))
    if "project" in summary:
        lines.append(project_text(summary["project"]))
    if summary.get("acceptance_required"):
        lines.append(
            "Acceptance required: the preset is untested on some of this footage. After the "
            "user accepts, add --accept-uncertain-suitability to job run --execute."
        )
    return "\n".join(lines)


def plan_report(job: dict[str, Any], plan: dict[str, Any], files: bool = False) -> dict[str, Any]:
    """The plan for agents: summary first, the job's settings once, per-file rows on request."""
    settings = resolve_settings(job["preset"])
    summary = plan.get("summary") or summarize(plan)
    # Files that stay original lose nothing, so they need no warning.
    clips = [row["clip"] for row in plan["files"] if row.get("clip") and row["output"]]
    est_seconds = 0.0
    est_bytes = 0
    for row in plan.get("files", []):
        est = row.get("estimates") or {}
        if est.get("encode_seconds"):
            est_seconds += float(est["encode_seconds"])
        if est.get("video_bytes"):
            est_bytes += int(est["video_bytes"])
    advisories = collect_advisories(
        clips=clips,
        encoders=[settings["encoder"]] if settings.get("encoder") else None,
        container=settings.get("container"),
        policies=settings,
        output_dir=Path(job["output_root"]) if job.get("output_root") else None,
        estimated_output_bytes=summary.get("project", {}).get("output_bytes") or est_bytes or None,
        estimated_seconds=est_seconds or None,
    )
    if "name_clashes" in summary:
        advisories.append(
            _advisory(
                "names-differ-by-case",
                "warning",
                "storage",
                "File names differ only by letter case",
                clash_warning(summary["name_clashes"]),
                "Rename one of the originals first if the archive must work on such a disk.",
            )
        )
    for item in summary.get("copies", {}).get("warnings", []):
        again = item["kind"] == "compressed_copy"
        advisories.append(
            _advisory(
                "already-compressed-copy" if again else "identical-files-selected",
                "warning",
                "quality" if again else "storage",
                "Already a compressed copy" if again else "Identical files selected",
                item["message"],
                "Check it, then keep this job or create one from the original or without the file.",
            )
        )
    report: dict[str, Any] = {
        "summary": summary,
        "settings": settings,
        **({"choices": job["choices"]} if "choices" in job else {}),
        "advisories": advisories,
        **{
            k: v for k, v in plan.items() if k not in ("files", "summary", "alternatives", "timing")
        },
    }
    if "copies" in summary:
        # File names and folders in records, which anyone could have written.
        report["untrusted_fields"] = ["summary.copies", "advisories[].message"]
    if "alternatives" in plan:
        report["alternatives"] = [
            {
                **{k: v for k, v in item.items() if k not in ("files", "preset")},
                "path": item["path"],
                **({"summary": summarize(item)} if "files" in item else {}),
            }
            for item in plan["alternatives"]
        ]
    if files:
        report["files"] = [
            {
                **{k: v for k, v in row.items() if k != "settings"},
                **(
                    {"settings": row["settings"]} if row["settings"] not in (None, settings) else {}
                ),
                **(keep_reason(row["gaps"][0]) if row["gaps"] else {}),
            }
            for row in plan["files"]
        ]
    return report


def footage_facts(video: dict[str, Any]) -> dict[str, Any]:
    """The facts a preset's historical footage scope is matched against."""
    facts = {
        key: video[key]
        for key in (
            "width",
            "height",
            "pix_fmt",
            "fps",
            "color_space",
            "color_transfer",
            "color_primaries",
        )
        if key in video
    }
    return {**facts, "fps": str(Fraction(video["avg_frame_rate"]))}


def inspect_job(
    job: dict[str, Any],
    ffprobe: str = "ffprobe",
    ffmpeg: str = "ffmpeg",
    alternatives: list[Path] | None = None,
    *,
    hardware: dict[str, Any] | None = None,
) -> dict[str, Any]:
    plan = _inspect_job(job, ffprobe, ffmpeg, alternatives, hardware)
    plan["summary"] = summarize(plan)
    if "name_clashes" in plan:
        plan["summary"]["name_clashes"] = plan.pop("name_clashes")
    plan["summary"]["project"] = project_plan(
        Path(job["source_root"]), Path(job["output_root"]), plan
    )
    return plan


def _inspect_job(job, ffprobe, ffmpeg, alternatives, hardware) -> dict[str, Any]:
    validate_job(job)
    if hardware is None:
        try:
            hardware = inventory(ffmpeg, ffprobe)
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
            hardware = {"status": "unknown", "reason": str(error)}
    source, output = safe(Path(job["source_root"])), safe(Path(job["output_root"]))
    if not source.is_dir() or source == output or source.is_relative_to(output):
        raise ValueError("Invalid job roots")
    rows = []
    observed = timing.history()
    deleted = completed_deletions(job)
    used = set(deleted)
    everything = candidates(source)
    # Files outside the selection count too, or their exception could move to another file.
    exceptions = exceptions_by_file(
        job, [*deleted, *(path.relative_to(source).as_posix() for path in everything)]
    )
    refuse_moved_exceptions(job, source, output, exceptions)
    available = selected_sources(job, source, everything, deleted)
    require_same_sources(job, available)
    for path in available:
        if path.is_relative_to(output):
            continue
        relative = path.relative_to(source).as_posix()
        item = exceptions.get(relative, {})
        used.add(relative)
        settings = resolve_settings(item.get("preset", job["preset"]))
        destination = safe(output / (relative + suffix(settings)), output)
        row: dict[str, Any] = {
            "source": str(path),
            "source_bytes": path.stat().st_size,
            "relative": relative,
            # Every exception except keep-original is encoded, with its own settings.
            "action": "keep-original" if item.get("action") == "keep-original" else "encode",
            "exception": item.get("action"),
            "output": str(destination),
            "settings": settings,
            "compatibility": "not-probed",
            "gaps": [],
            "estimates": {"status": "unknown"},
        }
        if row["action"] == "keep-original":
            row.update(output=None, settings=None, compatibility="not-required")
        else:
            try:
                info = probe(path, ffprobe)
                from .acceptance import preservation_gaps

                gaps = preservation_gaps(path, info, settings)
                if gaps:
                    raise ValueError("; ".join(gaps))
                gaps = stream_gaps(info, settings)
                if gaps:
                    raise ValueError("; ".join(gaps))
                videos = sum(
                    stream["codec_type"] == "video"
                    and not stream.get("disposition", {}).get("attached_pic")
                    for stream in info["streams"]
                )
                if not videos:
                    raise ValueError("The file has no video, only sound or a cover picture")
                if videos != 1:
                    raise ValueError("Multiple video streams require a tested preservation path")
                row["clip"] = clip_summary(path, primary(info), info)
                video = inspect_source(path, 0, min(1, float(info["format"]["duration"])), ffprobe)
                characteristics = footage_facts(video)
                scope = inspect_preset(
                    item.get("preset", job["preset"]), {"footage": [characteristics]}
                )
                row.update(
                    footage=characteristics,
                    footage_scope=scope["footage_scope"],
                    sample_check=scope["sample_check"],
                )
                target = output_video(video, settings)
                row["output_size"] = [target["width"], target["height"]]
                row["capability"] = check_capability(
                    hardware, settings["encoder"], target["pix_fmt"]
                )
                require_capability(hardware, settings["encoder"], target["pix_fmt"])
                with preflight_scratch(output) as scratch:
                    probe_file = Path(scratch) / ("probe." + settings.get("container", "mkv"))
                    # Same command as the real encode, cut to one frame.
                    limit = ("-t", "0.1", "-frames:v", "1")
                    args = encode_command(ffmpeg, path, info, video, settings, probe_file, limit)
                    run(args, 30)
                    validate_output(
                        probe_file, target, settings["encoder"], target["pix_fmt"], ffprobe
                    )
                    restore_boxes(path, probe_file, settings)
                    probed = primary(probe(probe_file, ffprobe))
                    if rotation(video) != rotation(probed):
                        raise ValueError("Archive rotation mismatch")
                    if crop(video) != crop(probed):
                        raise ValueError(CROP_LOST)
                    if settings.get("data_mode") == "preserve":
                        if camera_boxes(path) != camera_boxes(probe_file):
                            raise ValueError("Camera data descriptions could not be restored")
                row["compatibility"] = (
                    "short encode/mux probe passed; full retention verification pending"
                )
                evidence = (
                    item.get("preset", job["preset"]).get("evidence", {}).get("estimates", {})
                )
                row["estimates"] = file_estimates(info, settings, evidence, row["source_bytes"])
                facts = timing.context(video, settings, hardware, path, output)
                row["timing"] = timing.predict(observed, facts, timing.clip_seconds(info))
            except (ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
                row.update(
                    action="keep-original",
                    output=None,
                    compatibility="unsupported"
                    if isinstance(error, ValueError)
                    else failure_status(str(error)),
                    gaps=[str(error)],
                )
        rows.append(row)
    if len(exceptions) != len(job["exceptions"]) or exceptions.keys() - used:
        raise ValueError("Exception path does not match an eligible source file")
    clashes = name_clashes(
        [
            Path(row["output"]).relative_to(output).as_posix()
            for row in (*rows, *deleted.values())
            if row["output"]
        ]
        if any(row["output"] for row in rows)  # Nothing to encode needs no writable folder.
        else [],
        output,
    )
    ancestor = output
    while not ancestor.exists():
        ancestor = ancestor.parent
    result: dict[str, Any] = {
        "files": rows,
        "hardware": hardware,
        "completed_deletions": list(deleted.values()),
        "timing": timing.project(rows, output),
        **({"name_clashes": clashes} if clashes else {}),
        "preflight": {
            "maximum_frames_per_file": 1,
            "timeout_seconds_per_probe": 30,
            "scratch": "job output ancestor, inherited permissions, removed after each probe",
        },
        "current_project_validated": False,
        "visual_status": "unreviewed",
        "estimates": {
            "status": "unknown"
            if any(row["estimates"]["status"] == "unknown" and row["output"] for row in rows)
            or not any(row["output"] for row in rows)
            else "historical-video-only",
            "scratch_bytes": sum(row["source_bytes"] for row in rows if row["output"]),
            "available_bytes": shutil.disk_usage(ancestor).free,
            "scratch_basis": "source-size planning allowance; output size not guaranteed",
        },
    }
    gaps = [gap for row in rows for gap in row["gaps"]]
    if (
        alternatives is None
        and gaps
        and all("Sidecar preservation" in gap or "Multiple video streams" in gap for gap in gaps)
    ):
        result["alternative_selection"] = (
            "Keep originals with sidecars or multiple video streams. No bundled preset resolves these gaps."
        )
        return result
    if alternatives is None and gaps:
        alternatives = starter_paths()
    if alternatives and gaps:
        result["alternative_selection"] = (
            "Select an alternative explicitly and preflight the new job; current job remains unchanged"
        )
        result["alternatives"] = []
        result["preflight"]["maximum_alternative_probes_per_file"] = len(alternatives)
        for path in alternatives:
            candidate = copy.deepcopy(job)
            candidate["output_root"] = str(
                output.parent / f".archivebench-alternative-{uuid4().hex}"
            )
            candidate["selected_files"] = [row["relative"] for row in rows]
            candidate.pop("source_identities", None)  # Checked above for the job itself.
            candidate.pop("client_rules", None)  # Sealed to the job; a new one is checked itself.
            candidate["exceptions"] = [
                item for name, item in exceptions.items() if name not in deleted
            ]
            document = json.loads(path.read_text(encoding="utf-8"))
            candidate["preset"] = document
            item = {"path": str(path), "preset": document}
            try:
                checked = _inspect_job(
                    candidate, ffprobe, ffmpeg, alternatives=[], hardware=hardware
                )
                item.update(
                    compatibility="short probes passed for all selected encodes"
                    if all(not row["gaps"] for row in checked["files"])
                    else "unsupported"
                    if any(row["compatibility"] == "unsupported" for row in checked["files"])
                    else "probe-failed",
                    files=checked["files"],
                    estimates=checked["estimates"],
                )
            except (ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
                item.update(
                    compatibility="unsupported"
                    if isinstance(error, ValueError)
                    else failure_status(str(error)),
                    gaps=[str(error)],
                )
            result["alternatives"].append(item)
    return result


def suitability_decision(job: dict[str, Any], plan: dict[str, Any], accept: bool = False) -> dict:
    """Consent for this selection and settings; never a visual or cleanup attestation."""
    output = safe(Path(job["output_root"]))
    path = safe(output / "suitability-acceptance.json", output)
    scope = []
    for row in plan["files"]:
        if row["output"]:
            stat = Path(row["source"]).stat()
            scope.append(
                {
                    "source": row["source"],
                    "size": stat.st_size,
                    "modified_ns": stat.st_mtime_ns,
                    "footage": row.get("footage"),
                    "footage_scope": row.get("footage_scope"),
                    "settings": row["settings"],
                }
            )
    binding = fingerprint({"job": job, "scope": scope})
    required = any(row.get("footage_scope") != "matches historical scope" for row in scope)
    recorded = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(recorded, dict):
        raise ValueError("Invalid suitability acceptance record")
    if not accept and recorded.get("status") == "accepted-uncertain":
        previous = recorded.get("scope", [])
        deleted = {item["source"] for item in plan.get("completed_deletions", [])}
        if (
            isinstance(previous, list)
            and all(
                isinstance(item, dict) and isinstance(item.get("source"), str) for item in previous
            )
            and recorded.get("binding") == fingerprint({"job": job, "scope": previous})
            and [item for item in previous if item["source"] not in deleted] == scope
        ):
            return recorded
    if accept and required:
        recorded = {
            "status": "accepted-uncertain",
            "binding": binding,
            "scope": scope,
            "note": "Explicit suitability acceptance; no visual review or deletion approval",
        }
        save(path, recorded)
    if required:
        return (
            recorded
            if recorded.get("binding") == binding and recorded.get("status") == "accepted-uncertain"
            else {"status": "acceptance-required", "binding": binding}
        )
    return {"status": "historical-scope-matches" if scope else "no-compatible-encodes"}


def run_job(
    job_path: Path,
    execute: bool = False,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
    stop_requested: Callable[[], bool] | None = None,
    accept_uncertain_suitability: bool = False,
    log: Callable[..., None] = print,
    size_limit: int | None = None,
    records: list[Path] | None = None,
) -> dict[str, Any]:
    """Preflight a saved job and, with `execute`, encode it.

    `size_limit` belongs to this run and not to the job, so another one can be chosen later.
    `records` are archives elsewhere that may know a selected file as their compressed copy.
    """
    if size_limit is not None and size_limit <= 0:
        raise ValueError("The size limit must be a positive number of bytes")
    job = json.loads(job_path.read_text(encoding="utf-8"))
    ruled = None
    if isinstance(job, dict) and "client_rules" in job:
        from .clients import check_bound, require_fit

        ruled = check_bound(job)
        if execute:
            require_fit(ruled)
    log(
        "Job preflight performs up to one frame per eligible file in temporary scratch (30-second limit per probe). "
        + (
            "Checking only the selected plan."
            if execute
            else "Incompatibilities may trigger bundled alternative probes. Full archive encoding requires --execute."
        ),
        flush=True,
    )
    plan = inspect_job(job, ffprobe, ffmpeg, alternatives=[] if execute else None)
    if stop_requested and stop_requested():
        raise KeyboardInterrupt
    plan["suitability"] = suitability_decision(job, plan, accept_uncertain_suitability)
    plan["summary"]["acceptance_required"] = plan["suitability"]["status"] == "acceptance-required"
    if ruled:
        plan["client_rules"] = ruled
        log(f"Client rules: {ruled['verdict']}", flush=True)
        for row in ruled["findings"]:
            log(f"- {row['rule']} ({row['file'] or 'job'}): {row['status']}. {row['why']}")
    if not execute:
        from .copies import job_copies

        if found := job_copies(job, records):
            plan["summary"]["copies"] = found
    if size_limit is not None:
        manifest = read_manifest(safe(Path(job["output_root"]))) or {}
        plan["summary"]["size_limit"] = size_forecast(
            size_limit, plan["files"], manifest.get("records", [])
        )
    encodes = plan["summary"]["encode"]["files"]
    log(
        summary_text(plan["summary"]) + "\n"
        f"Saved job: {job_path}\nSource: {job['source_root']}\nOutput: {job['output_root']}\n"
        "Stop retains completed records; current processing must finish stopping, and unfinished files "
        "restart from the beginning. Originals remain intact.\n"
        + (
            "Next: review incompatibility reasons; no files are ready to encode with these choices."
            if not encodes
            else "Next: review the plan and historical scope before starting. Compatibility is not quality acceptance."
        ),
        flush=True,
    )
    if execute:
        if plan["suitability"]["status"] == "acceptance-required":
            raise ValueError(
                "Accept uncertain preset suitability explicitly with --accept-uncertain-suitability after reviewing preflight"
            )
        archive(
            Path(job["source_root"]),
            Path(job["output_root"]),
            job_path,
            True,
            ffmpeg,
            ffprobe,
            job=job,
            plan=plan,
            stop_requested=stop_requested,
            log=log,
            size_limit=size_limit,
        )
    return plan
