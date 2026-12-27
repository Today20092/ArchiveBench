"""A private, rebuildable index of evidence ArchiveBench already saved.

`results.json`, `visual-reviews.json` and `archive-manifest.json` stay the source of truth: this
module only reads them, and only when the user imports them. It copies a fixed list of fields, so
paths, file names, labels, notes and error text never enter the index. The one thing the index
owns is the list of forgotten projects.
"""

import hashlib
import hmac
import json
import math
import re
import secrets
import sqlite3
import unicodedata
from collections import Counter
from collections.abc import Generator, Iterable
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import core
from .archive import MANIFEST, DetailedError
from .calibration import _profile_file
from .formats import retention
from .jobs import keep_reason
from .locks import lock_owner, locked

Row = dict[str, Any]

SCHEMA_VERSION = 1
# "ABev" in the SQLite header. It tells our file from any other database, even a damaged one.
APPLICATION_ID = 0x41426576

SCHEMA = """
CREATE TABLE scope (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL
);
CREATE TABLE document (
    id INTEGER PRIMARY KEY,
    scope_id INTEGER NOT NULL REFERENCES scope ON DELETE CASCADE,
    key TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('benchmark', 'archive-job')),
    status TEXT,
    content TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    facts TEXT NOT NULL,
    UNIQUE (scope_id, key)
);
CREATE TABLE identity (
    document_id INTEGER NOT NULL REFERENCES document ON DELETE CASCADE,
    value TEXT NOT NULL,
    PRIMARY KEY (document_id, value)
) WITHOUT ROWID;
CREATE TABLE observation (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES document ON DELETE CASCADE,
    reference TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('predicted', 'measured', 'human-judgment', 'approval')),
    status TEXT,
    event TEXT,
    source TEXT,
    section TEXT,
    setting TEXT,
    build TEXT,
    machine TEXT,
    facts TEXT NOT NULL
);
CREATE INDEX observation_document ON observation (document_id);
CREATE TABLE forgotten (
    digest TEXT PRIMARY KEY,
    what TEXT NOT NULL CHECK (what IN ('scope', 'evidence')),
    forgotten_at TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE secret (salt BLOB NOT NULL);
"""

UNITS = {
    "bytes": "B",
    "source_bytes": "B",
    "output_bytes": "B",
    "saving": "fraction of source bytes",
    "encode_seconds": "s",
    "timings": "s",
    "preparation_seconds": "s",
    "scoring_seconds": "s",
    "work_seconds": "s",
    "evaluation_seconds": "s",
    "estimated_seconds": "s",
    "vmaf": "VMAF 0-100",
    "vmaf_p5": "VMAF 0-100",
    "ssim": "SSIM 0-1",
    "xpsnr_y": "dB",
    "xpsnr_u": "dB",
    "xpsnr_v": "dB",
    "xpsnr_min": "dB",
    "video_bytes_per_second": "B per source second",
    "encode_seconds_per_second": "s per source second",
    "verification_seconds_per_second": "s per source second",
}
TRIAL_VALUES = ("bytes", "encode_seconds", "timings", "preparation_seconds", "scoring_seconds")
TRIAL_VALUES += ("work_seconds", "vmaf", "vmaf_p5", "ssim")
IDS = ("event", "source", "section", "setting", "build", "machine")


# --- Reading one field of an untrusted record. Anything unexpected becomes None, never a guess.


def _dict(value: Any) -> Row:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[Row]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _text(value: Any) -> str | None:
    """A short technical word such as an encoder or GPU name; anything path-like is refused."""
    # No slash, backslash or colon, so neither a path nor a drive letter can pass.
    known = isinstance(value, str) and re.fullmatch(r"[\w .,;+()\[\]@#&®™-]{1,160}", value)
    return value if known else None


def _number(value: Any) -> int | float | None:
    known = type(value) in (int, float) and math.isfinite(value)
    return value if known else None


def _sha(value: Any) -> str | None:
    known = isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
    return value if known else None


def _ratio(value: Any) -> str | None:
    known = isinstance(value, str) and re.fullmatch(r"\d{1,12}(/\d{1,12})?", value)
    return value if known else None


def _time(value: Any) -> str | None:
    try:
        return datetime.fromisoformat(value).isoformat()
    except TypeError, ValueError:
        return None


def _reason(message: Any) -> str:
    """A stable code; the original text can quote paths and footage metadata, so it stays out."""
    code = keep_reason(message)["reason"] if isinstance(message, str) else "not-recorded"
    return "other" if code == "unsupported" else code


def _combined(*parts: Any) -> str | None:
    """One identity for several facts, or None when any of them is unknown."""
    return None if any(part is None for part in parts) else core.fingerprint(list(parts))


def _values(row: Row, names: Iterable[str]) -> tuple[list[Row], list[str]]:
    """The recorded numbers with their units, and the names that were not recorded."""
    values, unknown = [], []
    for name in names:
        value = row.get(name)
        if isinstance(value, list):
            value = [_number(item) for item in value]
            value = value if value and None not in value else None
        else:
            value = _number(value)
        if value is None:
            unknown.append(name)
        else:
            values.append({"name": name, "value": value, "unit": UNITS[name]})
    return values, unknown


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise ValueError(f"Not a readable JSON record: {path}") from error


def _idle(folder: Path) -> None:
    # On Windows, reading a record while its run replaces it could make that run fail.
    if (folder / ".lock").exists() and lock_owner(folder)[1] is not False:
        raise FileExistsError(17, "A run is using this folder", str(folder / ".lock"))


