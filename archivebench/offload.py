"""Would sending a job to another computer finish sooner? A calculation from one JSON file.

The file is written by the person (docs/offload.md). Nothing here sends, connects, starts, reads
footage or changes a file. A missing number is unknown, never zero, and unknown keeps the job here.
"""

import heapq
import json
from pathlib import Path
from typing import Any

from .estimates import duration_label
from .ownership import GIB, MEGABIT, _only, _reject_constant

STAGES = ("decode", "encode", "scoring", "verification")
BASES = ("measured", "assumed")
# A remote finish must save more than this share of the local time; less counts as about equal.
TIE_SHARE = 0.1
COMPUTER_KEYS = (
    *STAGES,
    "jobs_at_once",
    "encoder_available",
    "free_scratch_gib",
    "queue_wait_seconds",
    "power_cost_per_hour",
)


def load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)


def _number(value: Any, where: str, *, positive: bool = False) -> None:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    # The upper limit also refuses infinity and integers too large for a float.
    if not (ok and 0 <= value < 1e12 and (value > 0 or not positive)):
        above = "above" if positive else "of at least"
        raise ValueError(f"{where} must be a number {above} 0")


def _marked(value: Any, where: str, *, positive: bool = False) -> None:
    if value is None:
        return
    if not isinstance(value, dict) or set(value) != {"value", "basis"}:
        raise ValueError(f'{where} must be {{"value": number, "basis": "measured" or "assumed"}}')
    if value["basis"] not in BASES:
        raise ValueError(f"{where}.basis must be measured or assumed")
    _number(value["value"], f"{where}.value", positive=positive)


