"""One versioned, read-only JSON explanation of a saved job or a `contents` preview, for any agent.

Eligibility and totals come from `jobs.plan_report` and `contents.preview_contents`; nothing is
decided here. The document is built field by field, so a new field of those reports stays out until
it is added. Without `full_paths` it holds no path, file name or other text that a user or a file
wrote.
"""

import json
import re
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from . import evidence, programs
from .acceptance import saved_acceptance
from .archive import MANIFEST, read_manifest
from .contents import preview_contents
from .jobs import inspect_job, keep_reason, plan_report, suitability_decision

CONTRACT = {"name": "archivebench.explain", "version": "1"}
OPERATIONS = {
    "job": "Explain a saved job file: each file's eligibility, the totals and the checks still due",
    "contents": "Explain a project folder preview: groups, choices and what each would free",
    "record": "Explain a finished run or archive folder: what was measured and verified, and what is "
    "unknown",
}
SETTINGS = ("encoder", "quality", "effort", "resolution", "pixel_format", "container")
SETTINGS += ("audio_mode", "timecode_mode", "data_mode", "drop_audio_tracks", "minimum_saving")


RECORD_UNITS = {
    **dict.fromkeys(("start_seconds", "seconds", "source_seconds", "session_seconds"), "seconds"),
    "objection_seconds": "seconds",
    **dict.fromkeys(("width", "height"), "pixels"),
    "frames": "frames",
    "score_every_nth_frame": "frames",
    "original_bits_per_second": "bits per second",
    "quality": "encoder quality scale",
    "minimum_saving": "fraction",
    "drop_audio_tracks": "track number",
    **dict.fromkeys(("files", "files_selected"), "files"),
    "logical_cpus": "processors",
}


def require_operation(name: str) -> None:
    if name not in OPERATIONS:
        raise ValueError(
            f"Unsupported operation {name!r}. Contract version {CONTRACT['version']} supports: "
            f"{', '.join(OPERATIONS)}. It cannot approve, run, change or delete anything."
        )


def _q(value: Any, unit: str, unknown: str = "not measured") -> dict[str, Any]:
    """A number with its unit; an unknown one is null with the reason."""
    return {
        "value": value,
        "unit": unit,
        **({"unknown_because": unknown} if value is None else {}),
    }


def _reason(message: str | None) -> str | None:
    """The stable code of a keep-original message; the message itself may name files."""
    if not message:
        return None
    if message.startswith("Shares its data with"):
        return "shares_data"
    if message.startswith("The archive runner cannot encode it"):
        return "not_encodable"
    return keep_reason(message)["reason"]


def _provenance(ffmpeg: str, ffprobe: str) -> dict[str, Any]:
    try:
        package = version("archivebench")
    except PackageNotFoundError:
        package = None
    try:
        tools: Any = {
            name: {**tool, "version": tool["version"].partition("\n")[0]}
            for name, tool in programs.toolchain(ffmpeg, ffprobe).items()
        }
        unknown = None
    except OSError, ValueError, RuntimeError:
        # The error text can hold the path of the program.
        tools, unknown = None, "FFmpeg or ffprobe is missing, or FFmpeg has no libvmaf"
    return {
        "archivebench": package,
        "tools": tools,
        **({"tools_unknown_because": unknown} if unknown else {}),
    }


