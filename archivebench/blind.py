"""Optional blind comparisons. Only per-pair counts survive a round, outside the run."""

import hashlib
from itertools import combinations
import json
import math
from fractions import Fraction
from pathlib import Path
import secrets
import subprocess
from tempfile import TemporaryDirectory
import threading
import time
from typing import Any

from . import core
from .archive import safe
from .budget import deadline
from .calibration import CLIP_SECONDS, _profile_file, _render_stops, _slider_stops, preference_scope
from .encoders import SPECS, available_efforts
from .locks import lock_owner, locked

type Row = dict[str, Any]
type Counts = dict[str, dict[str, int]]

_STALE = "This comparison changed. Reopen the blind test."
_MISSING = "You need two intact encodes of the same tuning scene and format. Try a deeper run."
_OUTCOMES = ("tie", "higher", "lower")


def _matches_clip(trial: Row, video: Row, ffprobe: str) -> bool:
    """Verify the actual stream and timing before aligning by frame number in the renderer."""
    info = json.loads(
        core.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,pix_fmt,codec_name,avg_frame_rate:packet=pts_time",
                "-read_intervals",
                f"%+#{video['frames'] + 1}",
                "-of",
                "json",
                trial["output"],
            ]
        )
    )
    (stream,) = info["streams"]
    fps = Fraction(video["fps"])
    stamps = sorted(float(p["pts_time"]) for p in info["packets"])
    return (
        stream["width"] == trial["width"]
        and stream["height"] == trial["height"]
        and stream["pix_fmt"] == trial["pixel_format"]
        and stream["codec_name"] == SPECS[trial["encoder"]][0]
        and Fraction(stream["avg_frame_rate"]) == fps
        and len(stamps) == video["frames"]
        # Matroska timestamps are rounded to milliseconds.
        and all(abs(t - i / fps) <= min(0.0011, 0.5 / fps) for i, t in enumerate(stamps))
    )


def _scene(
    root: Path, result: Row, purpose: str
) -> tuple[Row, list[Row], str, dict[Path, tuple[int, int, int]]]:
    sample, rows = _slider_stops(result)
    variant = rows[0]["variant"]
    policy = preference_scope(result, purpose, variant)
    video = sample["video"]
    if (
        not policy
        or type(video.get("frames")) is not int
        or video["frames"] < 2
        or not math.isclose(sample["seconds"] * float(Fraction(video["fps"])), video["frames"])
    ):
        raise ValueError(_MISSING)
    reference = safe(root / sample["id"] / "reference.mkv", root)
    files = {p: core.file_version(p) for p in (reference, reference.with_suffix(".json"))}
    ref_sha = core.reference_sha(reference)
    if not ref_sha:
        raise ValueError(_MISSING)
    stops = []
    seen = set()
    for row in rows:
        trial = next(t for t in row["trials"] if t["sample"] == sample["id"])
        encoder = row["encoder"]
        path = safe(Path(trial["output"]), root)
        version = core.file_version(path)
        if (
            trial.get("sha256") in seen
            or trial.get("scoring_backend") not in (None, "libvmaf", "libvmaf_cuda")
            or row["effort"] not in available_efforts(encoder)
            or not SPECS[encoder][2] <= row["quality"] <= SPECS[encoder][3]
            or not 0 <= trial["vmaf"] <= 100
            or path.parent.parent != root / variant / sample["id"]
            or path.name != "encoded.mkv"
            or version[1] != trial["bytes"]
            or core.digest(path) != trial.get("sha256")
        ):
            continue
        try:
            if not _matches_clip(trial, video, result["config"].get("ffprobe", "ffprobe")):
                continue
        except ValueError, KeyError, RuntimeError, ArithmeticError:
            continue
        seen.add(trial["sha256"])
        files[path] = version
        stops.append({**trial, "effort": row["effort"]})
    if (
        len(stops) < 2
        or len({(t.get("subsample", 1), t.get("scoring_backend")) for t in stops}) != 1
    ):
        raise ValueError(_MISSING)
    # Scope follows the measurements, not the changing pack, review status or floor.
    keys = (
        "variant",
        "encoder",
        "effort",
        "quality",
        "sha256",
        "vmaf",
        "subsample",
        "scoring_backend",
    )
    scope = core.fingerprint(
        [
            "blind-1",
            str(root),
            result.get("identity"),
            policy,
            sample["id"],
            sample["start"],
            sample["seconds"],
            ref_sha,
            [[t.get(k) for k in keys] for t in stops],
        ]
    )
    return sample, stops, scope, files