# --- Saved records to observations. Each parser returns one document:
#     kind, status, facts, identities (what proves it is the same run) and observations.


def _observation(reference: str, kind: str, status: str | None, facts: Row, **ids: Any) -> Row:
    return {
        "reference": reference,
        "kind": kind,
        "status": status,
        **{name: ids.get(name) for name in IDS},
        "facts": facts,
    }


def _tools(tools: Row) -> tuple[Row, str | None]:
    """Version and binary hash of each tool, and one identity for the build."""
    known = {}
    for name in ("ffmpeg", "ffprobe"):
        tool = _dict(tools.get(name))
        # The full version text lists build paths; keep only the version word.
        words = str(tool.get("version", "")).split()
        version = _text(words[2]) if words[1:2] == ["version"] and len(words) > 2 else None
        known[name] = {"version": version, "sha256": _sha(tool.get("sha256"))}
    return known, _combined(*(tool["sha256"] for tool in known.values()))


def _setting(row: Row) -> tuple[Row, str | None]:
    setting = {
        "encoder": _text(row.get("encoder")),
        # Records from before effort profiles used the balanced one (see aggregate_configs).
        "effort": _text(row.get("effort", "balanced")),
        "quality": _number(row.get("quality")),
        "variant": _text(row.get("variant")),
        "pixel_format": _text(row.get("pixel_format")),
        "resolution": _text(row.get("resolution")),
        "width": _number(row.get("width")),
        "height": _number(row.get("height")),
    }
    # A variant name is only a label for the format fields beside it.
    return setting, _combined(*(value for name, value in setting.items() if name != "variant"))


def _sections(result: Row, folder: Path) -> dict[str, Row]:
    """Measured footage sections by sample id, with the identities ArchiveBench already computed."""
    prints = list(_dict(result.get("source_fingerprints")).values())
    planned = _rows(_dict(result.get("config")).get("samples"))
    sections = {}
    for sample in _rows(result.get("samples")):
        name = _text(sample.get("id"))
        if name is None:
            continue
        number = re.fullmatch(r"source-(\d{1,6})", str(sample.get("source_id")))
        position = int(number[1]) - 1 if number else -1
        source = _sha(prints[position]) if 0 <= position < len(prints) else None
        start = _number(sample.get("start"))
        tuning = re.fullmatch(r"sample-(\d{1,6})", name)
        if start is None and tuning and 0 < int(tuning[1]) <= len(planned):
            start = _number(planned[int(tuning[1]) - 1].get("start"))
        reference = None
        if re.fullmatch(r"[\w-]+", name) and (folder / name / "reference.json").is_file():
            reference = _sha(_dict(_load(folder / name / "reference.json")).get("sha256"))
        video = _dict(sample.get("video"))
        seconds = _number(sample.get("seconds"))
        identity = _combined("source", source, start, seconds)
        sections[name] = {
            "identity": identity or _combined("reference", reference),
            "identity_basis": "source" if identity else "reference" if reference else None,
            "source": f"archivebench-fast-v1:{source}" if source else None,
            "source_in_run": f"source-{position + 1}" if number else None,
            "reference_sha256": reference,
            "stage": _text(sample.get("stage", "tuning")),
            "role": _text(sample.get("role")),
            "start_seconds": start,
            "seconds": seconds,
            "source_seconds": _number(sample.get("source_seconds")),
            "time_base": _ratio(video.get("time_base")),
            "fps": _ratio(video.get("fps")),
            "frames": _number(video.get("frames")),
            "width": _number(video.get("width")),
            "height": _number(video.get("height")),
            "codec": _text(video.get("codec_name")),
            "pixel_format": _text(video.get("pix_fmt")),
            "color_transfer": _text(video.get("color_transfer")),
            "original_bits_per_second": _number(sample.get("original_bps")) or None,
        }
    return sections


def _origin(trial: Row) -> str:
    """Whether this run encoded the trial itself or copied an earlier measurement."""
    hit = trial.get("cache_hit", "miss")
    if hit in ("miss", "cache"):
        return "fresh" if hit == "miss" else "cached"
    # Rescoring overwrites the marker; only a fresh encode has its own telemetry.
    return "fresh" if "telemetry" in trial else "unknown"


