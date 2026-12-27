"""`job run --size-limit-bytes`: stop before a file that would not fit, and resume after."""

import json
import shutil
from pathlib import Path

import pytest

from archivebench import cli
from archivebench.archive import DetailedError
from archivebench.core import digest, run
from archivebench.jobs import create_job, run_job, size_forecast


def row(name, size, estimate=None, action="encode"):
    estimates = {} if estimate is None else {"output_bytes": estimate}
    return {"source": name, "source_bytes": size, "action": action, "estimates": estimates}


def done(name, source, output, status="verified"):
    return {"source": name, "source_bytes": source, "output_bytes": output, "status": status}


def test_exact_limit_fits_and_one_byte_less_does_not():
    rows = [row("a", 100, 70), row("b", 200, 120), row("kept", 999, action="keep-original")]
    fits = size_forecast(190, rows, [])
    assert (fits["finished_bytes"], fits["estimated_bytes"], fits["over_bytes"]) == (0, 190, 0)
    assert size_forecast(189, rows, [])["over_bytes"] == 1
    # The first file grew past its estimate.
    grown = size_forecast(190, rows, [done("a", 100, 80)])
    assert (grown["finished_bytes"], grown["estimated_bytes"], grown["over_bytes"]) == (80, 120, 10)


def test_a_file_without_an_estimate_is_said_and_uses_the_finished_share():
    rows = [row("a", 100), row("b", 200)]
    before = size_forecast(50, rows, [])
    assert before["estimated_bytes"] == 0 and before["files_without_estimate"] == 2
    after = size_forecast(50, rows, [done("a", 100, 40)])
    assert after["estimated_bytes"] == 80 and after["files_without_estimate"] == 0
    assert after["files_from_finished_share"] == 1 and after["over_bytes"] == 70
    # Deleted originals keep their archive file; a discarded result has none.
    records = [done("a", 100, 40, "original_deleted"), done("b", 200, 190, "not_worth_encoding")]
    assert size_forecast(50, rows, records)["total_bytes"] == 40


def test_a_limit_must_be_a_positive_number(tmp_path):
    for limit in (0, -1):
        with pytest.raises(ValueError, match="positive"):
            run_job(tmp_path / "job.json", True, size_limit=limit)


@pytest.fixture
def job(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg required")
    source = tmp_path / "project"
    source.mkdir()
    for name in ("one", "two", "three"):
        run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=64x64:rate=10"]
            + ["-t", "1", "-c:v", "mpeg2video", "-b:v", "8M", str(source / f"{name}.mkv")]
        )
    settings: dict = {"version": 2, "type": "archive-settings", "encoder": "libx264", "quality": 30}
    settings |= {"pixel_format": "source", "resolution": "original", "minimum_saving": 0.1}
    preset = tmp_path / "preset.json"
    preset.write_text(json.dumps(settings))
    path = tmp_path / "job.json"
    path.write_text(json.dumps(create_job(source, tmp_path / "out", preset)))
    return path


def saved(job: Path) -> dict:
    return json.loads((job.parent / "out" / "archive-manifest.json").read_text(encoding="utf-8"))


def test_overrun_stops_before_the_next_file_and_resumes_after_a_choice(job):
    source = job.parent / "project"
    originals = {path: digest(path) for path in source.iterdir()}
    with pytest.raises(DetailedError, match="Size limit") as stopped:
        run_job(job, True, accept_uncertain_suitability=True, size_limit=1)
    details = stopped.value.details
    [first] = saved(job)["records"]
    assert first["status"] == "verified" and saved(job)["last_run"].startswith(
        "stopped: Size limit"
    )
    assert details["cause"] == "size_limit" and details["files_left"] == 2
    assert (
        details["finished_bytes"]
        == first["output_bytes"]
        == details["over_bytes"] + 1 - (details["estimated_bytes"])
    )
    assert not list((job.parent / "out").glob("*.partial.*"))
    kept = Path(first["output"])
    modified = kept.stat().st_mtime_ns
    # The same limit stops again and changes nothing; a larger one or none continues.
    with pytest.raises(DetailedError, match="Size limit"):
        run_job(job, True, size_limit=1)
    assert saved(job)["records"] == [first]
    run_job(job, True, size_limit=10**12)
    after = saved(job)
    assert [record["status"] for record in after["records"]] == ["verified"] * 3
    assert after["records"][0] == first and kept.stat().st_mtime_ns == modified
    assert len({json.dumps(record["settings"]) for record in after["records"]}) == 1
    assert after["job"] == json.loads(job.read_text())
    assert originals == {path: digest(path) for path in source.iterdir()}
    run_job(job, True, size_limit=1)  # Nothing is left to encode, so nothing to stop.


def test_without_the_option_nothing_about_the_limit_is_saved_or_shown(job, capsys):
    plan = run_job(job, accept_uncertain_suitability=True)
    assert "size_limit" not in plan["summary"]
    run_job(job, True)
    assert "ize limit" not in capsys.readouterr().out
    assert "size_limit" not in json.dumps(saved(job))
    assert run_job(job, size_limit=1)["summary"]["size_limit"]["files_left"] == 0


def test_command_line_explains_the_choices(job, capsys, monkeypatch):
    base = ["archivebench", "--json", "job", "run", str(job), "--size-limit-bytes", "1"]
    monkeypatch.setattr("sys.argv", base)
    cli.main()
    assert json.loads(capsys.readouterr().out)["summary"]["size_limit"]["limit_bytes"] == 1
    monkeypatch.setattr("sys.argv", [*base, "--execute", "--accept-uncertain-suitability"])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 1
    failure = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert failure["cause"] == "size_limit" and failure["over_bytes"] > 0
    assert "larger" in failure["message"] and "--size-limit-bytes" in failure["hint"]
