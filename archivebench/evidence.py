"""A private, rebuildable index of evidence ArchiveBench already saved.

`results.json`, `visual-reviews.json` and `archive-manifest.json` stay the source of truth: this
module only reads them, and only when the user imports them. It copies numbers, hashes and words
from a closed list, so nothing a person typed can enter the index except the scope name. What it
owns itself are a person's corrections, kept in the index, and the list of forgotten evidence, kept
in a file of its own so that losing the index cannot lose it.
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
from collections.abc import Callable, Generator, Iterable
from contextlib import closing, contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any

from . import core
from .archive import MANIFEST, DetailedError
from .calibration import PURPOSES, _profile_file
from .encoders import EFFORTS, SPECS
from .formats import PIXEL_FORMATS, RESOLUTIONS, format_variants, retention
from .contents import _in_proxies
from .jobs import keep_reason
from .locks import lock_owner
from .presets import resolve_settings
from .problems import ATTRIBUTIONS, KINDS, REASONS, load_reports
from .progressive import DEPTHS, fast_source_fingerprint

Row = dict[str, Any]

# Raise this when a table changes, or how a mark is made.
# Stored marks cannot be converted, so after a rebuild only forgotten scope names carry over.
# Version 4 held the forget list in a table; its marks are unchanged, so it is moved in place.
SCHEMA_VERSION = 5
IN_INDEX_VERSION = 4
# "ABev" in the SQLite header. It tells our file from any other database, even a damaged one.
APPLICATION_ID = 0x41426576

# A document is one imported record and never changes. A mark is a keyed hash of something that
# identifies evidence; forgetting keeps only the marks.
SCHEMA = """
CREATE TABLE scope (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, name TEXT NOT NULL);
CREATE TABLE document (
    id INTEGER PRIMARY KEY,
    scope_id INTEGER NOT NULL REFERENCES scope ON DELETE CASCADE,
    key TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('benchmark', 'archive-job')),
    status TEXT,
    imported_at TEXT NOT NULL,
    facts TEXT NOT NULL,
    UNIQUE (scope_id, key)
);
CREATE TABLE mark (
    document_id INTEGER NOT NULL REFERENCES document ON DELETE CASCADE,
    digest TEXT NOT NULL,
    PRIMARY KEY (document_id, digest)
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
CREATE TABLE secret (salt BLOB NOT NULL, listed INTEGER NOT NULL DEFAULT 0)
"""

# A correction is not tied to a document row, so a rebuild keeps it for the next import. `scope` is
# the keyed hash of the scope name.
CORRECTIONS = """
CREATE TABLE correction (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    document TEXT NOT NULL,
    reference TEXT,
    field TEXT NOT NULL,
    value TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    retracted_at TEXT
)
"""

TABLES = {"scope", "document", "mark", "observation", "correction", "secret"}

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
IDS = ("event", "source", "section", "setting", "build", "machine")


# Under these keys, records keep hashes of the FFmpeg programs, ArchiveBench's own files and the
# computer. Every client shares them, so they identify no evidence.
#   tools        results.json, and inside `hardware`
#   environment  results.json, and a preset's scope
#   hardware     archive-manifest.json
SHARED_KEYS = {"tools", "environment", "hardware"}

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
    *(*KINDS, *REASONS, *ATTRIBUTIONS),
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
    known = (type(value) is int and abs(value) < 2**63) or (
        type(value) is float and math.isfinite(value)
    )
    return value if known else None


def _match(pattern: str, value: Any) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(pattern, value, re.ASCII) else None


def _sha(value: Any) -> str | None:
    return _match(r"[0-9a-f]{64}", value)


def _file_hash(value: Any) -> str | None:
    """The hash of an archived file with its algorithm; one recorded without it is SHA-256."""
    found = _match(r"(blake3:)?[0-9a-f]{64}", value)
    return f"sha256:{found}" if found and ":" not in found else found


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
#     observations and `raw`, the JSON it came from.


def _hashes(value: Any) -> Generator[str]:
    """Every 256-bit hash in a raw record, as a key or a value at any depth.

    The name of any algorithm before it is left out, so an unknown one cannot escape either.
    """
    if isinstance(value, str):
        if found := re.fullmatch(r"(?:.*:)?([0-9a-fA-F]{64})", value):
            yield found[1].lower()
    elif isinstance(value, dict):
        for key in value.keys() - SHARED_KEYS:
            yield from _hashes(key)
            yield from _hashes(value[key])
    elif isinstance(value, list):
        for item in value:
            yield from _hashes(item)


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
        note = tool.get("identity_of")
        # Exact, because `_word` drops what follows punctuation, such as "program (unverified)".
        known[name]["identity_of"] = note if note in ("program", "launcher") else None
    return known, _build(known)


def _build(known: Row) -> str | None:
    """None unless the hashes are proven to be of the programs: a launcher outlives upgrades."""
    tools = [_dict(known.get(name)) for name in ("ffmpeg", "ffprobe")]
    proven = all(tool.get("identity_of") == "program" for tool in tools)
    return _combined(*(tool.get("sha256") for tool in tools)) if proven else None


def _stage(row: Row, sample: Any) -> str | None:
    """Old records leave out "tuning"; a validation section contradicts that default."""
    return _word(row.get("stage", None if str(sample).startswith("validation") else "tuning"))


def _sections(result: Row) -> dict[str, Row]:
    """Measured footage sections by sample id, with the identities the run already computed."""
    by_path = {Path(k): v for k, v in _dict(result.get("source_fingerprints")).items()}
    prints = list(_dict(result.get("source_fingerprints")).values())
    planned = _rows(_dict(result.get("config")).get("samples"))
    names = Counter(str(sample.get("id")) for sample in _rows(result.get("samples")))
    sections = {}
    for sample in _rows(result.get("samples")):
        name = _match(r"(sample|validation)-\d{1,6}", sample.get("id"))
        if name is None or names[name] > 1:
            continue
        number = _match(r"source-\d{1,6}", sample.get("source_id"))
        position = int(number.removeprefix("source-")) - 1 if number else -1
        source = _sha(prints[position]) if 0 <= position < len(prints) else None
        start = _number(sample.get("start"))
        index = int(name.partition("-")[2]) - 1
        if name.startswith("sample") and 0 <= index < len(planned):
            # The plan names the file too; when it names another one, neither is proven.
            if source and by_path.get(Path(str(planned[index].get("path"))), source) != source:
                source = None
            elif start is None:
                start = _number(planned[index].get("start"))
        video, seconds = _dict(sample.get("video")), _number(sample.get("seconds"))
        sections[name] = {
            "identity": _combined(source, start, seconds),
            "source": f"archivebench-fast-v1:{source}" if source else None,
            "source_in_run": number,
            "stage": _stage(sample, name),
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


def _stale(name: Any, changed: Callable[[Path], bool]) -> list[str]:
    """Why a source file, as its record names it, no longer stands for an original footage file.

    Read only, and the path is not stored. A file that is gone or unreadable stays unknown.
    """
    if not isinstance(name, str):
        return []
    path = PureWindowsPath(name)
    proxy = _in_proxies(Path(path.as_posix())) or re.search(
        r"[ _.-]proxy$", path.stem, re.IGNORECASE
    )
    found = ["proxy"] if proxy else []
    with suppress(OSError, ValueError):
        here = Path(name)
        if here.is_absolute() and here.is_file() and changed(here):
            found.append("source-changed")
    return found


def _reports(folder: Path) -> tuple[list[Row], list[Row]]:
    """The owner's problem reports beside an archive: as saved, and as observations.

    Notes and other typed text are left out.
    """
    try:
        saved = _rows(load_reports(folder))
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"Not a readable problem report file in {folder}") from error
    observations = []
    for number, report in enumerate(saved, 1):
        history = _rows(report.get("history"))
        if not history:
            continue
        first, last = history[0], history[-1]
        output, source = (
            _file_hash(report.get("output_hash")),
            _file_hash(report.get("source_hash")),
        )
        settings, setting = _archive_setting(_dict(report.get("settings")))
        facts = {
            "settings": settings,
            "reason": _word(last.get("reason")),
            "attribution": _word(last.get("attribution")),
            "reported_at": _time(first.get("recorded_at")),
            "retracted": bool(last.get("retracted")),
            # A report only gains states, so the longer history is the newer one.
            "revision": len(history),
        }
        # One report, wherever its archive was copied.
        event = _combined("report", output, facts["reported_at"])
        observations.append(
            _observation(
                f"reports/{number}",
                "human-judgment",
                _word(last.get("kind")),
                facts,
                event=event,
                source=source,
                setting=setting,
            )
        )
    return saved, observations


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
    for trial in _rows(result["trials"]):
        # A deeper run can give a variant id another format; then the id proves none.
        variant = _dict(variants.get(str(trial.get("variant"))))
        resolution = variant.get("resolution", "original")
        if variant and trial.get("resolution", resolution) != resolution:
            del variants[variant["id"]]
    # Records from before effort profiles used the balanced one (see aggregate_configs).
    effort = None if config.get("efforts") else "balanced"
    observations: list[Row] = []

    def add(reference: str, status: str | None, row: Row, facts: Row, **ids: Any) -> None:
        # A variant id is the user's own word; the format it stands for is not.
        row = {**_dict(variants.get(str(row.get("variant")))), **row}
        setting = {
            "encoder": _word(row.get("encoder")),
            "effort": _word(row.get("effort", effort)),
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

    for number, trial in enumerate(_rows(result["trials"]), 1):
        values, unknown = _values(trial, TRIAL_VALUES)
        values += _values(trial, ("xpsnr_y", "xpsnr_u", "xpsnr_v", "xpsnr_min"))[0]
        timings = next((v["value"] for v in values if v["name"] == "timings"), None)
        # The encoded bytes and the exact clock readings name one trial, wherever it is copied.
        event = _combined(_sha(trial.get("sha256")), timings)
        facts = {
            "stage": _stage(trial, trial.get("sample")),
            "origin": _origin(trial),
            "values": values,
            "encoded_sha256": _sha(trial.get("sha256")),
            "score_every_nth_frame": _number(trial.get("subsample")),
            "scoring_backend": _word(trial.get("scoring_backend")),
            "unknown": unknown,
        }
        add(f"trials/{number}", "measured", trial, facts, event=event)
    for number, screen in enumerate(_rows(result.get("screening")), 1):
        values, unknown = _values(screen, ("bytes", "encode_seconds", "vmaf", "vmaf_p5", "ssim"))
        facts = {"stage": "screen", "values": values, "unknown": [*unknown, "screened seconds"]}
        facts["encoded_sha256"] = _sha(screen.get("sha256"))
        event = _combined("screen", facts["encoded_sha256"], _number(screen.get("encode_seconds")))
        # A screen encodes a part of its section that is not recorded.
        add(f"screening/{number}", "measured", screen, facts, event=event, section=None)
    unfinished = set()
    for number, item in enumerate(_rows(result.get("work")), 1):
        if item.get("status") != "completed":
            work = tuple(str(item.get(k)) for k in ("sample", "variant", "encoder"))
            unfinished |= {(*work, str(item.get("quality"))), (*work, "None")}
            facts = {"stage": "tuning", "reason": _reason(item.get("reason"))}
            add(f"work/{number}", _word(item.get("status")), item, facts)
    for number, item in enumerate(_rows(result.get("skipped")), 1):
        # A fixed comparison lists the same failure in `work`, with more detail.
        work = tuple(str(item.get(k)) for k in ("sample", "variant", "encoder", "quality"))
        if work not in unfinished:
            facts = {"stage": _word(item.get("stage")), "reason": _reason(item.get("reason"))}
            facts["final"] = item["terminal"] if type(item.get("terminal")) is bool else None
            add(f"skipped/{number}", "skipped", item, facts)

    path = folder / "visual-reviews.json"
    reviews = _load(path) if path.is_file() else []
    for number, review in enumerate(_rows(reviews), 1):
        interval, candidate = _dict(review.get("interval")), _dict(review.get("candidate"))
        objections = review.get("objections")
        reviewed = _sha(candidate.get("sha256"))
        # Trial ids repeat between runs and encodes; the reviewed bytes and experiment do not.
        found = [
            n
            for n, trial in enumerate(_rows(result["trials"]), 1)
            if reviewed
            and (trial.get("id"), trial.get("sha256")) == (review.get("trial"), reviewed)
        ]
        same_run = review.get("benchmark_identity") in (None, result.get("identity"))
        trial = found[0] if same_run and len(found) == 1 else None
        facts = {
            "trial": f"trials/{trial}" if trial else None,
            "method": _word(review.get("method")),
            "start_seconds": _number(interval.get("start")),
            "seconds": _number(interval.get("seconds")),
            "objection_seconds": [_number(at) for at in objections]
            if isinstance(objections, list)
            else None,
            "candidate_sha256": reviewed,
            "recorded_at": _time(review.get("time")),
            "unknown": [
                "whether the reviewed media still matches",
                *([] if trial else ["which trial was reviewed"]),
            ],
        }
        reference = f"reviews/{trial or f'unknown-{number}'}"
        decision = _word(review.get("decision"))
        observations.append(_observation(reference, "human-judgment", decision, facts))

    stale = {}
    for name, value in _dict(result.get("source_fingerprints")).items():
        if _sha(value):
            why = _stale(name, lambda path: fast_source_fingerprint(path) != value)
            if why:
                stale[f"archivebench-fast-v1:{value}"] = why

    purpose = _word(config.get("purpose"))
    policy = result.get("rec709_policy")
    if policy is not None:
        policy = _match(r"native-samples-v\d{1,3}", policy) or "other"
    return {
        "kind": "benchmark",
        "status": _word(result.get("status")),
        # A source found changed later makes another document; the earlier one stays.
        "raw": [result, reviews, *([stale] if stale else [])],
        "observations": observations,
        "facts": {
            **({"stale_sources": stale} if stale else {}),
            "run_identity": run_identity,
            "strategy": _word(result.get("strategy", config.get("strategy", "tune"))),
            "depth": _word(config.get("depth")),
            "purpose": purpose,
            "validation_status": _word(result.get("validation_status")),
            "rec709_policy": policy,
            "session_seconds": _number(result.get("session_seconds")),
            "tools": tools,
            "hardware_identity": machine,
            "logical_cpus": _number(environment.get("logical_cpus")),
            "sections": sections,
            "unknown": [
                *([] if purpose else ["purpose"]),
                *([] if policy else ["rec709 policy"]),
                *([] if build else ["tool build"]),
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


def _resolved(document: Any) -> tuple[Row | None, str | None]:
    """The settings a job's runner would use from this preset; unknown if it would refuse it."""
    try:
        return _archive_setting(resolve_settings(document))
    except ValueError, TypeError, KeyError:
        return None, None


def _planned(job: Row, path: PureWindowsPath, base: tuple) -> tuple[str | None, tuple]:
    """What a job plans for one file: the action, and the settings with their identity."""
    root, exceptions = PureWindowsPath(str(job.get("source_root"))), job.get("exceptions", [])
    found = [item for item in _rows(exceptions) if root / str(item.get("path")) == path]
    readable = isinstance(exceptions, list) and len(_rows(exceptions)) == len(exceptions)
    if readable and path.is_relative_to(root) and len(found) < 2:
        action = found[0].get("action") if found else "encode"
        if action == "encode":
            return action, base
        if action == "keep-original":
            return action, (None, None)
        if action in ("stronger-setting", "other-resolution"):
            return action, _resolved(found[0].get("preset"))
    return None, (None, None)


def _archive_job(folder: Path | None, saved: Row | None = None) -> Row:
    """An archive folder's manifest, or a saved job that has none yet."""
    manifest = _record(folder, MANIFEST, "records") if folder else {"records": [], "job": saved}
    if saved is not None and manifest.get("job") != saved:
        raise ValueError("The job's archive folder belongs to another job; import that folder")
    job = _dict(manifest.get("job"))
    preset = _dict(job.get("preset"))
    base = own = _archive_setting(_dict(manifest.get("settings")))
    if job:
        base = _resolved(preset)
        if own[0] and own != base:
            base = (None, None)
    observations, done = [], set()
    for number, record in enumerate(_rows(manifest["records"]), 1):
        # Windows rules read both kinds of path and ignore case, as the runner does.
        path = PureWindowsPath(str(record.get("source")))
        done.add(path)
        source = _file_hash(record.get("source_hash"))
        algorithm, _, output = (_file_hash(record.get("output_hash")) or "sha256:").partition(":")
        # Only a manifest without a job applies its own settings to every file.
        settings, setting = _archive_setting(_dict(record.get("settings")))
        if not job and not record.get("settings"):
            settings, setting = base
        gaps = record.get("gaps")
        reasons = [_reason(gap) for gap in gaps] if isinstance(gaps, list) else []
        if record.get("status") == "failed":
            reasons.append(_reason(record.get("error")))
        elif record.get("status") == "keep_original" and not reasons:
            kept = _planned(job, path, base)[0] == "keep-original"
            reasons.append("job_exception" if kept else "not-recorded")
        # The runner writes a saving of 0 before it measures one.
        measured = record if _number(record.get("output_bytes")) else {**record, "saving": None}
        values, unknown = _values(measured, ("source_bytes", "output_bytes", "saving"))
        facts = {
            "settings": settings,
            "values": values,
            f"output_{algorithm}": output or None,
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
        root = PureWindowsPath(str(job.get("source_root")))
        selected = [root / str(name) for name in names]
    selected = selected if isinstance(selected, list) else None
    for number, name in enumerate(selected or [], 1):
        path = PureWindowsPath(str(name))
        if path not in done:
            action, (settings, setting) = _planned(job, path, base) if job else ("encode", base)
            kept = action == "keep-original"
            facts = {
                "settings": settings,
                "reasons": ["job_exception"] if kept else [],
                "unknown": ["source identity", *([] if settings or kept else ["settings"])],
            }
            observations.append(
                _observation(f"selected/{number}", "measured", "pending", facts, setting=setting)
            )
    evidence = _dict(preset.get("evidence"))
    rates = [name for name in UNITS if name.endswith("_per_second")]
    if values := _values(_dict(evidence.get("estimates")), rates)[0]:
        settings, setting = _resolved(preset)
        facts = {
            "settings": settings,
            "benchmark_identity": _sha(evidence.get("benchmark_identity")),
            "values": values,
            "unknown": ["retained streams", "verification", "untested footage"],
        }
        observations.append(
            _observation("preset/estimates", "predicted", None, facts, setting=setting)
        )
    decisions = {
        name: decision
        for name, decision in _dict(manifest.get("replacement_acceptance")).items()
        if _dict(decision).get("kind", name) == name
    }
    misfiled = len(decisions) < len(_dict(manifest.get("replacement_acceptance")))
    for name in DECISIONS:
        if decision := _dict(decisions.get(name)):
            unmet = decision.get("unmet_requirements")
            facts = {
                "binding": _sha(decision.get("binding")),
                "files": len(_rows(decision.get("mapping"))),
                "unmet_requirements": len(unmet) if isinstance(unmet, list) else None,
                "recorded_at": _time(decision.get("recorded_at")),
                "unknown": ["whether the accepted files and settings still match"],
            }
            kind = "approval" if name == "quality-tradeoff" else "human-judgment"
            status = _word(decision.get("decision"))
            observations.append(_observation(f"acceptance/{name}", kind, status, facts))
    suitability = _dict(manifest.get("suitability_acceptance"))
    if suitability.get("status") == "accepted-uncertain":
        facts = {
            "binding": _sha(suitability.get("binding")),
            "unknown": ["when", "whether it still matches"],
        }
        observations.append(_observation("suitability", "approval", "accept", facts))
    reports, reported = _reports(folder) if folder else ([], [])
    observations += reported
    stale = {}
    for record in _rows(manifest["records"]):
        source, size = _file_hash(record.get("source_hash")), _number(record.get("source_bytes"))
        # shortcut: a change that keeps the size goes unseen; hashing every original again
        # would read the whole archive source at each import.
        why = _stale(record.get("source"), lambda p: size is not None and p.stat().st_size != size)
        if source and why:
            stale[source] = why
    raw = [manifest, *([reports] if reports else []), *([stale] if stale else [])]
    return {
        "kind": "archive-job",
        "status": _word(manifest.get("last_run")) if folder else "not started",
        "raw": raw,
        "observations": observations,
        "facts": {
            **({"stale_sources": stale} if stale else {}),
            "settings": base[0],
            "tools_of_last_run": _tools(_dict(_dict(manifest.get("hardware")).get("tools")))[0],
            "suitability": _word(suitability.get("status")),
            "files_selected": len(selected) if selected is not None else None,
            "unknown": [
                *([] if selected is not None else ["file selection"]),
                *(
                    ["a decision of an unrecognized kind"]
                    if misfiled or set(decisions) - set(DECISIONS)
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


def _recognize(path: Path) -> int:
    """Refuse a file without our mark, before SQLite opens it; return its format version."""
    with path.open("rb") as stream:
        header = stream.read(100)
    ours = header[68:72] == APPLICATION_ID.to_bytes(4, "big")
    if header[:16] != b"SQLite format 3\0" or not ours:
        _refuse(path, "unrecognized")
    return int.from_bytes(header[60:64], "big")


def _version(db: sqlite3.Connection) -> int:
    return db.execute("PRAGMA user_version").fetchone()[0]


def _state(db: sqlite3.Connection) -> str:
    version = _version(db)
    if version not in (IN_INDEX_VERSION, SCHEMA_VERSION):
        return "older" if version < SCHEMA_VERSION else "newer"
    needed = TABLES
    if version == IN_INDEX_VERSION:
        needed = TABLES - {"correction"} | {"forgotten"}
    try:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
        intact = db.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
        salted = needed <= tables and db.execute("SELECT salt FROM secret").fetchone()
        return "ready" if intact and salted else "damaged"
    except sqlite3.Error as error:
        if _proves_damage(error):
            return "damaged"
        raise


def _proves_damage(error: sqlite3.Error) -> bool:
    """Whether SQLite found bad content, not a busy file, a full disk or a failed read."""
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    return code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def _upgrade(db: sqlite3.Connection) -> None:
    """Move an index's own forget list to its file, inside the caller's write transaction."""
    if _version(db) != IN_INDEX_VERSION or _state(db) != "ready":
        return
    rows = [(row["digest"], row["what"]) for row in db.execute("SELECT * FROM forgotten")]
    # On disk before the table goes: an interruption leaves it in both places, never in neither.
    _add_forgotten(_salt(db), rows)
    db.execute("DROP TABLE forgotten")
    db.execute("ALTER TABLE secret ADD COLUMN listed INTEGER NOT NULL DEFAULT 0")
    _mark_listed(db)
    # Only an older version's rebuild leaves this table here, and it always makes a new salt, so
    # no row in it can belong to any scope again.
    db.execute("DROP TABLE IF EXISTS correction")
    db.execute(CORRECTIONS)
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


@contextmanager
def _transaction(
    path: Path, write: bool = False, then: Callable[[], None] | None = None
) -> Generator[sqlite3.Connection]:
    """One consistent view of a usable index; a write commits as a whole or not at all.

    `then` runs after a successful commit, while no other process can use the index.
    """
    version = _recognize(path)
    try:
        with _connect(path) as db:
            if then:
                # Keeps the lock of the commit until the connection closes.
                db.execute("PRAGMA locking_mode = EXCLUSIVE")
            if version == IN_INDEX_VERSION:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    _upgrade(db)
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                _refuse(path, _state(db))
                yield db
            if then:
                then()
    except sqlite3.Error as error:
        if _proves_damage(error):
            _refuse(path, "damaged")
        raise OSError(f"The evidence index could not be used: {error}") from error


def _create(db: sqlite3.Connection, salt: bytes, corrections: list[tuple]) -> None:
    """Every table of an empty index, inside the caller's transaction."""
    for statement in [*SCHEMA.split(";"), CORRECTIONS]:
        db.execute(statement)
    db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    db.execute("INSERT INTO secret (salt) VALUES (?)", (salt,))
    _mark_listed(db)
    db.executemany("INSERT INTO correction VALUES (?, ?, ?, ?, ?, ?, ?, ?)", corrections)


def _install(path: Path, salt: bytes, old: str | None) -> None:
    """Put an empty index in place of the damaged file whose digest is `old`, or of no file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix="evidence-", suffix=".new", dir=path.parent)
    os.close(handle)
    fresh = Path(name)
    try:
        with _connect(fresh) as db, db:
            db.execute("BEGIN IMMEDIATE")
            _create(db, salt, [])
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


# --- The forget list: for each salt, the keyed hashes of what was forgotten.


def forgotten_path() -> Path:
    """Beside the index, and left alone when the index is deleted or rebuilt."""
    return index_path().with_name("evidence-forgotten.json")


def _forgotten() -> dict[str, dict[str, str]]:
    """The list; empty without a file, and an error rather than empty when it cannot be read."""
    path = forgotten_path()
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return {}
    try:
        value = _dict(json.loads(content))
    except ValueError:
        value = {}
    salts = value.get("salts")
    known = value.get("type") == "archivebench-forgotten" and value.get("version") == 1
    if (
        not known
        or not isinstance(salts, dict)
        or not all(
            _sha(salt)
            and isinstance(group, dict)
            and all(
                _sha(digest) and what in ("scope", "evidence") for digest, what in group.items()
            )
            for salt, group in salts.items()
        )
    ):
        raise DetailedError(
            "The list of forgotten evidence cannot be read. Nothing was changed. Restore that "
            "file, or move it away and forget those scopes again.",
            cause="forget_list_unreadable",
            forget_list=str(path),
        )
    return salts


def _write_forgotten(salts: dict[str, dict[str, str]]) -> None:
    """Replace the list as a whole: an interrupted write leaves the earlier one."""
    path = forgotten_path()
    value = {"type": "archivebench-forgotten", "version": 1, "salts": salts}
    handle, name = tempfile.mkstemp(prefix="evidence-", suffix=".new", dir=path.parent)
    fresh = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(fresh, path)
    finally:
        fresh.unlink(missing_ok=True)


def _add_forgotten(salt: bytes, rows: list[tuple[str, str]]) -> None:
    if rows:
        salts = _forgotten()
        group = salts.setdefault(salt.hex(), {})
        for digest, what in rows:
            group.setdefault(digest, what)
        _write_forgotten(salts)


def _mark_listed(db: sqlite3.Connection) -> None:
    if forgotten_path().exists():
        db.execute("UPDATE secret SET listed = 1")


def _list_missing(db: sqlite3.Connection) -> bool:
    """Whether a list was written and is gone. An index that cannot say counts as one that was."""
    if forgotten_path().exists():
        return False
    try:
        [listed] = db.execute("SELECT listed FROM secret").fetchone()
    except sqlite3.Error, TypeError:
        return True
    return bool(listed)


def _require_list(db: sqlite3.Connection) -> None:
    if _list_missing(db):
        raise DetailedError(
            "The list of forgotten evidence is missing. Nothing was changed. Restore that file. "
            "If it is lost, preview `evidence rebuild`, approve it, then forget those scopes again.",
            cause="forget_list_missing",
            forget_list=str(forgotten_path()),
        )


def _new_salt() -> bytes:
    """The salt the forget list already uses, so that a new index adds no other."""
    known = next(iter(_forgotten()), None)
    return bytes.fromhex(known) if known else secrets.token_bytes(32)


# --- Scopes, marks and the forget list.


def _scope_name(name: str) -> tuple[str, str]:
    """The name as shown, and the form that decides whether two names are the same."""
    shown = unicodedata.normalize("NFC", " ".join(name.split()))
    if not 1 <= len(shown) <= 80 or not shown.isprintable() or re.search(r"[/\\:]", shown):
        raise ValueError("Name the client or project in 1 to 80 characters, not with a path")
    return shown, unicodedata.normalize("NFC", shown.casefold())


def _salt(db: sqlite3.Connection) -> bytes:
    return db.execute("SELECT salt FROM secret").fetchone()[0]


def _scope_digest(salt: bytes, key: str) -> str:
    # A name is easy to guess, so make each guess slow.
    return hashlib.scrypt(key.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32).hex()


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


def _store(db: sqlite3.Connection, scope_id: int, document: Row, content: str, marks: set) -> Row:
    """Add one document, unless the scope already holds exactly this record."""
    key = content[:16]
    kept = {"document": key, "kind": document["kind"], "status": document["status"]}
    kept["observations"] = len(document["observations"])
    if _documents(db, scope_id, key):
        return {**kept, "result": "unchanged"}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    target = db.execute(
        "INSERT INTO document (scope_id, key, kind, status, imported_at, facts) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (scope_id, key, kept["kind"], kept["status"], now, json.dumps(document["facts"])),
    ).lastrowid
    db.executemany("INSERT INTO mark VALUES (?, ?)", [(target, digest) for digest in marks])
    columns = ("reference", "kind", "status", *IDS)
    db.executemany(
        f"INSERT INTO observation (document_id, {', '.join(columns)}, facts) "
        f"VALUES ({', '.join('?' * (len(columns) + 2))})",
        [
            (target, *(row[name] for name in columns), json.dumps(row["facts"]))
            for row in document["observations"]
        ],
    )
    return {**kept, "result": "imported"}


def import_evidence(scope: str, sources: list[Path], readd: bool = False) -> dict[str, Any]:
    """Copy facts from saved runs and archive jobs into one scope; all of them or none."""
    name, key = _scope_name(scope)
    documents = [document for source in sources for document in _parse(source)]
    if not documents:
        raise ValueError("Name at least one run folder, archive folder or saved job")
    path = index_path()
    if not path.exists():
        _install(path, _new_salt(), None)
    readded: dict[str, set[str]] = {}

    def shorten() -> None:
        # Interrupted before this, the list still refuses what was imported: too much, not less.
        if readded:
            salts = _forgotten()
            for salt, digests in readded.items():
                for digest in digests:
                    salts.get(salt, {}).pop(digest, None)
            _write_forgotten(salts)

    with _transaction(path, write=True, then=shorten if readd else None) as db:
        _require_list(db)
        _mark_listed(db)
        salt = _salt(db)
        # The content itself is a mark too: a record may hold no hash at all. Keep the order of
        # its keys: `source-1` means the first of the source fingerprints.
        found = [
            (document, [json.dumps(document["raw"]), *{*_hashes(document["raw"])}])
            for document in documents
        ]
        # Each salt in the list recognizes what was forgotten under it.
        refused = set()
        for other, group in _forgotten().items():
            key_salt = bytes.fromhex(other)
            wanted = {_scope_digest(key_salt, key)}
            wanted |= {_digest(key_salt, value) for _, values in found for value in values}
            for digest in wanted & group.keys():
                if readd:
                    readded.setdefault(other, set()).add(digest)
                else:
                    refused.add(group[digest])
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
        stored = []
        for document, values in found:
            marks = {_digest(salt, value) for value in values}
            stored.append(_store(db, scope_id, document, _digest(salt, values[0]), marks))
    results = dict(Counter(row["result"] for row in stored))
    return {"scope": name, "index": str(path), "results": results, "documents": stored}


def _documents(db: sqlite3.Connection, scope_id: int, key: str | None = None) -> list[Row]:
    rows = db.execute(
        "SELECT id, key AS document, kind, status, imported_at, facts FROM document "
        "WHERE scope_id = ? AND key = COALESCE(?, key) ORDER BY id",
        (scope_id, key),
    )
    return [{**dict(row), "facts": json.loads(row["facts"])} for row in rows]


def _corrections(db: sqlite3.Connection, scope: str, document: str) -> list[Row]:
    rows = db.execute(
        "SELECT id, reference, field, value, recorded_at, retracted_at FROM correction "
        "WHERE scope = ? AND document = ? ORDER BY id",
        (scope, document),
    )
    return [{**dict(row), "value": json.loads(row["value"])} for row in rows]


def _with_observations(db: sqlite3.Connection, document: Row, scope: str) -> Row:
    rows = db.execute(
        f"SELECT reference, kind, status, {', '.join(IDS)}, facts "
        "FROM observation WHERE document_id = ? ORDER BY id",
        (document.pop("id"),),
    )
    observations = [{**dict(row), "facts": json.loads(row["facts"])} for row in rows]
    # Older versions of the index stored a build for hashes that may be of a launcher.
    if _build(_dict(document["facts"].get("tools"))) is None:
        observations = [{**row, "build": None} for row in observations]
    if document["kind"] == "benchmark":
        document["facts"].setdefault("rec709_policy", None)
    corrections = _corrections(db, scope, document["document"])
    shown = {**document, "observations": observations}
    for correction in corrections:
        targets = [shown]
        if correction["reference"] is not None:
            targets = [row for row in observations if row["reference"] == correction["reference"]]
        correction["original"] = None
        if len(targets) == 1:
            with suppress(ValueError):
                correction["original"] = _recorded(targets[0], correction["field"])
    return {**document, "observations": observations, "corrections": corrections}


def _marks(documents: list[Row]) -> dict[str, Row]:
    """What repeats what and what is stale in one scope, by "document/reference".

    Computed at each read and kept beside the documents, which never change. Of two results of one
    setting on one section: the same encode is a copy, another encode on the same build and
    machine is a repeat, and a proven other build or machine is another setup.
    """
    stale: dict[str, set[str]] = {}
    groups: dict[tuple, list[tuple[str, Row]]] = {}
    marks: dict[str, Row] = {}
    for document in documents:
        for source, why in _dict(document["facts"].get("stale_sources")).items():
            stale.setdefault(source, set()).update(why)
    for document in documents:
        for row in document["observations"]:
            name = f"{document['document']}/{row['reference']}"
            if row["source"] in stale:
                marks[name] = {"stale": sorted(stale[row["source"]])}
            trial = row["kind"] == "measured" and row["reference"].startswith("trials/")
            if trial and row["section"] and row["setting"]:
                groups.setdefault((row["section"], row["setting"]), []).append((name, row))
    # shortcut: each list names every other member, which grows with the square of the copies.
    for members in groups.values():
        for name, row in members:
            for other, found in members:
                if other == name:
                    continue
                both = [(row[key], found[key]) for key in ("build", "machine")]
                differs = [
                    key
                    for key, (one, two) in zip(("build", "machine"), both)
                    if one and two and one != two
                ]
                entry: Any = other
                if row["event"] and row["event"] == found["event"]:
                    relation = "copy_of"
                elif differs:
                    relation, entry = "other_setup", {"observation": other, "differs": differs}
                elif row["event"] and found["event"] and all(all(pair) for pair in both):
                    relation = "repeat_of"
                else:
                    relation = "unknown_relation"
                marks.setdefault(name, {}).setdefault(relation, []).append(entry)
    return marks


def _scope_documents(db: sqlite3.Connection, name: str, gone: Any = ()) -> list[Row]:
    """One scope's documents with their observations, without any that holds a mark in `gone`."""
    digest = _scope_key_digest(db, name)
    found = []
    for document in _documents(db, _scope_id(db, name)):
        marks = db.execute("SELECT digest FROM mark WHERE document_id = ?", (document["id"],))
        if not gone or not any(mark["digest"] in gone for mark in marks):
            found.append(_with_observations(db, document, digest))
    return found


def _scope_key_digest(db: sqlite3.Connection, name: str) -> str:
    return _scope_digest(_salt(db), _scope_name(name)[1])


def _scopes(db: sqlite3.Connection) -> list[Row]:
    rows = db.execute(
        "SELECT name AS scope, "
        "SUM(d.kind = 'benchmark') AS benchmarks, "
        "SUM(d.kind = 'archive-job') AS archive_jobs "
        "FROM scope s JOIN document d ON d.scope_id = s.id GROUP BY s.id ORDER BY s.key"
    )
    return [dict(row) for row in rows]


def _existing() -> Path:
    path = index_path()
    if not path.exists():
        raise DetailedError("Nothing is indexed yet.", cause="index_absent", index=str(path))
    return path


def list_scopes() -> dict[str, Any]:
    """Scope names with their document counts. Nothing is compared across scopes."""
    path = index_path()
    if not path.exists():
        return {"index": str(path), "state": "absent", "scopes": []}
    with _transaction(path) as db:
        return {"index": str(path), "state": "ready", "scopes": _scopes(db)}


def list_documents(scope: str) -> dict[str, Any]:
    """The documents of one scope, in the order of their import."""
    with _transaction(_existing()) as db:
        rows = db.execute(
            "SELECT d.key AS document, d.kind, d.status, imported_at, COUNT(o.id) AS observations, "
            "(SELECT COUNT(*) FROM correction c WHERE c.scope = ? AND c.document = d.key "
            "AND c.retracted_at IS NULL) AS corrections "
            "FROM document d LEFT JOIN observation o ON o.document_id = d.id "
            "WHERE scope_id = ? GROUP BY d.id ORDER BY d.id",
            (_scope_key_digest(db, scope), _scope_id(db, scope)),
        )
        return {"scope": _scope_name(scope)[0], "documents": [dict(row) for row in rows]}


def inspect_document(scope: str, key: str) -> dict[str, Any]:
    """Every stored fact of one document in one scope."""
    with _transaction(_existing()) as db:
        documents = _scope_documents(db, scope)
        found = next((d for d in documents if d["document"] == key), None)
        if found is None:
            raise ValueError("No document with that id in this scope; see `evidence list --scope`")
        marks = {
            name.partition("/")[2]: value
            for name, value in _marks(documents).items()
            if name.partition("/")[0] == key
        }
        return {"scope": _scope_name(scope)[0], **found, "marks": marks}


def export(scopes: list[str] | None) -> dict[str, Any]:
    """Everything stored about the named scopes, kept apart; None asks for every scope."""
    with _transaction(_existing()) as db:
        names = [row["scope"] for row in _scopes(db)] if scopes is None else scopes
        exported = []
        for name in names:
            documents = _scope_documents(db, name)
            entry = {"scope": _scope_name(name)[0], "documents": documents}
            exported.append({**entry, "marks": _marks(documents)})
    return {"type": "archivebench-evidence", "version": SCHEMA_VERSION, "scopes": exported}


def build_identity(tools: dict[str, Any]) -> str | None:
    """The build a run with these `programs.toolchain()` facts would record; None if unproven."""
    return _tools(tools)[1]


def usable_documents(scope: str) -> list[Row]:
    """One scope's documents with their observations and corrections, without any document that
    shares evidence with something forgotten since its import."""
    with _transaction(_existing()) as db:
        _require_list(db)
        found = _scope_documents(db, scope, _forgotten().get(_salt(db).hex(), {}))
    marks = _marks(found)
    for document in found:
        for row in document["observations"]:
            mark = marks.get(f"{document['document']}/{row['reference']}", {})
            if "stale" in mark:
                row["stale"] = mark["stale"]
    return found


# --- Corrections.


def _recorded(target: Row, field: str) -> Any:
    """The one recorded value a field names, such as "facts.settings.quality"."""
    parts = field.split(".")
    node: Any = target if parts[0] in ("facts", "status") else None
    for part in parts:
        if isinstance(node, list):
            # A list of named numbers: "facts.values.vmaf".
            node = {row["name"]: row["value"] for row in _rows(node) if "name" in row}
        if not isinstance(node, dict) or part not in node:
            raise ValueError("No such recorded fact; see `evidence inspect`")
        node = node[part]
    if isinstance(node, (dict, list)):
        raise ValueError("Name one value inside that fact; see `evidence inspect`")
    return node


# The kind of each correctable fact by its name, so an unknown one cannot take any other.
NUMBERS = set(
    "quality width height minimum_saving score_every_nth_frame start_seconds seconds "
    "source_seconds frames original_bits_per_second session_seconds logical_cpus files "
    "files_selected unmet_requirements".split()
)
CHOICES = {
    "encoder": {*SPECS},
    "effort": {*EFFORTS},
    "pixel_format": {*PIXEL_FORMATS},
    "resolution": {*RESOLUTIONS},
    "depth": {*DEPTHS},
    "purpose": {*PURPOSES},
    "strategy": {"fixed", "tune", "progressive"},
    "stage": {"tuning", "validation", "capability", "screen"},
    "method": {"native", "browser", "editor"},
    "codec": set("h264 hevc av1 vp9 prores dnxhd mjpeg mpeg2video mpeg4 ffv1".split()),
    "container": {"mov", "mp4", "mkv"},
    "scoring_backend": {"libvmaf", "libvmaf_cuda"},
}
# Statuses that this module writes itself, beside the words it copies from records.
STATUSES = {"measured", "skipped"}


def _check_correction(name: str, current: Any, value: Any) -> None:
    """Only unknown or a value of this field's own kind; never typed text."""
    words = WORDS | STATUSES
    policy = name == "rec709_policy"
    if isinstance(current, str) and not policy and current not in words | {"other"}:
        raise ValueError("That fact is an identity or a time, which cannot be corrected")
    if value is None:
        return
    if policy:
        fits = _match(r"native-samples-v\d{1,3}", value) is not None
    elif name in CHOICES:
        fits = isinstance(value, str) and value in CHOICES[name]
    elif name in NUMBERS or type(current) in (int, float):
        fits = _number(value) is not None
    elif name == "final" or isinstance(current, bool):
        fits = isinstance(value, bool)
    else:
        fits = isinstance(current, str) and isinstance(value, str) and value in words
    if not fits:
        raise ValueError("That is not a value of this fact's kind; give one that is, or unknown")


def correct(
    scope: str, document: str, field: str, value: Any, reference: str | None = None
) -> dict[str, Any]:
    """Record a correction of one fact beside the original, which stays as it was."""
    with _transaction(_existing(), write=True) as db:
        found = _documents(db, _scope_id(db, scope), document)
        if not found:
            raise ValueError("No document with that id in this scope; see `evidence list --scope`")
        digest = _scope_key_digest(db, scope)
        shown = _with_observations(db, found[0], digest)
        targets = [shown]
        if reference is not None:
            targets = [row for row in shown["observations"] if row["reference"] == reference]
        if len(targets) != 1:
            raise ValueError("That reference does not name one observation of this document")
        current = _recorded(targets[0], field)
        _check_correction(field.rsplit(".", 1)[-1], current, value)
        same = [
            row
            for row in shown["corrections"]
            if (row["reference"], row["field"]) == (reference, field) and not row["retracted_at"]
        ]
        # Compared as JSON: 1, 1.0 and true are different records.
        if same and json.dumps(same[0]["value"]) == json.dumps(value):
            return {**same[0], "result": "unchanged"}
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        db.executemany(
            "UPDATE correction SET retracted_at = ? WHERE id = ?",
            [(now, row["id"]) for row in same],
        )
        made = db.execute(
            "INSERT INTO correction (scope, document, reference, field, value, recorded_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (digest, document, reference, field, json.dumps(value), now),
        ).lastrowid
    record = {"id": made, "reference": reference, "field": field, "value": value}
    record["original"] = current
    return {**record, "recorded_at": now, "retracted_at": None, "result": "corrected"}


def retract(scope: str, document: str, correction: int) -> dict[str, Any]:
    """Withdraw one correction; it stays on record with the time it was withdrawn."""
    with _transaction(_existing(), write=True) as db:
        digest = _scope_key_digest(db, scope)
        rows = _corrections(db, digest, document)
        found = [row for row in rows if row["id"] == correction]
        if not found:
            raise ValueError("No correction with that id on this document; see `evidence inspect`")
        if found[0]["retracted_at"]:
            return {**found[0], "result": "unchanged"}
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        db.execute("UPDATE correction SET retracted_at = ? WHERE id = ?", (now, correction))
    return {**found[0], "retracted_at": now, "result": "retracted"}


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
        digest = _scope_key_digest(db, scope)
        documents = _documents(db, row["id"]) if row else []
        documents = [_with_observations(db, document, digest) for document in documents]
        # A rebuild leaves corrections without their document, so count them by scope.
        corrections = [
            list(found)
            for found in db.execute("SELECT * FROM correction WHERE scope = ?", (digest,))
        ]
        current = _preview_id("forget", key, documents, corrections)
        plan = {
            "scope": name,
            "documents": len(documents),
            "corrections": len(corrections),
            "preview_id": current,
            "executed": _approved(preview_id, current),
            "not_covered": [
                "exports you already made",
                "the run folders, archive folders and jobs themselves",
                "backups or synced copies of the index file",
                "the same runs under another client, for what a rebuild emptied and you did not "
                "import again",
            ],
        }
        if plan["executed"]:
            # A new list would stand in for the missing one, and the loss would go unnoticed.
            _require_list(db)
            marks = db.execute(
                "SELECT digest FROM mark m JOIN document d ON d.id = m.document_id "
                "JOIN scope s ON s.id = d.scope_id WHERE s.key = ?",
                (key,),
            )
            forgotten = [(mark["digest"], "evidence") for mark in marks]
            # The list first: if the removal then fails, too much is refused, never too little.
            _add_forgotten(_salt(db), [*forgotten, (digest, "scope")])
            _mark_listed(db)
            db.execute("DELETE FROM correction WHERE scope = ?", (digest,))
            db.execute("DELETE FROM scope WHERE key = ?", (key,))
    return plan


def _index_forget_list(
    db: sqlite3.Connection, state: str, version: int
) -> tuple[str, bytes | None, list[tuple[str, str]]]:
    """What the index itself still holds of the forget list, which only older formats do."""
    try:
        [salt] = db.execute("SELECT salt FROM secret").fetchone() or [None]
        find = "SELECT 1 FROM sqlite_master WHERE name = 'forgotten'"
        rows = None
        if db.execute(find).fetchone():
            rows = [(row["digest"], row["what"]) for row in db.execute("SELECT * FROM forgotten")]
    except sqlite3.Error as error:
        # Another format may lack these tables. Any other failure that does not prove damage, such
        # as a busy file, must not cost the user the forget list.
        missing = getattr(error, "sqlite_errorcode", 0) == sqlite3.SQLITE_ERROR
        if not _proves_damage(error) and not (missing and state != "ready"):
            raise
        salt = rows = None
    if salt is None or rows is None:
        # From this version on, the list is not in the index, so nothing of it is at stake.
        return ("kept" if version >= SCHEMA_VERSION else "unreadable"), salt, []
    if state in ("older", "newer"):
        return "scope names only", salt, [row for row in rows if row[1] == "scope"]
    return "kept", salt, rows


def _rebuild_plan(path: Path, preview_id: str | None, *found: Any) -> Row:
    state, scopes, forget_list, corrections, _digest_of_file = found
    current = _preview_id("rebuild", *found)
    return {
        "state": state,
        "index": str(path),
        "scopes_removed": scopes,
        "forget_list": forget_list,
        "corrections_kept": None if corrections is None else len(corrections),
        "preview_id": current,
        "executed": _approved(preview_id, current),
    }


def rebuild(preview_id: str | None = None) -> dict[str, Any]:
    """Preview emptying the index; with that preview's id, empty it.

    The forget list and the corrections stay. Import each scope again afterwards.
    """
    path = _existing()
    version = _recognize(path)
    fallback = _new_salt()
    salt = None
    try:
        with _connect(path) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state, old = _state(db), core.digest(path)
            scopes = _scopes(db) if state == "ready" else None
            forget_list, salt, held = _index_forget_list(db, state, _version(db))
            if forget_list == "kept" and not held and _list_missing(db):
                forget_list = "missing"
            # None when they cannot be read, or are of a format this version does not know.
            corrections = None
            if state == "ready":
                corrections = []
                if _version(db) == SCHEMA_VERSION:
                    corrections = [tuple(row) for row in db.execute("SELECT * FROM correction")]
            elif state == "older" and version < IN_INDEX_VERSION:
                corrections = []
            plan = _rebuild_plan(path, preview_id, state, scopes, forget_list, corrections, old)
            if plan["executed"]:
                if salt is not None:
                    _add_forgotten(salt, held)
                if state != "damaged":
                    find = "SELECT name FROM sqlite_master WHERE type = 'table'"
                    for table in (TABLES | {"forgotten"}) & {r["name"] for r in db.execute(find)}:
                        db.execute(f"DROP TABLE {table}")
                    _create(db, salt or fallback, corrections or [])
    except sqlite3.Error as error:
        if not _proves_damage(error):
            raise OSError(f"The evidence index could not be read: {error}") from error
        old = core.digest(path)
        kept = "unreadable"
        if version >= SCHEMA_VERSION:
            kept = "kept" if forgotten_path().exists() else "missing"
        plan = _rebuild_plan(path, preview_id, "damaged", None, kept, None, old)
    if plan["executed"] and plan["state"] == "damaged":
        _install(path, salt or fallback, old)
    return plan