def _benchmark(folder: Path) -> Row:
    _idle(folder)
    path = folder / "results.json"
    result = _load(path)
    if not isinstance(result, dict) or not isinstance(result.get("trials"), list):
        raise ValueError(f"Not an ArchiveBench results record: {path}")
    if result.get("version", 1) != 1:
        raise ValueError(f"Unsupported results version in {path}")
    config, environment = _dict(result.get("config")), _dict(result.get("environment"))
    tools, build = _tools(_dict(result.get("tools")))
    machine = _sha(environment.get("hardware_identity"))
    sections = _sections(result, folder)
    observations = []

    def add(reference: str, status: str | None, row: Row, facts: Row, kind: str = "measured"):
        setting, setting_id = _setting(row)
        name = _text(row.get("sample"))
        section = sections.get(name or "", {})
        event = None
        if status == "measured" and _sha(row.get("sha256")) and row.get("timings"):
            # The encoded bytes and the exact clock readings name one encode, wherever it is copied.
            event = _combined(row["sha256"], _values(row, ["timings"])[0] or None)
        observations.append(
            _observation(
                reference,
                kind,
                status,
                {"settings": setting, "section": name, **facts},
                event=event,
                source=section.get("source"),
                section=section.get("identity"),
                setting=setting_id,
                build=build,
                machine=machine,
            )
        )
        return event

    fresh = []
    for index, trial in enumerate(_rows(result["trials"])):
        values, unknown = _values(trial, TRIAL_VALUES)
        values += _values(trial, ("xpsnr_y", "xpsnr_u", "xpsnr_v", "xpsnr_min"))[0]
        facts = {
            "stage": _text(trial.get("stage", "tuning")),
            "origin": _origin(trial),
            "values": values,
            "encoded_sha256": _sha(trial.get("sha256")),
            "score_every_nth_frame": _number(trial.get("subsample")),
            "scoring_backend": _text(trial.get("scoring_backend")),
            "unknown": unknown,
        }
        name = _text(trial.get("id")) or f"number-{index + 1}"
        event = add(f"trials/{name}", "measured", trial, facts)
        if event and facts["origin"] == "fresh":
            fresh.append(event)
    for index, screen in enumerate(_rows(result.get("screening"))):
        values, unknown = _values(screen, ("bytes", "encode_seconds", "vmaf", "vmaf_p5", "ssim"))
        facts = {"stage": "screen", "values": values, "unknown": [*unknown, "screened seconds"]}
        add(f"screening/{index + 1}", "measured", screen, facts)
    unfinished = set()
    for index, item in enumerate(_rows(result.get("work"))):
        name = _text(item.get("id")) or f"number-{index + 1}"
        if values := _values(item, ["estimated_seconds"])[0]:
            facts = {"basis": "earlier trials in this run", "values": values, "unknown": []}
            add(f"work/{name}", "recorded", item, facts, "predicted")
        if item.get("status") != "completed":
            unfinished.add(tuple(str(item.get(k)) for k in ("sample", "variant", "encoder")))
            facts = {"stage": "tuning", "reason": _reason(item.get("reason"))}
            add(f"work/{name}", _text(item.get("status")), item, facts)
    for index, item in enumerate(_rows(result.get("skipped"))):
        # A fixed comparison lists the same failure in `work`, with more detail.
        if tuple(str(item.get(k)) for k in ("sample", "variant", "encoder")) in unfinished:
            continue
        facts = {
            "stage": _text(item.get("stage")),
            "reason": _reason(item.get("reason")),
            "final": item.get("terminal") if type(item.get("terminal")) is bool else None,
        }
        add(f"skipped/{index + 1}", "skipped", item, facts)
    for index, attempt in enumerate(_rows(_dict(result.get("discovery")).get("attempts"))):
        guesses = [
            {
                "name": name,
                "value": _number(_dict(guess).get("mean")),
                "standard_deviation": _number(_dict(guess).get("sd")),
                "unit": UNITS[name],
            }
            for name, guess in _dict(attempt.get("prediction")).items()
            if name in UNITS
        ]
        if guesses:
            facts = {"basis": "search model", "values": guesses, "unknown": []}
            add(f"discovery/{index + 1}", "recorded", attempt, facts, "predicted")

    encodes = {
        row["reference"]: row["facts"]["encoded_sha256"]
        for row in observations
        if row["reference"].startswith("trials/")
    }
    # Without its own encode a run has no proof of which run it is; only an equal record matches.
    identities = fresh or [_content({"facts": result.get("identity"), "rows": observations})]
    reviews = folder / "visual-reviews.json"
    for index, review in enumerate(_rows(_load(reviews)) if reviews.is_file() else []):
        trial = _text(review.get("trial"))
        interval, candidate = _dict(review.get("interval")), _dict(review.get("candidate"))
        objections = review.get("objections")
        known = encodes.get(f"trials/{trial}")
        facts = {
            "trial": trial,
            "method": _text(review.get("method")),
            "start_seconds": _number(interval.get("start")),
            "seconds": _number(interval.get("seconds")),
            "objection_seconds": [_number(at) for at in objections]
            if isinstance(objections, list)
            else None,
            "candidate_sha256": _sha(candidate.get("sha256")),
            "matches_trial": known == candidate.get("sha256") if known else None,
            "recorded_at": _time(review.get("time")),
            "not_copied": ["reviewer", "note"],
        }
        status = _text(review.get("decision"))
        observations.append(_observation(f"reviews/{index + 1}", "human-judgment", status, facts))

    return {
        "kind": "benchmark",
        "status": _text(result.get("status")),
        "identities": sorted(set(identities)),
        "observations": observations,
        "facts": {
            "run_identity": _sha(result.get("identity")),
            "strategy": _text(result.get("strategy", config.get("strategy", "tune"))),
            "depth": _text(config.get("depth")),
            "purpose": _text(config.get("purpose")),
            "validation_status": _text(result.get("validation_status")),
            "session_seconds": _number(result.get("session_seconds")),
            "tools": tools,
            "machine": {
                "hardware_identity": machine,
                "platform": _text(environment.get("platform")),
                "cpu": _text(environment.get("cpu")),
                "logical_cpus": _number(environment.get("logical_cpus")),
                "gpus": [
                    _text(name)
                    for name in environment.get("gpu_names") or []
                    if isinstance(name, str)
                ],
            },
            "sections": sections,
            "unknown": [
                *([] if _text(config.get("purpose")) else ["purpose"]),
                *([] if any(s["source"] for s in sections.values()) else ["source identity"]),
                "whether another source file is an independent shoot",
                "ArchiveBench version",
                "storage class and competing load",
            ],
        },
    }


