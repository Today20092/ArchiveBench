"""Smart zero-admin footage, editor, storage, and power/thermal advisories."""

from __future__ import annotations

import platform
import re
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any

_DISK_MEDIA_CACHE: dict[str, str] = {}
_LOG_HDR_KEYWORDS = re.compile(
    r"(?:^|[^a-z0-9])(v[-_]?log|s[-_]?log\d?|c[-_]?log\d?|log[-_]?c\d?|n[-_]?log|d[-_]?log|hlg|hdr|bt2020|pq)(?:$|[^a-z0-9])",
    re.IGNORECASE,
)


def _advisory(
    adv_id: str,
    severity: str,
    category: str,
    title: str,
    message: str,
    action: str,
) -> dict[str, str]:
    return {
        "id": adv_id,
        "severity": severity,
        "category": category,
        "title": title,
        "message": message,
        "action": action,
    }


def clip_summary(path: Path, video: dict[str, Any], info: dict[str, Any]) -> dict[str, Any]:
    fps_raw = video.get("avg_frame_rate", "0/1")
    try:
        fps = float(Fraction(fps_raw))
    except ValueError, ZeroDivisionError:
        fps = 0.0
    duration = float(info.get("format", {}).get("duration") or video.get("duration") or 0.0)
    streams = list(info.get("streams", []))
    has_tc = any(
        bool(s.get("tags", {}).get("timecode")) or s.get("codec_tag_string") == "tmcd"
        for s in streams
    ) or bool(info.get("format", {}).get("tags", {}).get("timecode"))
    has_data = any(s.get("codec_type") == "data" for s in streams)
    audio_streams = sum(1 for s in streams if s.get("codec_type") == "audio")
    return {
        "path": str(path),
        "name": path.name,
        "codec": video.get("codec_name", "unknown"),
        "width": video.get("width", 0),
        "height": video.get("height", 0),
        "pix_fmt": video.get("pix_fmt", "unknown"),
        "fps": fps_raw,
        "r_frame_rate": video.get("r_frame_rate", ""),
        "fps_value": round(fps, 3),
        "duration": duration,
        "size_bytes": path.stat().st_size,
        "is_422": "422" in str(video.get("pix_fmt", "")),
        "is_10bit": "10" in str(video.get("pix_fmt", "")),
        "color_transfer": video.get("color_transfer", ""),
        "color_primaries": video.get("color_primaries", ""),
        "color_space": video.get("color_space", ""),
        "has_timecode": has_tc,
        "has_data_stream": has_data,
        "audio_streams": audio_streams,
    }


