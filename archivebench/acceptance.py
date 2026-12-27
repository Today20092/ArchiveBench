"""Job replacement evidence: automated checks and explicit human decisions."""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .archive import (
    MINIMUM_SAVING,
    manifest_owned,
    meets_minimum_saving,
    named,
    read_manifest,
    safe,
    shares_file,
    verify_archive,
)
from .core import fingerprint, probe, save
from .presets import resolve_settings
from .formats import retention
from .hashes import matches
from .locks import locked
from .mux import suffix


def preservation_gaps(
    source: Path, info: dict[str, Any], settings: dict[str, Any] | None = None
) -> list[str]:
    gaps = []
    tags = [
        info.get("format", {}).get("tags", {}),
        *(stream.get("tags", {}) for stream in info.get("streams", [])),
    ]
    if (
        any("timecode" in key.casefold() for group in tags for key in group)
        and (settings or {}).get("timecode_mode", "reject") == "reject"
    ):
        gaps.append("Timecode requires a tested preservation/relink path; keep original")
    sidecars = [
        path.name
        for path in source.parent.iterdir()
        if path.is_file()
        and path != source
        and path.suffix.casefold() in {".xmp", ".xml", ".bim", ".cpi", ".thm"}
        and (
            path.stem.casefold() == source.stem.casefold()
            or path.name.casefold().startswith(source.name.casefold() + ".")
        )
    ]
    if sidecars:
        gaps.append("Sidecar preservation is untested; keep original: " + ", ".join(sidecars))
    return gaps


def _row(source: str, output: str, record: dict, settings: dict) -> dict[str, Any]:
    """One entry of the mapping that an acceptance is bound to."""
    return {
        "source": source,
        "output": output,
        "source_hash": record["source_hash"],
        "output_hash": record["output_hash"],
        "settings": settings,
        "retained_requirements": retention(settings),
    }


def _accepts(decisions: dict, binding: str) -> bool:
    """Whether the recorded decisions accept exactly the files that `binding` names."""

    def current_acceptance(kind):
        record = decisions.get(kind)
        return (
            isinstance(record, dict)
            and record.get("binding") == binding
            and record.get("decision") == "accept"
            and not record.get("unmet_requirements")
        )

    return (
        all(current_acceptance(kind) for kind in ("visual", "editor"))
        or (
            current_acceptance("quality-tradeoff")
            and all(
                not isinstance(decisions.get(kind), dict)
                or decisions[kind].get("binding") != binding
                or decisions[kind].get("decision") != "reject"
                or decisions["quality-tradeoff"].get("recorded_at", "")
                > decisions[kind].get("recorded_at", "")
                for kind in ("visual", "editor")
            )
        )
    ) and not any(
        isinstance(record, dict)
        and record.get("binding") == binding
        and record.get("unmet_requirements")
        for record in decisions.values()
    )


def saved_acceptance(manifest: dict[str, Any]) -> set[str]:
    """Recorded sources of the verified copies that the saved decisions still cover.

    From records alone, for reports: cleanup still needs `inspect_acceptance`, which checks files.
    """
    verified = [r for r in manifest["records"] if r["status"] == "verified"]
    if "job" not in manifest or not verified:
        return set()
    mapping = [_row(r["source"], r["output"], r, r["settings"]) for r in verified]
    binding = fingerprint({"job": manifest["job"], "mapping": mapping})
    decisions = manifest.get("replacement_acceptance", {})
    return {r["source"] for r in verified} if _accepts(decisions, binding) else set()


