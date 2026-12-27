"""Local stdlib HTTP + SSE server backing the unified ArchiveBench Web UI."""

from __future__ import annotations

import argparse
import contextlib
import io
import ipaddress
import json
import mimetypes
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from . import brand, core, optimization, projects
from .acceptance import inspect_acceptance, record_acceptance
from .archive import EXTENSIONS, cleanup, read_manifest, safe
from .blind import BlindComparison
from .calibration import (
    apply_quality_floor,
    load_eye_profile,
    prepare_eye_calibration,
    submit_eye_calibration,
)
from .choices import option_presets
from .contents import forget_replaced, preview_contents
from .estimates import clip_duration_sync, duration_label, measured_rate
from .formats import RESOLUTIONS
from .hardware import inventory
from .jobs import plan_report, run_job
from .locks import benchmark_blocker
from .media import safe_asset_path
from .presets import make_preset, resolve_settings, starter_paths
from .progressive import (
    DEPTHS,
    _config_key,
    aggregate_configs,
    build_preset_pack,
    hardware_matrix,
    make_slot_preset,
    refine_progressive,
    run_progressive,
    saved_floor,
    save_pack_to_library,
    suggest_scenes,
)
from .report import write_report
from .review import prepare_review, record_review
from .scoring import detect_scoring_backends
from .selection import chosen_job, project_defaults, selection_defaults, selected_job
from .telemetry import snapshot_sensors

ASSETS_DIR = Path(__file__).with_name("assets")
DEFAULT_PRESET_DIR = Path.home() / "Documents" / "ArchiveBench Presets"
ASSET_TYPES = {
    "/assets/app.js": "text/javascript; charset=utf-8",
    "/assets/app.css": "text/css; charset=utf-8",
}
VIEWS = ("projects", "bench", "library", "archive", "cleanup")
MAX_BODY_BYTES = 10 * 1024 * 1024
CSP_HEADER = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; font-src 'self'"
)


class _EventStreamWriter(io.TextIOBase):
    def __init__(self, emit: Any, event_type: str) -> None:
        self._emit = emit
        self._event_type = event_type
        self._buf = ""

    def write(self, text: str) -> int:
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            stripped = line.strip()
            if stripped:
                self._emit({"type": self._event_type, "message": stripped})
        return len(text)

    def flush(self) -> None:
        if self._buf.strip():
            self._emit({"type": self._event_type, "message": self._buf.strip()})
            self._buf = ""


class SessionState:
    """Thread-safe shared state for one local ArchiveBench Web UI server."""

    def __init__(
        self,
        *,
        preset_directory: Path | None = None,
        initial_view: str = "projects",
        initial_paths: list[Path] | None = None,
        initial_run: Path | None = None,
        runs_root: Path | None = None,
    ) -> None:
        self.lock = threading.RLock()
        self.blind = BlindComparison()
        self.csrf_token = secrets.token_urlsafe(24)
        self.preset_dir = safe(preset_directory or DEFAULT_PRESET_DIR)
        self.preset_dir.mkdir(parents=True, exist_ok=True)
        self.runs_root = safe(runs_root or (self.preset_dir.parent / "ArchiveBench Runs"))
        self.initial_view = initial_view if initial_view in VIEWS else "projects"
        self.initial_paths = [str(safe(p)) for p in (initial_paths or []) if p.exists()]
        clip = bool(self.initial_paths) and Path(self.initial_paths[0]).is_file()
        if self.initial_view == "projects" and (initial_run or clip):
            self.initial_view = "bench"  # A clip or a saved run is about finding a preset.
        self.subscribers: list[queue.Queue[dict[str, Any] | None]] = []
        self.runs: dict[str, Path] = {}
        self.active_run_id: str | None = None
        self.active_run_dir: Path | None = None
        self.last_result: dict[str, Any] | None = None
        if initial_run is not None:
            run_dir = safe(initial_run)
            results_file = run_dir / "results.json"
            if results_file.is_file():
                self.active_run_dir = run_dir
                self.active_run_id = self.register_run(run_dir)
                self.last_result = json.loads(results_file.read_text(encoding="utf-8"))
        self.bench_thread: threading.Thread | None = None
        self.bench_stop = threading.Event()
        self.bench_running = False
        self.archive_thread: threading.Thread | None = None
        self.archive_stop = threading.Event()
        self.archive_running = False
        self.last_job_path: Path | None = None
        self.written_jobs: dict[Path, bytes] = {}  # What this server wrote, to replace only that.
        self.last_archive_status: dict[str, Any] | None = None
        self.hardware_cache: dict[str, Any] | None = None
        # One project preview at a time; a newer request stops an older one.
        self.contents_lock = threading.Lock()
        self.contents_ticket = 0
        self.contents_source: Path | None = None
        self.contents_cache: dict[tuple, dict] = {}
        self.work = projects.Work(self.broadcast)

    def subscribe(self) -> queue.Queue[dict[str, Any] | None]:
        sub: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=256)
        with self.lock:
            self.subscribers.append(sub)
        return sub

    def unsubscribe(self, sub: queue.Queue[dict[str, Any] | None]) -> None:
        with self.lock:
            if sub in self.subscribers:
                self.subscribers.remove(sub)

    def broadcast(self, event: dict[str, Any]) -> None:
        with self.lock:
            subs = list(self.subscribers)
        for sub in subs:
            try:
                sub.put_nowait(event)
            except queue.Full:
                pass

    def require_no_project_work(self) -> None:
        """Both would share the disk and the encoder, and spoil measured times."""
        if self.work.running():
            raise ValueError("Wait for the running project check to finish")

    def close_subscribers(self) -> None:
        with self.lock:
            subs = list(self.subscribers)
        for sub in subs:
            try:
                sub.put_nowait(None)
            except queue.Full:
                pass

    def hardware_summary(self, *, refresh: bool = False) -> dict[str, Any]:
        with self.lock:
            if self.hardware_cache is not None and not refresh:
                return self.hardware_cache
        try:
            inv = inventory()
            summary = {
                "platform": inv["platform"],
                "cpu": inv["cpu"],
                "logical_cpus": inv["logical_cpus"],
                "gpu_names": list(dict.fromkeys(d["name"] for d in inv["devices"])),
                "configured": inv["configured"],
                "libvmaf": inv["libvmaf"],
            }
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
            summary = {"error": str(error), "gpu_names": [], "configured": [], "libvmaf": False}
        with self.lock:
            self.hardware_cache = summary
        return summary

    def register_run(self, run_dir: Path) -> str:
        resolved = safe(run_dir)
        with self.lock:
            for existing_id, existing_path in self.runs.items():
                if existing_path == resolved:
                    return existing_id
            run_id = uuid4().hex[:12]
            self.runs[run_id] = resolved
            return run_id

    def completed_run(self, run_id: str) -> Path:
        with self.lock:
            if self.bench_running:
                raise ValueError("Wait for the benchmark to finish")
            if not self.active_run_dir or not run_id or run_id != self.active_run_id:
                raise ValueError("The active run changed. Reload the results.")
            return self.active_run_dir