SETTINGS = ("encoder", "effort", "quality", "pixel_format", "resolution", "container")
SETTINGS += ("timecode_mode", "data_mode", "minimum_saving")


def _archive_setting(settings: Row) -> tuple[Row | None, str | None]:
    if not settings:
        return None, None
    chosen = {k: settings[k] for k in SETTINGS if k in settings} | retention(settings)
    known = {
        name: [_number(track) for track in value]
        if isinstance(value, list)
        else _number(value)
        if _number(value) is not None
        else _text(value)
        for name, value in chosen.items()
    }
    return known, core.fingerprint(known)


def _archive_job(folder: Path | None, job: Row | None = None) -> Row:
    """An archive folder's manifest, or a saved job that has none yet."""
    if folder is not None:
        _idle(folder)
        manifest = _load(folder / MANIFEST)
        if not isinstance(manifest, dict) or not isinstance(manifest.get("records"), list):
            raise ValueError(f"Not an ArchiveBench archive manifest: {folder / MANIFEST}")
        if manifest.get("version") != 1:
            raise ValueError(f"Unsupported archive manifest version in {folder / MANIFEST}")
        job = _dict(manifest.get("job"))
    else:
        manifest = {"records": [], "job": job}
        job = _dict(job)
    preset = _dict(job.get("preset"))
    base, base_id = _archive_setting(
        _dict(manifest.get("settings")) or _dict(preset.get("settings")) or preset
    )
    root = manifest.get("source_root") or job.get("source_root")
    # Hashes the saved roots and choices, so it survives a moved folder and holds no path.
    identity = "job:" + core.fingerprint(
        job or [root, manifest.get("output_root"), manifest.get("settings")]
    )
    tools, build = _tools(_dict(_dict(manifest.get("hardware")).get("tools")))
    observations = []
    identities = [identity]
    done = set()
    for index, record in enumerate(_rows(manifest["records"])):
        done.add(str(record.get("source")))
        source = _sha(record.get("source_hash"))
        identities.append(f"{identity}:{index + 1}:{source}")
        settings, setting = _archive_setting(_dict(record.get("settings")))
        gaps = record.get("gaps")
        reasons = [_reason(gap) for gap in gaps] if isinstance(gaps, list) else []
        if record.get("status") == "failed":
            reasons.append(_reason(record.get("error")))
        elif record.get("status") == "keep_original" and not reasons:
            reasons.append("job_exception")
        values, unknown = _values(record, ("source_bytes", "output_bytes", "saving"))
        if "output_bytes" in unknown:
            # The runner writes a saving of 0 before it measures one.
            values = [value for value in values if value["name"] != "saving"]
            unknown = [*unknown, "saving"] if "saving" not in unknown else unknown
        facts = {
            "settings": settings if settings or job else base,
            "values": values,
            "output_sha256": _sha(record.get("output_hash")),
            "reasons": reasons,
            "scope": "whole file",
            "unknown": [*unknown, "encode seconds", "verification seconds"],
        }
        status = _text(record.get("status"))
        ids = {
            "source": f"sha256:{source}" if source else None,
            "setting": setting if settings or job else base_id,
            "build": build,
        }
        observations.append(_observation(f"records/{index + 1}", "measured", status, facts, **ids))
    selected = manifest.get("selected_sources")
    if not isinstance(selected, list):
        names = job.get("selected_files")
        # The manifest writes a selected file as an absolute source path.
        selected = (
            [str(Path(str(root)) / str(name)) for name in names]
            if isinstance(names, list)
            else None
        )
    for index, name in enumerate(selected or []):
        if str(name) not in done:
            facts = {"settings": base, "scope": "whole file", "unknown": ["source identity"]}
            observations.append(
                _observation(f"selected/{index + 1}", "measured", "unfinished", facts)
            )
    estimates = _dict(_dict(preset.get("evidence")).get("estimates"))
    rates = [name for name in UNITS if name.endswith("_per_second")]
    if values := _values(estimates, rates)[0]:
        facts = {
            "settings": base,
            "basis": "earlier benchmark saved in the preset",
            "benchmark_identity": _sha(_dict(preset.get("evidence")).get("benchmark_identity")),
            "values": values,
            "unknown": ["retained streams", "verification", "untested footage"],
        }
        observations.append(
            _observation("preset/estimates", "predicted", "recorded", facts, setting=base_id)
        )
    for kind, decision in sorted(_dict(manifest.get("replacement_acceptance")).items()):
        if _text(kind) is None or not isinstance(decision, dict):
            continue
        unmet = decision.get("unmet_requirements")
        facts = {
            "decision_kind": kind,
            "binding": _sha(decision.get("binding")),
            "files": len(_rows(decision.get("mapping"))),
            "unmet_requirements": len(unmet) if isinstance(unmet, list) else None,
            "recorded_at": _time(decision.get("recorded_at")),
            "not_copied": ["reviewer", "note", "editor", "project_copy", "unmet requirement text"],
        }
        judged = "human-judgment" if kind in ("visual", "editor") else "approval"
        status = _text(decision.get("decision"))
        observations.append(_observation(f"acceptance/{kind}", judged, status, facts))
    suitability = _dict(manifest.get("suitability_acceptance"))
    if suitability.get("status") == "accepted-uncertain":
        facts = {
            "decision_kind": "suitability",
            "binding": _sha(suitability.get("binding")),
            "files": len(_rows(suitability.get("scope"))),
            "recorded_at": None,
        }
        observations.append(_observation("suitability", "approval", "accept", facts))
    last_run = str(manifest.get("last_run") or ("not recorded" if folder else "not started"))
    return {
        "kind": "archive-job",
        # The text after these words can quote an error, so only the first word is kept.
        "status": _text(last_run.partition(":")[0].partition(";")[0]),
        "identities": identities,
        "observations": observations,
        "facts": {
            "settings": base,
            "tools_of_last_run": tools,
            "suitability": _text(suitability.get("status")),
            "files_selected": len(selected) if selected is not None else None,
            "unknown": [
                *([] if selected is not None else ["file selection"]),
                "purpose",
                "tools of earlier runs of this job",
                "whether this job replaced an earlier one with the same folders and settings",
                "whether another source file is an independent shoot",
            ],
        },
    }


