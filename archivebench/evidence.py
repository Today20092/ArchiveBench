"""A private, rebuildable index of evidence ArchiveBench already saved.

`results.json`, `visual-reviews.json` and `archive-manifest.json` stay the source of truth: this
module only reads them, and only when the user imports them. It copies numbers, hashes and words
from a closed list, so nothing a person typed can enter the index except the scope name. The one
thing the index owns is the list of forgotten evidence.
"""

import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import tempfile
import unicodedata
from collections import Counter
from collections.abc import Generator, Iterable
from contextlib import closing, contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import core
from .archive import MANIFEST, DetailedError
from .calibration import PURPOSES, _profile_file
from .encoders import EFFORTS, SPECS
from .formats import PIXEL_FORMATS, RESOLUTIONS, format_variants, retention
from .jobs import keep_reason
from .locks import lock_owner
from .progressive import DEPTHS

Row = dict[str, Any]

# Raise this when a table changes, or anything a mark is made from, such as how an event is built.
# Stored marks cannot be converted, so after a rebuild only forgotten scope names carry over.
SCHEMA_VERSION = 2
# "ABev" in the SQLite header. It tells our file from any other database, even a damaged one.
APPLICATION_ID = 0x41426576

# A document is one snapshot of a run or job and never changes. Snapshots that share proof of being
# the same run carry the same `run` key. A mark is a keyed hash of something that identifies
# evidence. Forgetting keeps only the marks.
SCHEMA = """
CREATE TABLE scope (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, name TEXT NOT NULL);
CREATE TABLE document (
    id INTEGER PRIMARY KEY,
    scope_id INTEGER NOT NULL REFERENCES scope ON DELETE CASCADE,
    key TEXT NOT NULL,
    run TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('benchmark', 'archive-job')),
    status TEXT,
    imported_at TEXT NOT NULL,
    facts TEXT NOT NULL,
    UNIQUE (scope_id, key)
);
CREATE TABLE mark (
    document_id INTEGER NOT NULL REFERENCES document ON DELETE CASCADE,
    digest TEXT NOT NULL,
    proves_run INTEGER NOT NULL,
    PRIMARY KEY (document_id, digest)
) WITHOUT ROWID;
CREATE TABLE observation (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES document ON DELETE CASCADE,
    reference TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('predicted', 'measured', 'human-judgment', 'approval')),
    status TEXT,
    event TEXT,
    encodes INTEGER,
    source TEXT,
    section TEXT,
    setting TEXT,
    build TEXT,
    machine TEXT,
    facts TEXT NOT NULL
);
CREATE INDEX observation_document ON observation (document_id);
CREATE TABLE forgotten (digest TEXT PRIMARY KEY, what TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE secret (salt BLOB NOT NULL);
"""

TABLES = {"scope", "document", "mark", "observation", "forgotten", "secret"}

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
IDS = ("event", "encodes", "source", "section", "setting", "build", "machine")


# Every word that may be stored. Records also hold words a person typed, such as variant ids.
WORDS = {
    *(*SPECS, *EFFORTS, *PIXEL_FORMATS, *RESOLUTIONS, *DEPTHS, *PURPOSES),
    *"h264 hevc av1 vp9 prores dnxhd mjpeg mpeg2video mpeg4 ffv1".split(),
    *"fixed tune progressive tuning validation capability".split(),
    *"libvmaf libvmaf_cuda xpsnr mov mp4 mkv copy aac none drop preserve reject accept".split(),
    *"native browser editor running completed budget_exhausted interrupted failed pending".split(),
    *"verified keep_original not_worth_encoding original_deleted finished stopped".split(),
    *"accepted-uncertain historical-scope-matches no-compatible-encodes".split(),
    *"validated incomplete unavailable".split(),
    *("not selected", "not started", "not requested", "no qualifying tuning candidates"),
    "no tier-meeting candidates to validate",
}


# --- Reading one field of an untrusted record. Anything unexpected becomes None, never a guess.


def _dict(value: Any) -> Row:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[Row]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _word(value: Any) -> str | None:
    """A known technical word, "other" for any other text, None when nothing was recorded."""
    if not isinstance(value, str):
        return None
    # Some statuses add free text after punctuation: "stopped: <error>", "validated (2 of 3 ...)".
    word = re.split(r"[:;(]", value)[0].strip()
    return word if word in WORDS else "other"


def _number(value: Any) -> int | float | None:
    known = type(value) in (int, float) and math.isfinite(value)
    return value if known else None


def _match(pattern: str, value: Any) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(pattern, value, re.ASCII) else None


def _sha(value: Any) -> str | None:
    return _match(r"[0-9a-f]{64}", value)


def _ratio(value: Any) -> str | None:
    return _match(r"\d{1,12}(/\d{1,12})?", value)


def _time(value: Any) -> str | None:
    """The moment in UTC, so that two of them compare as text; None without a time zone."""
    try:
        moment = datetime.fromisoformat(value)
    except TypeError, ValueError:
        return None
    return moment.astimezone(timezone.utc).isoformat() if moment.tzinfo else None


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