def _preset_entry(path: Path, source: str) -> dict[str, Any] | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        settings = resolve_settings(doc)
        preset = doc if doc.get("type") == "archive-preset" else make_preset(settings)
        enc = settings["encoder"]
        rate = measured_rate(preset)
        return {
            "id": f"{source}:{path.name}",
            "source": source,
            "path": str(path),
            "filename": path.name,
            "name": preset["name"],
            "description": preset["description"],
            "encoder": enc,
            "effort": settings.get("effort", "balanced"),
            "quality": settings["quality"],
            "pixel_format": settings["pixel_format"],
            "resolution": settings.get("resolution", "original"),
            "hardware": "CPU" if enc.startswith("lib") else enc.rsplit("_", 1)[-1].upper(),
            "measurement_status": preset.get("evidence", {}).get("measurement_status", "unknown"),
            "visual_status": preset.get("evidence", {}).get("visual_status", "unreviewed"),
            "measured_rate": rate,
            "footage_scope": preset.get("scope", {}).get("footage", []),
            "preset": preset,
        }
    except OSError, ValueError, KeyError, TypeError:
        return None


def _list_presets(state: SessionState) -> dict[str, Any]:
    user_presets: list[dict[str, Any]] = []
    if state.preset_dir.is_dir():
        for path in sorted(state.preset_dir.glob("*.json")):
            entry = _preset_entry(path, "user")
            if entry is not None:
                user_presets.append(entry)
    starters: list[dict[str, Any]] = []
    for path in starter_paths():
        entry = _preset_entry(path, "starter")
        if entry is not None:
            starters.append(entry)
    return {
        "preset_directory": str(state.preset_dir),
        "user": user_presets,
        "starters": starters,
    }


def _list_fs(raw_path: str) -> dict[str, Any]:
    if not raw_path.strip():
        if os.name == "nt":
            roots = []
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                drive = Path(f"{letter}:\\")
                if drive.exists():
                    roots.append({"name": str(drive), "path": str(drive), "type": "dir"})
            return {"path": "", "parent": "", "entries": roots}
        raw_path = str(Path.home())
    target = safe(Path(raw_path))
    if not target.is_dir():
        raise ValueError("Directory not found")
    dirs: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    for child in sorted(target.iterdir(), key=lambda p: p.name.casefold()):
        if child.is_symlink() or getattr(os.path, "isjunction", lambda _v: False)(child):
            continue
        try:
            if child.is_dir():
                if child.name.startswith("."):
                    continue
                dirs.append({"name": child.name, "path": str(child), "type": "dir"})
            elif child.is_file() and child.suffix.lower() in EXTENSIONS:
                files.append(
                    {
                        "name": child.name,
                        "path": str(child),
                        "type": "file",
                        "size_bytes": child.stat().st_size,
                    }
                )
        except OSError:
            continue
    parent = str(target.parent) if target.parent != target else ""
    return {"path": str(target), "parent": parent, "entries": dirs + files}


def _allowed_run_asset(run_dir: Path, rel: str) -> Path:
    if not rel or "\\" in rel or ".." in rel.split("/") or rel.startswith("/"):
        raise ValueError("Invalid asset path")
    allowed = (
        safe_asset_path(rel)
        or rel in ("report.html", "trials.csv", "summary.md")
        or bool(re.fullmatch(r"sample-\d+/original\.jpg", rel))
        or bool(re.fullmatch(r"[a-z0-9-]+/sample-\d+/[a-z0-9_.-]+/preview\.jpg", rel))
        or bool(re.fullmatch(r"calibration/[0-9a-f]{12}/(?:normal|zoom)\.mp4", rel))
    )
    if not allowed:
        raise ValueError("Asset path not permitted")
    resolved = safe(run_dir / rel, run_dir)
    if not resolved.is_file():
        raise FileNotFoundError(rel)
    return resolved


def _current_pack(result: dict[str, Any]) -> dict[str, Any] | None:
    pack = result.get("preset_pack")
    if result.get("config", {}).get("strategy") == "progressive" and pack:
        return build_preset_pack(result, quality_floor=saved_floor(result))
    return None


def _resume_config(result: dict[str, Any]) -> dict[str, Any] | None:
    config = result.get("config", {})
    budget = config.get("budget_minutes")
    if (
        result.get("strategy") != "progressive"
        or config.get("strategy") != "progressive"
        or result.get("status") not in ("running", "interrupted", "budget_exhausted")
        or config.get("depth") not in DEPTHS
        or type(budget) not in (int, float)
        or not 0 < budget < float("inf")
        or not config.get("samples")
        or not config.get("variants")
    ):
        return None
    try:
        return _saved_config(result)
    except KeyError, TypeError, ValueError:
        return None


def _saved_config(result: dict[str, Any], *, restore_variants: bool = True) -> dict[str, Any]:
    config = result["config"].copy()
    active = config.pop("active_variant_ids", None)
    if restore_variants and active is not None:
        policies = {v["id"]: v for v in config["variants"]}
        if (
            not isinstance(active, list)
            or not active
            or len(set(active)) != len(active)
            or any(key not in policies for key in active)
        ):
            raise ValueError("Could not restore the selected formats")
        config["variants"] = [policies[key] for key in active]
    return config


def _sanitize_result_for_ui(
    result: dict[str, Any] | None, run_id: str | None, root: Path | None
) -> dict[str, Any] | None:
    if result is None:
        return None
    cleaned = json.loads(json.dumps(result))
    if pack := _current_pack(result):
        cleaned["preset_pack"] = pack
        cleaned["pareto_analysis"] = pack.get("pareto_analysis")
    cleaned["run_id"] = run_id
    busy = benchmark_blocker(root) if root else None
    # The run ID names a folder. Bind the click to the checkpoint the user actually saw.
    cleaned["resume_checkpoint"] = (
        core.fingerprint(result) if root and not busy and _resume_config(result) else None
    )
    cleaned["bench_notice"] = busy
    if root and not busy and result.get("status") == "running":
        cleaned["bench_notice"] = benchmark_blocker(root, "running")
    return cleaned


def _job_policies(body: dict[str, Any]) -> dict[str, Any]:
    policies = body.get("policies") or {}
    names = ("container", "timecode_mode", "data_mode", "audio_mode", "drop_audio_tracks")
    return {name: policies[name] for name in names if policies.get(name) is not None}


class _SavedJob(NamedTuple):
    """The job file beside an output folder, to notice when anything changes it."""

    path: Path
    data: bytes | None
    started: bool


def _saved_job(output_root: Path) -> _SavedJob:
    path = Path(str(output_root) + ".job.json")
    started = (output_root / "archive-job.json").exists() or read_manifest(output_root) is not None
    return _SavedJob(path, path.read_bytes() if path.is_file() else None, started)


