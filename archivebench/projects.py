"""The projects that the Web UI remembers, and where each one stands.

The list holds only folder names. Every status comes from saved records; nothing here hashes a
file, and nothing here accepts, repairs or deletes one.
"""

import json
import os
import re
import shutil
import tempfile
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import core, defects, health, problems
from .archive import read_manifest, safe
from .clients import deletion_refusal
from .acceptance import saved_acceptance
from .overview import _checks, _read
from .recovery import _load, export_inventory

IMAGE = re.compile(r"\d{1,2}-0-(?:source|encode)\.png")
# How much of a clip one comparison reads, and how many clips it looks at without being asked.
SECONDS = 5
CLIPS = 3

_lock = threading.Lock()


def registry_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".config"))
    return base / "ArchiveBench" / "projects.json"


def _load_all() -> list[dict[str, Any]]:
    path = registry_path()
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError(f"Unsupported project list; it was left unchanged: {path}")
    return data["projects"]


def _change(change: Callable[[list[dict[str, Any]]], Any]) -> Any:
    with _lock:
        entries = _load_all()
        result = change(entries)
        core.save(registry_path(), {"version": 1, "projects": entries})
        return result


def _started(output: str | None) -> bool:
    return bool(output) and (Path(output) / "archive-manifest.json").is_file()


def remember(source: Path, output: Path | None = None) -> dict[str, Any]:
    """The entry of a source folder, and of its archive once there is one.

    A folder can have two archives. Only an output folder that no job has used is replaced.
    """

    def change(entries: list[dict[str, Any]]) -> dict[str, Any]:
        same = [entry for entry in entries if entry["source"] == str(source)]
        if output is not None:
            match = [entry for entry in same if entry["output"] == str(output)]
            same = match or [entry for entry in same if not _started(entry["output"])]
        if same:
            entry = same[0]
            entries.remove(entry)
        else:
            entry = {
                "id": uuid4().hex[:12],
                "source": str(source),
                "output": None,
                "recovery": None,
            }
        entry.pop("hidden", None)
        if output is not None:
            entry["output"] = str(output)
        entry["opened_at"] = datetime.now(UTC).isoformat()
        entries.insert(0, entry)
        return entry

    return _change(change)


def open_path(path: Path, archive: bool = False) -> dict[str, Any]:
    """The project of a source folder, or of an archive folder, whose manifest names its source.

    With `archive` only an archive folder is accepted.
    """
    folder = safe(path)
    if not folder.is_dir():
        raise ValueError("Choose a folder that exists")
    manifest = read_manifest(folder)
    if manifest is None:
        if archive:
            raise ValueError("That folder holds no ArchiveBench archive")
        return remember(folder)
    return remember(Path(manifest["source_root"]), folder)


def forget(project: str) -> None:
    """Hide a project. Its entry stays, so opening the folder again finds the recovery folder."""

    def change(entries: list[dict[str, Any]]) -> None:
        for entry in entries:
            if entry["id"] == project:
                entry["hidden"] = True

    _change(change)


def find(project: str) -> dict[str, Any]:
    entry = next((row for row in _load_all() if row["id"] == project and "hidden" not in row), None)
    if entry is None:
        raise ValueError("This project is no longer in your list. Open its folder again.")
    return entry


def _set(project: str, **facts: str) -> dict[str, Any]:
    def change(entries: list[dict[str, Any]]) -> dict[str, Any]:
        entry = next(entry for entry in entries if entry["id"] == project)
        entry.update(facts)
        return entry

    find(project)
    return _change(change)


def relocate(project: str, folder: Path) -> dict[str, Any]:
    """Point the project at an archive folder that was moved."""
    root = safe(folder)
    manifest = read_manifest(root)
    if manifest is None:
        raise ValueError("That folder holds no ArchiveBench archive")
    if manifest["source_root"] != find(project)["source"]:
        raise ValueError("That archive was made from another project")
    return _set(project, output=str(root))