def _drive_media_type(path: Path) -> str | None:
    """Return 'HDD', 'SSD', or None (unknown) with zero admin rights and bounded timeout."""
    resolved = path.resolve()
    system = platform.system()
    if system == "Windows":
        drive = resolved.drive.rstrip(":\\").upper()
        if not drive or len(drive) != 1:
            return None
        if drive in _DISK_MEDIA_CACHE:
            return _DISK_MEDIA_CACHE[drive] or None
        media: str | None = None
        try:
            script = (
                f"$d = (Get-Partition -DriveLetter '{drive}' -ErrorAction Stop | "
                "Get-Disk -ErrorAction Stop); "
                "$p = Get-PhysicalDisk -ErrorAction Stop | Where-Object DeviceId -eq $d.Number; "
                "if ($p) { $p.MediaType }"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            out = proc.stdout.strip().upper()
            if "HDD" in out:
                media = "HDD"
            elif "SSD" in out or "NVME" in out:
                media = "SSD"
        except OSError, subprocess.TimeoutExpired:
            media = None
        _DISK_MEDIA_CACHE[drive] = media or ""
        return media

    if system == "Linux":
        try:
            mount_dev = ""
            best_len = -1
            proc_mounts = Path("/proc/mounts").read_text(encoding="utf-8")
            for line in proc_mounts.splitlines():
                parts = line.split()
                if len(parts) < 2 or not parts[0].startswith("/dev/"):
                    continue
                mp = parts[1]
                if str(resolved).startswith(mp) and len(mp) > best_len:
                    best_len = len(mp)
                    mount_dev = Path(parts[0]).name
            base = re.sub(r"p?\d+$", "", mount_dev)
            rot = Path(f"/sys/block/{base}/queue/rotational")
            if rot.is_file():
                val = rot.read_text(encoding="utf-8").strip()
                return "HDD" if val == "1" else "SSD"
        except OSError:
            return None
    return None


def _power_status() -> dict[str, Any]:
    """Best-effort laptop & battery detection without admin rights or heavy tools."""
    system = platform.system()
    info = {"is_laptop": False, "on_battery": False}
    try:
        if system == "Windows":
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue | "
                    "Select-Object -ExpandProperty BatteryStatus",
                ],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            lines = [line.strip() for line in proc.stdout.splitlines() if line.strip().isdigit()]
            if lines:
                info["is_laptop"] = True
                # Win32_Battery BatteryStatus == 1 means discharging (on battery).
                info["on_battery"] = any(int(code) == 1 for code in lines)
        elif system == "Linux":
            ps_dir = Path("/sys/class/power_supply")
            if ps_dir.is_dir():
                for bat in ps_dir.glob("BAT*"):
                    info["is_laptop"] = True
                    status_file = bat / "status"
                    if status_file.is_file():
                        st = status_file.read_text(encoding="utf-8").strip().lower()
                        if st == "discharging":
                            info["on_battery"] = True
        elif system == "Darwin":
            proc = subprocess.run(
                ["pmset", "-g", "batt"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            text = proc.stdout.lower()
            if "internalbattery" in text:
                info["is_laptop"] = True
                if "battery power" in text:
                    info["on_battery"] = True
    except OSError, subprocess.TimeoutExpired:
        pass
    return info


def editor_advisories(
    clips: list[dict[str, Any]],
    *,
    encoders: list[str] | None = None,
    container: str | None = None,
) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    enc_list = [e.lower() for e in (encoders or [])]
    has_10bit = any(
        "10" in str(c.get("pix_fmt", "")) or "p010" in str(c.get("pix_fmt", "")) for c in clips
    )
    has_h26x = (not enc_list) or any(
        any(tok in e for tok in ("264", "265", "hevc")) for e in enc_list
    )
    if has_10bit and has_h26x:
        items.append(
            _advisory(
                "resolve-free-10bit",
                "warning",
                "editor",
                "10-bit H.264/HEVC in DaVinci Resolve Free",
                "Windows DaVinci Resolve Free cannot decode 10-bit H.264 or HEVC camera/archive files (Resolve Studio can; macOS Free supports 10-bit HEVC).",
                "Test reopening one archived clip in your editor before deleting originals, or keep originals if you edit on Windows Resolve Free.",
            )
        )
    has_av1 = any("av1" in e for e in enc_list) or any(
        "av1" in str(c.get("codec", "")).lower() for c in clips
    )
    if has_av1:
        items.append(
            _advisory(
                "av1-nle-decode",
                "info",
                "editor",
                "AV1 hardware decode check",
                "AV1 saves extra space, but smooth timeline scrubbing requires RTX 40+, Intel Arc, AMD RDNA 3+, Apple M3+, or Resolve 18.5+.",
                "Choose HEVC/H.264 if you edit directly from archive copies on older GPUs or editors.",
            )
        )
    if container and container.lower().lstrip(".") == "mkv":
        items.append(
            _advisory(
                "mkv-nle-compat",
                "info",
                "editor",
                "MKV compatibility in editors",
                "Some editors (including Adobe Premiere Pro and older NLE versions) do not relink or import MKV containers reliably.",
                "Use MOV or MP4 when you plan to reopen archived clips inside an editing project.",
            )
        )
    return items


def color_and_vfr_advisories(clips: list[dict[str, Any]]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    has_hdr_log = False
    has_vfr = False
    for clip in clips:
        transfer = str(clip.get("color_transfer", "")).lower()
        primaries = str(clip.get("color_primaries", "")).lower()
        space = str(clip.get("color_space", "")).lower()
        name = str(clip.get("name", "")) + " " + str(clip.get("path", ""))
        if (
            transfer in ("arib-std-b67", "smpte2084", "bt2020-10", "bt2020-12")
            or primaries == "bt2020"
            or space.startswith("bt2020")
            or bool(_LOG_HDR_KEYWORDS.search(name))
        ):
            has_hdr_log = True

        avg_raw = str(clip.get("fps") or clip.get("avg_frame_rate") or "")
        r_raw = str(clip.get("r_frame_rate") or "")
        if avg_raw and r_raw:
            try:
                avg_f = float(Fraction(avg_raw))
                r_f = float(Fraction(r_raw))
                if avg_f > 0 and r_f > 0 and abs(r_f - avg_f) / max(r_f, avg_f) > 0.01:
                    has_vfr = True
            except ValueError, ZeroDivisionError:
                pass

    if has_hdr_log:
        items.append(
            _advisory(
                "hdr-log-preview",
                "warning",
                "color",
                "HDR or Log footage detected",
                "Browser comparison stills are 8-bit sRGB previews and cannot show full Log/HDR highlight or shadow grading latitude.",
                "Use the Shadow-Lift toggle during Blind Eye Calibration and grade one archived clip with your real LUT before deleting originals.",
            )
        )
    if has_vfr:
        items.append(
            _advisory(
                "vfr-sync-risk",
                "warning",
                "color",
                "Variable frame rate (VFR) detected",
                "Nominal and average frame rates differ by more than 1%. VFR clips can drift out of audio sync inside video editors.",
                "Spot-check audio sync at the start and end of an archived copy before removing originals.",
            )
        )
    return items


def stream_policy_advisories(
    clips: list[dict[str, Any]],
    *,
    policies: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    has_tc = any(bool(c.get("has_timecode")) for c in clips)
    has_data = any(bool(c.get("has_data_stream")) for c in clips)
    has_multi_audio = any(int(c.get("audio_streams") or 0) > 1 for c in clips)
    if not (has_tc or has_data or has_multi_audio):
        return items

    if policies is None:
        parts = []
        if has_tc:
            parts.append("embedded timecode")
        if has_data:
            parts.append("camera data/metadata streams")
        if has_multi_audio:
            parts.append("multi-track audio")
        items.append(
            _advisory(
                "preserve-streams-reminder",
                "info",
                "streams",
                "Camera streams detected",
                f"Source footage includes {', '.join(parts)}.",
                "Keep Timecode=Preserve, Camera data=Preserve, and Audio=Copy when archiving if editing projects must relink.",
            )
        )
        return items

    if has_tc and policies.get("timecode_mode") == "drop":
        items.append(
            _advisory(
                "dropping-timecode",
                "warning",
                "streams",
                "Timecode will be dropped",
                "Source clips contain embedded timecode, which your current policy drops. Project relinking may break.",
                "Set Timecode to Preserve unless you never need to relink existing edits.",
            )
        )
    if has_data and policies.get("data_mode") == "drop":
        items.append(
            _advisory(
                "dropping-camera-data",
                "warning",
                "streams",
                "Camera data streams will be dropped",
                "Source clips contain non-video data streams (lens/gyro/camera metadata) that this policy drops.",
                "Set Camera data to Preserve if you rely on camera metadata or stabilization data.",
            )
        )
    if has_multi_audio and policies.get("audio_mode") not in (None, "copy"):
        items.append(
            _advisory(
                "multi-audio-reencode",
                "warning",
                "streams",
                "Multi-track audio will be re-encoded or dropped",
                "Source clips have multiple audio tracks; re-encoding or dropping audio alters channel layout or quality.",
                "Use Audio=Copy to keep every original audio track intact.",
            )
        )
    return items


def storage_advisories(
    output_dir: Path | None = None,
    *,
    estimated_output_bytes: int | None = None,
    min_free_bytes: int = 2 * 1024**3,
) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    if output_dir is None:
        return items
    target = Path(output_dir)
    probe_dir = target
    while not probe_dir.exists() and probe_dir.parent != probe_dir:
        probe_dir = probe_dir.parent
    if not probe_dir.exists():
        return items

    media = _drive_media_type(probe_dir)
    if media == "HDD":
        items.append(
            _advisory(
                "hdd-scratch-drive",
                "warning",
                "storage",
                "Output folder is on a spinning hard drive (HDD)",
                f"{probe_dir} appears to sit on an HDD, which slows lossless reference writes, scene scans, and batch verification.",
                "Point benchmark --output to an SSD when available; keep final cold archives on the HDD.",
            )
        )
    try:
        free = shutil.disk_usage(probe_dir).free
        needed = max(min_free_bytes, int(estimated_output_bytes or 0))
        if free < needed:
            free_gb = free / 1024**3
            need_gb = needed / 1024**3
            items.append(
                _advisory(
                    "low-disk-space",
                    "warning",
                    "storage",
                    "Low free disk space at destination",
                    f"Only {free_gb:.1f} GiB free on {probe_dir}, below the recommended {need_gb:.1f} GiB margin.",
                    "Free space or pick a larger destination drive before starting.",
                )
            )
    except OSError:
        pass
    return items


def thermal_power_advisories(
    *,
    telemetry: dict[str, Any] | None = None,
    estimated_seconds: float | None = None,
) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    power = _power_status()
    if power["on_battery"]:
        items.append(
            _advisory(
                "on-battery-power",
                "warning",
                "thermal",
                "Running on battery power",
                "Unplugged laptops aggressively throttle CPU and GPU clocks, slowing encodes and skewing benchmark speeds.",
                "Plug into wall power before benchmarking or running a long archive job.",
            )
        )
    elif power["is_laptop"] and (estimated_seconds is None or estimated_seconds >= 600):
        items.append(
            _advisory(
                "laptop-heat-soak",
                "info",
                "thermal",
                "Laptop sustained heat soak",
                "Short 5-second benchmarks finish before fans and chassis heat-soak. Long batch archives may run slower.",
                "Check live telemetry warnings and keep laptop vents clear for long encodes.",
            )
        )
    if telemetry and telemetry.get("throttled"):
        reasons = ", ".join(telemetry.get("throttle_reasons") or ["thermal/power limit"])
        items.append(
            _advisory(
                "telemetry-throttled",
                "warning",
                "thermal",
                "Hardware throttling observed",
                f"Throttling was detected during encoding ({reasons}).",
                "Expect longer batch archive times than short-sample estimates suggest.",
            )
        )
    return items


def collect_advisories(
    *,
    clips: list[dict[str, Any]] | None = None,
    encoders: list[str] | None = None,
    container: str | None = None,
    policies: dict[str, Any] | None = None,
    output_dir: Path | None = None,
    estimated_output_bytes: int | None = None,
    estimated_seconds: float | None = None,
    telemetry: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Aggregate and deduplicate smart ArchiveBench advisories for humans and agents."""
    found: list[dict[str, str]] = []
    clip_list = clips or []
    if clip_list:
        found.extend(editor_advisories(clip_list, encoders=encoders, container=container))
        found.extend(color_and_vfr_advisories(clip_list))
        found.extend(stream_policy_advisories(clip_list, policies=policies))
    found.extend(storage_advisories(output_dir, estimated_output_bytes=estimated_output_bytes))
    found.extend(thermal_power_advisories(telemetry=telemetry, estimated_seconds=estimated_seconds))
    deduped: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in found:
        if item["id"] not in seen:
            seen.add(item["id"])
            deduped.append(item)
    return deduped