def _record(folder: Path, name: str, rows: str) -> Row:
    # On Windows, reading a record while its run replaces it could make that run fail.
    if (folder / ".lock").exists() and lock_owner(folder)[1] is not False:
        raise FileExistsError(17, "A run is using this folder", str(folder / ".lock"))
    record = _load(folder / name)
    if not isinstance(record, dict) or not isinstance(record.get(rows), list):
        raise ValueError(f"Not an ArchiveBench record: {folder / name}")
    if record.get("version", 1) != 1:
        raise ValueError(f"Unsupported version in {folder / name}")
    return record


# --- Saved records to observations. Each parser returns one document: kind, status, facts,
#     observations, `run` (what proves which run it is) and `marks` (what else identifies it).


def _observation(reference: str, kind: str, status: str | None, facts: Row, **ids: Any) -> Row:
    ids = {name: ids.get(name) for name in IDS}
    return {"reference": reference, "kind": kind, "status": status, **ids, "facts": facts}


def _tools(tools: Row) -> tuple[Row, str | None]:
    """Version number and binary hash of each tool, and one identity for the build."""
    known = {}
    for name in ("ffmpeg", "ffprobe"):
        tool = _dict(tools.get(name))
        # The rest of the version text names the packager and lists build paths.
        version = re.match(r"\w+ version n?(\d+(?:\.\d+)+)", str(tool.get("version")), re.ASCII)
        known[name] = {"version": version and version[1], "sha256": _sha(tool.get("sha256"))}
    return known, _combined(*(tool["sha256"] for tool in known.values()))