def _saved_health(entry: dict[str, Any]) -> dict[str, Any] | None:
    """The last recorded check, from the recovery folder's own records."""
    if not entry["recovery"]:
        return None
    bundle = Path(entry["recovery"])
    if not (bundle / "inventory.json").is_file():
        return {"folder": str(bundle), "missing": True}
    data = _load(bundle)
    checks = _checks(bundle)[1]
    last = checks[-1] if checks else None
    review = next((row["next_review"] for row in reversed(checks) if "next_review" in row), None)
    files = [
        {
            "source": row["source"],
            "output": row["output"],
            "state": (last["files"].get(f"files/{row['output']}") if last else row["at_export"]),
            "decoding": (last or {})
            .get("decoding", {})
            .get(f"files/{row['output']}", {})
            .get("result"),
        }
        for row in data["files"]
        if "output" in row
    ]
    return {
        "folder": str(bundle),
        "missing": False,
        "checked_at": last["checked_at"] if last else data["checked_at"],
        "checks": len(checks),
        "next_review": review,
        "review_due": bool(review) and date.fromisoformat(review) <= date.today(),
        "files": files,
    }


def status(entry: dict[str, Any], *, details: bool = False) -> dict[str, Any]:
    """Where a project stands. `details` adds the names of the archived clips and checked files."""
    result: dict[str, Any] = {
        **entry,
        "name": Path(entry["source"]).name or entry["source"],
        "source_exists": Path(entry["source"]).is_dir(),
        "job_exists": bool(entry["output"]) and Path(entry["output"] + ".job.json").is_file(),
        "output_exists": bool(entry["output"]) and Path(entry["output"]).is_dir(),
        "step": "look",
        "counts": {},
        "error": None,
    }
    try:
        if _started(entry["output"]):
            result |= _archive_status(entry, details)
        elif result["job_exists"]:
            result["step"] = "archive"
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
        # One unreadable record must not hide the other projects.
        result["error"] = str(error) or type(error).__name__
    try:
        result["health"] = _saved_health(entry)
    except (ValueError, OSError, KeyError, TypeError) as error:
        result["health"] = {"folder": entry["recovery"], "missing": False, "error": str(error)}
    if result["health"] and not details:
        result["health"].pop("files", None)
    return result


def _archive_status(entry: dict[str, Any], details: bool) -> dict[str, Any]:
    root = Path(entry["output"])
    data = _read(root)
    manifest, rows = data["manifest"], data["rows"]
    counts: dict[str, int] = {}
    for row in rows.values():
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    copied = [row for row in rows.values() if row.get("copy")]
    deleted = [row for row in copied if row["state"] == "original_deleted"]

    def total(
        chosen: list[dict[str, Any]], pick: Callable[[dict[str, Any]], int | None]
    ) -> int | None:
        sizes = [pick(row) for row in chosen]
        return None if None in sizes else sum(size for size in sizes if size is not None)

    accepted = saved_acceptance(manifest)
    refusal = deletion_refusal(root, manifest)
    if counts.get("unfinished"):
        step = "archive"
    elif not counts.get("copy_and_original"):
        step = "done"
    elif not accepted:
        step = "check"
    else:
        step = "done" if refusal else "free"
    result = {
        "step": step,
        "counts": counts,
        "files": len(rows),
        "source_bytes": total(copied, lambda row: row["source_bytes"]),
        "copy_bytes": total(copied, lambda row: row["copy"][1]),
        "freed_bytes": total(deleted, lambda row: row["source_bytes"]),
        "accepted": bool(accepted),
        "client_rule": refusal,
        "moved": manifest["output_root"] != str(root),
        "problems": problems.list_reports(root)["clips"]["problem"],
    }
    if details:
        result["clips"] = _clips(manifest)
    return result