def _parse(source: Path) -> list[Row]:
    """Every document at one path: a run or archive folder, one of its records, or a saved job."""
    if source.is_dir():
        found = [
            read(source)
            for name, read in (("results.json", _benchmark), (MANIFEST, _archive_job))
            if (source / name).is_file()
        ]
        if not found:
            raise ValueError(f"No results.json or {MANIFEST} directly in {source}")
        return found
    if not source.exists():
        raise FileNotFoundError(2, "Source path not found", str(source))
    if source.name in ("results.json", MANIFEST):
        return [(_benchmark if source.name == "results.json" else _archive_job)(source.parent)]
    job = _load(source)
    if not isinstance(job, dict) or job.get("type") != "archive-job":
        raise ValueError(f"Choose a run folder, an archive folder or a saved job: {source}")
    output = Path(str(job.get("output_root")))
    if (output / MANIFEST).is_file():
        if _dict(_load(output / MANIFEST)).get("job") != job:
            raise ValueError("The job's archive folder belongs to another job; import that folder")
        return [_archive_job(output)]
    return [_archive_job(None, job)]


# --- The index file.


def index_path() -> Path:
    """Beside the saved eye profile, so one setting moves all private per-user data."""
    return _profile_file().parent / "evidence.sqlite3"


def _content(value: Any) -> str:
    return core.fingerprint(value)


@contextmanager
def _connect(path: Path, mode: str = "rw") -> Generator[sqlite3.Connection]:
    uri = f"{path.absolute().as_uri()}?mode={mode}"
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        # Deleted rows are overwritten, and no copy of them goes to a temporary file.
        db.execute("PRAGMA secure_delete = ON")
        db.execute("PRAGMA temp_store = MEMORY")
        yield db


def _damaged(error: sqlite3.Error) -> bool:
    code = getattr(error, "sqlite_errorcode", None)
    # SQLITE_ERROR covers a missing table or column; the others are CORRUPT and NOTADB.
    return code is not None and code & 0xFF in (1, 11, 26)


def _state(path: Path) -> str:
    """absent, unrecognized, damaged, older, newer or ready."""
    if not path.exists():
        return "absent"
    with path.open("rb") as stream:
        header = stream.read(100)
    if not header:
        return "absent"
    if header[:16] != b"SQLite format 3\0" or (
        int.from_bytes(header[68:72], "big") != APPLICATION_ID
    ):
        return "unrecognized"
    try:
        with _connect(path) as db:
            [version] = db.execute("PRAGMA user_version").fetchone()
            if version != SCHEMA_VERSION:
                return "older" if version < SCHEMA_VERSION else "newer"
            if db.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                return "damaged"
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
            wanted = {"scope", "document", "identity", "observation", "forgotten", "secret"}
            salted = wanted <= tables and db.execute("SELECT 1 FROM secret").fetchone()
            return "ready" if salted else "damaged"
    except sqlite3.Error as error:
        if _damaged(error):
            return "damaged"
        raise OSError(f"The evidence index is busy or unreadable: {error}") from error


REBUILD = {
    "run": "archivebench --json evidence rebuild",
    "ready": True,
    "needs": [],
}


def _refuse(path: Path, state: str) -> None:
    """Explain an index that cannot be used; `ready` and `absent` pass."""
    if state in ("ready", "absent"):
        return
    if state == "unrecognized":
        raise DetailedError(
            "The file at the evidence index location was not made by ArchiveBench, or its start is "
            "damaged. Nothing was changed. Move that file away, then import again.",
            cause="index_unrecognized",
            index=str(path),
        )
    raise DetailedError(
        {
            "damaged": "The evidence index is damaged.",
            "older": "The evidence index has an older format.",
            "newer": "A newer ArchiveBench wrote the evidence index. Update ArchiveBench to use it.",
        }[state]
        + " Your runs and archive jobs are intact. Rebuild the index, then import them again.",
        cause=f"index_{state}",
        index=str(path),
        next_commands=[REBUILD],
    )


@contextmanager
def _guarded(path: Path) -> Generator[None]:
    try:
        yield
    except sqlite3.Error as error:
        if _damaged(error):
            _refuse(path, "damaged")
        raise OSError(f"The evidence index could not be used: {error}") from error


@contextmanager
def _reading() -> Generator[sqlite3.Connection | None]:
    """The index for queries, or None when nothing was imported yet."""
    path = index_path()
    state = _state(path)
    _refuse(path, state)
    if state == "absent":
        yield None
        return
    with _guarded(path), _connect(path) as db:
        yield db


@contextmanager
def _transaction(db: sqlite3.Connection) -> Generator[None]:
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if db.in_transaction:  # SQLite already rolled back after some errors, such as a full disk.
            db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def _create(db: sqlite3.Connection, salt: bytes) -> None:
    for statement in SCHEMA.split(";"):
        db.execute(statement)
    db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    db.execute("INSERT INTO secret VALUES (?)", (salt,))


