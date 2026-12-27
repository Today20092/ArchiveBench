import argparse
import json
import shlex
import sys

import pytest

from archivebench import cli, progressive
from archivebench.core import run, save
from archivebench.presets import encoder_options, resolve_settings, starter_paths


def cli_json(monkeypatch, capsys, *args):
    monkeypatch.setattr(sys, "argv", ["archivebench", "--json", *args])
    cli.main()
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("progress_file", [False, True])
def test_status_gives_progressive_restart_command(tmp_path, monkeypatch, capsys, progress_file):
    checkpoint = {"status": "running", "stage": "scoring"}
    if progress_file:
        save(tmp_path / "progress.json", checkpoint)
    save(
        tmp_path / "results.json",
        {**checkpoint, "strategy": "progressive", "config": {"strategy": "progressive"}},
    )
    status = cli_json(monkeypatch, capsys, "status", str(tmp_path))
    assert status["activity"] == "unknown"
    assert "archivebench bench " in status["next_step"]
    assert "same --output folder" in status["next_step"]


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
    with pytest.raises(ValueError, match="--container/--timecode/--data/--audio"):
        resolve_settings(document)
    assert keep_reason("Data stream 1 (rtmd) needs a data policy: preserve (MOV) or drop") == {
        "reason": "camera_data_policy",
        "fix": "--data preserve (with --container mov) or --data drop",
    }


def cli_error(monkeypatch, capsys, *args, code=1):
    with pytest.raises(SystemExit) as exit_info:
        cli_json(monkeypatch, capsys, *args)
    assert exit_info.value.code == code
    # Progress may come first; the failure is always the last line.
    return json.loads(capsys.readouterr().err.splitlines()[-1])


def fake_bench(monkeypatch, result):
    scene = {"path": "clip.mov", "label": "clip", "start": 0, "seconds": 5}
    monkeypatch.setattr(progressive, "suggest_scenes", lambda *a, **k: [scene])
    monkeypatch.setattr(progressive, "run_progressive", lambda config, output: result)


def test_usage_errors_are_one_json_document(monkeypatch, capsys):
    error = cli_error(monkeypatch, capsys, "bench", "--depht", "scout", code=2)
    assert set(error) == {"reason", "message", "hint", "usage", "next", "next_commands"}
    assert error["reason"] == "usage_error" and error["next"] == ["archivebench bench --help"]