def _clips(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """Every archived clip by its name in the archive."""
    old_root = Path(manifest["output_root"])
    return [
        {
            "name": Path(record["output"]).relative_to(old_root).as_posix(),
            "source": record["source"],
            "source_bytes": record.get("source_bytes"),
            "copy_bytes": record.get("output_bytes"),
            "original": record["status"] == "verified",
        }
        for record in manifest["records"]
        if record["status"] in ("verified", "original_deleted")
    ]


def listing() -> list[dict[str, Any]]:
    return [status(entry) for entry in _load_all() if "hidden" not in entry]


def _unused(folder: Path) -> Path:
    """`folder`, or the same name with the first free number."""
    path, number = folder, 2
    while path.exists():
        path = folder.with_name(f"{folder.name} {number}")
        number += 1
    return path


def _section(clip: Path, start: float | None) -> tuple[float, float]:
    """Where to compare: whole frames, cut halfway between two of them so both files agree."""
    info = core.probe(clip)
    rate = core.primary(info).get("avg_frame_rate", "0/0")
    top, _, bottom = rate.partition("/")
    if not float(top) or not float(bottom or 1):
        raise ValueError("The frame rate is unknown")
    fps = float(top) / float(bottom or 1)
    duration = float(info["format"]["duration"])
    if start is not None and start >= duration:
        raise ValueError(f"This clip is {duration:.0f} seconds long")
    wanted = max(0.0, (duration - SECONDS) / 2) if start is None else start
    first = round(wanted * fps)
    return max(0.0, (first - 0.5) / fps), round(SECONDS * fps) / fps


def moments(
    entry: dict[str, Any],
    folder: Path,
    progress: Callable[..., None],
    *,
    clip: str | None = None,
    start: float | None = None,
) -> dict[str, Any]:
    """Pictures of where the copies differ most from their originals, for a person to look at.

    Without `clip` it compares the clips that shrank most, because they lost the most data.
    """
    root = Path(entry["output"])
    manifest = read_manifest(root)
    if manifest is None:
        raise ValueError("Archive some clips first")
    clips = [row for row in _clips(manifest) if row["original"] and Path(row["source"]).is_file()]
    if clip is not None:
        clips = [row for row in clips if row["name"] == clip]
    if not clips:
        raise ValueError("No copy still has its original beside it, so there is nothing to compare")
    clips.sort(key=lambda row: (row["copy_bytes"] or 0) / max(row["source_bytes"] or 1, 1))
    shown: list[dict[str, Any]] = []
    # A clip that cannot be compared does not use up a place, but the search stays short.
    for number, row in enumerate(clips[: CLIPS * 2]):
        done = sum(1 for item in shown if item["moments"])
        if done == CLIPS:
            break
        # What is ready can be looked at while the rest is compared.
        ready = {"clips": list(shown), "set": folder.name, "caveat": defects.LOOK_YOURSELF}
        progress(row["name"], done, min(CLIPS, len(clips)), result=ready)
        item: dict[str, Any] = {"name": row["name"], "reason": None, "moments": []}
        shown.append(item)
        try:
            source, copy = safe(Path(row["source"])), safe(root / row["name"], root)
            at, seconds = _section(source, start)
            result = defects.compare(
                source,
                copy,
                start=at,
                seconds=seconds,
                views=folder / str(number),
                same_cut=True,
                detail_step=defects.BLUR_STEP,
            )
        except (ValueError, OSError, RuntimeError, KeyError) as error:
            item["reason"] = str(error)
            continue
        item |= {"from": round(at, 1), "seconds": round(seconds, 1)}
        if result["comparison"] != "compared":
            item["reason"] = result["reason"]
            continue
        item["moments"] = [
            {
                "seconds": moment["seconds"],
                "signals": moment["signals"],
                "images": {side: f"{number}/{index}-0-{side}.png" for side in ("source", "encode")},
            }
            for index, moment in enumerate(result["views"]["moments"])
        ]
        if not item["moments"]:
            item["reason"] = "No measured difference in this section"
    return {"clips": shown, "set": folder.name, "caveat": defects.LOOK_YOURSELF}


def protect(entry: dict[str, Any], folder: Path | None = None) -> dict[str, Any]:
    """Write a recovery folder, which later checks compare the archive with."""
    root = safe(Path(entry["output"]))
    if folder is None:
        # The archive is often inside the project, and the recovery folder must be outside both.
        source = Path(entry["source"])
        beside = source if root.is_relative_to(source) else root
        folder = _unused(beside.with_name(f"{beside.name} Recovery"))
    name = Path(entry["source"]).name or "Project"
    result = export_inventory(root, safe(folder), name)
    _set(entry["id"], recovery=str(folder))
    return {"ok": result["ok"], "counts": result["counts"]}


class Work:
    """Long project work, one at a time, with a state that survives a page reload."""

    def __init__(self, broadcast: Callable[[dict[str, Any]], None]) -> None:
        self.broadcast = broadcast
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.states: dict[tuple[str, str], dict[str, Any]] = {}
        self.images: Path | None = None

    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def of(self, project: str) -> dict[str, Any]:
        with self.lock:
            return {
                kind: dict(state)
                for (owner, kind), state in self.states.items()
                if owner == project
            }

    def start(self, project: str, kind: str, job: Callable[[Callable[..., None]], Any]):
        key = (project, kind)

        def publish(**facts: Any) -> None:
            with self.lock:
                self.states[key] = facts
            self.broadcast({"type": "project_work", "id": project, "kind": kind})

        def worker() -> None:
            try:
                result = job(
                    lambda label, done, total, **facts: publish(
                        status="running", label=label, done=done, total=total, **facts
                    )
                )
                publish(status="completed", result=result)
            except Exception as error:  # noqa: BLE001 - the page must hear about every failure
                publish(status="failed", error=str(error) or type(error).__name__)

        with self.lock:
            if self.running():
                raise ValueError("Wait for the running check to finish")
            self.states[key] = {"status": "running", "label": "", "done": 0, "total": 0}
            self.thread = threading.Thread(target=worker, daemon=True)
            self.thread.start()

    def image_folder(self) -> Path:
        if self.images is None:
            self.images = Path(tempfile.mkdtemp(prefix="archivebench-moments-"))
        folder = self.images / uuid4().hex
        folder.mkdir()
        return folder

    def image(self, name: str) -> Path:
        """One picture of this session; anything else is refused."""
        parts = name.split("/")
        if (
            self.images is None
            or len(parts) != 3
            or not re.fullmatch(r"[0-9a-f]{32}", parts[0])
            or not re.fullmatch(r"\d{1,2}", parts[1])
            or not IMAGE.fullmatch(parts[2])
        ):
            raise ValueError("Unknown picture")
        path = self.images / name
        if not path.is_file():
            raise FileNotFoundError("Unknown picture")
        return path

    def close(self) -> None:
        if self.images is not None:
            shutil.rmtree(self.images, ignore_errors=True)


def respond(work: Work, action: str, body: dict[str, Any], *, busy: bool) -> dict[str, Any]:
    """One `/api/project/ACTION` request. `busy` is true while a benchmark or an archive runs."""
    if action == "open":
        path = Path(body["path"])
        if path.is_file():
            return {"is_clip": True}
        return status(open_path(path, bool(body.get("archive"))), details=True)
    if action == "forget":
        forget(body["id"])
        return {}
    entry = find(body["id"])
    if action == "status":
        return status(entry, details=True) | {"work": work.of(entry["id"])}
    if action == "relocate":
        return status(relocate(entry["id"], Path(body["path"])), details=True)
    if not _started(entry["output"]):
        raise ValueError("Archive some clips first")
    root = Path(entry["output"])
    if action == "reports":
        return problems.list_reports(root)
    if action == "report":
        return problems.add_report(root, body["clip"], body["kind"], **body.get("fields", {}))
    if action == "retract":
        return problems.retract_report(root, int(body["number"]), body.get("note"))
    if action not in ("moments", "protect", "check", "rehearse"):
        raise ValueError("Unknown project action")
    if busy:
        raise ValueError("Wait until the running benchmark or archive finishes")

    def job(progress: Callable[..., None]) -> Any:
        if action == "moments":
            start = body.get("start")
            return moments(
                entry,
                work.image_folder(),
                progress,
                clip=body.get("clip"),
                start=None if start is None else float(start),
            )
        if action == "protect":
            return protect(entry, Path(body["path"]) if body.get("path") else None)
        if not entry["recovery"]:
            raise ValueError("Make a recovery folder first")
        bundle = Path(entry["recovery"])
        if action == "rehearse":
            target = _unused(Path(body["path"]) / "ArchiveBench restore test")
            return health.rehearse(bundle, root, target, list(body["names"]))
        result = health.check(
            bundle,
            root,
            record=True,
            next_review=body.get("next_review") or None,
            decode_files=bool(body.get("decode")),
        )
        return {
            key: result[key] for key in ("ok", "archive", "integrity", "completeness", "decoding")
        }

    work.start(entry["id"], action, job)
    return {"started": True}
