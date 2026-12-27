"""Marks that say what footage is worth, and which files one editor export uses.

A mark becomes an ordinary file choice (`contents --pick`), and only through a rule the person
wrote. An imported edit only suggests, or keeps a file unchanged when a clip is unclear.
Nothing in this module writes, encodes, approves or deletes a file.
"""

import hashlib
import json
import math
import os
import posixpath
import re
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from .archive import safe
from .choices import FEWER_PIXELS, KEEP, OPTIONS, SMALLER
from .contents import BY_TYPE, SHOWN, _in_proxies, _is_proxy_of, _line, _look, _scan
from .core import primary, probe
from .mux import timecode

MARKS = {
    "protected_original": "Protected original",
    "select": "Select",
    "reusable": "Reusable",
    "reference": "Reference",
    "can_be_made_again": "Can be made again",
}
PERSON, IMPORTED = "person", "imported edit"
USED, UNCLEAR, UNUSED = "used in this edit", "possibly used; unresolved", "unused in this edit"
MAX_BYTES = 32 * 1024 * 1024
RETIME = re.compile(r"time|speed|freeze", re.IGNORECASE)


def _read(path: Path, kind: str) -> tuple[Any, str]:
    """JSON from a file that anyone could have written."""
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"The {kind} is larger than {MAX_BYTES // 1024**2} MiB")
    try:
        # Bytes, because Windows PowerShell 5.1 saves redirected output as UTF-16.
        return json.loads(data), hashlib.sha256(data).hexdigest()
    except (ValueError, RecursionError) as error:
        raise ValueError(f"The {kind} is not readable JSON") from error


def load_marks(path: Path) -> dict[str, Any]:
    """A saved decision list, also from a saved `--json selections` result."""
    document, _ = _read(path, "decision list")
    if isinstance(document, dict):
        document = document.get("decision_list", document)
    if (
        not isinstance(document, dict)
        or document.get("type") != "archivebench-selections"
        or document.get("version") != 1
        or not isinstance(document.get("rules"), dict)
        or not isinstance(document.get("marks"), list)
    ):
        raise ValueError(
            "A decision list needs type archivebench-selections, version 1, rules and marks"
        )
    for mark, option in document["rules"].items():
        if mark not in MARKS or not isinstance(option, str) or option not in OPTIONS:
            raise ValueError(
                f"Rule {mark}={option} must be one of {', '.join(MARKS)} with one of "
                f"{', '.join(OPTIONS)}"
            )
    if document["rules"].get("protected_original", KEEP) != KEEP:
        raise ValueError("A protected original always stays unchanged")
    seen = set()
    for row in document["marks"]:
        if (
            not isinstance(row, dict)
            or not {"path", "mark", "source"} <= set(row) <= {"path", "mark", "source", "edit"}
            or not all(isinstance(value, str) for value in row.values())
            or row["mark"] not in MARKS
            or row["source"] not in (PERSON, IMPORTED)
        ):
            raise ValueError(
                f"Each mark needs a path, a mark ({', '.join(MARKS)}) and a source "
                f"({PERSON} or {IMPORTED})"
            )
        row["path"] = Path(row["path"]).as_posix()
        if row["path"] in seen:
            raise ValueError(f"Two marks for {row['path']}")
        seen.add(row["path"])
    return document