def inspect_acceptance(
    output_root: Path, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe"
) -> dict[str, Any]:
    from .jobs import exceptions_by_file, validate_job

    root = safe(output_root)
    manifest = read_manifest(root)
    if manifest is None:
        raise ValueError("No archive manifest in this destination")
    if "job" not in manifest:
        raise ValueError(
            "Legacy manifest: use documented --reviewed cleanup; no acceptance migration"
        )
    job = manifest["job"]
    validate_job(job)
    source_root = safe(Path(job["source_root"]))
    if (
        not manifest_owned(manifest, source_root, root, resolve_settings(job["preset"]), job)
        or job["output_root"] != str(root)
        or root == source_root
        or source_root.is_relative_to(root)
    ):
        raise ValueError("Invalid acceptance roots/manifest or settings differ from saved job")
    chosen = manifest.get("selected_sources", [r["source"] for r in manifest["records"]])
    exceptions = exceptions_by_file(
        job, [Path(value).relative_to(source_root).as_posix() for value in chosen]
    )
    mapping, seen, gaps = [], set(), []
    outputs: dict[str, list[Path]] = {}
    for record in manifest["records"]:
        if record["status"] != "verified":
            continue
        source = safe(Path(record["source"]), source_root)
        output = safe(Path(record["output"]), root)
        relative = source.relative_to(source_root).as_posix()
        if "selected_files" in job and relative not in job["selected_files"]:
            raise ValueError("Record is outside the saved file selection")
        exception = exceptions.get(relative, {})
        settings = resolve_settings(exception.get("preset", job["preset"]))
        if exception.get("action") == "keep-original" or record.get("settings") != settings:
            raise ValueError("Record settings differ from saved job/exception")
        if relative in seen or output != root / (relative + suffix(settings)):
            raise ValueError("Duplicate record or mapping mismatch")
        seen.add(relative)
        if not (matches(source, record["source_hash"]) and matches(output, record["output_hash"])):
            raise ValueError("Source/output changed; acceptance invalid")
        # A disk that ignores letter case opens a renamed file, or one file for two records.
        if not named(Path(record["source"]), source_root) or shares_file(output, relative, outputs):
            raise ValueError("File name differs from its record; acceptance invalid")
        if not meets_minimum_saving(
            source.stat().st_size,
            output.stat().st_size,
            settings.get("minimum_saving", MINIMUM_SAVING),
        ):
            raise ValueError("Insufficient actual savings")
        verify_archive(output, source, settings, ffmpeg, ffprobe)
        gaps.extend(preservation_gaps(source, probe(source, ffprobe), settings))
        mapping.append(_row(str(source), str(output), record, settings))
    binding = fingerprint({"job": job, "mapping": mapping})
    from .clients import deletion_refusal

    refusal = deletion_refusal(root, manifest)
    decisions = manifest.get("replacement_acceptance", {})

    return {
        "binding": binding,
        "mapping": mapping,
        "gaps": gaps,
        "attestations": decisions,
        "eligible": mapping if _accepts(decisions, binding) and not gaps and not refusal else [],
        **({"client_rule": refusal} if refusal else {}),
        "caveat": "Quality-tradeoff acceptance does not claim visual/editor inspection. "
        "Unknown proprietary metadata and sidecar requirements must be reported as unmet.",
    }


def record_acceptance(
    output_root: Path,
    kind: str,
    decision: str,
    reviewer: str,
    *,
    editor: str = "",
    project_copy: str = "",
    note: str = "",
    unmet_requirements: list[str] | None = None,
) -> dict[str, Any]:
    if kind not in ("visual", "editor", "quality-tradeoff") or decision not in ("accept", "reject"):
        raise ValueError("Choose visual/editor/quality-tradeoff and accept/reject")
    if not reviewer.strip() or not note.strip():
        raise ValueError("Reviewer and decision note are required")
    if kind == "editor" and (not editor.strip() or not project_copy.strip()):
        raise ValueError("Named editor/version and separate project copy are required")
    unmet = unmet_requirements or []
    if not isinstance(unmet, list) or any(
        not isinstance(value, str) or not value.strip() for value in unmet
    ):
        raise ValueError("Unmet requirements must be a list of nonempty strings")
    root = safe(output_root)
    with locked(root):
        state = inspect_acceptance(root)
        if not state["mapping"]:
            raise ValueError("No verified outputs to review")
        if decision == "accept" and (state["gaps"] or unmet):
            raise ValueError("Unmet preservation requirements: keep originals")
        record = {
            "kind": kind,
            "decision": decision,
            "reviewer": reviewer,
            "note": note,
            "editor": editor,
            "project_copy": project_copy,
            "unmet_requirements": unmet,
            "binding": state["binding"],
            "mapping": state["mapping"],
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
        path = root / "archive-manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest.setdefault("replacement_acceptance", {})[kind] = record
        save(path, manifest)
        from .job_summary import refresh_summary

        refresh_summary(root)
        return record
