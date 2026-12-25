from __future__ import annotations

import json
import sys
from pathlib import Path

from archivebench.cli import main
from archivebench.workspace import (
    init_workspace,
    record_archive_job,
    record_benchmark,
    sync_workspace,
    workspace_status,
)


def test_icm_workspace_init_record_and_walk_test(tmp_path, monkeypatch, capsys):
    ws = tmp_path / "ws"
    monkeypatch.setenv("ARCHIVEBENCH_PROFILE_PATH", str(tmp_path / "eye-profile.json"))

    init = init_workspace(ws, name="Studio Archive")
    assert init["broken_links"] == []
    assert (ws / "AGENTS.md").is_file()
    agents_lines = (ws / "AGENTS.md").read_text(encoding="utf-8").splitlines()
    assert len(agents_lines) <= 60
    assert (ws / "CLAUDE.md").read_text(encoding="utf-8").strip() == "Read AGENTS.md."
    assert (ws / "GEMINI.md").read_text(encoding="utf-8").strip() == "Read AGENTS.md."
    for folder in ("01_camera-profiles", "02_presets", "03_benchmarks", "04_archive-jobs"):
        assert (ws / folder / "CONTEXT.md").is_file()
        assert (ws / folder / "_index.md").is_file()

    # Record a synthetic completed benchmark result.
    run_dir = tmp_path / "bench-run"
    run_dir.mkdir()
    (run_dir / "report.html").write_text("<html></html>", encoding="utf-8")
    results = {
        "version": 1,
        "status": "completed",
        "identity": "abc123",
        "config": {"depth": "scout", "profile": "compact"},
        "tools": {},
        "environment": {
            "platform": "Windows",
            "cpu": "Test CPU",
            "logical_cpus": 8,
            "gpu_names": [],
        },
        "samples": [
            {
                "id": "sample-1",
                "stage": "tuning",
                "label": "clip.mp4",
                "seconds": 5.0,
                "original_bps": 48_000_000,
                "video": {
                    "width": 3840,
                    "height": 2560,
                    "pix_fmt": "yuv420p10le",
                    "fps": "30000/1001",
                },
            }
        ],
        "trials": [
            {
                "id": "t1",
                "sample": "sample-1",
                "variant": "match-source",
                "variant_label": "Match source",
                "encoder": "libx264",
                "effort": "balanced",
                "quality": 20,
                "stage": "tuning",
                "pixel_format": "yuv420p10le",
                "width": 3840,
                "height": 2560,
                "resolution": "original",
                "bytes": 2_000_000,
                "encode_seconds": 3.0,
                "vmaf": 95.2,
                "vmaf_p5": 94.0,
                "ssim": None,
            }
        ],
        "validation_required": 0,
        "validation_shortlist": [],
        "telemetry": {"available": False},
        "advisories": [
            {
                "id": "resolve-free-10bit",
                "severity": "warning",
                "category": "editor",
                "title": "10-bit H.264/HEVC in DaVinci Resolve Free",
                "message": "Needs Studio on Windows",
                "action": "Test reopen before delete",
            }
        ],
    }
    res_path = run_dir / "results.json"
    res_path.write_text(json.dumps(results), encoding="utf-8")

    rec = record_benchmark(ws, res_path, camera="lumix-open-gate")
    assert rec["check"] == "pass"
    assert rec["broken_links"] == []
    assert Path(rec["camera_profile"]).is_file()
    assert len(rec["saved_presets"]) == 4

    # Record an archive job with no manifest yet -> pending check.
    job_path = tmp_path / "shoot.job.json"
    job_path.write_text(
        json.dumps({"output_root": str(tmp_path / "archive-out")}), encoding="utf-8"
    )
    job_rec = record_archive_job(ws, job_path, shoot="wedding-2026")
    assert job_rec["check"].startswith("pending:")
    assert job_rec["broken_links"] == []

    # After an approved cleanup nothing is left to accept.
    done = tmp_path / "cleaned-out"
    done.mkdir()
    (done / "archive-manifest.json").write_text(
        json.dumps({"records": [{"status": "original_deleted"}]}), encoding="utf-8"
    )
    job_path.write_text(json.dumps({"output_root": str(done)}), encoding="utf-8")
    cleaned = record_archive_job(ws, job_path, shoot="wedding-2026")
    assert (cleaned["status"], cleaned["check"]) == ("cleaned", "pass")

    # Sync and status read purely from disk.
    synced = sync_workspace(ws)
    assert synced["broken_links"] == []
    status = workspace_status(ws)
    assert status["camera_profiles"] == ["lumix-open-gate"]
    assert len(status["presets"]) == 4
    assert status["benchmarks"][0]["check"] == "pass"
    assert status["archive_jobs"][0]["shoot"] == "wedding-2026"
    assert status["broken_links"] == []

    # CLI workspace status --json check.
    monkeypatch.setattr(sys, "argv", ["archivebench", "--json", "workspace", "status", str(ws)])
    main()
    cli_status = json.loads(capsys.readouterr().out)
    assert cli_status["initialized"] is True
    assert cli_status["broken_links"] == []
