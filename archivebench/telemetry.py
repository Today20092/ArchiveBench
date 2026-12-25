"""Zero-admin hardware telemetry and sustained-load throttle detection.

Never feed live sensor output into hardware.inventory() or core.machine()
because those drive benchmark resume fingerprints.
"""

from __future__ import annotations

import csv
import shutil
import statistics
import subprocess
import sys
import threading
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _run_probe(args: list[str], timeout: float = 3.0) -> str | None:
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout
    except OSError, subprocess.TimeoutExpired:
        return None


def _parse_float(raw: str) -> float | None:
    text = raw.strip()
    if not text or text.casefold() in ("n/a", "[n/a]", "not supported", "unknown"):
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value


def parse_nvidia_csv(raw: str) -> list[dict[str, Any]]:
    """Parse nvidia-smi CSV output with thermal/power throttle flags."""
    gpus: list[dict[str, Any]] = []
    for row in csv.reader(raw.splitlines(), skipinitialspace=True):
        if len(row) < 8 or not row[0].strip().isdigit():
            continue
        sw_thermal = row[5].strip().casefold() == "active"
        hw_thermal = row[6].strip().casefold() == "active"
        sw_power = row[7].strip().casefold() == "active"
        reasons: list[str] = []
        if hw_thermal:
            reasons.append("hw_thermal_slowdown")
        if sw_thermal:
            reasons.append("sw_thermal_slowdown")
        if sw_power:
            reasons.append("sw_power_cap")
        gpus.append(
            {
                "vendor": "NVIDIA",
                "index": int(row[0].strip()),
                "name": row[1].strip(),
                "temp_c": _parse_float(row[2]),
                "sm_mhz": _parse_float(row[3]),
                "power_w": _parse_float(row[4]),
                "sw_thermal_slowdown": sw_thermal,
                "hw_thermal_slowdown": hw_thermal,
                "sw_power_cap": sw_power,
                "throttled": bool(reasons),
                "throttle_reasons": reasons,
            }
        )
    return gpus


def _probe_amd_gpus() -> list[dict[str, Any]]:
    if shutil.which("amd-smi"):
        raw = _run_probe(["amd-smi", "metric", "--temperature", "--power", "--csv"])
        if raw:
            gpus: list[dict[str, Any]] = []
            for idx, line in enumerate(raw.splitlines()[1:]):
                parts = [p.strip() for p in line.split(",")]
                if len(parts) < 2:
                    continue
                temp = _parse_float(parts[0])
                if temp is None:
                    continue
                gpus.append(
                    {
                        "vendor": "AMD",
                        "index": idx,
                        "name": "AMD GPU",
                        "temp_c": temp,
                        "sm_mhz": None,
                        "power_w": _parse_float(parts[1]),
                        "throttled": False,
                        "throttle_reasons": [],
                    }
                )
            if gpus:
                return gpus
    if shutil.which("rocm-smi"):
        raw = _run_probe(["rocm-smi", "--showtemp", "--csv"])
        if raw:
            gpus = []
            for idx, line in enumerate(raw.splitlines()[1:]):
                parts = [p.strip() for p in line.split(",")]
                if len(parts) < 2:
                    continue
                temp = _parse_float(parts[1])
                if temp is None:
                    continue
                gpus.append(
                    {
                        "vendor": "AMD",
                        "index": idx,
                        "name": parts[0] or "AMD GPU",
                        "temp_c": temp,
                        "sm_mhz": None,
                        "power_w": None,
                        "throttled": False,
                        "throttle_reasons": [],
                    }
                )
            return gpus
    return []


def _linux_cpu_temp_c() -> float | None:
    if sys.platform != "linux":
        return None
    readings: list[float] = []
    for pattern in ("/sys/class/hwmon/hwmon*/temp*_input", "/sys/class/thermal/thermal_zone*/temp"):
        root_str, _, leaf = pattern.partition("/*/")
        base = Path(root_str)
        if not base.is_dir():
            continue
        for path in base.glob("*/" + leaf):
            try:
                raw = path.read_text(encoding="utf-8").strip()
                val = float(raw) / 1000.0
                if 0.0 < val < 150.0:
                    readings.append(val)
            except OSError, ValueError:
                continue
    return round(max(readings), 1) if readings else None


def _macos_thermal_level() -> int | None:
    if sys.platform != "darwin":
        return None
    raw = _run_probe(["sysctl", "-n", "machdep.xcpm.cpu_thermal_level"], timeout=2.0)
    if not raw:
        return None
    try:
        return int(raw.strip())
    except ValueError:
        return None


def snapshot_sensors() -> dict[str, Any]:
    """Capture one non-admin, driver-free sensor snapshot across NVIDIA/AMD/Linux/macOS."""
    gpus: list[dict[str, Any]] = []
    if shutil.which("nvidia-smi"):
        raw = _run_probe(
            [
                "nvidia-smi",
                "--query-gpu=index,name,temperature.gpu,clocks.sm,power.draw,"
                "clocks_event_reasons.sw_thermal_slowdown,"
                "clocks_event_reasons.hw_thermal_slowdown,"
                "clocks_event_reasons.sw_power_cap",
                "--format=csv,noheader,nounits",
            ],
            timeout=3.0,
        )
        if raw:
            gpus.extend(parse_nvidia_csv(raw))
    if not gpus:
        gpus.extend(_probe_amd_gpus())

    cpu_temp = _linux_cpu_temp_c()
    mac_level = _macos_thermal_level()
    reasons = sorted({r for gpu in gpus for r in gpu.get("throttle_reasons", [])})
    if mac_level is not None and mac_level > 0:
        reasons.append(f"macos_thermal_level_{mac_level}")
    available = bool(gpus) or cpu_temp is not None or mac_level is not None
    return {
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "gpus": gpus,
        "cpu_temp_c": cpu_temp,
        "macos_thermal_level": mac_level,
        "throttled": bool(reasons),
        "throttle_reasons": reasons,
        "available": available,
    }