def _object(value: Any, allowed: tuple[str, ...], where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be an object")
    _only(value, allowed, where)
    return value


def validate(doc: Any) -> None:
    _object(doc, ("files", "link", "local", "remote"), "top level")
    files = doc.get("files")
    if not isinstance(files, list) or not files:
        raise ValueError("files must list at least one file")
    for index, item in enumerate(files):
        where = f"files[{index}]"
        _object(item, ("gib", "source_seconds", "output_gib"), where)
        _number(item.get("gib"), f"{where}.gib", positive=True)
        _number(item.get("source_seconds"), f"{where}.source_seconds", positive=True)
        _marked(item.get("output_gib"), f"{where}.output_gib")
    link = _object(doc.get("link"), ("up_mbps", "down_mbps"), "link")
    for key, value in link.items():
        _marked(value, f"link.{key}", positive=True)
    for name in ("local", "remote"):
        allowed = COMPUTER_KEYS + (("allows_this_footage",) if name == "remote" else ())
        computer = _object(doc.get(name), allowed, name)
        for key in (*STAGES, "queue_wait_seconds"):
            _marked(computer.get(key), f"{name}.{key}")
        for key in ("free_scratch_gib", "power_cost_per_hour"):
            if computer.get(key) is not None:
                _number(computer[key], f"{name}.{key}")
        jobs = computer.get("jobs_at_once")
        if jobs is not None and (type(jobs) is not int or not 1 <= jobs <= 1024):
            raise ValueError(f"{name}.jobs_at_once must be a whole number from 1 to 1024")
        if not isinstance(computer.get("encoder_available"), (bool, type(None))):
            raise ValueError(f"{name}.encoder_available must be true or false")


class _Reader:
    """Reads the numbers one option needs, and notes which are unknown or assumed."""

    def __init__(self) -> None:
        self.unknown: list[str] = []
        self.assumed: list[str] = []

    def plain(self, value: Any, where: str) -> Any:
        if value is None and where not in self.unknown:
            self.unknown.append(where)
        return value

    def marked(self, value: dict | None, where: str) -> float | None:
        if self.plain(value, where) is None:
            return None
        assert value is not None
        if value["basis"] == "assumed" and where not in self.assumed:
            self.assumed.append(where)
        return value["value"]


def _makespan(durations: list[float], jobs: int) -> float:
    """Each file goes whole to the job that is free first, longest file first."""
    lanes = [0.0] * jobs
    for duration in sorted(durations, reverse=True):
        heapq.heapreplace(lanes, lanes[0] + duration)
    return max(lanes)


def _work(
    reader: _Reader, name: str, computer: dict, stages: tuple[str, ...], lengths: list[float]
) -> float | None:
    rates = [reader.marked(computer.get(stage), f"{name}.{stage}") for stage in stages]
    jobs = reader.plain(computer.get("jobs_at_once"), f"{name}.jobs_at_once")
    if jobs is None or any(rate is None for rate in rates):
        return None
    rate = sum(value for value in rates if value is not None)
    return _makespan([rate * length for length in lengths], jobs)


def _transfer(size: float | None, mbps: float | None) -> float | None:
    return None if size is None or mbps is None else size * 8 / (mbps * MEGABIT)


def _total(*values: float | None) -> float | None:
    known = [value for value in values if value is not None]
    return sum(known) if len(known) == len(values) else None


def _power(*parts: tuple[float | None, float | None]) -> float | None:
    """(busy seconds, cost per hour) pairs; unknown when any of them is."""
    costs = [None if s is None or rate is None else s / 3600 * rate for s, rate in parts]
    return _total(*costs)


def _short(computer: dict, needed: float | None) -> bool:
    free = computer.get("free_scratch_gib")
    return free is not None and needed is not None and needed > free * GIB


def calculate(doc: dict[str, Any]) -> dict[str, Any]:
    validate(doc)
    local, remote = doc["local"], doc["remote"]
    lengths = [item["source_seconds"] for item in doc["files"]]
    source_bytes = sum(item["gib"] for item in doc["files"]) * GIB

    here, there = _Reader(), _Reader()
    sizes = [
        there.marked(item.get("output_gib"), f"files[{index}].output_gib")
        for index, item in enumerate(doc["files"])
    ]
    output_bytes = _total(*sizes)
    if output_bytes is not None:
        output_bytes *= GIB
    else:
        here.unknown += there.unknown  # The output must also fit on this computer.
    here.assumed += there.assumed

    local_work = _work(here, "local", local, STAGES, lengths)
    local_wait = here.marked(local.get("queue_wait_seconds"), "local.queue_wait_seconds")
    local_time = _total(local_wait, local_work)
    here.plain(local.get("free_scratch_gib"), "local.free_scratch_gib")
    here.plain(local.get("encoder_available"), "local.encoder_available")

    # shortcut: the steps run one after another, so overlapping copies and work would be faster.
    up = there.marked(doc["link"].get("up_mbps"), "link.up_mbps")
    wait = there.marked(remote.get("queue_wait_seconds"), "remote.queue_wait_seconds")
    work = _work(there, "remote", remote, STAGES, lengths)
    down = there.marked(doc["link"].get("down_mbps"), "link.down_mbps")
    # A returned file is always checked again here, whatever was checked there.
    check = _work(there, "local", local, ("verification",), lengths)
    steps = {
        "copy_up_seconds": _transfer(source_bytes, up),
        "queue_wait_seconds": wait,
        "work_seconds": work,
        "copy_back_seconds": _transfer(output_bytes, down),
        "local_check_seconds": check,
    }
    remote_time = _total(*steps.values())
    there.plain(remote.get("free_scratch_gib"), "remote.free_scratch_gib")
    there.plain(remote.get("encoder_available"), "remote.encoder_available")
    there.plain(local.get("free_scratch_gib"), "local.free_scratch_gib")

    local_unable = []
    if local.get("encoder_available") is False:
        local_unable.append("this computer does not have the needed encoder")
    if _short(local, output_bytes):
        local_unable.append("this computer does not have enough free space for the output")

    remote_unable = []
    if remote.get("allows_this_footage") is not True:
        remote_unable.append("this footage is not allowed on the other computer")
    if remote.get("encoder_available") is False:
        remote_unable.append("the other computer does not have the needed encoder")
    if _short(remote, _total(source_bytes, output_bytes)):
        remote_unable.append("the other computer does not have enough free scratch space")
    if _short(local, output_bytes):
        remote_unable.append("the returned files would not fit on this computer")
    remote_unable += [f"unknown: {name}" for name in there.unknown]

    if local_unable:
        local_time = None
    saving = None if local_time is None or remote_time is None else local_time - remote_time
    if local_unable:
        result = "cannot decide" if remote_unable else "remote"
        reasons = local_unable + remote_unable
    elif remote_unable or here.unknown or saving is None or local_time is None:
        result = "local"
        reasons = remote_unable + [
            f"unknown: {name}" for name in here.unknown if name not in there.unknown
        ]
    elif saving <= TIE_SHARE * local_time:
        result = "local"
        reasons = [
            "sending it would be slower"
            if saving < 0
            else f"about equal: it saves {TIE_SHARE:.0%} of the local time or less"
        ]
    else:
        result = "remote"
        reasons = ["sending it finishes sooner, counting the copies and the check here"]

    assumed = sorted(set(here.assumed + there.assumed))
    moved = _total(source_bytes, output_bytes)
    # Equal finish time, with the same speed both ways.
    spare = _total(local_time, *(None if v is None else -v for v in (wait, work, check)))
    break_even = moved * 8 / spare / MEGABIT if moved is not None and spare and spare > 0 else None
    return {
        "result": result,
        "reasons": reasons,
        "options": {
            "local": {
                "finish_seconds": local_time,
                "bytes_moved": 0,
                "power_cost": None
                if local_unable
                else _power((local_work, local.get("power_cost_per_hour"))),
            },
            "remote": {
                "finish_seconds": remote_time,
                "bytes_moved": moved,
                "power_cost": _power(
                    (work, remote.get("power_cost_per_hour")),
                    (check, local.get("power_cost_per_hour")),
                ),
                "steps": steps,
            },
        },
        "saving": {
            "seconds": saving,
            "basis": None if saving is None else "assumed" if assumed else "measured",
            "assumed": assumed,
        },
        "break_even_mbps": break_even,
        "remote_result_verified": False,
    }


def format_text(result: dict[str, Any]) -> str:
    def time(seconds: float | None) -> str:
        return "unknown" if seconds is None else duration_label(seconds)

    lines = [f"Result: {result['result']}"]
    lines += [f"  {reason}" for reason in result["reasons"]]
    for name, title in (("local", "Finish here"), ("remote", "Send to the other computer")):
        option = result["options"][name]
        moved = option["bytes_moved"]
        cost = option["power_cost"]
        lines.append(
            f"{title}: {time(option['finish_seconds'])}; bytes moved "
            f"{'unknown' if moved is None else f'{moved:,.0f}'}; power cost "
            f"{'unknown' if cost is None else f'{cost:,.2f}'}"
        )
    saving = result["saving"]
    if saving["seconds"] is not None:
        word = "saving" if saving["seconds"] >= 0 else "extra time"
        lines.append(f"Sending, {word}: {time(abs(saving['seconds']))} ({saving['basis']})")
    if saving["assumed"]:
        lines.append("Assumed, not measured: " + ", ".join(saving["assumed"]))
    speed = result["break_even_mbps"]
    lines.append(
        "Break-even link speed: "
        + ("none or unknown" if speed is None else f"{speed:,.1f} Mbit/s both ways")
    )
    lines.append(
        "Nothing was sent or started. A returned file is not verified until it is checked here."
    )
    return "\n".join(lines)