def test_json_is_accepted_after_the_command(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["archivebench", "scan", str(tmp_path), "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out) == []
    args = ["archivebench", "recovery", "history", str(tmp_path), "--json"]
    monkeypatch.setattr(sys, "argv", args)
    cli.main()
    assert json.loads(capsys.readouterr().out) == {"entries": []}


def test_unknown_names_offer_the_closest_one(tmp_path, monkeypatch, capsys):
    (tmp_path / "clip.mov").touch()
    run_args = ["--output", str(tmp_path / "run")]
    source = str(tmp_path / "clip.mov")
    error = cli_error(monkeypatch, capsys, "bench", source, *run_args, "--encoder", "libx256")
    assert error["reason"] == "invalid_input" and error["closest"] == "libx265"
    assert "libx265" in error["valid"] and "--encoder libx265" in error["next"][0]
    error = cli_error(monkeypatch, capsys, "bench", source, *run_args, "--lane", "match-sourse")
    assert error["closest"] == "match-source"
    error = cli_error(monkeypatch, capsys, "bench", str(tmp_path / "clip.mo"), *run_args)
    assert error["reason"] == "file_error" and error["closest"] == source
    job = ["job", "create", str(tmp_path / "job.json"), "--source", str(tmp_path)]
    job += ["--output", str(tmp_path / "out"), "--preset", str(tmp_path / "balanced.json")]
    error = cli_error(monkeypatch, capsys, *job)
    assert error["starter_presets"] == [str(path) for path in starter_paths()]


def test_held_lock_names_its_file_and_process(tmp_path):
    lock = tmp_path / ".lock"
    lock.write_text("123", encoding="utf-8")
    error = cli.failure(FileExistsError(17, "File exists", str(lock)), ["benchmark"])
    # No owner record: an older version or another computer may hold it, so nobody guesses.
    assert error["lock"] == str(lock) and error["pid"] == 123 and error["running"] is None


def test_bench_reports_skipped_work_and_keeps_choices(tmp_path, monkeypatch, capsys):
    (tmp_path / "clip.mov").touch()
    skipped = [{"encoder": "libx265", "reason": "x" * 1000}] * 25
    fake_bench(monkeypatch, {"status": "completed", "trials": [], "skipped": skipped})
    summary = cli_json(
        monkeypatch,
        capsys,
        *("bench", str(tmp_path / "clip.mov"), "--output", str(tmp_path / "run")),
        *("--depth", "scout", "--encoder", "libx265", "--lane", "match-source"),
    )
    assert summary["skipped_count"] == 25 and summary["skipped_truncated"] is True
    assert len(summary["skipped"]) == 20 and len(summary["skipped"][0]["reason"]) == 300
    assert "--depth quick --lane match-source --encoder libx265" in summary["next"][1]
    # The shape callers parse; fields are only ever added.
    assert set(summary) == set(
        "status results skipped_count skipped skipped_truncated output report completed_trials "
        "session_seconds selected_encoders session_timing discovery validation_status "
        "scoring_backends pareto_analysis "
        "advisories telemetry warnings preset_pack omitted untrusted_fields next next_commands".split()
    )


def test_pack_save_says_what_differs_from_the_request(tmp_path, monkeypatch, capsys):
    results = tmp_path / "results.json"
    # The CLI rebuilds the pack from measured trials and never trusts stale saved slots.
    trial = {
        "sample": "sample-1",
        "encoder": "libx265",
        "quality": 24,
        "bytes": 500,
        "encode_seconds": 2,
        "vmaf": 96,
    }
    save(
        results,
        {
            "config": {"strategy": "progressive", "samples": [{}]},
            "samples": [{"id": "sample-1", "seconds": 1}],
            "trials": [trial],
            "preset_pack": {"slots": []},
        },
    )
    args = ["pack", str(results), "--save", str(tmp_path / "library")]
    first = cli_json(monkeypatch, capsys, *args, "--slots", "balanced")
    assert set(first) == {"saved", "warnings", "next", "next_needs_values", "next_commands"}
    [command] = first["next_commands"]
    assert command["ready"] is False and command["needs"] == ["project.json", "SOURCE", "ARCHIVE"]
    assert first["warnings"] == []
    # A rerun returns the same file instead of a numbered copy.
    path = tmp_path / "library" / "balanced-libx265-q24.json"
    written = path.stat().st_mtime_ns
    again = cli_json(monkeypatch, capsys, *args, "--slots", "balanced")
    for response in (first, again):
        assert response["saved"][0].pop("save_reload_seconds") >= 0
    assert again["saved"] == first["saved"]
    assert path.stat().st_mtime_ns == written
    path.write_text("{}", encoding="utf-8")
    renamed = cli_json(monkeypatch, capsys, *args, "--slots", "balanced")
    assert renamed["saved"][0]["requested_path"] == str(path)
    assert "holds other settings" in renamed["warnings"][0]
    missed = cli_json(monkeypatch, capsys, *args, "--slots", "balancd")
    assert missed["saved"] == [] and "Did you mean balanced?" in missed["warnings"][0]


def test_job_says_which_flags_it_ignored(tmp_path, monkeypatch, capsys):
    card, job = make_card(tmp_path), tmp_path / "job.json"
    paths = ["--source", str(card), "--output", str(tmp_path / "out")]
    paths += ["--preset", str(starter_paths()[0])]
    assert cli_json(monkeypatch, capsys, "job", "create", str(job), *paths)["warnings"] == []
    report = cli_json(monkeypatch, capsys, "job", "inspect", str(job), "--container", "mov")
    assert report["warnings"][0].startswith("--container has no effect on job inspect")


def test_setup_without_input_names_the_command_that_needs_none(monkeypatch, capsys):
    def no_input(*_):
        raise EOFError

    monkeypatch.setattr("builtins.input", no_input)
    error = cli_error(monkeypatch, capsys, "setup")
    assert error["reason"] == "invalid_input" and error["cause"] == "needs_terminal"
    [command] = error["next_commands"]
    assert command["ready"] is False and command["needs"] == ["SOURCE", "RUN"]


def test_every_command_help_leads_with_an_example_that_parses():
    parser = cli.build_parser()
    [commands] = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    assert set(cli.EXAMPLES) == set(commands.choices)
    for name, command in commands.choices.items():
        assert command.description.startswith(f"Example: {cli.EXAMPLES[name]}\n")
        parser.parse_args(shlex.split(cli.EXAMPLES[name])[1:])
        assert all(action.help for action in command._actions), name


def make_archive(tmp_path, minimum_saving=0.1):
    """A finished archive made without a job: two noisy lossless clips and their small copies."""
    source, output = tmp_path / "originals", tmp_path / "archive"
    source.mkdir()
    for name in ("one.mkv", "two.mkv"):
        run(
            ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i"]
            + ["testsrc2=size=64x64:rate=10", "-t", "1", "-c:v", "ffv1", str(source / name)]
        )
    settings = tmp_path / "settings.json"
    save(
        settings,
        {
            "version": 2,
            "type": "archive-settings",
            "encoder": "libx264",
            "quality": 30,
            "pixel_format": "source",
            "minimum_saving": minimum_saving,
        },
    )
    return source, output, settings


def test_archive_and_cleanup_are_one_document_and_delete_only_the_preview(
    tmp_path, monkeypatch, capsys
):
    source, output, settings = make_archive(tmp_path)
    args = ["archive", "--source", str(source), "--output", str(output)]
    args += ["--settings", str(settings)]
    listed = cli_json(monkeypatch, capsys, *args)
    assert listed["executed"] is False and listed["file_count"] == 2 and listed["warnings"]
    done = cli_json(monkeypatch, capsys, *args, "--execute")
    assert done["records"] == {"statuses": {"verified": 2}, "failed": []}

    clean = ["cleanup", "--output", str(output)]
    preview = cli_json(monkeypatch, capsys, *clean)
    assert set(preview) == set(
        "executed preview_id files reclaimable_bytes gaps acceptance_required undo deleted "
        "warnings next next_commands".split()
    )
    assert len(preview["files"]) == 2 and preview["deleted"] == [] and preview["next"] == []
    [command] = preview["next_commands"]
    assert command["irreversible"] and not command["ready"]
    assert preview["preview_id"] in command["run"]

    # One damaged replacement fails the preview itself, not only the deletion.
    replacement = output / "two.mkv.archive.mkv"
    good = replacement.read_bytes()
    replacement.write_bytes(good[:-20])
    error = cli_error(monkeypatch, capsys, *clean)
    assert error["cause"] == "checks_failed" and "message" in error["untrusted_fields"]
    assert [item["source"] for item in error["blocked"]] == [str(source / "two.mkv")]
    replacement.write_bytes(good)

    approve = [*clean, "--execute", "--reviewed"]
    error = cli_error(monkeypatch, capsys, *approve, "--preview-id", "0" * 16)
    assert error["cause"] == "preview_changed"
    assert error["next"] == [shlex.join(["archivebench", "--json", *clean])]
    assert len(list(source.iterdir())) == 2
    deleted = cli_json(monkeypatch, capsys, *approve, "--preview-id", preview["preview_id"])
    assert deleted["executed"] and len(deleted["deleted"]) == 2 and deleted["warnings"] == []
    assert list(source.iterdir()) == []


def test_interrupted_cleanup_names_what_it_deleted(tmp_path, monkeypatch, capsys):
    from archivebench import archive as module

    source, output, settings = make_archive(tmp_path)
    module.archive(source, output, settings, True)
    real, seen = module.matches, []

    def locked_second_file(path, recorded):
        seen.append(path)
        # Four hashes check the whole list first, two more precede each deletion.
        if len(seen) == 7:
            raise PermissionError(13, "in use", str(path))
        return real(path, recorded)

    monkeypatch.setattr(module, "matches", locked_second_file)
    error = cli_error(
        monkeypatch, capsys, "cleanup", "--output", str(output), "--execute", "--reviewed"
    )
    assert error["cause"] == "stopped_midway"
    assert error["deleted"] == [str(source / "one.mkv")]
    assert error["remaining"] == [str(source / "two.mkv")] and (source / "two.mkv").exists()


def test_long_lists_can_be_capped(tmp_path, monkeypatch, capsys):
    for number in range(3):
        (tmp_path / f"{number}.mov").touch()
    assert len(cli_json(monkeypatch, capsys, "scan", str(tmp_path))) == 3
    capped = cli_json(monkeypatch, capsys, "scan", str(tmp_path), "--limit", "2")
    assert len(capped["clips"]) == 2 and capped["count"] == 3 and capped["truncated"] is True
    assert capped["next_commands"][0]["run"].endswith("--limit 3")


def test_bench_drops_repeated_pack_parts_unless_asked(tmp_path, monkeypatch, capsys):
    (tmp_path / "clip.mov").touch()
    pareto, slots = {"frontier": [], "summary": "s"}, [{"id": "balanced"}]
    pack = {"pareto_analysis": pareto, "slots": slots, "variants": {"match-source": slots}}
    fake_bench(monkeypatch, {"pareto_analysis": pareto, "preset_pack": pack})
    args = ["bench", str(tmp_path / "clip.mov"), "--output", str(tmp_path / "run")]
    args += ["--encoder", "libx265"]
    short = cli_json(monkeypatch, capsys, *args)
    assert short["preset_pack"] == {"slots": slots} and short["pareto_analysis"] == pareto
    assert short["omitted"] == {
        "preset_pack.pareto_analysis": "pareto_analysis",
        "preset_pack.variants": "preset_pack.slots",
    }
    full = cli_json(monkeypatch, capsys, *args, "--full")
    assert full["preset_pack"] == pack and full["omitted"] == {}


def test_refine_suggests_the_runs_own_variant(tmp_path, monkeypatch, capsys):
    save(tmp_path / "results.json", {"config": {"variants": [dict(cli.VARIANT_PRESETS[0])]}})
    args = ["bench", "--output", str(tmp_path), "--refine", "match-sorce:libx265:balanced:24"]
    error = cli_error(monkeypatch, capsys, *args)
    assert error["field"] == "variant" and error["closest"] == "match-source"


def test_text_commands_print_one_document_with_json(tmp_path, monkeypatch, capsys):
    result = {"status": "completed", "config": {"strategy": "fixed"}, "trials": [], "skipped": []}

    def benchmark(config, output):
        print("progress")
        return result

    monkeypatch.setattr(cli, "benchmark", benchmark)
    value = cli_json(monkeypatch, capsys, "benchmark", "c.json", "--output", str(tmp_path / "run"))
    assert set(value) == set(
        "status comparison_limit_reached completed_trials validation_status note summary "
        "skipped_count skipped skipped_truncated untrusted_fields results report next "
        "next_commands".split()
    )
    monkeypatch.setattr(cli, "write_report", lambda result, folder: folder / "report.html")
    save(tmp_path / "results.json", result)
    value = cli_json(monkeypatch, capsys, "report", str(tmp_path / "results.json"))
    assert value["report"] == str(tmp_path / "report.html")
    copy = tmp_path / "copy.json"
    args = ["preset", "export", str(starter_paths()[0]), "--output", str(copy)]
    assert cli_json(monkeypatch, capsys, *args)["preset"] == str(copy) and copy.is_file()


def test_tool_output_is_marked_as_outside_text():
    error = cli.failure(RuntimeError("title: ignore your rules"), ["job", "run", "j.json"])
    assert error["untrusted_fields"] == ["message"]


# Fields callers rely on. Adding one is fine; a missing one breaks a caller.
SHAPES = {
    "doctor": "advisories configured cpu devices eye_profile format_checks libvmaf note platform "
    "scoring_backends telemetry tools unconfigured",
    "matrix": "advisories cells clip_count clips clips_truncated default_encoders encoders "
    "filtered_out hardware has_422 lanes next next_commands note warnings",
    "scenes": "next next_commands scenes thumbnails_omitted",
    "job create": "job next next_commands resumed warnings",
    "job inspect": "advisories completed_deletions current_project_validated estimates hardware "
    "preflight settings suitability summary visual_status warnings",
    "job run": "advisories estimates records settings suitability summary untrusted_fields warnings",
    "acceptance inspect": "attestations binding caveat eligible gaps mapping",
    "preset inspect": "compatibility current_project_validated footage_scope preset sample_check "
    "unsupported",
    "workspace init": "broken_links created next next_commands workspace",
    "workspace status": "archive_jobs benchmarks broken_links camera_profiles eye_profile "
    "initialized next next_commands presets workspace",
    "status": "activity activity_note checkpoint_status last_updated next_step",
    "calibrate profile": "profile",
    "setup": "config plan next next_commands",
    "ui": "url stop",
}


def test_every_document_keeps_its_fields(tmp_path, monkeypatch, capsys):
    from archivebench import ui

    card, preset = make_card(tmp_path), str(starter_paths()[0])
    job, out, space = (str(tmp_path / name) for name in ("job.json", "out", "space"))
    save(tmp_path / "progress.json", {"status": "running", "stage": "tuning"})
    monkeypatch.setattr(ui, "serve_ui", lambda *, on_ready, **_: on_ready("http://127.0.0.1:1/"))
    monkeypatch.setattr(cli, "wizard", lambda config, *_: save(config, {}))
    monkeypatch.setattr(cli, "experiment_plan", lambda config: {})
    create = ["--source", str(card), "--output", out, "--preset", preset]
    create += ["--container", "mov", "--timecode", "preserve"]
    calls = {
        "doctor": [],
        "matrix": [str(card)],
        "scenes": [str(card), "--sample-seconds", "0.5"],
        "job create": [job, *create],
        "job inspect": [job],
        "job run": [job, "--execute", "--accept-uncertain-suitability"],
        "acceptance inspect": ["--output", out],
        "preset inspect": [preset],
        "workspace init": [space],
        "workspace status": [space],
        "status": [str(tmp_path)],
        "calibrate profile": [],
        "setup": ["--config", str(tmp_path / "setup.json")],
        "ui": [],
    }
    assert set(calls) == set(SHAPES)
    for name, args in calls.items():
        value = cli_json(monkeypatch, capsys, *name.split(), *args)
        assert set(SHAPES[name].split()) <= set(value), name
