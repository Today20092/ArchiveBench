"""Observed seconds per stage, and what they predict on this machine and storage.

An observation holds numbers, a stage and hashed facts: no paths or file names. Only fresh, finished
work is recorded. A prediction is saved apart from them, before its work starts, only to check it
later. It never predicts anything and is never shown as a measurement.
"""

import ctypes
import json
import os
import statistics
import sys
import time
import uuid
from collections import Counter
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeGuard

from .core import fingerprint
from .estimates import duration_label

STAGES = ("decode", "encode", "scoring", "verification", "transfer")
MIN_RUNS = 3
LATEST_RUNS = 20
# Each part of a context, and why an observation that differs in it is set aside.
PARTS = {
    "machine": "different machine",
    "tool": "tool build changed",
    "driver": "driver changed",
    "encoder": "encoder or settings changed",
    "source_storage": "source storage changed",
    "output_storage": "output storage changed",
    "footage": "different footage format",
}


def history_path() -> Path:
    override = os.environ.get("ARCHIVEBENCH_TIMING_PATH")
    if override:
        return Path(override)
    from .calibration import _profile_file  # Imports the archive, which imports this.

    return _profile_file().parent / "timing.jsonl"


def predictions_path() -> Path:
    return history_path().with_suffix(".predictions.jsonl")


def storage(path: Path) -> dict[str, str]:
    """The kind of drive behind `path`, and a hash that tells one volume from another."""
    path = path.absolute()
    while not path.exists() and path != path.parent:
        path = path.parent
    kind = "unknown"
    if sys.platform == "win32":
        types = {2: "removable", 3: "local", 4: "network", 5: "optical", 6: "memory"}
        kind = types.get(ctypes.windll.kernel32.GetDriveTypeW(path.anchor), "unknown")
    return {"class": kind, "volume": fingerprint([path.anchor, path.stat().st_dev])[:16]}


def context(
    video: dict, settings: dict, hardware: dict, source: Path, output: Path
) -> dict[str, Any] | None:
    """What an observation must share to predict this file, or None when a part is unknown."""
    try:
        tool = hardware["tools"]["ffmpeg"]
        devices = hardware["devices"]
        return {
            # Kept apart on purpose: the saved machine identity also changes with a tool update.
            "machine": fingerprint(
                [hardware["cpu"], hardware["logical_cpus"], sorted(d["name"] for d in devices)]
            ),
            "tool": fingerprint([tool["version"], tool["sha256"]]),
            "driver": fingerprint(sorted(str(d.get("driver")) for d in devices)),
            "encoder": fingerprint(settings),
            "source_storage": storage(source),
            "output_storage": storage(output),
            "footage": fingerprint(
                [video.get(k) for k in ("codec_name", "width", "height", "pix_fmt", "fps")]
            ),
        }
    except KeyError, TypeError, ValueError, OSError:
        return None


def _positive(value: Any) -> TypeGuard[float]:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 < value < 1e12  # Also refuses NaN, infinity and integers too large to divide.
    )


def clip_seconds(info: dict) -> float:
    """The duration `probe` reported, or 0 when it is unknown. Never raises: 0 predicts nothing."""
    try:
        value = float(info["format"]["duration"])
    except KeyError, TypeError, ValueError:
        return 0.0
    return value if _positive(value) else 0.0


def observe(stage: str, seconds: float, source_seconds: float, facts: dict) -> dict[str, Any]:
    """Append one fresh, finished measurement."""
    if stage not in STAGES or not _positive(seconds) or not _positive(source_seconds):
        raise ValueError("Invalid timing observation")
    row = {"stage": stage, "seconds": seconds, "source_seconds": source_seconds, **facts}
    _append(history_path(), row)
    return row


def _append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # shortcut: one appended line per row, never trimmed; compact it if it passes megabytes.
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, allow_nan=False) + "\n")


def history(path: Path | None = None) -> list[dict]:
    """Saved observations. A missing file or a damaged line only means less is known."""
    try:
        lines = (path or history_path()).read_text(encoding="utf-8").splitlines()
    except OSError, ValueError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def estimate(
    observations: list[dict], stage: str, facts: dict | None, source_seconds: float
) -> dict[str, Any]:
    """A range from repeated comparable runs, or unknown, with why other runs were set aside."""
    rates: list[float] = []
    aside: Counter[str] = Counter()
    for row in observations if facts else []:
        seconds, length = row.get("seconds"), row.get("source_seconds")
        if row.get("stage") != stage or not _positive(seconds) or not _positive(length):
            continue
        assert facts is not None
        reasons = [reason for part, reason in PARTS.items() if row.get(part) != facts[part]]
        if reasons:
            # Another machine explains every other difference.
            aside.update(reasons[:1] if reasons[0] == PARTS["machine"] else reasons)
        else:
            rates.append(seconds / length)
    rates = rates[-LATEST_RUNS:]
    result: dict[str, Any] = {"status": "unknown", "runs": len(rates), "set_aside": dict(aside)}
    if len(rates) >= MIN_RUNS and _positive(source_seconds):
        result.update(
            status="predicted",
            low_seconds=min(rates) * source_seconds,
            median_seconds=statistics.median(rates) * source_seconds,
            high_seconds=max(rates) * source_seconds,
        )
    return result