def detect_fps_drift(
    fps_samples: Sequence[tuple[float, float]],
    *,
    min_duration: float = 12.0,
    drop_threshold: float = 0.15,
) -> dict[str, Any]:
    """Compare early vs late encode FPS on sustained workloads to spot throttling."""
    valid = [(float(t), float(fps)) for t, fps in fps_samples if fps > 0]
    if len(valid) < 6:
        return {
            "evaluated": False,
            "throttled": False,
            "reason": "insufficient samples",
            "drop_ratio": None,
            "early_fps": None,
            "late_fps": None,
        }
    valid.sort(key=lambda item: item[0])
    duration = valid[-1][0] - valid[0][0]
    if duration < min_duration:
        return {
            "evaluated": False,
            "throttled": False,
            "reason": "workload too short for drift check",
            "drop_ratio": None,
            "early_fps": None,
            "late_fps": None,
        }
    window = max(2, len(valid) // 4)
    early = statistics.mean(fps for _, fps in valid[:window])
    late = statistics.mean(fps for _, fps in valid[-window:])
    drop_ratio = (early - late) / early if early > 0 else 0.0
    return {
        "evaluated": True,
        "throttled": drop_ratio > drop_threshold,
        "reason": (
            f"encode speed dropped {drop_ratio * 100:.1f}% over {duration:.1f}s"
            if drop_ratio > drop_threshold
            else "steady encode throughput"
        ),
        "drop_ratio": round(drop_ratio, 4),
        "early_fps": round(early, 2),
        "late_fps": round(late, 2),
    }


def aggregate_telemetry(summaries: list[dict[str, Any]]) -> dict[str, Any]:
    """Merge per-trial telemetry summaries into one run-level summary."""
    usable = [s for s in summaries if isinstance(s, dict)]
    if not usable:
        return {
            "samples": 0,
            "available": False,
            "peak_gpu_temp_c": None,
            "min_gpu_sm_mhz": None,
            "max_gpu_sm_mhz": None,
            "peak_gpu_power_w": None,
            "peak_cpu_temp_c": None,
            "throttled": False,
            "throttle_reasons": [],
        }

    def _collect(key: str) -> list[float]:
        return [float(s[key]) for s in usable if s.get(key) is not None]

    gpu_temps = _collect("peak_gpu_temp_c")
    min_sms = _collect("min_gpu_sm_mhz")
    max_sms = _collect("max_gpu_sm_mhz")
    powers = _collect("peak_gpu_power_w")
    cpu_temps = _collect("peak_cpu_temp_c")
    reasons = sorted({r for s in usable for r in s.get("throttle_reasons", [])})
    return {
        "samples": sum(int(s.get("samples", 0)) for s in usable),
        "available": any(bool(s.get("available")) for s in usable),
        "peak_gpu_temp_c": round(max(gpu_temps), 1) if gpu_temps else None,
        "min_gpu_sm_mhz": round(min(min_sms), 1) if min_sms else None,
        "max_gpu_sm_mhz": round(max(max_sms), 1) if max_sms else None,
        "peak_gpu_power_w": round(max(powers), 1) if powers else None,
        "peak_cpu_temp_c": round(max(cpu_temps), 1) if cpu_temps else None,
        "throttled": any(bool(s.get("throttled")) for s in usable) or bool(reasons),
        "throttle_reasons": reasons,
    }


def _summarize_snapshots(snapshots: list[dict[str, Any]]) -> dict[str, Any]:
    gpu_temps: list[float] = []
    sm_clocks: list[float] = []
    powers: list[float] = []
    cpu_temps: list[float] = []
    reasons: set[str] = set()
    for snap in snapshots:
        for gpu in snap.get("gpus", []):
            if gpu.get("temp_c") is not None:
                gpu_temps.append(float(gpu["temp_c"]))
            if gpu.get("sm_mhz") is not None:
                sm_clocks.append(float(gpu["sm_mhz"]))
            if gpu.get("power_w") is not None:
                powers.append(float(gpu["power_w"]))
        if snap.get("cpu_temp_c") is not None:
            cpu_temps.append(float(snap["cpu_temp_c"]))
        reasons.update(snap.get("throttle_reasons", []))
    return {
        "samples": len(snapshots),
        "available": any(bool(s.get("available")) for s in snapshots),
        "peak_gpu_temp_c": round(max(gpu_temps), 1) if gpu_temps else None,
        "min_gpu_sm_mhz": round(min(sm_clocks), 1) if sm_clocks else None,
        "max_gpu_sm_mhz": round(max(sm_clocks), 1) if sm_clocks else None,
        "peak_gpu_power_w": round(max(powers), 1) if powers else None,
        "peak_cpu_temp_c": round(max(cpu_temps), 1) if cpu_temps else None,
        "throttled": bool(reasons),
        "throttle_reasons": sorted(reasons),
    }


class TelemetrySampler:
    """Context manager sampling native sensors on a daemon thread during encodes."""

    def __init__(self, interval: float = 1.0) -> None:
        self.interval = max(0.25, float(interval))
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._snapshots: list[dict[str, Any]] = []
        self._thread: threading.Thread | None = None
        self.summary: dict[str, Any] = _summarize_snapshots([])

    def _capture(self) -> None:
        snap = snapshot_sensors()
        with self._lock:
            self._snapshots.append(snap)

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self._capture()

    def __enter__(self) -> TelemetrySampler:
        self._capture()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._capture()
        with self._lock:
            self.summary = _summarize_snapshots(list(self._snapshots))