def _sections(result: Row) -> dict[str, Row]:
    """Measured footage sections by sample id, with the identities the run already computed."""
    prints = list(_dict(result.get("source_fingerprints")).values())
    planned = _rows(_dict(result.get("config")).get("samples"))
    sections = {}
    for sample in _rows(result.get("samples")):
        name = _match(r"(sample|validation)-\d{1,6}", sample.get("id"))
        if name is None:
            continue
        number = _match(r"source-\d{1,6}", sample.get("source_id"))
        position = int(number.removeprefix("source-")) - 1 if number else -1
        source = _sha(prints[position]) if 0 <= position < len(prints) else None
        start = _number(sample.get("start"))
        index = int(name.partition("-")[2]) - 1
        if start is None and name.startswith("sample") and 0 <= index < len(planned):
            start = _number(planned[index].get("start"))
        video, seconds = _dict(sample.get("video")), _number(sample.get("seconds"))
        sections[name] = {
            # Without a source identity, only the same experiment proves the same section: a run
            # identity binds the footage hashes, settings, tools and machine.
            "identity": _combined(source, start, seconds)
            or _combined(_sha(result.get("identity")), name),
            "source": f"archivebench-fast-v1:{source}" if source else None,
            "source_in_run": number,
            "stage": _word(sample.get("stage", "tuning")),
            "start_seconds": start,
            "seconds": seconds,
            "source_seconds": _number(sample.get("source_seconds")),
            "time_base": _ratio(video.get("time_base")),
            "fps": _ratio(video.get("fps")),
            "frames": _number(video.get("frames")),
            "width": _number(video.get("width")),
            "height": _number(video.get("height")),
            "codec": _word(video.get("codec_name")),
            "pixel_format": _word(video.get("pix_fmt")),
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
    result = _record(folder, "results.json", "trials")
    config, environment = _dict(result.get("config")), _dict(result.get("environment"))
    tools, build = _tools(_dict(result.get("tools")))
    machine, run_identity = _sha(environment.get("hardware_identity")), _sha(result.get("identity"))
    sections = _sections(result)
    try:
        variants = {variant["id"]: variant for variant in format_variants(config)}
    except ValueError, TypeError, KeyError:
        variants = {}
    observations: list[Row] = []

    def add(reference: str, status: str | None, row: Row, facts: Row, **ids: Any) -> None:
        # A variant id is the user's own word; the format it stands for is not.
        row = {**_dict(variants.get(str(row.get("variant")))), **row}
        setting = {
            "encoder": _word(row.get("encoder")),
            # Records from before effort profiles used the balanced one (see aggregate_configs).
            "effort": _word(row.get("effort", "balanced")),
            "quality": _number(row.get("quality")),
            "pixel_format": _word(row.get("pixel_format")),
            "resolution": _word(row.get("resolution")),
            "width": _number(row.get("width")),
            "height": _number(row.get("height")),
        }
        name = _match(r"(sample|validation)-\d{1,6}", row.get("sample"))
        section = sections.get(name or "", {})
        ids = {"source": section.get("source"), "section": section.get("identity")} | ids
        ids |= {"setting": None if "other" in setting.values() else _combined(*setting.values())}
        facts = {"settings": setting, "section": name, **facts}
        ids |= {"build": build, "machine": machine}
        observations.append(_observation(reference, "measured", status, facts, **ids))

    fresh, numbers = [], {}
    for number, trial in enumerate(_rows(result["trials"]), 1):
        numbers.setdefault(str(trial.get("id")), number)
        values, unknown = _values(trial, TRIAL_VALUES)
        values += _values(trial, ("xpsnr_y", "xpsnr_u", "xpsnr_v", "xpsnr_min"))[0]
        timings = next((v["value"] for v in values if v["name"] == "timings"), None)
        # The encoded bytes and the exact clock readings name one trial, wherever it is copied.
        event = _combined(_sha(trial.get("sha256")), timings)
        facts = {
            "stage": _word(trial.get("stage", "tuning")),
            "origin": _origin(trial),
            "values": values,
            "encoded_sha256": _sha(trial.get("sha256")),
            "score_every_nth_frame": _number(trial.get("subsample")),
            "scoring_backend": _word(trial.get("scoring_backend")),
            "unknown": unknown,
        }
        encodes = len(timings) if isinstance(timings, list) else 1
        add(f"trials/{number}", "measured", trial, facts, event=event, encodes=encodes)
        if event and facts["origin"] == "fresh":
            fresh.append(event)
    for number, screen in enumerate(_rows(result.get("screening")), 1):
        values, unknown = _values(screen, ("bytes", "encode_seconds", "vmaf", "vmaf_p5", "ssim"))
        facts = {"stage": "screen", "values": values, "unknown": [*unknown, "screened seconds"]}
        facts["encoded_sha256"] = _sha(screen.get("sha256"))
        event = _combined("screen", facts["encoded_sha256"], _number(screen.get("encode_seconds")))
        # A screen encodes an unrecorded part of its section, so it repeats nothing provably.
        ids = {"event": event, "encodes": 1, "section": None}
        add(f"screening/{number}", "measured", screen, facts, **ids)
        if event:
            fresh.append(event)
    unfinished = set()
    for number, item in enumerate(_rows(result.get("work")), 1):
        if item.get("status") != "completed":
            unfinished.add(tuple(str(item.get(k)) for k in ("sample", "variant", "encoder")))
            facts = {"stage": "tuning", "reason": _reason(item.get("reason"))}
            add(f"work/{number}", _word(item.get("status")), item, facts)
    for number, item in enumerate(_rows(result.get("skipped")), 1):
        # A fixed comparison lists the same failure in `work`, with more detail.
        if tuple(str(item.get(k)) for k in ("sample", "variant", "encoder")) not in unfinished:
            facts = {"stage": _word(item.get("stage")), "reason": _reason(item.get("reason"))}
            facts["final"] = item["terminal"] if type(item.get("terminal")) is bool else None
            add(f"skipped/{number}", "skipped", item, facts)

    # Preparation can stop before any section exists, so take the footage from the run itself.
    prints = map(_sha, _dict(result.get("source_fingerprints")).values())
    marks = [run_identity, *(row["event"] for row in observations)]
    marks += [f"archivebench-fast-v1:{source}" for source in prints if source]
    reviews = folder / "visual-reviews.json"
    for number, review in enumerate(_rows(_load(reviews)) if reviews.is_file() else [], 1):
        interval, candidate = _dict(review.get("interval")), _dict(review.get("candidate"))
        objections = review.get("objections")
        trial = numbers.get(str(review.get("trial")))
        facts = {
            "trial": f"trials/{trial}" if trial else None,
            "method": _word(review.get("method")),
            "start_seconds": _number(interval.get("start")),
            "seconds": _number(interval.get("seconds")),
            "objection_seconds": [_number(at) for at in objections]
            if isinstance(objections, list)
            else None,
            "candidate_sha256": _sha(candidate.get("sha256")),
            "recorded_at": _time(review.get("time")),
            "unknown": ["whether the reviewed media still matches"],
        }
        reference = f"reviews/{trial or f'unknown-{number}'}"
        decision = _word(review.get("decision"))
        observations.append(_observation(reference, "human-judgment", decision, facts))

    purpose = _word(config.get("purpose"))
    return {
        "kind": "benchmark",
        "status": _word(result.get("status")),
        # Repeats share a run identity, so only an encode of its own proves which run this is.
        "run": fresh,
        "marks": marks,
        "observations": observations,
        "facts": {
            "run_identity": run_identity,
            "strategy": _word(result.get("strategy", config.get("strategy", "tune"))),
            "depth": _word(config.get("depth")),
            "purpose": purpose,
            "validation_status": _word(result.get("validation_status")),
            "session_seconds": _number(result.get("session_seconds")),
            "tools": tools,
            "hardware_identity": machine,
            "logical_cpus": _number(environment.get("logical_cpus")),
            "sections": sections,
            "unknown": [
                *([] if purpose else ["purpose"]),
                *([] if any(s["source"] for s in sections.values()) else ["source identity"]),
                "whether another source file is an independent shoot",
                "ArchiveBench version",
                "storage class and competing load",
            ],
        },
    }


SETTINGS = ("encoder", "effort", "quality", "pixel_format", "resolution", "container")
SETTINGS += ("timecode_mode", "data_mode", "minimum_saving")
DECISIONS = ("visual", "editor", "quality-tradeoff")


def _archive_setting(settings: Row) -> tuple[Row | None, str | None]:
    if not settings:
        return None, None
    chosen = {k: settings[k] for k in SETTINGS if k in settings} | retention(settings)
    known = {
        name: [_number(track) for track in value]
        if isinstance(value, list)
        else _word(value)
        if isinstance(value, str)
        else _number(value)
        for name, value in chosen.items()
    }
    return known, None if "other" in known.values() else core.fingerprint(known)


def _archive_job(folder: Path | None, saved: Row | None = None) -> Row:
    """An archive folder's manifest, or a saved job that has none yet."""
    manifest = _record(folder, MANIFEST, "records") if folder else {"records": [], "job": saved}
    if saved is not None and manifest.get("job") != saved:
        raise ValueError("The job's archive folder belongs to another job; import that folder")
    job = _dict(manifest.get("job"))
    preset = _dict(job.get("preset"))
    base, base_id = _archive_setting(
        _dict(manifest.get("settings")) or _dict(preset.get("settings")) or preset
    )
    roots = [manifest.get(key) for key in ("source_root", "output_root")]
    observations, marks, done = [], [], set()
    for number, record in enumerate(_rows(manifest["records"]), 1):
        done.add(str(record.get("source")))
        source = _sha(record.get("source_hash"))
        source = f"sha256:{source}" if source else None
        marks.append(source)
        # Only a manifest without a job applies its own settings to every file.
        settings, setting = _archive_setting(_dict(record.get("settings")))
        if not job:
            settings, setting = base, base_id
        gaps = record.get("gaps")
        reasons = [_reason(gap) for gap in gaps] if isinstance(gaps, list) else []
        if record.get("status") == "failed":
            reasons.append(_reason(record.get("error")))
        elif record.get("status") == "keep_original" and not reasons:
            reasons.append("job_exception")
        # The runner writes a saving of 0 before it measures one.
        measured = record if _number(record.get("output_bytes")) else {**record, "saving": None}
        values, unknown = _values(measured, ("source_bytes", "output_bytes", "saving"))
        facts = {
            "settings": settings,
            "values": values,
            "output_sha256": _sha(record.get("output_hash")),
            "reasons": reasons,
            # The manifest keeps the tools and machine of its latest run only.
            "unknown": [*unknown, "encode seconds", "tool build", "machine"],
        }
        status = _word(record.get("status"))
        ids = {"source": source, "setting": setting}
        observations.append(_observation(f"records/{number}", "measured", status, facts, **ids))
    selected = manifest.get("selected_sources")
    names = job.get("selected_files")
    if not isinstance(selected, list) and isinstance(names, list):
        # The manifest writes a selected file as an absolute source path.
        root = Path(str(manifest.get("source_root") or job.get("source_root")))
        selected = [str(root / str(name)) for name in names]
    selected = selected if isinstance(selected, list) else None
    for number, name in enumerate(selected or [], 1):
        if str(name) not in done:
            facts = {"settings": base, "unknown": ["source identity"]}
            observations.append(_observation(f"selected/{number}", "measured", "pending", facts))
    evidence = _dict(preset.get("evidence"))
    rates = [name for name in UNITS if name.endswith("_per_second")]
    if values := _values(_dict(evidence.get("estimates")), rates)[0]:
        facts = {
            "settings": base,
            "benchmark_identity": _sha(evidence.get("benchmark_identity")),
            "values": values,
            "unknown": ["retained streams", "verification", "untested footage"],
        }
        observations.append(
            _observation("preset/estimates", "predicted", None, facts, setting=base_id)
        )
    decisions = _dict(manifest.get("replacement_acceptance"))
    for name in DECISIONS:
        if decision := _dict(decisions.get(name)):
            unmet = decision.get("unmet_requirements")
            facts = {
                "binding": _sha(decision.get("binding")),
                "files": len(_rows(decision.get("mapping"))),
                "unmet_requirements": len(unmet) if isinstance(unmet, list) else None,
                "recorded_at": _time(decision.get("recorded_at")),
            }
            kind = "approval" if name == "quality-tradeoff" else "human-judgment"
            status = _word(decision.get("decision"))
            observations.append(_observation(f"acceptance/{name}", kind, status, facts))
    suitability = _dict(manifest.get("suitability_acceptance"))
    if suitability.get("status") == "accepted-uncertain":
        facts = {"binding": _sha(suitability.get("binding")), "unknown": ["when"]}
        observations.append(_observation("suitability", "approval", "accept", facts))
    return {
        "kind": "archive-job",
        "status": _word(manifest.get("last_run")) if folder else "not started",
        "run": [core.fingerprint(job or roots)] if job or any(roots) else [],
        "marks": marks,
        "observations": observations,
        "facts": {
            "settings": base,
            "tools_of_last_run": _tools(_dict(_dict(manifest.get("hardware")).get("tools")))[0],
            "suitability": _word(suitability.get("status")),
            "files_selected": len(selected) if selected is not None else None,
            "unknown": [
                *([] if selected is not None else ["file selection"]),
                *(
                    ["a decision of an unrecognized kind"]
                    if set(decisions) - set(DECISIONS)
                    else []
                ),
                "purpose",
                "whether this job replaced an earlier one with the same folders and settings",
                "whether another source file is an independent shoot",
            ],
        },
    }


def _parse(source: Path) -> list[Row]:
    """Every document at one path: a run or archive folder, one of its records, or a saved job."""
    readers = {"results.json": _benchmark, MANIFEST: _archive_job}
    if source.is_dir():
        found = [read(source) for name, read in readers.items() if (source / name).is_file()]
        if not found:
            raise ValueError(f"No results.json or {MANIFEST} directly in {source}")
        return found
    if not source.exists():
        raise FileNotFoundError(2, "Source path not found", str(source))
    if source.name in readers:
        return [readers[source.name](source.parent)]
    job = _load(source)
    if not isinstance(job, dict) or job.get("type") != "archive-job":
        raise ValueError(f"Choose a run folder, an archive folder or a saved job: {source}")
    output = Path(str(job.get("output_root")))
    return [_archive_job(output if (output / MANIFEST).is_file() else None, job)]


# --- The index file.


def index_path() -> Path:
    """Beside the saved eye profile, so one setting moves all private per-user data."""
    return _profile_file().parent / "evidence.sqlite3"


@contextmanager
def _connect(path: Path) -> Generator[sqlite3.Connection]:
    """An existing file; never creates one."""
    uri = f"{path.absolute().as_uri()}?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        # Overwrite deleted rows, so forgotten facts do not stay in the file.
        db.execute("PRAGMA secure_delete = ON")
        yield db


def _refuse(path: Path, state: str) -> None:
    """Explain an index that cannot be used."""
    if state == "ready":
        return
    messages = {
        "unrecognized": "The file at the evidence index location was not made by ArchiveBench, or "
        "its start is damaged. Nothing was changed. Move that file away, then import again.",
        "damaged": "The evidence index is damaged.",
        "older": "The evidence index has an older format.",
        "newer": "A newer ArchiveBench wrote the evidence index. Nothing was changed. Update "
        "ArchiveBench to use it.",
    }
    details: Row = {"cause": f"index_{state}", "index": str(path)}
    if state in ("damaged", "older"):
        messages[state] += " Your runs and archive jobs are intact. Rebuild it, then import again."
        rebuild = {"run": "archivebench --json evidence rebuild", "ready": True, "needs": []}
        details["next_commands"] = [rebuild]
    raise DetailedError(messages[state], **details)


def _recognize(path: Path) -> None:
    """Refuse a file that does not carry our mark, before SQLite opens it."""
    with path.open("rb") as stream:
        header = stream.read(100)
    ours = header[68:72] == APPLICATION_ID.to_bytes(4, "big")
    if header[:16] != b"SQLite format 3\0" or not ours:
        _refuse(path, "unrecognized")


def _state(db: sqlite3.Connection) -> str:
    [version] = db.execute("PRAGMA user_version").fetchone()
    if version != SCHEMA_VERSION:
        return "older" if version < SCHEMA_VERSION else "newer"
    try:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
        intact = db.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
        salted = TABLES <= tables and db.execute("SELECT salt FROM secret").fetchone()
        return "ready" if intact and salted else "damaged"
    except sqlite3.Error as error:
        if _proves_damage(error):
            return "damaged"
        raise


def _proves_damage(error: sqlite3.Error) -> bool:
    """Whether SQLite found bad content, not a busy file, a full disk or a failed read."""
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    return code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


@contextmanager
def _transaction(path: Path, write: bool = False) -> Generator[sqlite3.Connection]:
    """One consistent view of a usable index; a write commits as a whole or not at all."""
    _recognize(path)
    try:
        with _connect(path) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            _refuse(path, _state(db))
            yield db
    except sqlite3.Error as error:
        if _proves_damage(error):
            _refuse(path, "damaged")
        raise OSError(f"The evidence index could not be used: {error}") from error


def _create(db: sqlite3.Connection, salt: bytes, forgotten: list[tuple[str, str]]) -> None:
    """Every table of an empty index, inside the caller's transaction."""
    for statement in SCHEMA.split(";"):
        db.execute(statement)
    db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    db.execute("INSERT INTO secret VALUES (?)", (salt,))
    db.executemany("INSERT INTO forgotten VALUES (?, ?)", forgotten)


def _install(path: Path, salt: bytes, forgotten: list[tuple[str, str]], old: str | None) -> None:
    """Put an empty index in place of the damaged file whose digest is `old`, or of no file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix="evidence-", suffix=".new", dir=path.parent)
    os.close(handle)
    fresh = Path(name)
    try:
        with _connect(fresh) as db, db:
            db.execute("BEGIN IMMEDIATE")
            _create(db, salt, forgotten)
        if old is None:
            # Unlike a rename, a link never replaces an index another import made just now.
            with suppress(FileExistsError):
                os.link(fresh, path)
        elif core.digest(path) != old:
            raise OSError("The evidence index changed meanwhile. Nothing was replaced; try again.")
        else:
            # No lock is needed: every command refuses a damaged index, so none can write to it.
            fresh.replace(path)
    finally:
        fresh.unlink(missing_ok=True)


# --- Scopes, marks and the forget list.


def _scope_name(name: str) -> tuple[str, str]:
    """The name as shown, and the form that decides whether two names are the same."""
    shown = unicodedata.normalize("NFC", " ".join(name.split()))
    if not 1 <= len(shown) <= 80 or not shown.isprintable() or re.search(r"[/\\:]", shown):
        raise ValueError("Name the client or project in 1 to 80 characters, not with a path")
    return shown, unicodedata.normalize("NFC", shown.casefold())


def _salt(db: sqlite3.Connection) -> bytes:
    return db.execute("SELECT salt FROM secret").fetchone()[0]


def _scope_digest(db: sqlite3.Connection, key: str) -> str:
    # A name is easy to guess, so make each guess slow.
    return hashlib.scrypt(key.encode(), salt=_salt(db), n=2**14, r=8, p=1, dklen=32).hex()


def _scope_id(db: sqlite3.Connection, name: str) -> int:
    row = db.execute("SELECT id FROM scope WHERE key = ?", (_scope_name(name)[1],)).fetchone()
    if row is None:
        show = {"run": "archivebench --json evidence list", "ready": True, "needs": []}
        raise DetailedError(
            "Nothing is indexed under that scope name.", cause="unknown_scope", next_commands=[show]
        )
    return row["id"]


# --- Commands.


def _digest(salt: bytes, value: str) -> str:
    return hmac.digest(salt, value.encode(), "sha256").hex()


def _store(db: sqlite3.Connection, scope_id: int, document: Row, content: str, marks: Row) -> Row:
    """Add one snapshot, unless the scope already holds exactly this content."""
    key = content[:16]
    kept = {"document": key, "kind": document["kind"], "status": document["status"]}
    kept["observations"] = len(document["observations"])
    find = "SELECT run FROM document WHERE scope_id = ? AND key = ?"
    if known := db.execute(find, (scope_id, key)).fetchone():
        return {**kept, "run": known["run"], "result": "unchanged"}
    proofs = json.dumps([digest for digest, proves in marks.items() if proves])
    runs = [
        row["run"]
        for row in db.execute(
            "SELECT run FROM document d JOIN mark m ON m.document_id = d.id WHERE d.scope_id = ? "
            "AND m.proves_run AND m.digest IN (SELECT value FROM json_each(?)) ORDER BY d.id",
            (scope_id, proofs),
        )
    ]
    run = runs[0] if runs else key
    # One snapshot can prove that two others, so far apart, belong to the same run.
    db.executemany(
        "UPDATE document SET run = ? WHERE scope_id = ? AND run = ?",
        [(run, scope_id, other) for other in {*runs} - {run}],
    )
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    target = db.execute(
        "INSERT INTO document (scope_id, key, run, kind, status, imported_at, facts) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (scope_id, key, run, kept["kind"], kept["status"], now, json.dumps(document["facts"])),
    ).lastrowid
    db.executemany("INSERT INTO mark VALUES (?, ?, ?)", [(target, *mark) for mark in marks.items()])
    columns = ("reference", "kind", "status", *IDS)
    db.executemany(
        f"INSERT INTO observation (document_id, {', '.join(columns)}, facts) "
        f"VALUES ({', '.join('?' * (len(columns) + 2))})",
        [
            (target, *(row[name] for name in columns), json.dumps(row["facts"]))
            for row in document["observations"]
        ],
    )
    return {**kept, "run": run, "result": "snapshot added" if runs else "imported"}


def import_evidence(scope: str, sources: list[Path], readd: bool = False) -> dict[str, Any]:
    """Copy facts from saved runs and archive jobs into one scope; all of them or none."""
    name, key = _scope_name(scope)
    documents = [document for source in sources for document in _parse(source)]
    if not documents:
        raise ValueError("Name at least one run folder, archive folder or saved job")
    path = index_path()
    if not path.exists():
        _install(path, secrets.token_bytes(32), [], None)
    with _transaction(path, write=True) as db:
        salt, scope_digest = _salt(db), _scope_digest(db, key)
        marked = []
        for document in documents:
            # The content itself is a mark too: a record may hold nothing else that identifies it.
            content = _digest(
                salt,
                core.fingerprint(
                    [document[k] for k in ("run", "kind", "status", "facts", "observations")]
                ),
            )
            marks = {_digest(salt, value): False for value in document["marks"] if value}
            marks |= {_digest(salt, value): True for value in document["run"]}
            marked.append((document, content, {content: False, **marks}))
        wanted = [scope_digest, *(digest for _, _, marks in marked for digest in marks)]
        if readd:
            db.executemany("DELETE FROM forgotten WHERE digest = ?", [(d,) for d in wanted])
        refused = {
            row["what"]
            for row in db.execute(
                "SELECT what FROM forgotten WHERE digest IN (SELECT value FROM json_each(?))",
                (json.dumps(wanted),),
            )
        }
        if refused:
            scoped = "scope" in refused
            raise DetailedError(
                (
                    "You asked ArchiveBench to forget that scope."
                    if scoped
                    else "Some of this evidence was forgotten with another scope."
                )
                + " Nothing was imported. Add --readd only if its owner wants it back.",
                cause="forgotten_scope" if scoped else "forgotten_evidence",
            )
        db.execute("INSERT OR IGNORE INTO scope (key, name) VALUES (?, ?)", (key, name))
        scope_id = _scope_id(db, scope)
        stored = [_store(db, scope_id, *item) for item in marked]
    results = dict(Counter(row["result"] for row in stored))
    return {"scope": name, "index": str(path), "results": results, "documents": stored}


# One encode counts once, however many snapshots hold it. Two trials repeat each other when all four
# identities are known and equal. Within one trial, every timing after the first is a repeat.
COUNTS = """
WITH encode AS (
    SELECT COALESCE(event, run || reference) AS name, reference LIKE 'screening/%' AS screen,
        MAX(encodes) AS encodes, source, setting, build, machine,
        section || setting || build || machine AS alike
    FROM observation JOIN document d ON d.id = document_id
    WHERE d.scope_id = ? AND encodes IS NOT NULL GROUP BY name
)
SELECT COALESCE(SUM(encodes) FILTER (WHERE NOT screen), 0) AS measurements,
    COALESCE(SUM(encodes) FILTER (WHERE NOT screen), 0)
        - COUNT(DISTINCT COALESCE(alike, name)) FILTER (WHERE NOT screen) AS repeat_timings,
    COUNT(*) FILTER (WHERE screen) AS screens,
    COALESCE(SUM(encodes) FILTER (WHERE alike IS NULL), 0) AS cannot_be_compared,
    COUNT(DISTINCT source) AS source_files,
    COUNT(DISTINCT setting) AS settings,
    COUNT(DISTINCT build) AS tool_builds,
    COUNT(DISTINCT machine) AS machines
FROM encode
"""


def _documents(db: sqlite3.Connection, scope_id: int, key: str | None = None) -> list[Row]:
    rows = db.execute(
        "SELECT id, key AS document, run, kind, status, imported_at, facts FROM document "
        "WHERE scope_id = ? AND key = COALESCE(?, key) ORDER BY id",
        (scope_id, key),
    )
    return [{**dict(row), "facts": json.loads(row["facts"])} for row in rows]


def _with_observations(db: sqlite3.Connection, document: Row) -> Row:
    rows = db.execute(
        f"SELECT reference, kind, status, {', '.join(IDS)}, facts "
        "FROM observation WHERE document_id = ? ORDER BY id",
        (document.pop("id"),),
    )
    observations = [{**dict(row), "facts": json.loads(row["facts"])} for row in rows]
    return {**document, "observations": observations}


def _scopes(db: sqlite3.Connection) -> list[Row]:
    rows = db.execute(
        "SELECT name AS scope, "
        "COUNT(DISTINCT run) FILTER (WHERE d.kind = 'benchmark') AS benchmarks, "
        "COUNT(DISTINCT run) FILTER (WHERE d.kind = 'archive-job') AS archive_jobs "
        "FROM scope s JOIN document d ON d.scope_id = s.id GROUP BY s.id ORDER BY s.key"
    )
    return [dict(row) for row in rows]


def _existing() -> Path:
    path = index_path()
    if not path.exists():
        raise DetailedError("Nothing is indexed yet.", cause="index_absent", index=str(path))
    return path


def list_scopes() -> dict[str, Any]:
    """Scope names with their run and job counts. Nothing is compared across scopes."""
    path = index_path()
    if not path.exists():
        return {"index": str(path), "state": "absent", "scopes": [], "forgotten": 0}
    with _transaction(path) as db:
        find = "SELECT COUNT(*) FROM forgotten WHERE what = 'scope'"
        [forgotten] = db.execute(find).fetchone()
        scopes = _scopes(db)
        return {"index": str(path), "state": "ready", "scopes": scopes, "forgotten": forgotten}


def _disagreements(snapshots: list[Row]) -> list[Row]:
    """Every status or number that snapshots of one run give differently, with all its values."""
    told: dict[tuple[str, str], list[Row]] = {}

    def tell(snapshot: Row, name: str, reference: str, facts: Row) -> None:
        for field, value in facts.items():
            row = {"document": snapshot["document"], "imported_at": snapshot["imported_at"]}
            row |= {"reference": reference, "value": value}
            told.setdefault((name, field), []).append(row)

    for snapshot in snapshots:
        facts = {
            name: snapshot["facts"].get(name) for name in ("validation_status", "session_seconds")
        }
        tell(snapshot, "run", "run", {"status": snapshot["status"], **facts})
        for row in snapshot["observations"]:
            # Every metric, so that one missing from a snapshot shows as null.
            values = {value["name"]: value["value"] for value in row["facts"].get("values", [])}
            values = {"status": row["status"], **dict.fromkeys(UNITS), **values}
            tell(snapshot, row["event"] or row["reference"], row["reference"], values)
    return [
        {"field": field, "values": rows}
        for (_, field), rows in told.items()
        if any(row["value"] != rows[0]["value"] for row in rows)
    ]


def list_documents(scope: str) -> dict[str, Any]:
    """One scope: how its measurements relate, and each run with its snapshots."""
    with _transaction(_existing()) as db:
        scope_id = _scope_id(db, scope)
        comparison = dict(db.execute(COUNTS, (scope_id,)).fetchone())
        documents = [_with_observations(db, row) for row in _documents(db, scope_id)]
    runs: dict[str, Row] = {}
    for document in documents:
        run = {"run": document["run"], "kind": document["kind"], "snapshots": []}
        runs.setdefault(document["run"], run)["snapshots"].append(document)
    for run in runs.values():
        run["disagreements"] = _disagreements(run["snapshots"])
        for snapshot in run["snapshots"]:
            del snapshot["run"], snapshot["kind"]
            counts: dict[str, Counter[str]] = {}
            for row in snapshot["observations"]:
                counts.setdefault(row["kind"], Counter())[row["status"] or "unknown"] += 1
            snapshot["observations"] = counts
            snapshot["unknown"] = snapshot.pop("facts")["unknown"]
    return {"scope": _scope_name(scope)[0], "comparison": comparison, "runs": [*runs.values()]}


def inspect_document(scope: str, key: str) -> dict[str, Any]:
    """Every stored fact of one snapshot in one scope."""
    with _transaction(_existing()) as db:
        found = _documents(db, _scope_id(db, scope), key)
        if not found:
            raise ValueError("No document with that id in this scope; see `evidence list --scope`")
        return {"scope": _scope_name(scope)[0], **_with_observations(db, found[0])}


def export(scopes: list[str] | None) -> dict[str, Any]:
    """Everything stored about the named scopes, kept apart; None asks for every scope."""
    with _transaction(_existing()) as db:
        names = [row["scope"] for row in _scopes(db)] if scopes is None else scopes
        exported = [
            {
                "scope": _scope_name(name)[0],
                "documents": [
                    _with_observations(db, row) for row in _documents(db, _scope_id(db, name))
                ],
            }
            for name in names
        ]
    return {"type": "archivebench-evidence", "version": SCHEMA_VERSION, "scopes": exported}


def _preview_id(*plan: Any) -> str:
    return core.fingerprint(plan)[:16]


def _approved(preview_id: str | None, current: str) -> bool:
    """Whether to go ahead; refuses an approval that was given for anything else."""
    if preview_id not in (None, current):
        raise DetailedError(
            "The index changed since that preview. Nothing was changed; preview again.",
            cause="preview_changed",
            preview_id=preview_id,
            current_preview_id=current,
        )
    return preview_id is not None


def forget(scope: str, preview_id: str | None = None) -> dict[str, Any]:
    """Preview removing one scope; with that preview's id, remove it and refuse it from now on."""
    name, key = _scope_name(scope)
    path = _existing()
    # The preview and the removal use the same transaction, so they see the same rows.
    with _transaction(path, write=True) as db:
        row = db.execute("SELECT id FROM scope WHERE key = ?", (key,)).fetchone()
        documents = _documents(db, row["id"]) if row else []
        documents = [_with_observations(db, document) for document in documents]
        current = _preview_id("forget", key, documents)
        plan = {
            "scope": name,
            "documents": len(documents),
            "preview_id": current,
            "executed": _approved(preview_id, current),
            "not_covered": [
                "exports you already made",
                "the run folders, archive folders and jobs themselves",
                "backups or synced copies of the index file",
            ],
        }
        if plan["executed"]:
            db.execute(
                "INSERT OR IGNORE INTO forgotten SELECT digest, 'evidence' FROM mark m "
                "JOIN document d ON d.id = m.document_id JOIN scope s ON s.id = d.scope_id "
                "WHERE s.key = ?",
                (key,),
            )
            digest = _scope_digest(db, key)
            db.execute("INSERT OR IGNORE INTO forgotten VALUES (?, 'scope')", (digest,))
            db.execute("DELETE FROM scope WHERE key = ?", (key,))
    return plan


def _forget_list(db: sqlite3.Connection, state: str) -> tuple[str, bytes, list[tuple[str, str]]]:
    """What a rebuild can keep of the forget list, and the salt its digests need."""
    try:
        [salt] = db.execute("SELECT salt FROM secret").fetchone() or [None]
        rows = [(row["digest"], row["what"]) for row in db.execute("SELECT * FROM forgotten")]
    except sqlite3.Error as error:
        # Another format may lack these tables. Any other failure that does not prove damage, such
        # as a busy file, must not cost the user the forget list.
        missing = getattr(error, "sqlite_errorcode", 0) == sqlite3.SQLITE_ERROR
        if not _proves_damage(error) and not (missing and state != "ready"):
            raise
        salt = None
    if salt is None:
        return "unreadable", secrets.token_bytes(32), []
    if state in ("older", "newer"):
        return "scope names only", salt, [row for row in rows if row[1] == "scope"]
    return "kept", salt, rows


def _rebuild_plan(path: Path, preview_id: str | None, *found: Any) -> Row:
    state, scopes, forget_list, _digest_of_file = found
    current = _preview_id("rebuild", *found)
    return {
        "state": state,
        "index": str(path),
        "scopes_removed": scopes,
        "forget_list": forget_list,
        "preview_id": current,
        "executed": _approved(preview_id, current),
    }


def rebuild(preview_id: str | None = None) -> dict[str, Any]:
    """Preview emptying the index; with that preview's id, empty it.

    The forget list stays. Import each scope again afterwards.
    """
    path = _existing()
    _recognize(path)
    salt, forgotten = secrets.token_bytes(32), []
    try:
        with _connect(path) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state, old = _state(db), core.digest(path)
            scopes = _scopes(db) if state == "ready" else None
            forget_list, salt, forgotten = _forget_list(db, state)
            plan = _rebuild_plan(path, preview_id, state, scopes, forget_list, old)
            if plan["executed"] and state != "damaged":
                find = "SELECT name FROM sqlite_master WHERE type = 'table'"
                for table in TABLES & {row["name"] for row in db.execute(find)}:
                    db.execute(f"DROP TABLE {table}")
                _create(db, salt, forgotten)
    except sqlite3.Error as error:
        if not _proves_damage(error):
            raise OSError(f"The evidence index could not be read: {error}") from error
        old = core.digest(path)
        plan = _rebuild_plan(path, preview_id, "damaged", None, "unreadable", old)
    if plan["executed"] and plan["state"] == "damaged":
        _install(path, salt, forgotten, old)
    return plan
