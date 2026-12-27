import http.client
import io
import json
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from archivebench.ui import create_server, serve_ui


def _req(url: str, *, method: str = "GET", body: dict | None = None, token: str | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["X-ArchiveBench-Token"] = token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def _make_clip(path: Path) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=128x96:rate=12",
            "-t",
            "2.0",
            "-c:v",
            "ffv1",
            "-level",
            "3",
            str(path),
        ],
        check=True,
    )
    return path


@pytest.fixture
def live_server(tmp_path):
    preset_dir = tmp_path / "presets"
    runs_root = tmp_path / "runs"
    server, state = create_server(
        host="127.0.0.1",
        port=0,
        preset_directory=preset_dir,
        runs_root=runs_root,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield base, state, tmp_path
    finally:
        state.bench_stop.set()
        state.archive_stop.set()
        state.close_subscribers()
        server.shutdown()
        server.server_close()


def test_csrf_and_path_traversal_protection(live_server):
    base, state, tmp_path = live_server
    # Missing or wrong CSRF token must be rejected.
    status, _ = _req(f"{base}/api/presets/import", method="POST", body={"preset": {}})
    assert status == 403
    status, _ = _req(
        f"{base}/api/presets/import", method="POST", body={"preset": {}}, token="wrong"
    )
    assert status == 403

    # /api/run-asset blocks traversal and unknown run IDs.
    status, _ = _req(f"{base}/api/run-asset?run=missing&path=../../secret.txt")
    assert status == 404
    run_id = state.register_run(tmp_path)
    status, _ = _req(f"{base}/api/run-asset?run={run_id}&path=../../secret.txt")
    assert status == 400

    # /api/presets/delete rejects files outside preset_dir.
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    status, _ = _req(
        f"{base}/api/presets/delete",
        method="POST",
        body={"path": str(outside)},
        token=state.csrf_token,
    )
    assert status == 400
    assert outside.exists()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_end_to_end_bench_save_archive_and_cleanup_gates(live_server, monkeypatch):
    base, state, tmp_path = live_server
    src_dir = tmp_path / "footage"
    src_dir.mkdir()
    clip = _make_clip(src_dir / "clip.mkv")
    tok = state.csrf_token

    status, app_state = _req(f"{base}/api/state")
    assert status == 200 and app_state["preset_directory"] == str(state.preset_dir)
    assert "telemetry" in app_state

    status, fs_data = _req(f"{base}/api/fs?path={urllib.parse.quote(str(src_dir))}")
    assert status == 200 and any(e["name"] == "clip.mkv" for e in fs_data["entries"])

    status, matrix = _req(
        f"{base}/api/matrix", method="POST", body={"paths": [str(clip)]}, token=tok
    )
    assert status == 200 and matrix["clips"][0]["name"] == "clip.mkv"

    status, scenes_resp = _req(
        f"{base}/api/scenes",
        method="POST",
        body={"paths": [str(clip)], "count": 2, "sample_seconds": 0.8},
        token=tok,
    )
    assert status == 200 and scenes_resp["scenes"]
    sample = scenes_resp["scenes"][0]

    # Run a tiny Scout benchmark via HTTP API.
    status, started = _req(
        f"{base}/api/bench/start",
        method="POST",
        body={
            "depth": "scout",
            "budget_minutes": 2.0,
            "variants": [
                {
                    "id": "match-source",
                    "label": "Match source",
                    "pixel_format": "source",
                    "resolution": "original",
                }
            ],
            "encoders": ["libx264"],
            "samples": [
                {
                    "path": sample["path"],
                    "label": sample["label"],
                    "start": sample["start"],
                    "seconds": sample["seconds"],
                }
            ],
        },
        token=tok,
    )
    assert status == 202
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        _, cur = _req(f"{base}/api/state")
        if not cur["bench_running"] and cur["last_result"] is not None:
            break
        time.sleep(0.25)
    assert cur["last_result"]["status"] == "completed"

    # Save preset pack to library.
    status, save_resp = _req(
        f"{base}/api/presets/save-pack", method="POST", body={"slots": ["balanced"]}, token=tok
    )
    assert status == 200 and len(save_resp["saved"]) == 1
    preset_path = save_resp["saved"][0]["path"]

    # Test /api/bench/pack-floor, calibrate-prepare, and calibrate-submit.
    status, floor_resp = _req(
        f"{base}/api/bench/pack-floor",
        method="POST",
        body={"quality_floor": 90.0},
        token=tok,
    )
    assert status == 200 and floor_resp["quality_floor"] == 90.0
    status, cal_prep = _req(
        f"{base}/api/bench/calibrate-prepare", method="POST", body={}, token=tok
    )
    assert status == 200 and cal_prep["stops"][-1]["id"] == "original"
    # The clips are served; the session file beside them is not.
    for view in cal_prep["views"].values():
        with urllib.request.urlopen(f"{base}{view['url']}", timeout=10) as clip_resp:
            assert clip_resp.headers["Content-Type"] == "video/mp4"
            assert clip_resp.read(8)[4:] == b"ftyp"
    blocked, _ = _req(
        f"{base}/api/run-asset?run={cal_prep['run_id']}&path=calibration/{cal_prep['session_id']}/stops.json"
    )
    assert blocked == 400
    choice = {"session_id": cal_prep["session_id"], "stop": "s1", "save_profile": False}
    status, _ = _req(
        f"{base}/api/bench/calibrate-submit",
        method="POST",
        body={**choice, "purpose": "../keep"},
        token=tok,
    )
    assert status == 400
    status, cal_sub = _req(
        f"{base}/api/bench/calibrate-submit",
        method="POST",
        body={**choice, "purpose": "keep"},
        token=tok,
    )
    assert status == 200 and cal_sub["personal_vmaf_floor"] >= 75.0
    assert Path(cal_sub["saved"]["path"]).parent == state.preset_dir
    assert cal_sub["saved"]["name"] in json.dumps(cal_sub["library"])

    # Scan & preflight archive job.
    status, scan = _req(
        f"{base}/api/archive/scan",
        method="POST",
        body={"paths": [str(src_dir)], "preset_path": preset_path},
        token=tok,
    )
    assert status == 200 and len(scan["files"]) == 1
    out_dir = tmp_path / "archived"
    status, preflight = _req(
        f"{base}/api/archive/preflight",
        method="POST",
        body={
            "source_root": scan["source_root"],
            "output_root": str(out_dir),
            "preset_path": preset_path,
            "selected_files": [scan["files"][0]["relative"]],
            "policies": {
                "container": "mkv",
                "timecode_mode": "drop",
                "data_mode": "drop",
                "audio_mode": "copy",
            },
        },
        token=tok,
    )
    assert status == 200 and preflight["job_path"]

    # Run archive job. A second request that redirects stdout midway must not swallow its log.
    log, stray, broadcast = [], io.StringIO(), state.broadcast

    def record(event):
        if event["type"] == "archive_log":
            log.append(event["message"])
            monkeypatch.setattr(sys, "stdout", stray)
        broadcast(event)

    monkeypatch.setattr(state, "broadcast", record)
    status, _ = _req(
        f"{base}/api/archive/run",
        method="POST",
        body={
            "job_path": preflight["job_path"],
            "job_id": preflight["job_id"],
            "accept_uncertain_suitability": True,
        },
        token=tok,
    )
    assert status == 202
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        _, cur = _req(f"{base}/api/state")
        if (
            not cur["archive_running"]
            and cur["last_archive_status"]
            and cur["last_archive_status"]["status"] != "running"
        ):
            break
        time.sleep(0.25)
    assert cur["last_archive_status"]["status"] == "completed"
    assert "Verifying complete output..." in log
    assert any("% saved" in line for line in log)
    assert stray.getvalue() == ""

    # Cleanup before acceptance must have zero eligible originals.
    status, preview_before = _req(
        f"{base}/api/cleanup/preview", method="POST", body={"output_root": str(out_dir)}, token=tok
    )
    assert status == 200 and preview_before["eligible"] == []
    assert clip.exists()

    # Record quality-tradeoff acceptance, then test wrong confirmation rejected.
    status, accepted = _req(
        f"{base}/api/cleanup/accept",
        method="POST",
        body={
            "output_root": str(out_dir),
            "kind": "quality-tradeoff",
            "decision": "accept",
            "reviewer": "Tester",
            "note": "Test tradeoff accepted",
        },
        token=tok,
    )
    assert status == 200 and len(accepted["inspection"]["eligible"]) == 1
    binding = accepted["inspection"]["binding"]
    status, _ = _req(
        f"{base}/api/cleanup/execute",
        method="POST",
        body={
            "output_root": str(out_dir),
            "binding": binding,
            "selected_sources": [str(clip)],
            "reviewed": True,
            "confirmation": "WRONG",
        },
        token=tok,
    )
    assert status == 400 and clip.exists()


def test_initial_run_preload_serves_results(tmp_path):
    run_dir = tmp_path / "existing-run"
    run_dir.mkdir()
    (run_dir / "results.json").write_text(
        json.dumps({"status": "completed", "config": {"depth": "scout"}, "trials": []}),
        encoding="utf-8",
    )
    server, state = create_server(
        host="127.0.0.1",
        port=0,
        preset_directory=tmp_path / "presets",
        runs_root=tmp_path / "runs",
        initial_run=run_dir,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        head_req = urllib.request.Request(f"{base}/", method="HEAD")
        with urllib.request.urlopen(head_req, timeout=10) as head_resp:
            assert head_resp.status == 200
            assert "text/html" in head_resp.headers.get("Content-Type", "")
        status, app_state = _req(f"{base}/api/state")
        assert status == 200
        assert app_state["active_run_id"] is not None
        assert app_state["last_result"]["status"] == "completed"
        assert "telemetry" in app_state
    finally:
        state.close_subscribers()
        server.shutdown()
        server.server_close()


def test_foreign_host_names_cannot_read_the_token(live_server):
    base, state, _ = live_server
    port = int(base.rsplit(":", 1)[1])

    def get(host):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.request("GET", "/", headers={"Host": host})
        response = connection.getresponse()
        return response.status, response.read().decode("utf-8")

    for host in ("evil.example", f"evil.example:{port}", "127.0.0.1.evil.example", "[bad", ""):
        status, page = get(host)
        assert status == 403 and state.csrf_token not in page, host
    for host in (f"localhost:{port}", "100.71.29.14:8765", "[::1]:8765", "pc.tail1234.ts.net"):
        assert get(host)[0] == 200, host


def test_missing_fields_get_an_error_reply(live_server):
    base, state, _ = live_server
    status, reply = _req(
        f"{base}/api/cleanup/inspect", method="POST", body={}, token=state.csrf_token
    )
    assert status == 400 and "output_root" in reply["error"]


def test_new_run_drops_the_previous_result(live_server, monkeypatch):
    base, state, tmp_path = live_server
    release = threading.Event()

    def waiting_run(*_args, on_event, **_kwargs):
        on_event({"type": "progress", "stage": "preparation"})
        release.wait(10)
        raise RuntimeError("stopped")

    monkeypatch.setattr("archivebench.ui.run_progressive", waiting_run)
    state.last_result = {"status": "completed", "trials": []}
    body = {
        "samples": [{"path": "clip.mkv"}],
        "variants": [{"id": "match-source"}],
        "output_dir": str(tmp_path / "new-run"),
    }
    events = state.subscribe()
    try:
        status, reply = _req(
            f"{base}/api/bench/start", method="POST", body=body, token=state.csrf_token
        )
        assert status == 202
        assert state.last_result is None
        started = events.get(timeout=2)
        assert started.pop("type") == "bench_started"
        assert reply == {"status": "started", **started}
        assert started["run_id"] == state.active_run_id
        assert started["run_dir"] == body["output_dir"]
        assert started["budget_minutes"] > 0
        assert events.get(timeout=2) == {
            "type": "bench_event",
            **started,
            "event": {"type": "progress", "stage": "preparation"},
        }
    finally:
        release.set()
        state.bench_thread.join(10)
        state.unsubscribe(events)
    assert events.get(timeout=2) == {
        "type": "bench_error",
        "run_id": started["run_id"],
        "error": "stopped",
    }


@pytest.mark.parametrize("depth", ["quick", "standard", "thorough"])
def test_scout_upgrade_resolves_depth_defaults(live_server, monkeypatch, depth):
    from archivebench.progressive import DEPTHS

    base, state, root = live_server
    saved = {
        "samples": [{"path": "clip.mkv", "start": 2, "seconds": 3}],
        "variants": [{"id": "accepted-420"}],
        "encoders": ["libx265"],
        "scoring": "vmaf",
    }
    scout = dict(saved, depth="scout", efforts=["balanced"], predict_targets=[], budget_minutes=3)
    path = root / "results.json"
    seen = []

    def capture(config, *args, **kwargs):
        seen.append(config)
        return {"status": "completed", "config": config, "trials": []}

    monkeypatch.setattr("archivebench.ui.run_progressive", capture)

    def upgrade(prior, **options):
        path.write_text(json.dumps({"config": prior}), encoding="utf-8")
        status, _ = _req(
            f"{base}/api/bench/upgrade",
            method="POST",
            body={"run_dir": str(root), "depth": depth, **options},
            token=state.csrf_token,
        )
        assert status == 202
        state.bench_thread.join(10)
        return seen.pop()

    cfg = upgrade(scout)
    assert saved.items() <= cfg.items()
    for key in ("efforts", "predict_targets", "budget_minutes"):
        assert cfg[key] == DEPTHS[depth][key]
    cfg = upgrade(scout, efforts=["balanced"], predict_targets=[91], budget_minutes=7)
    assert cfg["budget_minutes"] == 7
    assert cfg["efforts"] == ["balanced"]
    assert cfg["predict_targets"] == [91]
    assert upgrade(cfg)["predict_targets"] == [91]
    dropped = {"id": "dropped"}
    subset = dict(
        scout,
        variants=[*saved["variants"], dropped],
        active_variant_ids=[saved["variants"][0]["id"]],
    )
    assert upgrade(subset)["variants"] == saved["variants"]
    assert upgrade(subset, variants=[dropped])["variants"] == [dropped]


def test_single_goal_uses_library_settings_and_explicit_limits(live_server, monkeypatch):
    base, state, _ = live_server
    _, library = _req(f"{base}/api/presets")
    preset = library["starters"][0]
    seen = []

    def capture(config, *args, **kwargs):
        seen.append(config)
        return {"status": "completed", "config": config, "trials": []}

    monkeypatch.setattr("archivebench.ui.run_progressive", capture)
    body = {
        "goal": "check",
        "depth": "scout",
        "scoring": "fast",
        "purpose": "edit",
        "samples": [{"path": "clip.mkv", "start": 0, "seconds": 3}],
        "variants": [{"id": "ignored"}],
        "encoders": ["ignored"],
        "preset_id": preset["id"],
        "quality_floor": 92.5,
        "max_gib_hour": 4.5,
        "budget_minutes": 8,
    }

    def start(**options):
        return _req(
            f"{base}/api/bench/start", method="POST", body=body | options, token=state.csrf_token
        )

    for invalid in (
        {"purpose": "other"},
        {"search": "bayesian"},
        {"goal": "", "search": "bayesian"},
        {"goal": "smallest", "min_improvement_pct": 3},
        {"goal": "smallest", "search": "unknown"},
        *(
            {"goal": "fastest", "search": "bayesian", "min_improvement_pct": value}
            for value in (-1, 101, True, "2", None)
        ),
        {"preset_id": ""},
        {"preset_id": preset["path"]},
        {"quality_floor": 92.1},
        {"max_gib_hour": 0},
        {"goal": "unknown"},
    ):
        assert start(**invalid)[0] == 400
    assert not seen
    assert start(variants=[])[0] == 202
    state.bench_thread.join(10)
    cfg = seen.pop()
    assert cfg["goal"] == "check" and cfg["purpose"] == "edit"
    assert "search" not in cfg and "min_improvement_pct" not in cfg
    assert cfg["scoring"] == "vmaf" and cfg["depth"] == "thorough"
    assert cfg["encoders"] == [preset["encoder"]] and cfg["efforts"] == [preset["effort"]]
    assert cfg["seed_quality"] == preset["quality"]
    assert cfg["variants"][0]["pixel_format"] == preset["pixel_format"]
    assert cfg["predict_targets"] == [92.5]
    assert cfg["budget_minutes"] == 8 and cfg["max_gib_hour"] == 4.5
    for goal in ("smallest", "fastest"):
        threshold = {"min_improvement_pct": 1.25} if goal == "smallest" else {}
        assert (
            start(
                goal=goal,
                search="bayesian",
                **threshold,
                purpose="",
                preset_id="",
                variants=[
                    {
                        "id": "source",
                        "label": "Source",
                        "resolution": "original",
                        "pixel_format": "source",
                    }
                ],
                encoders=["libx265"],
            )[0]
            == 202
        )
        state.bench_thread.join(10)
        cfg = seen.pop()
        assert cfg["search"] == "bayesian"
        assert cfg["min_improvement_pct"] == threshold.get("min_improvement_pct", 0)
        assert cfg["goal"] == goal and "purpose" not in cfg and "seed_quality" not in cfg


def test_blind_test_rejects_stale_or_running_projects(live_server):
    base, state, root = live_server
    state.active_run_dir = root
    state.active_run_id = state.register_run(root)
    url = f"{base}/api/bench/blind"
    body = {"run_id": "stale", "action": "summary", "purpose": "keep"}
    assert _req(url, method="POST", body=body)[0] == 403
    status, data = _req(url, method="POST", body=body, token=state.csrf_token)
    assert status == 400 and "active run changed" in data["error"]
    body["run_id"] = state.active_run_id
    state.bench_running = True
    status, data = _req(url, method="POST", body=body, token=state.csrf_token)
    assert status == 400 and "finish" in data["error"]
    assert _req(f"{url}-clip?run={state.active_run_id}&session=bad&view=normal")[0] == 400


@pytest.fixture
def checkpoint_server(live_server, monkeypatch):
    from archivebench import ui

    base, state, root = live_server
    monkeypatch.setattr(state, "hardware_summary", lambda: {})
    monkeypatch.setattr(ui, "snapshot_sensors", lambda: {})
    monkeypatch.setattr(ui, "detect_scoring_backends", lambda: {})
    monkeypatch.setattr(ui, "load_eye_profile", lambda: None)
    resumed = []

    def resume(config, output, **kwargs):
        resumed.append((output, config, kwargs.get("expected_checkpoint")))
        return {"strategy": "progressive", "status": "interrupted", "config": config, "trials": []}

    monkeypatch.setattr(ui, "run_progressive", resume)
    state.active_run_dir = root
    run_id = state.active_run_id = state.register_run(root)

    def post(route, **body):
        return _req(
            f"{base}/api/{route}",
            method="POST",
            token=state.csrf_token,
            body={"run_id": run_id, **body},
        )

    return base, state, root, post, resumed


def test_running_checkpoint_is_read_only_until_resumed(checkpoint_server, monkeypatch):
    from archivebench import locks, ui

    base, state, root, post, resumed = checkpoint_server
    monkeypatch.setattr(ui, "save_pack_to_library", lambda *args, **kwargs: [])
    result = {
        "strategy": "progressive",
        "status": "running",
        "config": {
            "strategy": "progressive",
            "depth": "scout",
            "budget_minutes": 3,
            "samples": [{"path": "clip.mkv"}],
            "variants": [{"id": "source"}],
        },
        "trials": [],
        "preset_pack": {"quality_floor": 92, "slots": []},
    }
    state.last_result = result
    path = root / "results.json"
    path.write_text(json.dumps(result))
    lock = root / ".lock"
    owner = root / locks.OWNER

    def check(message):
        before = {p: p.read_bytes() for p in root.iterdir() if p.is_file()}
        status, data = _req(f"{base}/api/state")
        assert status == 200 and not data["bench_running"]
        saved = data["last_result"]
        assert saved["status"] == "running" and saved["preset_pack"]["quality_floor"] == 92
        assert message in saved["bench_notice"]
        for route, body in (
            ("bench/optimize", {"preferences": {}}),
            ("bench/optimize", {"action": "save-preset", "preferences": {}}),
            ("bench/blind", {"action": "summary", "purpose": "keep"}),
            ("presets/save-pack", {}),
            ("bench/pack-floor", {"quality_floor": 94}),
            ("bench/calibrate-submit", {}),
            ("bench/refine", {}),
        ):
            assert post(route, **body) == (400, {"error": saved["bench_notice"]})
        assert {p: p.read_bytes() for p in root.iterdir() if p.is_file()} == before
        return saved["resume_checkpoint"]

    checkpoint = check("same output folder")
    assert checkpoint
    lock.write_text("123")
    assert check("Wait for the benchmark") is None
    assert post("bench/resume", checkpoint=checkpoint)[0] == 400
    owner.write_text(json.dumps({**locks.owner_record(), "host": "other-machine", "pid": 123}))
    monkeypatch.setattr(locks, "process_alive", lambda *_: False)
    assert check("Wait for the benchmark") is None
    assert post("bench/resume", checkpoint=checkpoint)[0] == 400
    owner.write_text(json.dumps({**locks.owner_record(), "pid": 123}))
    monkeypatch.setattr(locks, "process_alive", lambda *_: True)
    assert check("Wait for the benchmark") is None
    assert post("bench/resume", checkpoint=checkpoint)[0] == 400
    assert post("bench/upgrade", depth="quick")[0] == 400
    monkeypatch.setattr(locks, "process_alive", lambda *_: False)
    assert check("same output folder") == checkpoint
    assert post("bench/resume", checkpoint=checkpoint)[0] == 202
    state.bench_thread.join(5)
    assert resumed.pop() == (root, result["config"], checkpoint)
    assert post("bench/upgrade", depth="quick")[0] == 202
    state.bench_thread.join(5)
    assert resumed.pop()[0] == root

    for status in ("interrupted", "completed"):
        path.write_text(json.dumps({**result, "status": status}))
        saved = _req(f"{base}/api/state")[1]["last_result"]
        assert saved["status"] == status and not saved["bench_notice"]
        assert post("presets/save-pack")[0] == 200
        assert lock.read_text() == "123"


def test_resume_uses_exact_saved_controls_and_active_formats(checkpoint_server):
    base, state, root, post, resumed = checkpoint_server
    lane = {"id": "source", "pixel_format": "source", "label": "Source"}
    config = {
        "strategy": "progressive",
        "budget_minutes": 7.25,
        "scoring": "vmaf",
        "variants": [lane],
        "encoders": ["libx265"],
        "efforts": ["compact"],
        "samples": [{"path": "clip.mkv", "start": 1, "seconds": 3}],
        "predict_targets": [95.5],
    }
    for depth, goal in (
        ("quick", {}),
        ("standard", {}),
        ("thorough", {}),
        ("thorough", {"goal": "check", "seed_quality": 21, "quality_floor": 95.5}),
        (
            "thorough",
            {
                "goal": "fastest",
                "search": "bayesian",
                "min_improvement_pct": 3.5,
                "max_gib_hour": 2,
                "quality_floor": 95.5,
                "purpose": "client",
            },
        ),
    ):
        expected = dict(config, depth=depth, **goal)
        saved = dict(expected, active_variant_ids=["source"])
        if not goal:
            saved["variants"] = [{"id": "previous"}, lane]
        result = {
            "strategy": "progressive",
            "config": saved,
            "trials": [],
            "status": "budget_exhausted" if depth == "thorough" else "interrupted",
        }
        if goal:
            result["discovery"] = {
                "frozen": True,
                "winner": {"encoder": "libx265", "quality": 21, "effort": "compact"},
            }
        path = root / "results.json"
        path.write_text(json.dumps(result))
        checkpoint = _req(f"{base}/api/state")[1]["last_result"]["resume_checkpoint"]
        assert checkpoint and not resumed
        status, reply = post("bench/resume", checkpoint=checkpoint)
        assert status == 202 and reply["run_id"] == state.active_run_id
        state.bench_thread.join(5)
        assert resumed.pop() == (root, expected, checkpoint)
        assert json.loads(path.read_text()) == result


def test_resume_refuses_changed_or_ineligible_checkpoints(checkpoint_server):
    base, state, root, post, resumed = checkpoint_server
    path = root / "results.json"
    config = {
        "strategy": "progressive",
        "depth": "quick",
        "budget_minutes": 3,
        "samples": [{"path": "clip.mkv"}],
        "variants": [{"id": "source"}],
    }
    result = {"strategy": "progressive", "status": "interrupted", "config": config}

    def publish(**changes):
        path.write_text(json.dumps({**result, **changes}))
        return _req(f"{base}/api/state")[1]["last_result"]["resume_checkpoint"]

    checkpoint = publish()
    assert checkpoint
    for extra in (
        {"run_id": "old"},
        {"run_dir": str(root)},
        {"output_dir": "other"},
        {"budget_minutes": 5},
        {"depth": "thorough"},
        {"goal": "fastest"},
        {"search": "bayesian"},
        {"variants": []},
        {"quality_floor": 80},
    ):
        assert post("bench/resume", checkpoint=checkpoint, **extra)[0] == 400
    assert post("bench/resume")[0] == 400
    state.bench_running = True
    assert post("bench/resume", checkpoint=checkpoint)[0] == 400
    state.bench_running = False
    assert publish(config={**config, "budget_minutes": 10}) != checkpoint
    assert post("bench/resume", checkpoint=checkpoint)[0] == 400
    for changes in (
        {"strategy": "fixed"},
        {"status": "completed"},
        {"status": "failed"},
        {"config": {**config, "strategy": "fixed"}},
        {"config": {**config, "budget_minutes": 0}},
        {"config": {**config, "active_variant_ids": ["old"]}},
        {"config": {**config, "active_variant_ids": []}},
    ):
        assert publish(**changes) is None
        assert post("bench/resume", checkpoint=checkpoint)[0] == 400
    assert not resumed


def test_optimization_active_run_profiles_and_exact_preset(live_server, monkeypatch):
    from archivebench.report import public_result

    base, state, root = live_server
    monkeypatch.setenv("LOCALAPPDATA", str(root))
    state.active_run_dir = root
    state.active_run_id = state.register_run(root)
    path = root / "results.json"
    variant = {"id": "source", "label": "Match", "pixel_format": "source", "resolution": "original"}
    sample = {"path": "C:/private/clip.mkv", "start": 0, "seconds": 1}
    key = {"variant": "source", "encoder": "libx264", "quality": 21, "effort": "compact"}
    trial = {
        **key,
        "sample": "sample-1",
        "vmaf": 96,
        "bytes": 1000,
        "encode_seconds": 1,
        "pixel_format": "yuv420p",
    }
    result: dict = {
        "identity": "test",
        "status": "completed",
        "config": {
            "strategy": "progressive",
            "variants": [variant],
            "samples": [sample],
            "validation_samples": [{**sample, "start": 2}],
        },
        "samples": [
            {"id": "sample-1", "seconds": 1, "source_id": "one"},
            {"id": "validation-1", "seconds": 1, "stage": "validation", "start": 2},
        ],
        "validation_required": 1,
        "trials": [],
        "skipped": [],
        "optimization": {"private": "stale"},
    }

    def request(**body):
        return _req(
            f"{base}/api/bench/optimize",
            method="POST",
            body={"run_id": state.active_run_id, "preferences": {}} | body,
            token=state.csrf_token,
        )

    def choices(analysis, domain="exploration"):
        return analysis["variants"]["source"][domain]["choices"]

    path.write_text(json.dumps(result))
    assert choices(request()[1]["analysis"])["personal"] is None
    for bad in (
        {"run_id": "wrong"},
        {"run_dir": str(root)},
        {"preferences": {"extra": 0}},
        {"preferences": {"tolerance": None}},
        {"action": "save", "purpose": "wrong"},
        {"action": "unknown"},
    ):
        assert request(**bad)[0] == 400
    state.bench_running = True
    assert request()[0] == 400
    state.bench_running = False
    result["trials"] = [trial]
    path.write_text(json.dumps(result))
    status, data = request(
        action="save", purpose="edit", preferences={"priority": "time", "quality_floor": 95}
    )
    assert status == 200
    status, loaded = _req(
        f"{base}/api/bench/optimize",
        method="POST",
        body={"run_id": state.active_run_id, "action": "load", "purpose": "edit"},
        token=state.csrf_token,
    )
    assert status == 200 and loaded == data
    analysis = loaded["analysis"]
    point = choices(analysis)["personal"]
    assert point["evidence_status"] == "provisional"
    assert choices(analysis, "validated")["personal"] is None
    body = {
        "action": "save-preset",
        "domain": "exploration",
        "personal": point,
        "preferences": analysis["preferences"],
        "quality_floor": 95,
        "identity": "test",
    }
    for bad in (
        {"quality_floor": 92},
        {"domain": "validated"},
        {"identity": "other"},
        {"personal": {**point, "effort": "fast"}},
        {"personal": {**point, "evidence_status": "validated"}},
    ):
        assert request(**(body | bad))[0] == 400
    status, saved = request(**body)
    assert status == 200
    preset = saved["library"]["user"][0]["preset"]
    assert all(preset["settings"][k] == v for k, v in key.items())
    assert (
        not preset["settings"]["validated"] and preset["evidence"]["visual_status"] == "unreviewed"
    )
    assert json.loads(path.read_text()) == result
    result["config"] = {**result["config"], "goal": "fastest", "quality_floor": 93}
    result["discovery"] = {"winner": key, "status": "validated"}
    result["preset_pack"] = {"quality_floor": 80}
    result["validation_shortlist"] = [key]
    result["trials"].append({**trial, "sample": "validation-1", "stage": "validation", "vmaf": 94})
    path.write_text(json.dumps(result))
    assert request(**body)[0] == 400
    assert choices(request(preferences=analysis["preferences"])[1]["analysis"])["personal"] is None
    public = public_result(result)
    assert public["optimization"]["preferences"]["priority"] == "balanced"
    assert "private" not in json.dumps(public)
    confirmed = choices(public["optimization"], "validated")["personal"]
    assert confirmed["validation_vmaf"] == 94
    assert (
        request(
            action="save-preset",
            domain="validated",
            personal=confirmed,
            quality_floor=93,
            identity="test",
        )[0]
        == 200
    )
    result["trials"].pop()
    path.write_text(json.dumps(result))
    assert (
        request(
            action="save-preset",
            domain="validated",
            personal=confirmed,
            quality_floor=93,
            identity="test",
        )[0]
        == 400
    )
    assert choices(public_result(result)["optimization"])["personal"] is None
    result["trials"].append({**trial, "sample": "validation-1", "stage": "validation", "vmaf": 91})
    path.write_text(json.dumps(result))
    assert choices(public_result(result)["optimization"])["personal"] is None
    status, reply = _req(
        f"{base}/api/presets/save-pack",
        method="POST",
        body={"run_id": state.active_run_id},
        token=state.csrf_token,
    )
    assert status == 400 and "fresh checks" in reply["error"]


def test_single_goal_cannot_upgrade_to_pack(live_server):
    base, state, root = live_server
    (root / "results.json").write_text(json.dumps({"config": {"goal": "check"}}), encoding="utf-8")
    status, reply = _req(
        f"{base}/api/bench/upgrade",
        method="POST",
        body={"run_dir": str(root), "depth": "quick"},
        token=state.csrf_token,
    )
    assert status == 400 and "new benchmark" in reply["error"]


def test_historical_pack_rebuilt_for_display_and_save(live_server, monkeypatch):
    base, state, root = live_server
    stale = {"quality_floor": 91, "slots": [{"evidence_status": "validated"}]}
    result = {
        "config": {"strategy": "progressive"},
        "preset_pack": stale,
        "pareto_analysis": {"summary": "stale"},
        "trials": [],
    }
    state.last_result = result
    state.active_run_dir = root
    (root / "results.json").write_text(json.dumps(result), encoding="utf-8")
    monkeypatch.setattr(state, "hardware_summary", lambda: {})
    status, data = _req(f"{base}/api/state")
    assert status == 200
    current = data["last_result"]["preset_pack"]
    assert current["slots"] == [] and current["quality_floor"] == 91
    assert data["last_result"]["pareto_analysis"] == current["pareto_analysis"]
    saved = []
    monkeypatch.setattr(
        "archivebench.ui.save_pack_to_library", lambda pack, *args, **kwargs: saved.append(pack)
    )
    status, _ = _req(
        f"{base}/api/presets/save-pack",
        method="POST",
        body={"preset_pack": stale},
        token=state.csrf_token,
    )
    assert status == 200 and saved == [current]


def test_closing_waits_for_the_running_job(monkeypatch, tmp_path):
    server, state = create_server(port=0, preset_directory=tmp_path / "presets")
    finished = []

    def job():
        state.archive_stop.wait(10)
        time.sleep(0.2)
        finished.append(True)

    state.archive_thread = threading.Thread(target=job, daemon=True)
    state.archive_thread.start()
    monkeypatch.setattr("archivebench.ui.create_server", lambda **_kwargs: (server, state))
    threading.Timer(0.2, server.shutdown).start()
    serve_ui(open_browser=False)
    assert finished == [True]


def _project_body(tmp_path, source, **changed):
    from test_choices import preset

    saved = tmp_path / "preset.json"
    saved.write_text(json.dumps(preset(measured=False, encoder="libx264", quality=30)))
    return {
        "source": str(source),
        "output_root": str(tmp_path / "out"),
        "preset_path": str(saved),
        "fewer_pixels": "720p",
        "policies": {"container": "mkv"},
        **changed,
    }


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_project_choices_probe_once_and_create_the_job_that_was_shown(live_server, monkeypatch):
    from archivebench import choices, contents
    from test_choice_jobs import clip

    base, state, tmp_path = live_server
    source = tmp_path / "project"
    for name in ("a.mkv", "b.mkv", "c.mkv"):
        clip(source / name)

    def post(path, body):
        return _req(f"{base}/api/archive/{path}", method="POST", body=body, token=state.csrf_token)

    probes = []
    for module, name in ((contents, "probe"), (choices, "inspect_source")):
        real = getattr(module, name)
        monkeypatch.setattr(
            module, name, lambda path, *rest, _real=real: probes.append(path) or _real(path, *rest)
        )
    status, first = post("contents", _project_body(tmp_path, source))
    assert status == 200, first
    assert first["default_output_root"] == str(source / "Archived Footage")
    assert first["storage"]["copied_files"] == 0 and len(probes) == 6
    # An output folder that does not exist yet still shows the free space of its drive.
    assert first["storage"]["drives"][0]["available_bytes"]

    chosen = _project_body(
        tmp_path, source, files={"a.mkv": "smaller", "b.mkv": "fewer-pixels"}, use="watch"
    )
    status, report = post("contents", chosen)
    assert len(probes) == 6, "a new choice must not read the videos again"
    # The page and the command line show the same account of the same choices.
    presets = choices.option_presets(
        json.loads(Path(chosen["preset_path"]).read_text()), "720p", {"container": "mkv"}
    )
    same = contents.preview_contents(
        source,
        destination=tmp_path,
        use="watch",
        prefer="keep",
        file_choices=["a.mkv=smaller", "b.mkv=fewer-pixels"],
        presets=presets,
    )
    del report["default_output_root"]
    for value in (report, same):
        for drive in value["storage"]["drives"]:
            for key in [key for key in drive if key.endswith("_bytes")]:
                del drive[key]  # Free space moves while the test runs.
    assert report == json.loads(json.dumps(same))

    create = {**chosen, "preview_id": report["selection_id"]}
    status, plan = post("contents-job", create)
    assert status == 200, plan
    job = json.loads(Path(plan["job_path"]).read_text(encoding="utf-8"))
    assert job["selected_files"] == ["a.mkv", "b.mkv"]
    assert job["choices"]["files"] == chosen["files"]
    assert {row["relative"]: row["exception"] for row in plan["files"]} == {
        "a.mkv": None,
        "b.mkv": "other-resolution",
    }
    assert sorted(path.name for path in source.iterdir()) == ["a.mkv", "b.mkv", "c.mkv"]

    # Until the job runs, another choice replaces it.
    other = _project_body(tmp_path, source, files={"c.mkv": "smaller"})
    _, report = post("contents", other)
    status, plan = post("contents-job", {**other, "preview_id": report["selection_id"]})
    assert status == 200, plan
    saved = Path(plan["job_path"])
    assert json.loads(saved.read_text(encoding="utf-8"))["selected_files"] == ["c.mkv"]

    # Once it has started, it does not.
    before = saved.read_bytes()
    (tmp_path / "out").mkdir(exist_ok=True)
    (tmp_path / "out" / "archive-job.json").write_bytes(before)
    _, report = post("contents", chosen)
    status, error = post("contents-job", {**chosen, "preview_id": report["selection_id"]})
    assert status == 400 and "another destination" in error["error"]
    assert saved.read_bytes() == before


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_project_job_refuses_a_file_replaced_behind_the_preview(live_server):
    import os

    from test_choice_jobs import clip

    base, state, tmp_path = live_server
    source = tmp_path / "project"
    clip(source / "a.mkv")
    body = _project_body(tmp_path, source, files={"a.mkv": "smaller"})

    def post(path, body):
        return _req(f"{base}/api/archive/{path}", method="POST", body=body, token=state.csrf_token)

    _, seen = post("contents", body)
    # Same size and time, other data: only the fresh identity can tell.
    path, entry = source / "a.mkv", (source / "a.mkv").stat()
    data = bytearray(path.read_bytes())
    data[-1] ^= 1
    path.write_bytes(data)
    os.utime(path, ns=(entry.st_atime_ns, entry.st_mtime_ns))
    status, error = post("contents-job", {**body, "preview_id": seen["selection_id"]})
    assert status == 400 and "changed since you looked" in error["error"]
    assert not Path(f"{body['output_root']}.job.json").exists()
    # The next preview shows the new file, so the user is not stuck.
    _, again = post("contents", body)
    assert again["selection_id"] != seen["selection_id"]
    status, _ = post("contents-job", {**body, "preview_id": again["selection_id"]})
    assert status == 200


def test_single_clip_is_not_a_project(live_server):
    base, state, tmp_path = live_server
    clip = tmp_path / "a.mkv"
    clip.write_bytes(b"x")
    status, answer = _req(
        f"{base}/api/archive/contents",
        method="POST",
        body={"source": str(clip)},
        token=state.csrf_token,
    )
    assert (status, answer) == (200, {"individual_clips": True})


@pytest.fixture
def project_page(live_server):
    """A folder with two clips, and the requests that the project page sends."""
    from test_choice_jobs import clip

    base, state, tmp_path = live_server
    source = tmp_path / "project"
    for name in ("a.mkv", "b.mkv"):
        clip(source / name)

    def post(path, body):
        return _req(f"{base}/api/archive/{path}", method="POST", body=body, token=state.csrf_token)

    def body(**files):
        return _project_body(tmp_path, source, files={f"{k}.mkv": v for k, v in files.items()})

    def create(**files):
        _, seen = post("contents", body(**files))
        return post("contents-job", {**body(**files), "preview_id": seen["selection_id"]})

    return SimpleNamespace(source=source, state=state, post=post, body=body, create=create)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_run_starts_only_the_job_that_the_page_showed(project_page):
    page = project_page
    _, first = page.create(a="smaller")
    _, second = page.create(b="smaller")
    assert first["job_path"] == second["job_path"] and first["job_id"] != second["job_id"]
    run = {"job_path": first["job_path"], "accept_uncertain_suitability": True}
    status, error = page.post("run", {**run, "job_id": first["job_id"]})
    assert status == 400 and "not the job shown here" in error["error"]
    status, _ = page.post("run", run)
    assert status == 400 and not page.state.archive_running
    assert not Path(page.body()["output_root"]).exists()
    status, _ = page.post("run", {**run, "job_id": second["job_id"]})
    assert status == 202
    page.state.archive_thread.join(60)
    records = page.state.last_archive_status["records"]
    assert [Path(record["source"]).name for record in records] == ["b.mkv"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_job_file_that_this_page_did_not_write_is_kept(project_page):
    page = project_page
    _, plan = page.create(a="smaller")
    path = Path(plan["job_path"])
    edited = path.read_bytes() + b"\n"
    path.write_bytes(edited)
    status, error = page.create(b="smaller")
    assert status == 400 and "another destination" in error["error"]
    # The same choices would only rewrite it, so that is no reason to touch it either.
    status, plan = page.create(a="smaller")
    assert status == 200 and path.read_bytes() == edited


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_old_job_stays_in_place_until_the_new_one_is_written(project_page, monkeypatch):
    from archivebench import ui

    page = project_page
    _, plan = page.create(a="smaller")
    path = Path(plan["job_path"])
    before = path.read_bytes()
    real, seen = ui.chosen_job, []

    def spy(*args, **options):
        seen.append(path.read_bytes())
        return real(*args, **options)

    def full(*_args):
        seen.append(path.read_bytes())
        raise OSError("No space left")

    monkeypatch.setattr(ui, "chosen_job", spy)
    monkeypatch.setattr(ui.core, "save", full)
    status, _ = page.create(b="smaller")
    assert status == 400 and seen == [before, before] and path.read_bytes() == before


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_job_that_starts_while_another_is_prepared_is_not_replaced(project_page, monkeypatch):
    from archivebench import ui

    page = project_page
    _, plan = page.create(a="smaller")
    path = Path(plan["job_path"])
    before, real = path.read_bytes(), ui.chosen_job

    def start_meanwhile(*args, **options):
        page.state.archive_running = True
        return real(*args, **options)

    monkeypatch.setattr(ui, "chosen_job", start_meanwhile)
    status, error = page.create(b="smaller")
    page.state.archive_running = False
    assert status == 400 and "running archive job" in error["error"]
    assert path.read_bytes() == before


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_replaced_file_loses_every_remembered_fact(project_page, monkeypatch):
    import os

    from archivebench import contents

    page = project_page
    path = page.source / "a.mkv"
    _, first = page.post("contents", page.body(b="smaller"))
    probes, real = [], contents.probe
    monkeypatch.setattr(
        contents, "probe", lambda path, *rest: probes.append(path.name) or real(path, *rest)
    )

    def same_size_and_time(change):
        entry, data = path.stat(), bytearray(path.read_bytes())
        change(data)
        path.write_bytes(data)
        os.utime(path, ns=(entry.st_atime_ns, entry.st_mtime_ns))

    # The replacement is no video at all, so its old probe and role are wrong.
    def erase(data):
        data[:] = bytes(len(data))

    same_size_and_time(erase)
    body = page.body(a="smaller")
    _, shown = page.post("contents", body)
    status, error = page.post("contents-job", {**body, "preview_id": shown["selection_id"]})
    assert status == 400 and "changed since you looked" in error["error"]
    _, again = page.post("contents", body)
    assert next(row for row in again["files"] if row["path"] == "a.mkv")["probe_error"]
    assert set(probes) == {"a.mkv"}, "an unchanged file must not be read again"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_remembered_facts_cover_only_files_that_are_still_there(project_page):
    page = project_page
    page.post("contents", page.body())
    assert {Path(key[0]).name for key in page.state.contents_cache} == {"a.mkv", "b.mkv"}
    (page.source / "a.mkv").unlink()
    page.post("contents", page.body())
    assert {Path(key[0]).name for key in page.state.contents_cache} == {"b.mkv"}


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_plan_shows_the_real_picture_size(project_page):
    page = project_page
    # 1080p clips and a 1440p limit: the exception keeps the original size.
    body = {**page.body(a="smaller", b="fewer-pixels"), "fewer_pixels": "1440p"}
    _, seen = page.post("contents", body)
    _, plan = page.post("contents-job", {**body, "preview_id": seen["selection_id"]})
    assert {row["relative"]: row["output_size"] for row in plan["files"]} == {
        "a.mkv": [1920, 1080],
        "b.mkv": [1920, 1080],
    }
    _, plan = page.create(a="smaller", b="fewer-pixels")
    assert plan["files"][1]["output_size"] == [1280, 720]


def test_missing_exception_is_named_in_the_page_words(live_server):
    base, state, tmp_path = live_server
    (tmp_path / "project").mkdir()
    status, error = _req(
        f"{base}/api/archive/contents",
        method="POST",
        body=_project_body(tmp_path, tmp_path / "project", files={"gone.mkv": "keep"}),
        token=state.csrf_token,
    )
    assert (
        status == 400 and "Remove its exception" in error["error"] and "gone.mkv" in error["error"]
    )
