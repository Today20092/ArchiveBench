import json
import shlex
import sys

from archivebench import cli
from archivebench.core import run
from archivebench.presets import encoder_options, resolve_settings, starter_paths


def cli_json(monkeypatch, capsys, *args):
    monkeypatch.setattr(sys, "argv", ["archivebench", "--json", *args])
    cli.main()
    return json.loads(capsys.readouterr().out)


def test_job_commands_print_one_json_document(tmp_path, monkeypatch, capsys):
    card = tmp_path / "card"
    card.mkdir()
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i"]
        + ["testsrc2=size=64x36:rate=10", "-t", "1", "-c:v", "libx264", "-crf", "0"]
        + ["-pix_fmt", "yuv420p", str(card / "C0001.MOV")]
    )
    job, output = tmp_path / "job.json", tmp_path / "archive"
    paths = ["--source", str(card), "--output", str(output), "--preset", str(starter_paths()[0])]
    created = cli_json(monkeypatch, capsys, "job", "create", str(job), *paths)
    assert created["job"] == str(job) and created["resumed"] is False
    assert created["next"] == [shlex.join(["archivebench", "--json", "job", "inspect", str(job)])]
    inspected = cli_json(monkeypatch, capsys, "job", "inspect", str(job))
    assert inspected["summary"]["encode"]["files"] == 1 and inspected["summary"]["keep"] == []
    assert inspected["summary"]["acceptance_required"] in (True, False)
    assert "files" not in inspected and "records" not in inspected
    detailed = cli_json(monkeypatch, capsys, "job", "inspect", str(job), "--files")
    # The job's settings appear once, not in every file row.
    assert [row["action"] for row in detailed["files"]] == ["encode"]
    assert "settings" not in detailed["files"][0] and detailed["settings"]["encoder"]
    accept = "--accept-uncertain-suitability"
    finished = cli_json(monkeypatch, capsys, "job", "run", str(job), "--execute", accept)
    # A tiny clip may save under the 10% minimum; either outcome passed verification.
    statuses = finished["records"]["statuses"]
    assert sum(statuses.values()) == 1
    assert set(statuses) <= {"verified", "not_worth_encoding"}
    assert (card / "C0001.MOV").exists()


def test_saved_presets_keep_working_after_the_source_label_change():
    document = json.loads(starter_paths()[0].read_text(encoding="utf-8"))
    assert document["encoder_options"][document["encoder_options"].index("-pix_fmt") + 1] == (
        "source"
    )
    legacy = {**document, "encoder_options": encoder_options(document["settings"], "yuv420p")}
    assert resolve_settings(legacy) == resolve_settings(document)


def make_card(tmp_path):
    card = tmp_path / "card"
    card.mkdir()
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i"]
        + ["testsrc2=size=64x36:rate=10", "-t", "1", "-c:v", "libx264", "-crf", "0"]
        + ["-pix_fmt", "yuv420p", "-timecode", "01:00:00:00", str(card / "C0001.MOV")]
    )
    return card


def test_job_create_flags_build_the_desktop_job(tmp_path, monkeypatch, capsys):
    from archivebench.selection import selected_job

    card, preset = make_card(tmp_path), starter_paths()[0]
    flags = ["--container", "mov", "--timecode", "preserve", "--data", "preserve"]
    flags += ["--audio", "copy"]
    job = tmp_path / "job.json"
    paths = ["--source", str(card), "--output", str(tmp_path / "out"), "--preset", str(preset)]
    cli_json(monkeypatch, capsys, "job", "create", str(job), *paths, *flags)
    policies = {"container": "mov", "audio_mode": "copy", "data_mode": "preserve"}
    policies |= {"timecode_mode": "preserve"}
    expected = selected_job(card, tmp_path / "out", preset, ["C0001.MOV"], policies)
    assert json.loads(job.read_text(encoding="utf-8")) == json.loads(json.dumps(expected))
    summary = cli_json(monkeypatch, capsys, "job", "inspect", str(job))["summary"]
    assert summary["encode"]["files"] == 1


def test_keep_reasons_have_codes_and_fixes(tmp_path, monkeypatch, capsys):
    card, preset = make_card(tmp_path), starter_paths()[0]
    job = tmp_path / "job.json"
    paths = ["--source", str(card), "--output", str(tmp_path / "out"), "--preset", str(preset)]
    cli_json(monkeypatch, capsys, "job", "create", str(job), *paths, "--timecode", "reject")
    report = cli_json(monkeypatch, capsys, "job", "inspect", str(job), "--files")
    [group] = report["summary"]["keep"]
    assert group["reason"] == "timecode_policy" and group["files"] == 1
    assert group["fix"].startswith("--timecode preserve")
    assert report["files"][0]["reason"] == "timecode_policy"


def test_invalid_flag_combination_is_refused_with_a_reason(tmp_path, monkeypatch, capsys):
    import pytest

    card, job = make_card(tmp_path), tmp_path / "job.json"
    argv = ["archivebench", "--json", "job", "create", str(job), "--source", str(card)]
    argv += ["--output", str(tmp_path / "out"), "--preset", str(starter_paths()[0])]
    monkeypatch.setattr(sys, "argv", argv + ["--container", "mp4", "--data", "preserve"])
    with pytest.raises(SystemExit):
        cli.main()
    error = json.loads(capsys.readouterr().err)
    assert error["reason"] == "invalid_input" and "requires MOV" in error["message"]
    assert not job.exists()


def test_edited_preset_points_to_job_flags():
    from archivebench.jobs import keep_reason

    document = json.loads(starter_paths()[0].read_text(encoding="utf-8"))
    document["settings"]["container"] = "mov"
    import pytest

    with pytest.raises(ValueError, match="--container/--timecode/--data/--audio"):
        resolve_settings(document)
    assert keep_reason("Data stream 1 (rtmd) needs a data policy: preserve (MOV) or drop") == {
        "reason": "camera_data_policy",
        "fix": "--data preserve (with --container mov) or --data drop",
    }