def _preview_project(
    state: SessionState, body: dict[str, Any], *, recheck: bool = False
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """The `archivebench contents` report for the page's choices, and the presets behind it.

    `recheck` compares every remembered file with its data instead of trusting size and time.
    """
    source = safe(Path(body["source"]))
    if missing := [name for name in body.get("files", {}) if not (source / name).is_file()]:
        raise ValueError(f"No longer in this folder: {', '.join(missing)}. Remove its exception.")
    smaller = json.loads(Path(body["preset_path"]).read_text(encoding="utf-8"))
    fewer = body["fewer_pixels"]
    if fewer not in RESOLUTIONS:
        fewer = json.loads(Path(fewer).read_text(encoding="utf-8"))
    presets = option_presets(smaller, fewer, _job_policies(body))
    # A job makes its own output folder, so its parent already shows the right drive.
    output = safe(Path(body["output_root"])) if body.get("output_root") else None
    destination = output.parent if output and not output.exists() else output
    report = _contents(
        state,
        source,
        recheck=recheck,
        destination=destination,
        use=body.get("use"),
        device=body.get("device") or None,
        playback_checks=body.get("playback_checks"),
        playback_evidence=body.get("playback_evidence"),
        prefer=body.get("project") or "keep",
        group_choices=[f"{name}={value}" for name, value in body.get("groups", {}).items()],
        file_choices=[f"{name}={value}" for name, value in body.get("files", {}).items()],
        presets=presets,
    )
    return report, presets


def _contents(
    state: SessionState, source: Path, *, recheck: bool = False, **options: Any
) -> dict[str, Any]:
    """`preview_contents` with this session's memory; a newer request stops an older one."""
    with state.lock:
        state.contents_ticket += 1
        ticket = state.contents_ticket
    sent = 0.0

    def progress(stage: str, done: int, total: int) -> None:
        nonlocal sent
        if ticket != state.contents_ticket:
            raise ValueError("A newer request replaced this one")
        if time.monotonic() - sent > 0.25:
            sent = time.monotonic()
            state.broadcast(
                {"type": "contents_progress", "stage": stage, "done": done, "total": total}
            )

    with state.contents_lock:
        if state.contents_source != source:
            state.contents_source, state.contents_cache = source, {}
        if recheck:
            forget_replaced(state.contents_cache)
        return preview_contents(source, cache=state.contents_cache, progress=progress, **options)


def _slug_filename(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-") or "preset"


def _checked_result(root: Path) -> dict[str, Any]:
    result = json.loads((root / "results.json").read_bytes())
    if reason := benchmark_blocker(root, result.get("status")):
        raise ValueError(reason)
    return result


def _optimize(state: SessionState, body: dict[str, Any]) -> dict[str, Any]:
    action = body.get("action", "analyze")
    fields = {
        "analyze": {"preferences"},
        "load": {"purpose"},
        "save": {"preferences", "purpose"},
        "save-preset": {"preferences", "domain", "personal", "quality_floor", "identity"},
    }
    if action not in fields or body.keys() - {"action", "run_id"} - fields[action]:
        raise ValueError("Unknown optimization action or field")
    with state.lock:
        root = state.completed_run(body["run_id"])
        result = _checked_result(root)
        values = (
            optimization.load_preferences(body["purpose"])
            if action == "load"
            else body["preferences"]
        )
        if not isinstance(values, dict):
            raise ValueError("Invalid optimization preferences")
        analysis = optimization.analyze(result, **values)
        if action == "save":
            optimization.save_preferences(body["purpose"], analysis["preferences"])
        if action != "save-preset":
            return {"analysis": analysis}

        point = body["personal"]
        domain = body["domain"]
        if not isinstance(point, dict) or domain not in ("validated", "exploration"):
            raise ValueError("Select a current measured setting")
        choices = analysis["variants"][point["variant"]][domain]["choices"]
        if (
            point != choices["personal"]
            or body["quality_floor"] != analysis["quality_floor"]
            or body["identity"] != result.get("identity")
            or (analysis["frozen"] and domain != "validated")
        ):
            raise ValueError("The measured choice changed or did not qualify. Refresh the results.")
        row = next(r for r in aggregate_configs(result) if _config_key(r) == _config_key(point))
        slot = {
            "id": "personal",
            "label": "Personal choice"
            if point["evidence_status"] == "validated"
            else "Measured starting point",
            "target_vmaf": analysis["quality_floor"],
        }
        slot["preset"] = make_slot_preset(result, row, slot)
        saved = save_pack_to_library({"slots": [{**row, **slot}]}, state.preset_dir)
        return {"saved": saved, "library": _list_presets(state)}


def _is_local_host(header: str) -> bool:
    machine = socket.gethostname().casefold()
    try:
        name = (urlparse(f"//{header}").hostname or "").rstrip(".")
        # Only Tailscale can point *.ts.net names, so a website cannot rebind one.
        if name in ("localhost", machine, f"{machine}.local") or name.endswith(".ts.net"):
            return True
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def _make_handler(state: SessionState, server_ref: dict[str, ThreadingHTTPServer]):
    class ArchiveBenchHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_headers(self, status: int, content_type: str, length: int) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP_HEADER)
            self.end_headers()

        def _send_json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, allow_nan=False).encode("utf-8")
            self._send_headers(status, "application/json; charset=utf-8", len(body))
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length_raw = self.headers.get("Content-Length", "0")
            try:
                length = int(length_raw)
            except ValueError as error:
                raise ValueError("Invalid Content-Length") from error
            if length < 0 or length > MAX_BODY_BYTES:
                raise ValueError("Request body too large")
            raw = self.rfile.read(length) if length else b"{}"
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object")
            return data

        def parse_request(self) -> bool:
            """Refuse foreign host names, so a website rebound to this address cannot read the token."""
            if not super().parse_request():
                return False
            if _is_local_host(self.headers.get("Host", "")):
                return True
            self.close_connection = True
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Open the Web UI by its IP address"})
            return False

        def _run_dir(self, body: dict[str, Any]) -> Path:
            with state.lock:
                if state.bench_running:
                    raise ValueError("Wait for the benchmark to finish")
                run_dir = Path(body["run_dir"]) if body.get("run_dir") else state.active_run_dir
            if run_dir is None:
                raise ValueError("No benchmark run loaded")
            _checked_result(run_dir)
            return run_dir

        def _check_csrf(self) -> bool:
            token = self.headers.get("X-ArchiveBench-Token", "")
            return bool(token) and secrets.compare_digest(token, state.csrf_token)

        def _index_html(self) -> bytes:
            template = brand.add((ASSETS_DIR / "app.html").read_text(encoding="utf-8"))
            boot = {
                "initial_view": state.initial_view,
                "initial_paths": state.initial_paths,
                "preset_directory": str(state.preset_dir),
                "depths": DEPTHS,
            }
            boot_json = json.dumps(boot, ensure_ascii=True).replace("<", "\\u003c")
            return (
                template.replace("__CSRF__", state.csrf_token)
                .replace(
                    "__OPTIMIZATION_CSS__",
                    (ASSETS_DIR / "optimization.css").read_text(encoding="utf-8"),
                )
                .replace("__BOOT__", boot_json)
                .encode("utf-8")
            )

        def do_HEAD(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/":
                html = self._index_html()
                self._send_headers(HTTPStatus.OK, "text/html; charset=utf-8", len(html))
                return
            if path in ASSET_TYPES:
                asset = ASSETS_DIR / path.rsplit("/", 1)[-1]
                self._send_headers(HTTPStatus.OK, ASSET_TYPES[path], asset.stat().st_size)
                return
            self._send_headers(HTTPStatus.NOT_FOUND, "application/json; charset=utf-8", 0)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            try:
                if path == "/":
                    html = self._index_html()
                    self._send_headers(HTTPStatus.OK, "text/html; charset=utf-8", len(html))
                    self.wfile.write(html)
                    return

                if path in ASSET_TYPES:
                    asset = (ASSETS_DIR / path.rsplit("/", 1)[-1]).read_bytes()
                    self._send_headers(HTTPStatus.OK, ASSET_TYPES[path], len(asset))
                    self.wfile.write(asset)
                    return

                if path == "/api/projects":
                    self._send_json(HTTPStatus.OK, {"projects": projects.listing()})
                    return

                if path == "/api/project-image":
                    data = state.work.image(query.get("name", [""])[0]).read_bytes()
                    self._send_headers(HTTPStatus.OK, "image/png", len(data))
                    self.wfile.write(data)
                    return

                if path == "/api/state":
                    with state.lock:
                        result = state.last_result
                        root = None if state.bench_running else state.active_run_dir
                        if root and (root / "results.json").is_file():
                            # A separate benchmark process may have stopped or resumed since launch.
                            result = json.loads((root / "results.json").read_bytes())
                        else:
                            root = None
                        payload = {
                            "hardware": None,
                            "preset_directory": str(state.preset_dir),
                            "initial_view": state.initial_view,
                            "initial_paths": state.initial_paths,
                            "bench_running": state.bench_running,
                            "archive_running": state.archive_running,
                            "active_run_id": state.active_run_id,
                            "active_run_dir": str(state.active_run_dir)
                            if state.active_run_dir
                            else None,
                            "last_result": _sanitize_result_for_ui(
                                result, state.active_run_id, root
                            ),
                            "last_archive_status": state.last_archive_status,
                            "depths": DEPTHS,
                        }
                    payload["hardware"] = state.hardware_summary()
                    payload["telemetry"] = snapshot_sensors()
                    payload["scoring_backends"] = detect_scoring_backends()
                    payload["eye_profile"] = load_eye_profile()
                    self._send_json(HTTPStatus.OK, payload)
                    return

                if path == "/api/presets":
                    self._send_json(HTTPStatus.OK, _list_presets(state))
                    return

                if path == "/api/fs":
                    raw_path = query.get("path", [""])[0]
                    self._send_json(HTTPStatus.OK, _list_fs(raw_path))
                    return

                if path == "/api/bench/blind-clip":
                    run_id = query.get("run", [""])[0]
                    state.completed_run(run_id)
                    data = state.blind.clip(
                        query.get("session", [""])[0], run_id, query.get("view", [""])[0]
                    )
                    self._send_headers(HTTPStatus.OK, "video/mp4", len(data))
                    self.wfile.write(data)
                    return

                if path == "/api/run-asset":
                    run_id = query.get("run", [""])[0]
                    rel = query.get("path", [""])[0]
                    with state.lock:
                        run_dir = state.runs.get(run_id)
                    if run_dir is None:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown run id"})
                        return
                    asset = _allowed_run_asset(run_dir, rel)
                    data = asset.read_bytes()
                    mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                    self._send_headers(HTTPStatus.OK, mime, len(data))
                    self.wfile.write(data)
                    return

                if path == "/api/events":
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    sub = state.subscribe()
                    try:
                        hello = json.dumps({"type": "connected"})
                        self.wfile.write(f"data: {hello}\n\n".encode("utf-8"))
                        self.wfile.flush()
                        while True:
                            try:
                                event = sub.get(timeout=15)
                            except queue.Empty:
                                self.wfile.write(b": ping\n\n")
                                self.wfile.flush()
                                continue
                            if event is None:
                                break
                            encoded = json.dumps(event, allow_nan=False)
                            self.wfile.write(f"data: {encoded}\n\n".encode("utf-8"))
                            self.wfile.flush()
                    except BrokenPipeError, ConnectionResetError, OSError:
                        pass
                    finally:
                        state.unsubscribe(sub)
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            except FileNotFoundError as error:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(error)})
            except (ValueError, RuntimeError, OSError) as error:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            if not self._check_csrf():
                self.close_connection = True  # The body stays unread.
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid or missing CSRF token"})
                return
            try:
                body = self._read_json()
                self._handle_post(path, body)
            except (ValueError, RuntimeError, OSError) as error:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            except (KeyError, TypeError) as error:
                self._send_json(
                    HTTPStatus.BAD_REQUEST, {"error": f"Missing or invalid field: {error}"}
                )

        def _handle_post(self, path: str, body: dict[str, Any]) -> None:
            if path == "/api/pick-dialog":
                mode = body.get("mode", "directory")
                if mode not in ("directory", "files"):
                    raise ValueError("mode must be directory or files")
                snippet = (
                    "import json, tkinter as tk; from tkinter import filedialog; "
                    "r=tk.Tk(); r.withdraw(); r.attributes('-topmost', True); "
                    + (
                        "p=filedialog.askdirectory(); print(json.dumps([p] if p else []))"
                        if mode == "directory"
                        else "ps=filedialog.askopenfilenames(); print(json.dumps(list(ps)))"
                    )
                )
                try:
                    proc = subprocess.run(
                        [sys.executable, "-c", snippet],
                        capture_output=True,
                        text=True,
                        timeout=120,
                    )
                    if proc.returncode != 0:
                        self._send_json(HTTPStatus.OK, {"supported": False, "paths": []})
                        return
                    picked = json.loads(proc.stdout.strip() or "[]")
                    self._send_json(HTTPStatus.OK, {"supported": True, "paths": picked})
                except OSError, ValueError, subprocess.TimeoutExpired:
                    self._send_json(HTTPStatus.OK, {"supported": False, "paths": []})
                return

            if path == "/api/matrix":
                raw_paths = [Path(p) for p in body.get("paths", [])]
                if not raw_paths:
                    raise ValueError("Select at least one clip or folder")
                result = hardware_matrix(
                    raw_paths,
                    refresh=bool(body.get("refresh", False)),
                    probe=bool(body.get("probe", False)),
                )
                self._send_json(HTTPStatus.OK, result)
                return

            if path == "/api/scenes":
                raw_paths = [Path(p) for p in body.get("paths", [])]
                if not raw_paths:
                    raise ValueError("Select at least one clip or folder")
                scenes = suggest_scenes(
                    raw_paths,
                    count=int(body.get("count", 3)),
                    reserve_validation=bool(body.get("reserve_validation")),
                    sample_seconds=float(body.get("sample_seconds", 5.0)),
                )
                self._send_json(HTTPStatus.OK, {"scenes": scenes})
                return

            if path == "/api/bench/start":
                self._start_bench(body, upgrade=False)
                return

            if path == "/api/bench/optimize":
                self._send_json(HTTPStatus.OK, _optimize(state, body))
                return

            if path == "/api/bench/blind":
                root = state.completed_run(body["run_id"])
                self._send_json(HTTPStatus.OK, state.blind.request(root, body))
                return

            if path == "/api/bench/upgrade":
                self._start_bench(body, upgrade=True)
                return

            if path == "/api/bench/resume":
                if body.keys() != {"run_id", "checkpoint"}:
                    raise ValueError("Resume uses only the saved settings and budget")
                with state.lock:
                    root = state.completed_run(body["run_id"])
                    if state.runs.get(body["run_id"]) != root:
                        raise ValueError("The active run changed. Reload the results.")
                    if reason := benchmark_blocker(root):
                        raise ValueError(reason)
                    saved = json.loads(safe(root / "results.json", root).read_bytes())
                    cfg = _resume_config(saved)
                    if not cfg or core.fingerprint(saved) != body["checkpoint"]:
                        raise ValueError(
                            "This checkpoint changed or cannot resume. Reload the results."
                        )
                    self._launch_bench(cfg, root, checkpoint=body["checkpoint"])
                return

            if path == "/api/bench/stop":
                state.bench_stop.set()
                self._send_json(HTTPStatus.OK, {"stopping": True})
                return

            if path == "/api/bench/refine":
                with state.lock:
                    if state.bench_running:
                        self._send_json(
                            HTTPStatus.CONFLICT, {"error": "Benchmark is currently running"}
                        )
                        return
                    state.require_no_project_work()
                    run_dir = self._run_dir(body)
                    state.bench_running = True
                try:
                    res = refine_progressive(
                        run_dir,
                        variant_id=str(body["variant"]),
                        encoder=str(body["encoder"]),
                        effort=str(body.get("effort", "balanced")),
                        quality=int(body["quality"]) if body.get("quality") is not None else None,
                        target_vmaf=float(body["target_vmaf"])
                        if body.get("target_vmaf") is not None
                        else None,
                    )
                finally:
                    with state.lock:
                        state.bench_running = False
                updated = json.loads(
                    (run_dir.resolve() / "results.json").read_text(encoding="utf-8")
                )
                run_id = state.register_run(run_dir)
                with state.lock:
                    state.last_result = updated
                state.broadcast(
                    {
                        "type": "bench_updated",
                        "run_id": run_id,
                        "preset_pack": res.get("preset_pack"),
                    }
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "run_id": run_id,
                        "quality": res.get("quality"),
                        "added_count": len(res.get("added", [])),
                        "note": res.get("note", ""),
                        "result": _sanitize_result_for_ui(updated, run_id, run_dir),
                    },
                )
                return

            if path == "/api/bench/review-prepare":
                trial_id = str(body["trial_id"])
                run_dir = self._run_dir(body)
                info = prepare_review(run_dir, trial_id, seconds=float(body.get("seconds", 60)))
                updated = json.loads(
                    (run_dir.resolve() / "results.json").read_text(encoding="utf-8")
                )
                trial = next(t for t in updated["trials"] if t["id"] == trial_id)
                run_id = state.register_run(run_dir)
                moments = []
                for moment in trial.get("review_stills", {}).get("moments", []):
                    moments.append(
                        {
                            "frame_index": moment["frame_index"],
                            "seconds": moment["seconds"],
                            "vmaf": moment["vmaf"],
                            "original_url": f"/api/run-asset?run={run_id}&path={moment['original']['path']}"
                            if moment.get("original", {}).get("path")
                            else None,
                            "encoded_url": f"/api/run-asset?run={run_id}&path={moment['encoded']['path']}"
                            if moment.get("encoded", {}).get("path")
                            else None,
                        }
                    )
                self._send_json(
                    HTTPStatus.OK,
                    {"run_id": run_id, "trial_id": trial_id, "info": info, "moments": moments},
                )
                return

            if path == "/api/bench/review-record":
                run_dir = self._run_dir(body)
                record = record_review(
                    run_dir,
                    str(body["trial_id"]),
                    str(body["decision"]),
                    str(body.get("reviewer", "User")),
                    [float(x) for x in body.get("objections", [])],
                    str(body.get("note", "")),
                    str(body.get("method", "browser")),
                )
                updated = json.loads(
                    (run_dir.resolve() / "results.json").read_text(encoding="utf-8")
                )
                write_report(updated, run_dir.resolve())
                with state.lock:
                    state.last_result = updated
                self._send_json(HTTPStatus.OK, {"record": record})
                return

            if path == "/api/bench/calibrate-prepare":
                run_dir = self._run_dir(body)
                prep = prepare_eye_calibration(run_dir)
                run_id = state.register_run(run_dir)
                for view in prep["views"].values():
                    view["url"] = f"/api/run-asset?run={run_id}&path={view['path']}"
                self._send_json(HTTPStatus.OK, {**prep, "run_id": run_id})
                return

            if path == "/api/bench/calibrate-submit":
                run_dir = self._run_dir(body)
                cal = submit_eye_calibration(
                    run_dir,
                    str(body["session_id"]),
                    str(body["stop"]),
                    str(body["purpose"]),
                    state.preset_dir,
                    save_profile=bool(body.get("save_profile", True)),
                )
                updated = json.loads(
                    (run_dir.resolve() / "results.json").read_text(encoding="utf-8")
                )
                run_id = state.register_run(run_dir)
                with state.lock:
                    state.last_result = updated
                state.broadcast(
                    {
                        "type": "bench_updated",
                        "run_id": run_id,
                        "preset_pack": cal["preset_pack"],
                    }
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        **cal,
                        "run_id": run_id,
                        "result": _sanitize_result_for_ui(updated, run_id, run_dir),
                        "library": _list_presets(state),
                    },
                )
                return

            if path == "/api/bench/pack-floor":
                run_dir = self._run_dir(body)
                raw_floor = body.get("quality_floor")
                floor = float(raw_floor) if raw_floor is not None else None
                res = apply_quality_floor(
                    run_dir,
                    floor,
                    save_profile=bool(body.get("save_profile", False)),
                )
                updated = json.loads(
                    (run_dir.resolve() / "results.json").read_text(encoding="utf-8")
                )
                run_id = state.register_run(run_dir)
                with state.lock:
                    state.last_result = updated
                state.broadcast(
                    {
                        "type": "bench_updated",
                        "run_id": run_id,
                        "preset_pack": res.get("preset_pack"),
                    }
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        **res,
                        "run_id": run_id,
                        "result": _sanitize_result_for_ui(updated, run_id, run_dir),
                    },
                )
                return

            if path == "/api/presets/save-pack":
                with state.lock:
                    if state.bench_running:
                        raise ValueError("Wait for the benchmark to finish before saving presets")
                    if body.get("run_id") and body["run_id"] != state.active_run_id:
                        raise ValueError("The active run changed. Reload before saving presets.")
                    run_dir = state.active_run_dir
                if not run_dir or not (run_dir / "results.json").is_file():
                    raise ValueError("No benchmark run loaded")
                result = _checked_result(run_dir)
                pack = _current_pack(result)
                if not pack:
                    raise ValueError("No Preset Pack available yet; run a benchmark first")
                target_dir = (
                    Path(body["library_dir"]) if body.get("library_dir") else state.preset_dir
                )
                saved = save_pack_to_library(
                    pack,
                    target_dir,
                    slots=body.get("slots"),
                    variant=body.get("variant"),
                    overwrite=bool(body.get("overwrite", False)),
                )
                self._send_json(HTTPStatus.OK, {"saved": saved, "library": _list_presets(state)})
                return

            if path == "/api/presets/import":
                doc = body.get("preset")
                if not isinstance(doc, dict):
                    raise ValueError("Supply a preset JSON object")
                settings = resolve_settings(doc)
                preset = (
                    doc
                    if doc.get("type") == "archive-preset"
                    else make_preset(
                        settings,
                        str(body.get("name", "")),
                        str(body.get("description", "")),
                    )
                )
                dest = state.preset_dir / f"{_slug_filename(preset['name'])}.json"
                if dest.exists():
                    idx = 2
                    while (
                        state.preset_dir / f"{_slug_filename(preset['name'])}-{idx}.json"
                    ).exists():
                        idx += 1
                    dest = state.preset_dir / f"{_slug_filename(preset['name'])}-{idx}.json"
                core.save(dest, preset)
                self._send_json(HTTPStatus.OK, {"path": str(dest), "library": _list_presets(state)})
                return

            if path == "/api/presets/delete":
                raw = body.get("path", "")
                if not raw:
                    raise ValueError("Preset path is required")
                target = safe(Path(raw), state.preset_dir)
                if not target.is_file() or target.suffix.lower() != ".json":
                    raise ValueError("User preset not found in library")
                target.unlink()
                self._send_json(
                    HTTPStatus.OK, {"deleted": str(target), "library": _list_presets(state)}
                )
                return

            if path == "/api/project/look":
                source = safe(Path(projects.find(body["id"])["source"]))
                self._send_json(HTTPStatus.OK, _contents(state, source))
                return

            if path == "/api/project/job":
                # Show the saved job again, for example after a restart or a stopped run.
                output_root = safe(Path(projects.find(body["id"])["output"] or ""))
                before = _saved_job(output_root)
                if before.data is None:
                    raise ValueError("This project has no saved job yet")
                self._save_and_preflight(json.loads(before.data), output_root, before)
                return

            if path.startswith("/api/project/"):
                action = path.removeprefix("/api/project/")
                with state.lock:
                    busy = state.archive_running or state.bench_running
                self._send_json(
                    HTTPStatus.OK, projects.respond(state.work, action, body, busy=busy)
                )
                return

            if path == "/api/archive/scan":
                raw_paths = [Path(p) for p in body.get("paths", [])]
                if not raw_paths:
                    raise ValueError("Select at least one folder or clip")
                source_root, output_root, rows = selection_defaults(raw_paths)
                preset_path = Path(body["preset_path"]) if body.get("preset_path") else None
                rate = None
                if preset_path and preset_path.is_file():
                    rate = measured_rate(json.loads(preset_path.read_text(encoding="utf-8")))
                items = []
                total_bytes = 0
                total_duration = 0.0
                for clip_path, checked in rows:
                    size = clip_path.stat().st_size
                    duration = clip_duration_sync(clip_path)
                    total_bytes += size
                    if duration:
                        total_duration += duration
                    items.append(
                        {
                            "path": str(clip_path),
                            "relative": clip_path.relative_to(source_root).as_posix(),
                            "checked": checked,
                            "size_bytes": size,
                            "duration": duration,
                            "estimated_seconds": (duration * rate) if (duration and rate) else None,
                        }
                    )
                est_total = (total_duration * rate) if (total_duration > 0 and rate) else None
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "source_root": str(source_root),
                        "output_root": str(output_root),
                        "files": items,
                        "total_bytes": total_bytes,
                        "total_duration": total_duration,
                        "estimated_seconds": est_total,
                        "estimated_label": duration_label(est_total) if est_total else None,
                    },
                )
                return

            if path == "/api/archive/preflight":
                source_root = safe(Path(body["source_root"]))
                output_root = safe(Path(body["output_root"]))
                preset_path = safe(Path(body["preset_path"]))
                selected = list(body.get("selected_files", []))
                if not selected:
                    raise ValueError("Select at least one clip to archive")
                before = _saved_job(output_root)
                job = selected_job(
                    source_root, output_root, preset_path, selected, _job_policies(body)
                )
                self._save_and_preflight(job, output_root, before)
                return

            if path == "/api/archive/contents":
                source = safe(Path(body["source"]))
                if source.is_file():
                    self._send_json(HTTPStatus.OK, {"individual_clips": True})
                    return
                report, _ = _preview_project(state, body)
                report["default_output_root"] = str(project_defaults(source)[0])
                self._send_json(HTTPStatus.OK, report)
                return

            if path == "/api/archive/contents-job":
                output_root = safe(Path(body["output_root"]))
                with state.lock:
                    if state.archive_running:
                        raise ValueError("Wait for the running archive job to finish")
                report, presets = _preview_project(state, body, recheck=True)
                if body["preview_id"] != report["selection_id"]:
                    raise ValueError(
                        "The chosen files or their settings changed since you looked. "
                        "Check the new result, then create the job again."
                    )
                before = _saved_job(output_root)
                # Choices stay open until a job runs, so this page may replace its own unused job.
                own = before.data is not None and before.data == state.written_jobs.get(before.path)
                job = chosen_job(
                    safe(Path(body["source"])),
                    output_root,
                    report,
                    presets,
                    replace_unused=own and not before.started,
                )
                self._save_and_preflight(job, output_root, before)
                return

            if path == "/api/archive/run":
                with state.lock:
                    if state.archive_running:
                        self._send_json(
                            HTTPStatus.CONFLICT, {"error": "Archive job is already running"}
                        )
                        return
                    state.require_no_project_work()
                    job_path = (
                        Path(body["job_path"]) if body.get("job_path") else state.last_job_path
                    )
                    if job_path is None or not job_path.is_file():
                        raise ValueError("Run preflight first to create an archive job")
                    if core.digest(job_path) != body["job_id"]:
                        raise ValueError(
                            "The saved job is not the job shown here; another window or program "
                            "changed it. Create the job again."
                        )
                    accept_uncertain = bool(body.get("accept_uncertain_suitability", False))
                    state.archive_running = True
                    state.archive_stop.clear()
                    state.last_archive_status = {
                        "status": "running",
                        "job_path": str(job_path),
                        "logs": [],
                    }

                def worker() -> None:
                    writer = _EventStreamWriter(state.broadcast, "archive_log")
                    try:
                        # Redirecting stdout would affect every thread, not only this job.
                        plan = run_job(
                            job_path,
                            execute=True,
                            stop_requested=state.archive_stop.is_set,
                            accept_uncertain_suitability=accept_uncertain,
                            log=partial(print, file=writer),
                        )
                        writer.flush()
                        job_doc = json.loads(job_path.read_text(encoding="utf-8"))
                        manifest = read_manifest(Path(job_doc["output_root"]))
                        records = manifest["records"] if manifest else []
                        statuses: dict[str, int] = {}
                        for rec in records:
                            statuses[rec["status"]] = statuses.get(rec["status"], 0) + 1
                        done_payload = {
                            "status": "completed",
                            "job_path": str(job_path),
                            "output_root": job_doc["output_root"],
                            "statuses": statuses,
                            "records": records,
                            "summary": plan.get("summary"),
                        }
                        with state.lock:
                            state.last_archive_status = done_payload
                        state.broadcast({"type": "archive_done", **done_payload})
                    except KeyboardInterrupt:
                        payload = {"status": "interrupted", "job_path": str(job_path)}
                        with state.lock:
                            state.last_archive_status = payload
                        state.broadcast({"type": "archive_done", **payload})
                    except Exception as error:
                        payload = {
                            "status": "failed",
                            "job_path": str(job_path),
                            "error": str(error),
                        }
                        with state.lock:
                            state.last_archive_status = payload
                        state.broadcast({"type": "archive_done", **payload})
                    finally:
                        with state.lock:
                            state.archive_running = False

                thread = threading.Thread(target=worker, daemon=True)
                with state.lock:
                    state.archive_thread = thread
                thread.start()
                self._send_json(
                    HTTPStatus.ACCEPTED, {"status": "started", "job_path": str(job_path)}
                )
                return

            if path == "/api/archive/stop":
                state.archive_stop.set()
                self._send_json(HTTPStatus.OK, {"stopping": True})
                return

            if path == "/api/cleanup/inspect":
                output_root = safe(Path(body["output_root"]))
                inspection = inspect_acceptance(output_root)
                self._send_json(HTTPStatus.OK, inspection)
                return

            if path == "/api/cleanup/accept":
                output_root = safe(Path(body["output_root"]))
                record = record_acceptance(
                    output_root,
                    str(body["kind"]),
                    str(body["decision"]),
                    str(body.get("reviewer", "")),
                    editor=str(body.get("editor", "")),
                    project_copy=str(body.get("project_copy", "")),
                    note=str(body.get("note", "")),
                    unmet_requirements=list(body.get("unmet_requirements", [])),
                )
                inspection = inspect_acceptance(output_root)
                self._send_json(HTTPStatus.OK, {"record": record, "inspection": inspection})
                return

            if path == "/api/cleanup/preview":
                output_root = safe(Path(body["output_root"]))
                inspection = inspect_acceptance(output_root)
                if refusal := inspection.get("client_rule"):
                    raise ValueError(refusal)
                eligible = []
                total_bytes = 0
                for item in inspection["eligible"]:
                    src = Path(item["source"])
                    out = Path(item["output"])
                    src_size = src.stat().st_size if src.is_file() else 0
                    out_size = out.stat().st_size if out.is_file() else 0
                    total_bytes += src_size
                    eligible.append(
                        {
                            **item,
                            "selected": False,
                            "source_bytes": src_size,
                            "output_bytes": out_size,
                        }
                    )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "binding": inspection["binding"],
                        "gaps": inspection["gaps"],
                        "attestations": inspection["attestations"],
                        "eligible": eligible,
                        "total_source_bytes": total_bytes,
                        "caveat": inspection["caveat"],
                    },
                )
                return

            if path == "/api/cleanup/execute":
                output_root = safe(Path(body["output_root"]))
                if body.get("confirmation") != "DELETE ORIGINALS" or not body.get("reviewed"):
                    raise ValueError(
                        "Type DELETE ORIGINALS and confirm review before deleting originals"
                    )
                selected_sources = list(body.get("selected_sources", []))
                if not selected_sources:
                    raise ValueError("Select at least one accepted verified original to delete")
                current = inspect_acceptance(output_root)
                if body.get("binding") != current["binding"]:
                    raise ValueError("Acceptance binding changed; inspect and preview again")
                with contextlib.redirect_stdout(io.StringIO()):
                    cleanup(
                        output_root,
                        execute=True,
                        reviewed=True,
                        selected_sources=selected_sources,
                    )
                updated = inspect_acceptance(output_root)
                self._send_json(HTTPStatus.OK, {"deleted": selected_sources, "inspection": updated})
                return

            if path == "/api/shutdown":
                self._send_json(HTTPStatus.OK, {"shutting_down": True})
                server = server_ref.get("server")
                if server is not None:
                    threading.Thread(target=server.shutdown, daemon=True).start()
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def _save_and_preflight(
            self, job: dict[str, Any], output_root: Path, before: _SavedJob
        ) -> None:
            job_path = before.path
            with state.lock:
                if state.archive_running:
                    raise ValueError("Wait for the running archive job to finish")
                if _saved_job(output_root) != before:
                    raise ValueError("The saved job changed meanwhile. Create the job again.")
                if before.data is None or json.loads(before.data) != job:
                    if before.data not in (None, state.written_jobs.get(job_path)):
                        raise ValueError(
                            f"{job_path} holds another job that this page did not write; choose "
                            "another destination"
                        )
                    core.save(job_path, job)
                    state.written_jobs[job_path] = job_path.read_bytes()
                job_id = core.digest(job_path)
                state.last_job_path = job_path
            plan = run_job(job_path, execute=False, log=lambda *_args, **_options: None)
            report = plan_report(job, plan, files=True)
            report["suitability"] = plan["suitability"]
            if core.digest(job_path) != job_id:
                raise ValueError("The saved job changed meanwhile. Create the job again.")
            report["job_path"] = str(job_path)
            report["job_id"] = job_id
            report["project_id"] = projects.remember(Path(job["source_root"]), output_root)["id"]
            self._send_json(HTTPStatus.OK, report)

        def _start_bench(self, body: dict[str, Any], *, upgrade: bool) -> None:
            with state.lock:
                if state.bench_running:
                    self._send_json(HTTPStatus.CONFLICT, {"error": "Benchmark is already running"})
                    return
                goal = body.get("goal")
                if "search" in body or "min_improvement_pct" in body:
                    if goal not in ("smallest", "fastest") or body.get("search") != "bayesian":
                        raise ValueError("Bayesian search requires a smallest or fastest goal")
                    if "min_improvement_pct" in body and body["min_improvement_pct"] is None:
                        raise ValueError("Provide a numeric minimum expected improvement")
                if goal and upgrade:
                    raise ValueError("Start a new benchmark to change the goal")
                depth = "thorough" if goal else str(body.get("depth", "quick"))
                if depth not in DEPTHS:
                    raise ValueError(f"Unsupported depth: {depth}")
                budget = float(body.get("budget_minutes", DEPTHS[depth]["budget_minutes"]))
                if not 0 < budget < float("inf"):
                    raise ValueError("Set a positive finite time budget")
                cfg: dict[str, Any] = {"version": 1, "strategy": "progressive", "scoring": "auto"}
                if upgrade:
                    run_dir = Path(body["run_dir"]) if body.get("run_dir") else state.active_run_dir
                    if run_dir is None or not (run_dir / "results.json").is_file():
                        raise ValueError("No existing progressive run to upgrade")
                    if reason := benchmark_blocker(run_dir):
                        raise ValueError(reason)
                    prior = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
                    cfg.update(_saved_config(prior, restore_variants=not body.get("variants")))
                    if cfg.get("goal"):
                        raise ValueError("Start a new benchmark for a different goal or depth")
                else:
                    if not body.get("samples"):
                        raise ValueError("Select at least one scene sample")
                    if not body.get("variants") and not (goal and body.get("preset_id")):
                        raise ValueError("Select at least one format lane")
                    run_name = time.strftime("bench-%Y%m%d-%H%M%S") + "-" + uuid4().hex[:6]
                    run_dir = (
                        Path(body["output_dir"])
                        if body.get("output_dir")
                        else (state.runs_root / run_name)
                    )
                previous = DEPTHS.get(cfg.get("depth", ""), {})
                # Older runs saved normalized defaults without marking explicit overrides.
                overrides = list(cfg.get("depth_overrides", []))
                for key in ("efforts", "predict_targets"):
                    if key in body and (key != "efforts" or body[key]):
                        cfg[key] = list(body[key])
                        if key not in overrides:
                            overrides.append(key)
                    elif key not in overrides:
                        if key not in cfg or cfg[key] == previous.get(key):
                            cfg[key] = DEPTHS[depth][key]
                        else:
                            overrides.append(key)
                cfg.update(depth=depth, budget_minutes=budget, depth_overrides=overrides)
                for key in ("samples", "variants", "encoders"):
                    if body.get(key):
                        cfg[key] = list(body[key])
                if body.get("scoring") in ("auto", "vmaf", "fast"):
                    cfg["scoring"] = body["scoring"]
                if goal:
                    from .discovery import configure

                    preset = None
                    if preset_id := body.get("preset_id"):
                        library = _list_presets(state)
                        preset = next(
                            (
                                p["preset"]
                                for p in library["user"] + library["starters"]
                                if p["id"] == preset_id
                            ),
                            None,
                        )
                        if preset is None:
                            raise ValueError("Choose a preset from the current library")
                    if purpose := body.get("purpose"):
                        if purpose not in ("keep", "edit", "client"):
                            raise ValueError("Choose keep, edit or client")
                        cfg["purpose"] = purpose
                    limit = body.get("max_gib_hour")
                    configure(
                        cfg,
                        goal=goal,
                        floor=float(body["quality_floor"]),
                        preset=preset,
                        max_gib_hour=float(limit) if limit is not None else None,
                        search=body.get("search"),
                        min_improvement_pct=body.get("min_improvement_pct"),
                    )
                run_dir = safe(run_dir)
                if not upgrade:
                    state.last_result = None
                self._launch_bench(cfg, run_dir)

        def _launch_bench(
            self, cfg: dict[str, Any], run_dir: Path, *, checkpoint: str | None = None
        ) -> None:
            # The caller holds state.lock from the eligibility checks through worker startup.
            state.require_no_project_work()
            run_id = state.register_run(run_dir)
            state.active_run_id = run_id
            state.active_run_dir = run_dir
            state.bench_running = True
            state.bench_stop.clear()
            # A reconnected tab may have missed the start. Carry the run identity
            # with progress and results so it can discard the previous project.
            started = {
                "run_id": run_id,
                "run_dir": str(run_dir),
                "depth": cfg["depth"],
                "budget_minutes": cfg["budget_minutes"],
            }

            def worker() -> None:
                try:

                    def on_event(event: dict[str, Any]) -> None:
                        state.broadcast({"type": "bench_event", **started, "event": event})

                    res = run_progressive(
                        cfg,
                        run_dir,
                        on_event=on_event,
                        stop_requested=state.bench_stop.is_set,
                        expected_checkpoint=checkpoint,
                    )
                    event = {
                        "type": "bench_finished",
                        **started,
                        "status": res["status"],
                        "result": _sanitize_result_for_ui(res, run_id, run_dir),
                    }
                    with state.lock:
                        state.last_result = res
                except Exception as error:
                    event = {"type": "bench_error", "run_id": run_id, "error": str(error)}
                with state.lock:
                    state.bench_running = False
                    state.broadcast(event)

            thread = threading.Thread(target=worker, daemon=True)
            state.bench_thread = thread
            # Other tabs receive no POST response, and even the initiating tab
            # can receive an immediate failure before it handles that response.
            state.broadcast({"type": "bench_started", **started})
            thread.start()
            self._send_json(HTTPStatus.ACCEPTED, {"status": "started", **started})

    return ArchiveBenchHandler