def _history(path: Path, scope: str, gaps: dict[str, float]) -> Counts | None:
    if not path.exists():
        return {}
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        counts = record["counts"]
        if (
            record["scope"] == scope
            and isinstance(counts, dict)
            and counts.keys() <= gaps.keys()
            and all(
                isinstance(row, dict)
                and row.keys() == set(_OUTCOMES)
                and all(type(n) is int and 0 <= n < 2**32 for n in row.values())
                and sum(row.values()) > 0
                for row in counts.values()
            )
        ):
            return counts
    except ValueError, KeyError, TypeError:
        pass
    return None


def _summary(counts: Counts | None, gaps: dict[str, float], evidence: str) -> Row:
    revision = core.fingerprint([evidence, counts])
    if counts is None:
        return {"revision": revision, "status": "invalid", "tolerance": None}
    tied = [gaps[p] for p, c in counts.items() if c["tie"]]
    preferred = [gaps[p] for p, c in counts.items() if c["higher"]]
    repeated = [gaps[p] for p, c in counts.items() if c["tie"] >= 2 and gaps[p] > 0]
    conflict = any(c["lower"] for c in counts.values()) or min(preferred, default=math.inf) <= max(
        tied, default=0
    )
    status = "conflict" if conflict else "tentative" if len(repeated) >= 2 else "insufficient"
    return {
        "revision": revision,
        "status": status,
        "rounds": sum(sum(row.values()) for row in counts.values()),
        "ties": sum(row["tie"] for row in counts.values()),
        "pairs": len(counts),
        "available": len(gaps),
        "tolerance": min(repeated) if status == "tentative" else None,
    }