def predict(observations: list[dict], facts: dict | None, source_seconds: float) -> dict[str, Any]:
    """The stages an archive job runs for one file, from a `history()` the caller read once."""
    return {
        stage: estimate(observations, stage, facts, source_seconds)
        for stage in ("encode", "verification")
    }


def _range(value: dict) -> str:
    low, median, high = (
        duration_label(value[f"{key}_seconds"]) for key in ("low", "median", "high")
    )
    return f"{low} to {high}, median {median}"


def _aside(counts: dict) -> str:
    return ", ".join(f"{reason} ({count})" for reason, count in counts.items())


def prediction_text(prediction: dict) -> str:
    parts = []
    for stage, value in prediction.items():
        if value["status"] == "predicted":
            text = f"{stage} {_range(value)}, from {value['runs']} runs"
        else:
            text = f"{stage} unknown ({value['runs']} of {MIN_RUNS} comparable runs)"
        if value["set_aside"]:
            text += f"; set aside: {_aside(value['set_aside'])}"
        parts.append(text)
    return "Predicted: " + "; ".join(parts)


@contextmanager
def measured(
    stage: str,
    facts: dict | None,
    source_seconds: float,
    log: Callable[..., None],
    observations: list[dict],
) -> Generator[None]:
    """Time the block, and record it only when it finishes. Timing never stops an archive."""
    key = None
    if facts and source_seconds:
        ahead = estimate(observations, stage, facts, source_seconds)
        if ahead["status"] == "predicted":
            key = uuid.uuid4().hex
            try:
                _append(predictions_path(), {**ahead, "id": key, "stage": stage})
            except (OSError, ValueError) as error:
                key = None
                log(f"Prediction not saved: {error}", flush=True)
    started = time.monotonic()
    yield
    seconds = time.monotonic() - started
    log(f"Measured {stage}: {duration_label(seconds)}", flush=True)
    if facts and source_seconds:
        try:
            row = {**facts, "prediction": key} if key else facts
            observations.append(observe(stage, seconds, source_seconds, row))
        except (OSError, ValueError) as error:
            log(f"Timing not saved: {error}", flush=True)


def project(rows: list[dict], output: Path) -> dict[str, Any]:
    """The remaining encode and verification time of a plan, only when every file has a range."""
    from .archive import read_manifest

    try:
        manifest = read_manifest(output) or {}
    except OSError, ValueError:
        manifest = {}  # The archive itself refuses a damaged manifest; a prediction must not.
    done = {
        record["source"]
        for record in manifest.get("records", [])
        if record.get("status") in ("verified", "not_worth_encoding")
    }
    pending = [row for row in rows if row.get("output") and row["source"] not in done]
    stages = [value for row in pending for value in row.get("timing", {}).values()]
    unknown = sum(
        not row.get("timing") or any(v["status"] != "predicted" for v in row["timing"].values())
        for row in pending
    )
    aside: Counter[str] = Counter()
    for row in pending:
        # The same history is set aside for every file alike, so do not add it up across files.
        for value in row.get("timing", {}).values():
            aside |= Counter(value["set_aside"])
    result: dict[str, Any] = {
        "status": "unknown",
        "files": len(pending),
        "unknown_files": unknown,
        "set_aside": dict(aside),
    }
    if pending and not unknown:
        result["status"] = "predicted"
        for key in ("low_seconds", "median_seconds", "high_seconds"):
            result[key] = sum(value[key] for value in stages)
        result["runs"] = min(value["runs"] for value in stages)
    return result


def project_text(value: dict) -> str:
    if value["status"] == "predicted":
        text = (
            f"Predicted encode and verification time: {_range(value)} for {value['files']} files, "
            f"from at least {value['runs']} comparable runs per stage."
        )
    else:
        text = (
            f"Predicted encode and verification time: unknown. {value['unknown_files']} of "
            f"{value['files']} files lack {MIN_RUNS} comparable runs."
        )
    if value["set_aside"]:
        text += f" Set aside: {_aside(value['set_aside'])}."
    return text + " Predictions, not measurements; other load is not counted."


def accuracy(observations: list[dict], predictions: list[dict]) -> dict[str, Any]:
    """Each saved prediction against the time its work then took. Unfinished work is not scored."""
    actual = {
        row["prediction"]: row["seconds"]
        for row in observations
        if isinstance(row.get("prediction"), str) and _positive(row.get("seconds"))
    }
    result: dict[str, Any] = {}
    for stage in ("encode", "verification"):
        saved = [
            row
            for row in predictions
            if row.get("stage") == stage
            and isinstance(row.get("id"), str)
            and all(_positive(row.get(f"{key}_seconds")) for key in ("low", "median", "high"))
        ]
        pairs = [(row, actual[row["id"]]) for row in saved if row["id"] in actual]
        value: dict[str, Any] = {
            "status": "cannot decide",
            "predictions": len(pairs),
            "without_actual": len(saved) - len(pairs),
        }
        if len(pairs) >= MIN_RUNS:
            value.update(
                status="measured",
                inside_range=sum(r["low_seconds"] <= a <= r["high_seconds"] for r, a in pairs),
                typical_error=statistics.median(abs(r["median_seconds"] - a) / a for r, a in pairs),
            )
        result[stage] = value
    return result