def _opaque(value: Any, ids: dict[str, str], key: str = "") -> Any:
    """The facts of a saved record with a unit on every number and no hash of anyone's file."""
    if isinstance(value, dict):
        if {"name", "value", "unit"} == set(value):
            return value
        return {_opaque(k, ids): _opaque(v, ids, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_opaque(item, ids, key) for item in value]
    if isinstance(value, str) and re.search(r"[0-9a-f]{64}", value):
        return ids.setdefault(value, f"id-{len(ids) + 1}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _q(value, RECORD_UNITS.get(key, "count"))
    return value


def _leaves(value: Any, prefix: str = "") -> set[str]:
    if isinstance(value, dict) and value:
        return set().union(
            *(_leaves(v, f"{prefix}.{k}" if prefix else k) for k, v in value.items())
        )
    if isinstance(value, list) and value:
        return set().union(*(_leaves(item, f"{prefix}[]") for item in value))
    return {prefix}


def _document(
    operation: str, full_paths: bool, body: dict[str, Any], ffmpeg: str, ffprobe: str
) -> dict[str, Any]:
    document = {
        "contract": CONTRACT,
        "operation": operation,
        "supported_operations": OPERATIONS,
        "authority": {
            "approves": [],
            "starts": [],
            "note": "An explanation only. It accepts no media, approves no cleanup and starts "
            "nothing. Changes go through the archivebench commands, which check them again.",
        },
        **body,
        "provenance": _provenance(ffmpeg, ffprobe),
    }
    privacy = {
        "sent_anywhere": False,
        "form": "full-paths" if full_paths else "redacted",
        "note": "ArchiveBench sends nothing. If you give this document to an outside provider, the "
        "fields below leave this computer.",
        "withheld": []
        if full_paths
        else ["paths", "file names", "preset names", "device and playback notes", "error texts"],
    }
    document["privacy"] = privacy
    privacy["fields_that_would_leave"] = []
    privacy["fields_that_would_leave"] = sorted(_leaves(document))
    return document


def explain_job(
    job_path: Path, *, full_paths: bool = False, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe"
) -> dict[str, Any]:
    """Preflight the job as `job inspect` does, without its alternative probes, and explain it."""
    job = json.loads(job_path.read_text(encoding="utf-8"))
    plan = inspect_job(job, ffprobe, ffmpeg, alternatives=[])
    plan["suitability"] = suitability_decision(job, plan)
    plan["summary"]["acceptance_required"] = plan["suitability"]["status"] == "acceptance-required"
    report = plan_report(job, plan, files=True)
    summary, project = report["summary"], report["summary"]["project"]
    files = []
    for number, row in enumerate(sorted(report["files"], key=lambda r: r["relative"]), 1):
        estimate = row["estimates"].get("output_bytes")
        files.append(
            {
                "id": f"file-{number}",
                **({"path": row["relative"], "problems": row["gaps"]} if full_paths else {}),
                "eligibility": row["action"],
                "reason": _reason(row["gaps"][0]) if row["gaps"] else None,
                "fix": row.get("fix"),
                "exception": row["exception"],
                "compatibility": row["compatibility"],
                "footage_scope": row.get("footage_scope"),
                "size": _q(row["source_bytes"], "bytes"),
                "estimated_output": _q(
                    estimate,
                    "bytes",
                    "no preset measurement applies" if row["output"] else "kept original",
                ),
            }
        )
    totals = {
        "encode": {
            "files": _q(summary["encode"]["files"], "files"),
            "size": _q(summary["encode"]["gb"], "GB"),
        },
        "keep_original": [
            {
                "reason": group["reason"],
                "fix": group["fix"],
                "files": _q(group["files"], "files"),
                "size": _q(group["gb"], "GB"),
            }
            for group in summary["keep"]
        ],
        "project": {
            name: _q(project[name], unit, "not known for every file")
            for name, unit in (
                ("project_bytes", "bytes"),
                ("output_bytes", "bytes"),
                ("potential_savings_bytes", "bytes"),
                ("actual_reclaimed_bytes", "bytes"),
                ("scratch_bytes", "bytes"),
                ("available_bytes", "bytes"),
                ("encode_seconds", "seconds"),
                ("verification_seconds", "seconds"),
            )
        },
        "completed_deletions": _q(len(report["completed_deletions"]), "files"),
    }
    settings = {key: report["settings"][key] for key in SETTINGS if key in report["settings"]}
    for key, unit in (("quality", "encoder quality scale"), ("minimum_saving", "fraction")):
        if key in settings:
            settings[key] = _q(settings[key], unit)
    if "drop_audio_tracks" in settings:
        settings["drop_audio_tracks"] = [
            _q(n, "track number") for n in settings["drop_audio_tracks"]
        ]
    body = {
        **(
            {
                "source": job["source_root"],
                "output": job["output_root"],
                "preset_name": job["preset"].get("name"),
                "untrusted_fields": [
                    *("source", "output", "preset_name"),
                    *("eligibility[].path", "eligibility[].problems"),
                ],
            }
            if full_paths
            else {}
        ),
        "settings": settings,
        "eligibility": files,
        "totals": totals,
        "checks": {
            "suitability": plan["suitability"]["status"],
            "acceptance_required": summary["acceptance_required"],
            "visual_status": report["visual_status"],
            "current_project_validated": report["current_project_validated"],
            "compatibility": "A short probe of one frame; full verification happens at encode",
            "cleanup": "Needs a current acceptance and separate approval of the exact deletion list",
        },
        "advisories": [
            {key: item[key] for key in ("id", "severity", "category")}
            for item in report["advisories"]
        ],
    }
    return _document("job", full_paths, body, ffmpeg, ffprobe)


def explain_contents(
    source: Path,
    *,
    full_paths: bool = False,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
    **inputs: Any,
) -> dict[str, Any]:
    """`preview_contents` with the same `inputs`, explained."""
    report = preview_contents(source, ffprobe=ffprobe, **inputs)
    storage = report["storage"]
    rows = sorted(report["files"], key=lambda row: row["path"])
    ids = {row["path"]: f"file-{number}" for number, row in enumerate(rows, 1)}
    files = [
        {
            "id": ids[row["path"]],
            **(
                {
                    "path": row["path"],
                    "group_reason": row["reason"],
                    "kept_because": row.get("kept_because"),
                }
                if full_paths
                else {}
            ),
            "group": row["group"],
            "review": row["review"],
            "choice": row.get("choice"),
            "in_copy": row["in_copy"],
            "reason": _reason(row.get("kept_because")),
            "same_data_as": ids.get(row.get("same_data_as", "")),
            "size": _q(row["bytes"], "bytes"),
            "estimated_output": _q(
                row.get("copy_bytes"),
                "bytes",
                "no preset measurement applies" if row["in_copy"] else "no size for this file",
            ),
        }
        for row in rows
    ]
    incomplete = f"the scan is {report['status']}"
    size = lambda value, why: _q(value, "bytes", why)  # noqa: E731
    replacement = storage["replacement"]
    blocked = replacement["unavailable_because"] or "a needed size is unknown"
    totals = {
        "files_seen": _q(report["files_seen"], "files"),
        "project_size": size(report["project_bytes"], incomplete),
        "known_size": size(report["known_bytes"], incomplete),
        "groups": {
            name: {"files": _q(group["files"], "files"), "size": _q(group["bytes"], "bytes")}
            for name, group in report["groups"].items()
        },
        "copy": {
            "of": storage["copy_of"],
            "files": _q(storage["copied_files"], "files"),
            "source_size": size(storage["copied_source_bytes"], incomplete),
            "output_size": size(storage["output_bytes"], "the copy's size is not known"),
            "output_basis": storage["output_basis"],
            "untouched_files": _q(storage["untouched_files"], "files"),
            "untouched_size": size(storage["untouched_bytes"], incomplete),
        },
        **{
            name: {
                key.removesuffix("_bytes"): size(storage[name][key], why)
                for key in storage[name]
                if key.endswith("_bytes")
            }
            for name, why in (("extra_copy", "a needed size is unknown"), ("replacement", blocked))
        },
        "drives": [
            {
                "holds": drive["holds"],
                "status": drive["status"],
                **{
                    key.removesuffix("_bytes"): size(drive[key], "the drive or a size is unknown")
                    for key in drive
                    if key.endswith("_bytes")
                },
            }
            for drive in storage["drives"]
        ],
        "options": {
            name: {
                group: {
                    "files": _q(value["files"], "files"),
                    "source_size": _q(value["source_bytes"], "bytes"),
                    "output_size": size(value["output_bytes"], "no preset measurement applies"),
                    "potential_savings": size(
                        value["potential_savings_bytes"], "no preset measurement applies"
                    ),
                    "fewer_pixels_files": _q(value["fewer_pixels_files"], "files"),
                    "unmeasured_footage_files": _q(value["unmeasured_footage_files"], "files"),
                    "stay_unchanged": [
                        {
                            "reason": _reason(kept["example"]),
                            "files": _q(kept["files"], "files"),
                            "size": _q(kept["bytes"], "bytes"),
                        }
                        for kept in value["stay_unchanged"]
                    ],
                }
                for group, value in option["groups"].items()
            }
            for name, option in report["options"].items()
        },
    }
    body = {
        **(
            {
                "source": report["source"],
                "selection_id": report["selection_id"],
                "untrusted_fields": [
                    *("source", "eligibility[].path", "eligibility[].group_reason"),
                    "eligibility[].kept_because",
                ],
            }
            if full_paths
            else {}
        ),
        "status": report["status"],
        "eligibility": files,
        "totals": totals,
        "problems": [
            {"id": ids.get(problem["path"]), "problem": problem["problem"]}
            for problem in report["problems"]
        ],
        "checks": {
            "groups": "Suggestions only; a group never means unused or unwanted",
            "compatibility": "Not preflighted; create a job and inspect it",
            "replacement": "Needs verified copies, replacement acceptance and separate approval of "
            "the exact deletion list",
        },
    }
    return _document("contents", full_paths, body, ffmpeg, ffprobe)


def explain_record(
    path: Path, *, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe"
) -> dict[str, Any]:
    """What a finished run or archive recorded, read as `evidence import` reads it.

    From saved records alone: no media is opened, so nothing here says a file is still intact.
    """
    folder = path.parent if path.name in (MANIFEST, "results.json") else path
    if not folder.is_dir():
        raise ValueError("explain record needs a finished run or archive folder")
    ids: dict[str, str] = {}
    records = []
    for document in evidence.parse(path):
        archive = document["kind"] == "archive-job"
        rows = document["observations"]
        files: dict[str, int] = {}
        for row in rows if archive else ():
            if row["reference"].startswith(("records/", "selected/")):
                status = row["status"] or "unknown"
                files[status] = files.get(status, 0) + 1
        record = {
            "kind": document["kind"],
            "status": document["status"],
            "facts": document["facts"],
            "observations": rows,
        }
        if archive:
            manifest = read_manifest(folder)
            accepted = len(saved_acceptance(manifest)) if manifest else 0
            record |= {
                "files_by_status": {name: _q(count, "files") for name, count in files.items()},
                "files_with_saved_acceptance": _q(accepted, "files"),
            }
            record["files_by_status"] = dict(sorted(record["files_by_status"].items()))
        keep = ("files_by_status", "files_with_saved_acceptance")
        records.append(
            {k: v if k in keep else _opaque(v, ids) for k, v in record.items()}  # fmt: skip
        )
    body = {
        "records": records,
        "checks": {
            "basis": "Saved records only; no media was opened",
            "integrity": "Not checked now; `archivebench recovery check` reads the files again",
            "quality": "Scores cover the measured sections only; `unknown` lists what is missing",
            "cleanup": "Needs a current acceptance and separate approval of the exact deletion list",
        },
    }
    return _document("record", False, body, ffmpeg, ffprobe)