class BlindComparison:
    """One live, single-use A/B mapping per UI server. Never expose a slider tile index."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.pending: Row | None = None

    def _discard(self) -> None:
        if self.pending:
            self.pending["temp"].cleanup()
            self.pending = None

    def _current(self, token: str, run_id: str) -> Row:
        pending = self.pending
        if not pending or pending["session"] != token or pending["run_id"] != run_id:
            raise ValueError(_STALE)
        return pending

    def clip(self, token: str, run_id: str, view: str) -> bytes:
        with self.lock:
            pending = self._current(token, run_id)
            if view not in pending["hashes"]:
                raise ValueError(_STALE)
            data = (Path(pending["temp"].name) / f"{view}.mp4").read_bytes()
            if hashlib.sha256(data).hexdigest() != pending["hashes"][view]:
                self._discard()
                raise ValueError(_STALE)
            pending["loaded"] = True
            return data

    def request(self, root: Path, body: Row) -> Row:
        action = body["action"]
        fields = {
            "summary": set(),
            "start": {"revision"},
            "apply": {"revision"},
            "reset": {"revision"},
            "seen": {"session", "side"},
            "cancel": {"session"},
            "vote": {"session", "choice"},
        }
        if action not in fields or body.keys() != fields[action] | {"action", "run_id", "purpose"}:
            raise ValueError("Invalid blind test request")
        with self.lock:
            if action == "cancel":
                if (
                    self.pending
                    and self.pending["session"] == body["session"]
                    and self.pending["purpose"] == body["purpose"]
                    and self.pending["run_id"] == body["run_id"]
                ):
                    self._discard()
                return {}
            if action == "seen":
                pending = self._current(body["session"], body["run_id"])
                if (
                    not pending["loaded"]
                    or body["purpose"] != pending["purpose"]
                    or body["side"] not in ("A", "B")
                ):
                    raise ValueError(_STALE)
                pending["seen"].add(body["side"])
                return {}
            try:
                with deadline.set(time.monotonic() + 120):
                    return self._compare(root, body)
            except subprocess.TimeoutExpired, RuntimeError, OSError, ArithmeticError:
                raise ValueError("The clips could not be checked. Reopen the blind test.") from None

    def _compare(self, root: Path, body: Row) -> Row:
        # A preview is a reader. Taking the run's exclusive lock would fail a concurrent upgrade.
        lock = root / ".lock"

        def busy() -> bool:
            # Only a writer can reclaim the run. Respect live and unknown owners.
            return lock.exists() and lock_owner(root)[1] is not False

        if busy():
            raise ValueError("Wait for the benchmark to finish")
        results = root / "results.json"
        snapshot = results.read_bytes()
        result = json.loads(snapshot)
        if result.get("status") == "running":
            raise ValueError("Wait for the benchmark to finish")
        purpose, action = body["purpose"], body["action"]
        try:
            sample, stops, scope, files = _scene(root, result, purpose)
        except ValueError, TypeError, KeyError, AttributeError, StopIteration:
            raise ValueError(_MISSING) from None
        path = _profile_file().parent / "blind" / f"{scope}.json"
        pairs = {f"{i}-{j}": (a, b) for (i, a), (j, b) in combinations(enumerate(stops), 2)}
        gaps = {key: abs(a["vmaf"] - b["vmaf"]) for key, (a, b) in pairs.items()}
        counts = _history(path, scope, gaps)
        # Keep scene counts, but expire live actions when other settings change in the same run.
        evidence = core.fingerprint(
            [scope, result["config"].get("variants"), result["samples"], result["trials"]]
        )
        summary = _summary(counts, gaps, evidence)

        def check_current() -> None:
            if (
                _history(path, scope, gaps) != counts
                or any(core.file_version(p) != version for p, version in files.items())
                or results.read_bytes() != snapshot
                or busy()
            ):
                raise ValueError(_STALE)

        check_current()
        if action == "summary":
            self._discard()
            return summary
        if action != "vote" and body["revision"] != summary["revision"]:
            raise ValueError(_STALE)
        if action == "reset":
            path.parent.mkdir(parents=True, exist_ok=True)
            with locked(path.parent):
                check_current()
                self._discard()
                path.unlink(missing_ok=True)
            return _summary({}, gaps, evidence)
        if counts is None:
            raise ValueError("Reset the unreadable local comparison history first.")
        if action == "apply":
            if summary["tolerance"] is None:
                raise ValueError(_STALE)
            return {"tolerance": summary["tolerance"]}

        if action == "start":
            self._discard()
            # Repeat two different pairs before moving on. Keep cycling after all have been seen.
            totals = {key: sum(counts.get(key, {}).values()) for key in pairs}
            ordered = sorted(pairs, key=lambda k: (gaps[k] == 0, gaps[k]))
            key = min(ordered, key=lambda k: (totals[k] // 2, ordered.index(k) // 2, totals[k]))
            pair = list(pairs[key])
            if secrets.randbelow(2):
                pair.reverse()
            config = result["config"]
            video = sample["video"]
            temp = TemporaryDirectory(prefix="archivebench-blind-")
            directory = Path(temp.name)
            try:
                views = _render_stops(
                    config.get("ffmpeg", "ffmpeg"),
                    [Path(t["output"]) for t in pair],
                    {**video, "width": pair[0]["width"], "height": pair[0]["height"]},
                    directory,
                    120,
                )
                hashes = {v: core.digest(directory / f"{v}.mp4") for v in views}
                check_current()
                if _scene(root, result, purpose)[2] != scope:
                    raise ValueError(_STALE)
                check_current()
            except Exception:
                temp.cleanup()
                raise
            token = secrets.token_hex(16)
            self.pending = {
                "session": token,
                "run_id": body["run_id"],
                "purpose": purpose,
                "revision": summary["revision"],
                "key": key,
                "pair": pair,
                "temp": temp,
                "hashes": hashes,
                "loaded": False,
                "seen": set(),
            }
            return {"session": token, "views": views}

        pending = self._current(body["session"], body["run_id"])
        if pending["revision"] != summary["revision"] or purpose != pending["purpose"]:
            raise ValueError(_STALE)
        choice = body["choice"]
        if pending["seen"] != {"A", "B"} or choice not in ("A", "B", "tie"):
            raise ValueError("Watch both clips, then choose A, B or can't tell.")
        key = pending["key"]
        a, b = pending["pair"]
        outcome = "tie"
        if choice != "tie":
            chosen, other = (a, b) if choice == "A" else (b, a)
            outcome = "higher" if chosen["vmaf"] > other["vmaf"] else "lower"
        for view, digest in pending["hashes"].items():
            if core.digest(Path(pending["temp"].name) / f"{view}.mp4") != digest:
                self._discard()
                raise ValueError(_STALE)
        path.parent.mkdir(parents=True, exist_ok=True)
        with locked(path.parent):
            check_current()
            counts.setdefault(key, dict.fromkeys(_OUTCOMES, 0))[outcome] += 1
            core.save(path, {"scope": scope, "counts": counts})
        self._discard()
        fields = ("encoder", "effort", "quality", "variant", "vmaf", "bytes")
        return {
            **_summary(counts, gaps, evidence),
            "reveal": {
                "settings": [{k: t[k] for k in fields} for t in (a, b)],
                "gap": gaps[key],
                "seconds": sample["seconds"],
                "shown": min(sample["seconds"], CLIP_SECONDS),
            },
        }