def _tailscale_ip() -> str | None:
    if not shutil.which("tailscale"):
        return None
    try:
        out = subprocess.run(
            ["tailscale", "ip", "-4"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if out.returncode == 0:
            ip = out.stdout.strip().splitlines()[0].strip()
            if ip:
                return ip
    except OSError, IndexError, subprocess.TimeoutExpired:
        pass
    return None


def create_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    preset_directory: Path | None = None,
    initial_view: str = "projects",
    initial_paths: list[Path] | None = None,
    initial_run: Path | None = None,
    runs_root: Path | None = None,
) -> tuple[ThreadingHTTPServer, SessionState]:
    state = SessionState(
        preset_directory=preset_directory,
        initial_view=initial_view,
        initial_paths=initial_paths,
        initial_run=initial_run,
        runs_root=runs_root,
    )
    server_ref: dict[str, ThreadingHTTPServer] = {}
    handler = _make_handler(state, server_ref)
    try:
        server = ThreadingHTTPServer((host, port), handler)
    except OSError:
        if port == 0:
            raise
        server = ThreadingHTTPServer((host, 0), handler)
    server.daemon_threads = True
    server_ref["server"] = server
    return server, state


def serve_ui(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    preset_directory: Path | None = None,
    initial_view: str = "projects",
    initial_paths: list[Path] | None = None,
    initial_run: Path | None = None,
    open_browser: bool = True,
    on_ready: Callable[[str], None] | None = None,
) -> None:
    server, state = create_server(
        host=host,
        port=port,
        preset_directory=preset_directory,
        initial_view=initial_view,
        initial_paths=initial_paths,
        initial_run=initial_run,
    )
    bound_host, bound_port = server.server_address[0], server.server_address[1]
    local_host = "127.0.0.1" if bound_host in ("0.0.0.0", "::") else str(bound_host)
    url = f"http://{local_host}:{bound_port}/"
    print(f"ArchiveBench Web UI running at {url}", flush=True)
    if bound_host in ("0.0.0.0", "::"):
        ts_ip = _tailscale_ip()
        if ts_ip:
            print(f"Tailscale URL: http://{ts_ip}:{bound_port}/", flush=True)
        print(
            "Anyone on this network can open this page, start jobs and delete originals. "
            f"Use --host {ts_ip or 'YOUR_TAILSCALE_IP'} to allow only your Tailscale devices.",
            flush=True,
        )
    if on_ready is not None:
        on_ready(url)
    if open_browser:
        threading.Timer(0.3, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        state.bench_stop.set()
        state.archive_stop.set()
        state.close_subscribers()
        state.work.close()
        server.server_close()
        # Exiting now would leave FFmpeg running and the folder locked.
        for thread in (state.bench_thread, state.archive_thread):
            if thread is not None and thread.is_alive():
                print("Stopping the running job; finished work is kept...", flush=True)
                thread.join()


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch the local ArchiveBench Web UI")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--preset-directory", type=Path)
    parser.add_argument(
        "--run", type=Path, dest="run_dir", help="Preload an existing benchmark run"
    )
    parser.add_argument("--view", choices=VIEWS, default="projects")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("paths", type=Path, nargs="*")
    args = parser.parse_args()
    serve_ui(
        host=args.host,
        port=args.port,
        preset_directory=args.preset_directory,
        initial_view=args.view,
        initial_paths=args.paths,
        initial_run=args.run_dir,
        open_browser=not args.no_browser,
    )


if __name__ == "__main__":
    main()