@contextmanager
def _writing(path: Path) -> Generator[sqlite3.Connection]:
    """One transaction on the index, created when absent. The caller holds the folder lock."""
    state = _state(path)
    _refuse(path, state)
    with _guarded(path), _connect(path, "rwc") as db, _transaction(db):
        if state == "absent":
            _create(db, secrets.token_bytes(32))
        yield db


@contextmanager
def _alone(path: Path) -> Generator[Path]:
    """Hold the index as its only writer; gives the scratch path a rebuild uses."""
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_name(path.name + ".rebuild")
    with locked(path.parent):
        # A rebuild that crashed can leave private rows in these.
        for leftover in (scratch, scratch.with_name(scratch.name + "-journal")):
            leftover.unlink(missing_ok=True)
        yield scratch


# --- Scopes and the forget list.


def _scope_name(name: str) -> tuple[str, str]:
    """The name as shown, and the form that decides whether two names are the same."""
    shown = unicodedata.normalize("NFC", " ".join(name.split()))
    if not 1 <= len(shown) <= 80 or not shown.isprintable() or re.search(r"[/\\:]", shown):
        raise ValueError("Name the client or project in 1 to 80 characters, not with a path")
    return shown, unicodedata.normalize("NFC", shown.casefold())


def _digest(db: sqlite3.Connection, what: str, value: str) -> str:
    [salt] = db.execute("SELECT salt FROM secret").fetchone()
    if what == "scope":
        # A name is easy to guess, so make each guess slow.
        return hashlib.scrypt(value.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32).hex()
    return hmac.digest(salt, value.encode(), "sha256").hex()


def _is_forgotten(db: sqlite3.Connection, digests: Iterable[str]) -> bool:
    find = "SELECT 1 FROM forgotten WHERE digest = ?"
    return any(db.execute(find, (digest,)).fetchone() for digest in digests)


def _scope_id(db: sqlite3.Connection, name: str) -> int:
    row = db.execute("SELECT id FROM scope WHERE key = ?", (_scope_name(name)[1],)).fetchone()
    if row is None:
        raise DetailedError(
            "Nothing is indexed under that scope name.",
            cause="unknown_scope",
            next_commands=[
                {"run": "archivebench --json evidence list", "ready": True, "needs": []}
            ],
        )
    return row["id"]


# --- Commands.


def _store(db: sqlite3.Connection, scope_id: int, document: Row) -> Row:
    """Insert or update one document; returns what happened to it."""
    content = _content({key: document[key] for key in ("kind", "status", "facts", "observations")})
    new = set(document["identities"])
    result, target, key = "imported", None, ""
    known = db.execute(
        "SELECT id, key, content FROM document WHERE scope_id = ? AND kind = ? ORDER BY id",
        (scope_id, document["kind"]),
    ).fetchall()
    for row in known:
        old = {
            value
            for (value,) in db.execute(
                "SELECT value FROM identity WHERE document_id = ?", (row["id"],)
            )
        }
        # Two copies that both went further than the other are two runs that share some encodes.
        if not (new <= old or old <= new):
            continue
        target, key = row["id"], row["key"]
        result = "unchanged" if row["content"] == content else "updated"
        if new < old:
            result = "kept newer"
        break
    if result in ("imported", "updated"):
        if target is not None:
            db.execute("DELETE FROM document WHERE id = ?", (target,))
        taken = {row["key"] for row in known} - {key}
        number = 0
        while not key or key in taken:
            key = core.fingerprint([document["identities"][0], number])[:12]
            number += 1
        target = db.execute(
            "INSERT INTO document (scope_id, key, kind, status, content, imported_at, facts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                scope_id,
                key,
                document["kind"],
                document["status"],
                content,
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
                json.dumps(document["facts"], sort_keys=True),
            ),
        ).lastrowid
        db.executemany("INSERT INTO identity VALUES (?, ?)", [(target, value) for value in new])
        db.executemany(
            "INSERT INTO observation (document_id, reference, kind, status, event, source, "
            "section, setting, build, machine, facts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    target,
                    row["reference"],
                    row["kind"],
                    row["status"],
                    *(row[name] for name in IDS),
                    json.dumps(row["facts"], sort_keys=True),
                )
                for row in document["observations"]
            ],
        )
    return {
        "document": key,
        "kind": document["kind"],
        "status": document["status"],
        "result": result,
        "observations": len(document["observations"]),
    }


def _import(db: sqlite3.Connection, scope: str, documents: list[Row], readd: bool) -> list[Row]:
    name, key = _scope_name(scope)
    scope_digest = _digest(db, "scope", key)
    evidence = [
        [_digest(db, "evidence", value) for value in document["identities"]]
        for document in documents
    ]
    if readd:
        db.executemany(
            "DELETE FROM forgotten WHERE digest = ?",
            [(digest,) for digest in (scope_digest, *(d for group in evidence for d in group))],
        )
    elif _is_forgotten(db, [scope_digest]):
        raise DetailedError(
            "You asked ArchiveBench to forget that scope. Nothing was imported. Add --readd only "
            "if its owner wants it back.",
            cause="forgotten_scope",
        )
    else:
        numbers = [n for n, group in enumerate(evidence, 1) if _is_forgotten(db, group)]
        if numbers:
            raise DetailedError(
                "Some of this evidence was forgotten with another scope. Nothing was imported. Add "
                "--readd only if its owner wants it back.",
                cause="forgotten_evidence",
                sources=numbers,
            )
    db.execute("INSERT OR IGNORE INTO scope (key, name) VALUES (?, ?)", (key, name))
    scope_id = _scope_id(db, scope)
    return [_store(db, scope_id, document) for document in documents]