def benchmark_stages(runs: list[Path]) -> dict[str, Any]:
    """Encode and scoring time of fresh trials in saved runs, read and never copied.

    Sections that differ in machine, tool build, storage, footage, length or settings stay apart.
    """
    from .evidence import _origin  # Imports the archive, which imports this.

    groups: dict[str, tuple[dict, list[float]]] = {}
    skipped = 0
    for run in runs:
        path = run / "results.json" if run.is_dir() else run
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
            config, trials = result["config"], result["trials"]
            samples = {s["id"]: s for s in result["samples"]}
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ValueError(f"Not a readable saved run: {run}") from error
        for trial in trials:
            if _origin(trial) != "fresh":
                continue
            try:
                machine = result["environment"]["hardware_identity"]
                ffmpeg = result["tools"]["ffmpeg"]
                tool = fingerprint([ffmpeg["version"], ffmpeg["sha256"]])
                sample = samples[trial["sample"]]
                video, length = sample["video"], round(float(sample["seconds"]), 1)
                output = Path(trial["output"])
                # A moved or removed encode no longer proves its drive: keep that run apart.
                drive = (
                    storage(output)
                    if output.is_file()
                    else {"class": "unknown", "volume": fingerprint(str(path.resolve()))}
                )
                shown = {
                    "machine": machine[:12],
                    "tool": tool[:12],
                    "storage": drive["class"],
                    "footage": f"{video.get('width')}x{video.get('height')} "
                    f"{video.get('codec_name')}",
                    "section_seconds": length,
                    **{key: trial.get(key) for key in ("encoder", "effort", "quality")},
                }
                variants = {v["id"]: v for v in config.get("variants", [])}
                same = [
                    machine,
                    tool,
                    drive,
                    [video.get(k) for k in ("codec_name", "width", "height", "pix_fmt", "fps")],
                    length,
                    [trial.get(k) for k in ("encoder", "effort", "quality", "pixel_format")],
                    variants.get(trial.get("variant"), trial.get("variant")),
                ]
            except KeyError, TypeError, ValueError, AttributeError, OSError:
                skipped += 1
                continue
            scoring = [
                trial.get("scoring_backend"),
                trial.get("subsample"),
                trial.get("scoring_threads"),
                config.get("include_ssim"),
                config.get("count_frames"),
            ]
            for stage, extra in (("encode", []), ("scoring", scoring)):
                seconds = trial.get(f"{stage}_seconds")
                if _positive(seconds):
                    key = fingerprint([stage, *same, *extra])
                    groups.setdefault(key, ({"stage": stage, **shown}, []))[1].append(seconds)
    return {
        "groups": [
            {
                **shown,
                "runs": len(seconds),
                "low_seconds": min(seconds),
                "median_seconds": statistics.median(seconds),
                "high_seconds": max(seconds),
            }
            for shown, seconds in groups.values()
        ],
        "trials_without_conditions": skipped,
        "not_recorded": ["decode", "hash", "copy"],
    }


def report(runs: list[Path]) -> dict[str, Any]:
    """Read only: how good past predictions were, and the stage times of the given runs."""
    return {
        "predictions": accuracy(history(), history(predictions_path())),
        "benchmarks": benchmark_stages(runs),
    }


def report_text(value: dict) -> str:
    lines = ["Predicted against actual time, for finished work:"]
    for stage, found in value["predictions"].items():
        if found["status"] == "measured":
            text = (
                f"actual inside the range {found['inside_range']} of {found['predictions']} times, "
                f"typical error {found['typical_error']:.0%}"
            )
        else:
            text = f"cannot decide ({found['predictions']} of {MIN_RUNS} predictions needed)"
        lines.append(f"  {stage}: {text}; {found['without_actual']} without a finished time")
    benchmarks = value["benchmarks"]
    if benchmarks["groups"]:
        lines.append("Measured benchmark stages, per section (not predictions):")
    for row in benchmarks["groups"]:
        lines.append(
            "  {stage}: {encoder} {effort} q{quality}, {footage}, {section_seconds:g}s section, "
            "{storage} storage, machine {machine}, FFmpeg {tool}: ".format(**row)
            # Sections take seconds, so whole-second labels would hide the difference.
            + f"{row['low_seconds']:.1f}s to {row['high_seconds']:.1f}s, "
            f"median {row['median_seconds']:.1f}s, runs: {row['runs']}"
        )
    if benchmarks["trials_without_conditions"]:
        lines.append(
            f"  {benchmarks['trials_without_conditions']} trials do not say under which "
            "conditions they ran, so they are left out."
        )
    lines.append("Not timed anywhere yet: decode on its own, hashing and copying.")
    return "\n".join(lines)