def frames(text: str, rate: Fraction | float) -> int:
    """The frame number of a timecode; `;` before the frames means drop-frame."""
    nominal = round(rate)
    found = re.fullmatch(r"(\d\d):([0-5]\d):([0-5]\d)([:;.])(\d\d\d?)", text)
    if not found or int(found[5]) >= nominal:
        raise ValueError(f"Timecode {text} does not fit the frame rate")
    hours, minutes, seconds, frame = (int(found[n]) for n in (1, 2, 3, 5))
    minutes += hours * 60
    count = (minutes * 60 + seconds) * nominal + frame
    if found[4] == ":":
        return count
    dropped = nominal // 15
    if nominal % 30 or not math.isclose(rate, nominal * 1000 / 1001, abs_tol=0.005):
        raise ValueError("Drop-frame timecode needs 29.97 or 59.94 frames per second")
    if minutes % 10 and not seconds and frame < dropped:
        raise ValueError(f"Drop-frame timecode has no {text}")
    return count - dropped * (minutes - minutes // 10)


def _file_span(path: Path, ffprobe: str) -> tuple[int, int, Fraction]:
    """First frame number, frame count and frame rate of a video file."""
    info = probe(path, ffprobe)
    stream = primary(info)
    start = timecode(info)
    if start is None:
        raise ValueError("The file has no timecode")
    rate = Fraction(stream["avg_frame_rate"])
    count = stream.get("nb_frames") or round(Fraction(stream["duration"]) * rate)
    return frames(start, rate), int(count), rate


def _media_span(media: Any) -> tuple[int, int, float, float] | None:
    """First frame, frame count and both rates of an `available_range`, when it is usable."""
    try:
        start, count = media["start_time"], media["duration"]
        first, length = round(float(start["value"])), round(float(count["value"]))
        return first, length, float(start["rate"]), float(count["rate"])
    except KeyError, TypeError, ValueError, OverflowError:
        return None


def _same_media(
    media: tuple[int, int, float, float] | None, path: Path, ffprobe: str
) -> str | None:
    """Why the media the edit describes is not surely this file, or None when it is."""
    if media is None:
        return "Only the name matches: the edit does not give the start and duration of the media"
    try:
        first, length, rate = _file_span(path, ffprobe)
    except (
        *(OSError, RuntimeError, ValueError, KeyError, ZeroDivisionError),
        subprocess.TimeoutExpired,
    ) as error:
        reason = str(error) if isinstance(error, ValueError) else "ffprobe could not read it"
        return f"Only the name matches: {reason}"
    # 23.976 and 23.98 are the same rate; 24 is another one.
    if any(not math.isclose(value, rate, abs_tol=0.005) for value in media[2:]):
        return "Only the name matches: the frame rate differs"
    if media[:2] != (first, length):
        return "Only the name matches: the timecode or duration differs"
    return None


def _schema(item: Any) -> str:
    return str(item.get("OTIO_SCHEMA", "")).partition(".")[0] if isinstance(item, dict) else ""


def _text(item: Any, key: str) -> str:
    value = item.get(key) if isinstance(item, dict) else None
    return value if isinstance(value, str) else ""


def _retimed(item: dict[str, Any]) -> bool:
    effects = item.get("effects") or []
    if not isinstance(effects, list):
        return True
    return any(
        RETIME.search(f"{_schema(e)} {_text(e, 'effect_name')} {_text(e, 'name')}")
        and not (_schema(e) == "LinearTimeWarp" and e.get("time_scalar") == 1)
        for e in effects
    )


def _clips(document: Any) -> list[dict[str, Any]]:
    """Every clip of an OpenTimelineIO document, also inside nested edits."""
    if _schema(document) not in ("Timeline", "SerializableCollection"):
        raise ValueError("The edit must be an OpenTimelineIO timeline (.otio)")
    found = []
    waiting: list[tuple[Any, bool]] = [(document, False)]
    while waiting:
        item, retimed = waiting.pop()
        schema = _schema(item)
        if schema in ("Gap", "Transition"):
            continue
        if schema == "Timeline":
            waiting.append((item.get("tracks"), retimed))
            continue
        children = item.get("children") if isinstance(item, dict) else None
        if schema in ("Stack", "Track", "SerializableCollection") and isinstance(children, list):
            retimed = retimed or _retimed(item)
            waiting += [(child, retimed) for child in reversed(children)]
            continue
        clip = {"name": _text(item, "name"), "target": "", "media": None, "problem": None}
        clip["generated"] = False
        found.append(clip)
        if schema != "Clip":
            clip["problem"] = f"ArchiveBench does not know this part of the edit: {schema or '?'}"
            continue
        references = item.get("media_references", {"": item.get("media_reference")})
        key = item.get("active_media_reference_key", "")
        if not isinstance(references, dict) or not isinstance(key, str):
            references = {}
        reference = references.get(key)
        kind = _schema(reference)
        clip["generated"] = kind == "GeneratorReference"
        clip["name"] = clip["name"] or _text(reference, "name")
        clip["target"] = _text(reference, "target_url")
        if kind == "ExternalReference" and clip["target"]:
            clip["media"] = _media_span(references[key].get("available_range"))
        elif not clip["generated"]:
            clip["problem"] = "The clip is offline or names no single media file"
        if sum(_schema(other) == "ExternalReference" for other in references.values()) > 1:
            clip["problem"] = "The clip has more than one media file, such as a proxy"
        if retimed or _retimed(item):
            clip["problem"] = "The clip has a speed change"
    return found


def _paths(target: str) -> set[str]:
    """The path in a file URL or a plain path. It is only compared as text, never opened."""
    paths = {target}
    if target[:5].lower() == "file:":
        path = re.sub(r"^//(?:localhost(?=/)|(?=/))", "", target[5:], flags=re.IGNORECASE)
        # Some programs write a plain path after file:// without encoding it.
        paths = {path, unquote(path)}
    return {_key(re.sub(r"^/(?=[A-Za-z]:)", "", path)) for path in paths}


def _key(path: str) -> str:
    if os.name == "nt" or re.match(r"[A-Za-z]:|\\\\", path):
        path = path.replace("\\", "/")
    path = posixpath.normpath(path)
    return path.casefold() if os.name == "nt" else path


def _match(
    clip: dict[str, Any], root: Path, names: dict[str, str], complete: bool, ffprobe: str
) -> tuple[str | None, str | None, list[str]]:
    """The one file a clip uses; or None, the reason, and every file it could mean.

    `names` holds each file of the project with its comparable full path.
    """
    paths = _paths(clip["target"]) if clip["target"] else set()
    exact = [name for name, path in names.items() if path in paths] if paths else []
    wanted = {posixpath.basename(path).casefold() for path in paths}
    named = [name for name in names if posixpath.basename(name).casefold() in wanted]
    reason = clip["problem"]
    if not reason and not exact:
        if not named:
            reason = "The file is not in this project folder; ArchiveBench did not look elsewhere"
        elif len(named) > 1:
            reason = f"{len(named)} files have this name"
        elif not complete:
            reason = "The scan is incomplete, so another file could have this name"
        elif trouble := _look(root / named[0], root)[1]:
            reason = trouble[1]
        else:
            reason = _same_media(clip["media"], root / named[0], ffprobe)
    matched = exact or named
    if not reason and len(matched) == 1:
        file = Path(matched[0])
        if not _in_proxies(file) and BY_TYPE.get(file.suffix.lower()) != "proxies":
            return matched[0], None, matched
        reason = "The edit uses a proxy"
    stems = {Path(name).stem.casefold() for name in (*wanted, clip["name"]) if name}
    alike = [
        name
        for name in names
        if Path(name).stem.casefold() in stems
        or any(_is_proxy_of(Path(file), [Path(name)]) for file in matched)
    ]
    return None, reason or "More than one file matches", sorted({*exact, *named, *alike})


def preview_selections(
    source: Path,
    *,
    marks: Path | None = None,
    edit: Path | None = None,
    ffprobe: str = "ffprobe",
) -> dict[str, Any]:
    """What a decision list and one editor export say about the files under `source`.

    `plan.picks` are FILE=OPTION choices for `contents --pick`. Changes nothing.
    """
    root = safe(source)
    if not root.is_dir():
        raise NotADirectoryError(20, "Not a folder", str(source))
    saved = load_marks(marks) if marks else {"rules": {}, "marks": []}
    rules = saved["rules"]
    chosen = {row["path"]: row for row in saved["marks"]}
    clips: list[dict[str, Any]] = []
    summary: dict[str, Any] | None = None
    if edit:
        document, sha256 = _read(edit, "OpenTimelineIO edit")
        clips = _clips(document)
        summary = {"file": edit.name, "sha256": sha256, "format": "OpenTimelineIO"}

    rows: list[dict] = []
    problems: list[dict] = []
    _scan(root, rows, problems)
    names = {row["path"]: _key(str(root / row["path"])) for row in rows}
    uses: dict[str, int] = {}
    held: dict[str, str] = {}
    unresolved: dict[tuple, dict[str, Any]] = {}
    # One file is often used by many clips; match each different reference once.
    matches: dict[tuple, tuple[str | None, str | None, list[str]]] = {}
    generated = 0
    for clip in clips:
        if clip["generated"] and not clip["problem"]:
            generated += 1
            continue
        key = tuple(clip.values())
        if key not in matches:
            matches[key] = _match(clip, root, names, not problems, ffprobe)
        file, reason, candidates = matches[key]
        if file:
            uses[file] = uses.get(file, 0) + 1
            continue
        reason = str(reason)
        entry = unresolved.setdefault(
            (clip["name"], clip["target"], reason),
            {
                "name": clip["name"],
                "target": clip["target"],
                "reason": reason,
                "candidates": candidates,
                "clips": 0,
            },
        )
        entry["clips"] += 1
        for name in candidates:
            held.setdefault(name, reason)
    if summary and edit:
        missing = sum(item["clips"] for item in unresolved.values())
        summary |= {"clips": len(clips), "unresolved_clips": missing, "generated_clips": generated}
        for name in uses:
            if chosen.get(name, {}).get("source") != PERSON:
                chosen[name] = {
                    "path": name,
                    "mark": "select",
                    "source": IMPORTED,
                    "edit": edit.name,
                }

    files, picks = [], []
    for row in rows:
        name = row["path"]
        mark = chosen.get(name, {})
        own = mark.get("source") == PERSON
        choice, why = None, "No mark of yours changes this file"
        if own and mark["mark"] == "protected_original":
            choice, why = KEEP, "You marked it as a protected original"
        elif name in held:
            # Only ever `keep`: an import can hold a file back, never make it smaller.
            choice, why = KEEP, f"A clip in the edit could mean this file: {held[name]}"
        elif own and mark["mark"] in rules:
            choice, why = rules[mark["mark"]], f"Your mark and your rule for {mark['mark']}"
        elif own:
            why = f"You gave no rule for {mark['mark']}"
        elif mark:
            why = "A suggestion from an edit; it changes nothing until you make the mark your own"
        if choice:
            picks.append(f"{name}={choice}")
        files.append(
            {
                "path": name,
                "bytes": row["bytes"],
                "mark": mark.get("mark"),
                "source": mark.get("source"),
                "edit": None
                if not edit
                else UNCLEAR
                if name in held
                else USED
                if name in uses
                else UNUSED,
                "clips": uses.get(name, 0),
                "choice": choice,
                "why": why,
            }
        )
    return {
        "source": str(root),
        "status": "incomplete" if problems else "complete",
        "edit": summary,
        "decision_list": {
            "type": "archivebench-selections",
            "version": 1,
            "rules": rules,
            "marks": [chosen[name] for name in sorted(chosen)],
        },
        "files": files,
        "unresolved": list(unresolved.values()),
        "marks_without_file": sorted(chosen.keys() - names.keys()),
        "problems": problems,
        "plan": {
            "picks": picks,
            "basis": "Choices for `archivebench contents --pick`. Nothing is encoded or deleted.",
        },
        "unused_note": "Unused in this edit never means low value."
        + (
            " Some clips are unresolved, so the list of unused files may be incomplete or wrong."
            if unresolved
            else ""
        ),
        # Names come from the folder and the edit, which anyone could have written.
        "untrusted_fields": [
            *("files[].path", "files[].why", "decision_list.marks[]", "marks_without_file[]"),
            *("unresolved[].name", "unresolved[].target", "unresolved[].reason"),
            *("unresolved[].candidates[]", "problems[].path", "plan.picks[]", "edit.file"),
        ],
    }


def contents_words(report: dict[str, Any]) -> list[str]:
    """The `contents` command that previews these choices; empty when there are none."""
    picks = report["plan"]["picks"]
    if not picks:
        return []
    options = {pick.rpartition("=")[2] for pick in picks}
    # shortcut: one word per file, so Windows' 32,767-character command limit stops a list of
    # several hundred files; let `contents` read a decision list when people reach it.
    return [
        *("archivebench", "contents", report["source"]),
        *(["--preset", "PRESET.json"] if SMALLER in options else []),
        *(["--fewer-pixels", "FEWER-PIXELS.json"] if FEWER_PIXELS in options else []),
        *(f"--pick={pick}" for pick in picks),
    ]


def selections_text(report: dict[str, Any]) -> str:
    """The same report for a person."""
    lines = [f"Project: {report['source']} ({len(report['files'])} files, {report['status']})"]

    def listing(title: str, items: list[str]) -> None:
        if items:
            lines.append(f"\n{title}: {len(items)}")
            lines.extend(f"  {_line(item)}" for item in items[:SHOWN])
            if len(items) > SHOWN:
                lines.append(f"  ... {len(items) - SHOWN} more; use --json to list all")

    listing("Not scanned", [f"{p['path']}: {p['detail']}" for p in report["problems"]])
    listing(
        "Marks",
        [
            f"{f['path']}: {MARKS[f['mark']]} ({f['source']})"
            for f in report["files"]
            if f["mark"] is not None
        ],
    )
    listing("Marks for files that are not here", report["marks_without_file"])
    if summary := report["edit"]:
        lines.append(
            f"\nEdit: {_line(summary['file'])}, {summary['clips']} clips, "
            f"{summary['unresolved_clips']} unresolved, {summary['generated_clips']} generated"
        )
        listing(
            "Unresolved clips; files they could mean stay unchanged",
            [
                f"{u['name'] or u['target'] or 'no name'} ({u['clips']} clips): {u['reason']}"
                + (f"; could be {', '.join(u['candidates'])}" if u["candidates"] else "")
                for u in report["unresolved"]
            ],
        )
        listing("Unused in this edit", [f["path"] for f in report["files"] if f["edit"] == UNUSED])
        lines.append(report["unused_note"])
    listing(
        "Choices these marks give",
        [
            f"{f['path']}: {OPTIONS[f['choice']]}. {f['why']}"
            for f in report["files"]
            if f["choice"]
        ],
    )
    if not report["plan"]["picks"]:
        lines.append("\nThese marks change no plan.")
    return "\n".join(lines)