def import_evidence(scope: str, sources: list[Path], readd: bool = False) -> dict[str, Any]:
    """Copy facts from saved runs and archive jobs into one scope; all of them or none."""
    _scope_name(scope)
    if not sources:
        raise ValueError("Name at least one run folder, archive folder or saved job")
    documents = [document for source in sources for document in _parse(source)]
    path = index_path()
    with _alone(path), _writing(path) as db:
        stored = _import(db, scope, documents, readd)
    return {
        "scope": _scope_name(scope)[0],
        "index": str(path),
        "results": dict(Counter(row["result"] for row in stored)),
        "documents": stored,
    }


COUNTS = """
WITH measured AS (
    SELECT o.* FROM observation o JOIN document d ON d.id = o.document_id
    WHERE d.scope_id = ? AND o.event IS NOT NULL
), repeated AS (
    SELECT COUNT(DISTINCT event) - 1 AS extra FROM measured
    WHERE section IS NOT NULL AND setting IS NOT NULL
        AND build IS NOT NULL AND machine IS NOT NULL
    GROUP BY section, setting, build, machine
)
SELECT COUNT(DISTINCT event) AS measurements,
    (SELECT COALESCE(SUM(extra), 0) FROM repeated) AS repeat_timings,
    COUNT(DISTINCT source) AS source_files,
    COUNT(DISTINCT section) AS sections,
    COUNT(DISTINCT setting) AS settings,
    COUNT(DISTINCT build) AS tool_builds,
    COUNT(DISTINCT machine) AS machines,
    COUNT(DISTINCT CASE WHEN section IS NULL OR setting IS NULL OR build IS NULL
        OR machine IS NULL THEN event END) AS cannot_be_compared
FROM measured
"""


def _documents(db: sqlite3.Connection, scope_id: int, key: str | None = None) -> list[Row]:
    query = "SELECT id, key, kind, status, imported_at, facts FROM document WHERE scope_id = ?"
    given: tuple[Any, ...] = (scope_id,)
    if key is not None:
        query, given = query + " AND key = ?", (scope_id, key)
    return [
        {
            "id": row["id"],
            "document": row["key"],
            "kind": row["kind"],
            "status": row["status"],
            "imported_at": row["imported_at"],
            "facts": json.loads(row["facts"]),
        }
        for row in db.execute(query + " ORDER BY id", given)
    ]


def _with_observations(db: sqlite3.Connection, document: Row) -> Row:
    rows = db.execute(
        "SELECT reference, kind, status, event, source, section, setting, build, machine, facts "
        "FROM observation WHERE document_id = ? ORDER BY id",
        (document.pop("id"),),
    )
    observations = [{**dict(row), "facts": json.loads(row["facts"])} for row in rows]
    return {**document, "observations": observations}


def list_scopes() -> dict[str, Any]:
    """Scope names with their document counts. Nothing is compared across scopes."""
    with _reading() as db:
        if db is None:
            return {"index": str(index_path()), "state": "absent", "scopes": [], "forgotten": 0}
        rows = db.execute(
            "SELECT name AS scope, SUM(d.kind = 'benchmark') AS benchmarks, "
            "SUM(d.kind = 'archive-job') AS archive_jobs "
            "FROM scope s JOIN document d ON d.scope_id = s.id GROUP BY s.id ORDER BY s.key"
        )
        [forgotten] = db.execute("SELECT COUNT(*) FROM forgotten WHERE what = 'scope'").fetchone()
        return {
            "index": str(index_path()),
            "state": "ready",
            "scopes": [dict(row) for row in rows],
            "forgotten": forgotten,
        }


def list_documents(scope: str) -> dict[str, Any]:
    """One scope: how its measurements relate, and each document with its status counts."""
    with _reading() as db:
        if db is None:
            return {"scope": _scope_name(scope)[0], "comparison": {}, "documents": []}
        scope_id = _scope_id(db, scope)
        comparison = dict(db.execute(COUNTS, (scope_id,)).fetchone())
        documents = _documents(db, scope_id)
        for document in documents:
            counts: dict[str, dict[str, int]] = {}
            for row in db.execute(
                "SELECT kind, COALESCE(status, 'unknown') AS status, COUNT(*) AS n "
                "FROM observation WHERE document_id = ? GROUP BY 1, 2 ORDER BY 1, 2",
                (document.pop("id"),),
            ):
                counts.setdefault(row["kind"], {})[row["status"]] = row["n"]
            document["observations"] = counts
            document["unknown"] = document.pop("facts")["unknown"]
        return {
            "scope": _scope_name(scope)[0],
            "comparison": comparison,
            "documents": documents,
        }


def inspect_document(scope: str, key: str) -> dict[str, Any]:
    """Every stored fact of one document in one scope."""
    with _reading() as db:
        found = _documents(db, _scope_id(db, scope), key) if db is not None else []
        if db is None or not found:
            raise ValueError("No document with that id in this scope; see `evidence list --scope`")
        return {"scope": _scope_name(scope)[0], **_with_observations(db, found[0])}


