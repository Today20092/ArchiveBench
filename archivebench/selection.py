"""Shared archive source selection and immutable job construction."""

import os
from pathlib import Path
from typing import Any

from .archive import candidates, safe
from .choices import job_parts
from .jobs import create_job, refuse_changed, resume_destination, validate_job
from .presets import with_policies


def selection_defaults(paths: list[Path]) -> tuple[Path, Path, list[tuple[Path, bool]]]:
    """Keep one stable relative-path namespace for the shared job engine."""
    paths = sorted({safe(p) for p in paths}, key=lambda p: str(p).casefold())
    if not paths or any(not p.exists() for p in paths):
        raise ValueError("Select existing folders or video files")
    if len(paths) == 1 and paths[0].is_dir():
        output, rows = project_defaults(paths[0])
        return paths[0], output, rows
    try:
        root = Path(os.path.commonpath([str(p if p.is_dir() else p.parent) for p in paths]))
    except ValueError as error:
        raise ValueError("Use a separate archive job for each source drive") from error
    files = set()
    for path in paths:
        if path.is_dir():
            files.update(candidates(path))
        elif path in candidates(path.parent):
            files.add(path)
        else:
            raise ValueError(f"Unsupported or excluded video: {path}")
    return root, root / "Archived Footage", [(p, True) for p in sorted(files)]


def project_defaults(root: Path) -> tuple[Path, list[tuple[Path, bool]]]:
    root = safe(root)
    files = candidates(root)
    original = [
        p
        for p in files
        if any(
            "".join(c for c in part.lower() if c.isalnum()) == "originalfootage"
            for part in p.relative_to(root).parts[:-1]
        )
    ]
    base = (
        root.parent
        if "".join(c for c in root.name.lower() if c.isalnum()) == "originalfootage"
        else root
    )
    return base / "Archived Footage", [(p, not original or p in original) for p in files]


def chosen_job(
    source: Path,
    output: Path,
    preview: dict[str, Any],
    presets: dict[str, dict[str, Any]],
    replace_unused: bool = False,
    client_rules: dict[str, Any] | None = None,
) -> dict:
    """A job for exactly the files and choices that a contents preview showed."""
    main, files, others = job_parts(preview, presets)
    return selected_job(
        *(source, output, main, files, {}, others),
        choices=preview["choices"],
        identities={row["path"]: row.get("identity") for row in preview["files"]},
        replace_unused=replace_unused,
        client_rules=client_rules,
    )


def selected_job(
    source: Path,
    output: Path,
    preset: Path | dict[str, Any],
    selected: list[str],
    policies: dict,
    exceptions: list[dict] | None = None,
    choices: dict[str, Any] | None = None,
    identities: dict[str, str] | None = None,
    replace_unused: bool = False,
    client_rules: dict[str, Any] | None = None,
) -> dict:
    """A job for exactly these files. `identities` are the ones a preview showed, if any.

    `replace_unused` ignores the destination's saved job; the caller knows that it never ran.
    """
    from .progressive import fast_source_fingerprint

    job = create_job(source, output, preset, exceptions)
    job.update(
        preset=with_policies(job["preset"], policies),
        selected_files=sorted(set(selected)),
        continue_on_error=True,
        progress=True,
    )
    if choices is not None:
        job["choices"] = choices
    validate_job(job)
    available = {p.relative_to(source.resolve()).as_posix() for p in candidates(source.resolve())}
    if not set(selected).issubset(available):
        raise ValueError("Selection contains missing or excluded files")
    root = Path(job["source_root"])
    job["source_identities"] = {
        name: fast_source_fingerprint(root / name) for name in job["selected_files"]
    }
    if identities is not None:
        refuse_changed(
            [n for n, seen in job["source_identities"].items() if identities.get(n) != seen],
            "the preview",
        )
    if client_rules is not None:
        from .clients import bind

        bind(job, client_rules)
    return job if replace_unused else resume_destination(job)