def export(scopes: list[str] | None) -> dict[str, Any]:
    """Everything stored about the named scopes, kept apart; None asks for every scope."""
    with _reading() as db:
        if db is None:
            raise ValueError("Nothing is indexed yet")
        names = (
            [row["name"] for row in db.execute("SELECT name FROM scope ORDER BY key")]
            if scopes is None
            else scopes
        )
        return {
            "type": "archivebench-evidence",
            "version": SCHEMA_VERSION,
            "scopes": [
                {
                    "scope": _scope_name(name)[0],
                    "documents": [
                        _with_observations(db, document)
                        for document in _documents(db, _scope_id(db, name))
                    ],
                }
                for name in names
            ],
        }


def _preview_id(path: Path, *plan: Any) -> str:
    """Binds an approval to this exact plan and these exact index bytes."""
    return core.fingerprint([*plan, core.digest(path) if path.exists() else None])[:16]


def _approved(preview_id: str, current: str) -> None:
    if preview_id != current:
        raise DetailedError(
            "The index changed since that preview. Nothing was changed; preview again.",
            cause="preview_changed",
            preview_id=preview_id,
            current_preview_id=current,
        )


def forget(scope: str, preview_id: str | None = None) -> dict[str, Any]:
    """Preview removing one scope; with that preview's id, remove it and refuse it from now on."""
    name, key = _scope_name(scope)
    path = index_path()
    with _reading() as db:
        documents = 0
        if db is not None:
            [documents] = db.execute(
                "SELECT COUNT(*) FROM document d JOIN scope s ON s.id = d.scope_id WHERE s.key = ?",
                (key,),
            ).fetchone()
    plan = {
        "scope": name,
        "documents": documents,
        "preview_id": _preview_id(path, "forget", key),
        "executed": False,
        "not_covered": [
            "exports you already made",
            "the run folders, archive folders and jobs themselves",
            "backups or synced copies of the index file",
        ],
    }
    if preview_id is None:
        return plan
    with _alone(path):
        _approved(preview_id, _preview_id(path, "forget", key))
        with _writing(path) as db:
            elsewhere = {
                value
                for (value,) in db.execute(
                    "SELECT value FROM identity i JOIN document d ON d.id = i.document_id "
                    "JOIN scope s ON s.id = d.scope_id WHERE s.key != ?",
                    (key,),
                )
            }
            mine = {
                value
                for (value,) in db.execute(
                    "SELECT value FROM identity i JOIN document d ON d.id = i.document_id "
                    "JOIN scope s ON s.id = d.scope_id WHERE s.key = ?",
                    (key,),
                )
            }
            # Evidence another scope also holds belongs to that scope too, so it stays importable.
            now = datetime.now(timezone.utc).date().isoformat()
            digests = [(_digest(db, "scope", key), "scope", now)]
            digests += [(_digest(db, "evidence", v), "evidence", now) for v in mine - elsewhere]
            db.executemany("INSERT OR IGNORE INTO forgotten VALUES (?, ?, ?)", digests)
            db.execute("DELETE FROM scope WHERE key = ?", (key,))
        with _guarded(path), _connect(path) as db:
            db.execute("VACUUM")
    return {**plan, "executed": True}


def _forget_list(path: Path) -> tuple[bytes, list[tuple[str, str, str]]] | None:
    """The salt and forget list, read even from an index that is otherwise unusable."""
    try:
        with _connect(path) as db:
            [salt] = db.execute("SELECT salt FROM secret").fetchone()
            rows = db.execute("SELECT digest, what, forgotten_at FROM forgotten").fetchall()
            return bytes(salt), [(row[0], row[1], row[2]) for row in rows]
    except sqlite3.Error, TypeError:
        return None


def rebuild(
    scope: str | None = None, sources: list[Path] | None = None, preview_id: str | None = None
) -> dict[str, Any]:
    """Preview replacing the index with an empty one; with that preview's id, replace it.

    The forget list moves to the new index. `sources` are imported into `scope` in the same step.
    """
    if bool(scope) != bool(sources):
        raise ValueError("Give --scope and at least one source together, or neither")
    documents = [document for source in sources or [] for document in _parse(source)]
    path = index_path()
    state = _state(path)
    if state == "unrecognized":
        _refuse(path, state)
    kept = _forget_list(path) if state != "absent" else (secrets.token_bytes(32), [])
    listed = list_scopes()["scopes"] if state == "ready" else None
    request = ("rebuild", scope and _scope_name(scope)[1], [_content(d) for d in documents])
    plan = {
        "state": state,
        "index": str(path),
        "scopes_removed": listed,
        "forget_list": "kept" if kept is not None else "unreadable",
        "documents_to_import": len(documents),
        "preview_id": _preview_id(path, *request),
        "executed": False,
    }
    if preview_id is None:
        return plan
    salt, forgotten = kept or (secrets.token_bytes(32), [])
    with _alone(path) as scratch:
        # The same bytes as above, so the forget list read there is still the current one.
        _approved(preview_id, plan["preview_id"])
        _approved(preview_id, _preview_id(path, *request))
        with _guarded(scratch), _connect(scratch, "rwc") as db, _transaction(db):
            _create(db, salt)
            db.executemany("INSERT INTO forgotten VALUES (?, ?, ?)", forgotten)
            stored = _import(db, scope, documents, False) if scope else []
        # A journal left by a damaged index must not be replayed into the new one.
        path.with_name(path.name + "-journal").unlink(missing_ok=True)
        scratch.replace(path)
    return {**plan, "executed": True, "documents": stored}
