"""What a choice-based job promises: the previewed files, unchanged, with their own settings."""

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from archivebench import cli, jobs
from archivebench.archive import cleanup
from archivebench.choices import job_parts, kept_facts, lost_facts, make_choices, option_presets
from archivebench.contents import contents_text, preview_contents
from archivebench.core import run, save
from archivebench.jobs import create_job, inspect_job, run_job
from archivebench.planning import project_plan
from archivebench.selection import selected_job
from test_choices import preset

ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")


def clip(path, seconds="0.5", source="testsrc2"):
    path.parent.mkdir(parents=True, exist_ok=True)
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i"]
        + [f"{source}=size=1920x1080:rate=10", "-t", seconds, "-c:v", "mpeg2video"]
        + ["-b:v", "40M", str(path)]
    )


def pick(root, output, *files, **changed):
    """Preview, then create the job, as the command line does."""
    presets = option_presets(preset(measured=False, encoder="libx264", quality=30), "720p")
    report = preview_contents(root, presets=presets, file_choices=list(files), **changed)
    main, names, exceptions = job_parts(report, presets)
    return selected_job(root, output, main, names, {}, exceptions, report["choices"])


@ffmpeg
def test_inspection_counts_both_kinds_of_smaller_file(tmp_path):
    source, output = tmp_path / "project", tmp_path / "out"
    for name in ("a.mkv", "b.mkv"):
        clip(source / name)
    plan = inspect_job(pick(source, output, "a.mkv=smaller", "b.mkv=fewer-pixels"), hardware={})
    summary = plan["summary"]
    assert summary["encode"]["files"] == 2 and summary["keep"] == []
    size = sum(path.stat().st_size for path in source.iterdir())
    project = summary["project"]
    assert project["kept_original_bytes"] == 0
    # Neither size is measured, so the whole result is unknown and not half known.
    assert project["output_bytes"] is None and project["potential_savings_bytes"] is None
    assert project["unknown_output_source_bytes"] == size
    exceptions = [row["exception"] for row in plan["files"]]
    assert exceptions == [None, "other-resolution"]
    # One measured file and one unknown file still make an unknown total.
    plan["files"][0]["estimates"] = {
        **{"output_bytes": 1, "potential_savings_bytes": 1, "unknown_streams": []},
        **{"video_bytes": 1, "encode_seconds": 1, "verification_seconds": 1},
    }
    assert project_plan(source, output, plan)["output_bytes"] is None


def test_older_unrestricted_job_is_not_reused_for_a_fixed_selection(tmp_path):
    source, output = tmp_path / "project", tmp_path / "out"
    source.mkdir()
    (source / "a.mkv").write_bytes(b"a")
    document = preset()
    old = create_job(source, output, document)
    save(Path(f"{output}.job.json"), old)
    with pytest.raises(ValueError, match="without this file selection"):
        selected_job(source, output, document, ["a.mkv"], {})
    # The old job itself still resumes.
    assert jobs.resume_destination(create_job(source, output, document)) == old


def test_saved_job_without_the_same_choices_is_not_reused(tmp_path):
    source, output = tmp_path / "project", tmp_path / "out"
    source.mkdir()
    (source / "a.mkv").write_bytes(b"a")
    document = preset()
    save(Path(f"{output}.job.json"), selected_job(source, output, document, ["a.mkv"], {}))
    chosen = make_choices("smaller", device="TV")
    with pytest.raises(ValueError, match="other choices"):
        selected_job(source, output, document, ["a.mkv"], {}, None, chosen)


def test_saved_selection_matches_the_exact_name(tmp_path):
    job = {"selected_files": ["Take.mov"]}
    lower, upper = tmp_path / "take.mov", tmp_path / "Take.mov"
    # Two files on Linux; the chosen one is gone after its cleanup.
    assert jobs.selected_sources(job, tmp_path, [lower], {"Take.mov": {}}) == []
    assert jobs.selected_sources(job, tmp_path, [lower, upper], {}) == [upper]
    # The same file renamed on Windows.
    with pytest.raises(ValueError, match="'Take.mov'.*'take.mov'"):
        jobs.selected_sources(job, tmp_path, [lower], {})
    with pytest.raises(ValueError, match="missing or excluded"):
        jobs.selected_sources(job, tmp_path, [], {})


@ffmpeg
def test_other_letter_case_is_never_encoded_in_place_of_the_chosen_file(tmp_path):
    source, output = tmp_path / "project", tmp_path / "out"
    clip(source / "Take.mkv")
    config = tmp_path / "job.json"
    save(config, pick(source, output, "Take.mkv=smaller"))
    (source / "Take.mkv").rename(source / "other")
    (source / "other").rename(source / "take.mkv")
    with pytest.raises(ValueError, match="exact name"):
        run_job(config, True, accept_uncertain_suitability=True)
    assert not output.exists()


@ffmpeg
def test_file_replaced_after_the_choice_is_not_encoded(tmp_path, monkeypatch):
    source, output = tmp_path / "project", tmp_path / "out"
    for name in ("a.mkv", "b.mkv"):
        clip(source / name)
    config = tmp_path / "job.json"
    job = pick(source, output, "a.mkv=smaller", "b.mkv=smaller")
    save(config, job)
    original = (source / "b.mkv").read_bytes()
    clip(source / "b.mkv", source="smptebars")
    with pytest.raises(ValueError, match="Changed since the job was created.*b.mkv"):
        run_job(config, True, accept_uncertain_suitability=True)
    assert not output.exists()
    with pytest.raises(ValueError, match="b.mkv"):
        save(Path(f"{output}.job.json"), job)
        pick(source, output, "a.mkv=smaller", "b.mkv=smaller")
    # Replaced while the job runs: checked again just before that file's encode.
    (source / "b.mkv").write_bytes(original)

    def log(text, **_):
        if str(text).startswith("File 2/2"):
            clip(source / "b.mkv", source="smptebars")

    with pytest.raises(ValueError, match="Changed since the job was created.*b.mkv"):
        run_job(config, True, accept_uncertain_suitability=True, log=log)
    records = json.loads((output / "archive-manifest.json").read_text(encoding="utf-8"))["records"]
    assert [Path(record["source"]).name for record in records] == ["a.mkv"]


@ffmpeg
def test_job_without_identities_keeps_working(tmp_path):
    source, output = tmp_path / "project", tmp_path / "out"
    clip(source / "a.mkv")
    job = pick(source, output, "a.mkv=smaller")
    del job["source_identities"]
    clip(source / "a.mkv", source="smptebars")
    config = tmp_path / "job.json"
    save(config, job)
    run_job(config, True, accept_uncertain_suitability=True)
    with pytest.raises(ValueError, match="acceptance"):
        cleanup(output, True, True)


def test_changed_file_is_refused_when_the_job_is_created(tmp_path):
    (tmp_path / "a.mkv").write_bytes(b"new")
    with pytest.raises(ValueError, match="Changed since the preview.*a.mkv"):
        selected_job(
            *(tmp_path, tmp_path / "out", preset(), ["a.mkv"], {}), identities={"a.mkv": "old"}
        )


def command(monkeypatch, capsys, *args):
    monkeypatch.setattr(sys, "argv", ["archivebench", *args])
    cli.main()
    return capsys.readouterr().out


@ffmpeg
def test_printed_command_refuses_a_folder_that_changed(tmp_path, monkeypatch, capsys):
    source, path = tmp_path / "project", tmp_path / "p.json"
    clip(source / "a.mkv")
    save(path, preset(measured=False, encoder="libx264", quality=30))
    flags = ["--preset", str(path), "--group", "unknown=smaller"]
    shown = json.loads(command(monkeypatch, capsys, "--json", "contents", str(source), *flags))
    [_, step] = shown["next_commands"]
    assert step["needs"] == ["JOB.json", "ARCHIVE"]
    assert f"--preview-id={shown['selection_id']}" in step["run"]
    create = ["--json", "job", "create", str(tmp_path / "job.json"), "--source", str(source)]
    create += ["--output", str(tmp_path / "out"), *flags, "--preview-id", shown["selection_id"]]
    shutil.copy(source / "a.mkv", source / "new.mkv")
    with pytest.raises(SystemExit):
        command(monkeypatch, capsys, *create)
    assert "changed since the preview" in capsys.readouterr().err
    assert not (tmp_path / "job.json").exists()
    (source / "new.mkv").unlink()
    command(monkeypatch, capsys, *create)
    job = json.loads((tmp_path / "job.json").read_text(encoding="utf-8"))
    assert job["selected_files"] == ["a.mkv"]


NAMES = ["-take.mov", "it's $HOME & co.mov", "‘curly’ `tick`.mov", "a,b;(c) {d} @e #f %g.mov"]


@pytest.mark.parametrize(
    "shell", ["pwsh", "powershell"] if os.name == "nt" else ["sh"], ids=lambda shell: shell
)
def test_printed_command_survives_the_users_shell(tmp_path, shell):
    if not shutil.which(shell):
        pytest.skip(f"{shell} is not installed")
    words = [f"--pick={name}=smaller" for name in NAMES] + ["--preset=C:/My Files/p.v2.json"]
    words += ["--device=TV", "--fewer-pixels=720p", "a.b"]
    echo = tmp_path / "echo.py"
    echo.write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    line = cli.shell_join([sys.executable, str(echo), *words])
    if os.name == "nt":
        script = tmp_path / "pasted.ps1"
        # Windows PowerShell reads a script as UTF-8 only with a byte order mark.
        script.write_text(f"& {line}\n", encoding="utf-8-sig")
        run_shell = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    else:
        run_shell = [shell, "-c", line]
    done = subprocess.run(run_shell, capture_output=True, text=True, check=True, timeout=60)
    received = json.loads(done.stdout)
    assert received == words
    parsed = cli.build_parser().parse_args(["contents", "PROJECT", *received[:-1]])
    assert parsed.pick == [f"{name}=smaller" for name in NAMES]


def test_job_command_can_be_parsed_again(monkeypatch):
    monkeypatch.setattr(cli, "shell_join", shlex.join)
    args = cli.build_parser().parse_args(
        ["contents", "project", "--pick=-take.mov=smaller", "--drop-audio-track=3"]
    )
    words = shlex.split(cli.job_command(args, "abc"))
    again = cli.build_parser().parse_args(words[1:])
    assert again.pick == ["-take.mov=smaller"] and again.drop_audio_track == [3]
    assert again.preview_id == "abc" and str(again.config) == "JOB.json"


@pytest.mark.parametrize(
    "chosen, flag",
    [
        ({"prefer": "fewer-pixels"}, "--fewer-pixels"),
        ({"group_choices": ["unknown=fewer-pixels"]}, "--fewer-pixels"),
        ({"file_choices": ["a.mkv=smaller"]}, "--preset"),
    ],
)
def test_choice_without_its_preset_is_refused_by_the_preview(tmp_path, chosen, flag):
    (tmp_path / "a.mkv").write_bytes(b"a")
    presets = {} if flag == "--preset" else option_presets(preset(), None)
    with pytest.raises(ValueError, match=f"Add {flag}"):
        preview_contents(tmp_path, presets=presets, **chosen)


@ffmpeg
def test_playback_result_covers_only_the_tested_size(tmp_path):
    clip(tmp_path / "a.mkv")
    presets = option_presets(preset(measured=False, encoder="libx264", quality=30), "720p")
    report = preview_contents(
        tmp_path,
        presets=presets,
        group_choices=["unknown=smaller"],
        device="TV",
        playback_checks=["h264/yuv420p/mkv/1280x720=fails"],
        playback_evidence="Black",
    )
    [same], [fewer] = (report["options"][name]["playback"] for name in ("smaller", "fewer-pixels"))
    assert (same["format"], same["result"]) == ("h264/yuv420p/mkv/1920x1080", "unknown")
    assert same["other_sizes"] == "same format fails at 1280x720; this size not checked"
    assert (fewer["result"], fewer["other_sizes"]) == ("fails", None)
    assert report["storage"]["copied_files"] == 1
    assert "h264/yuv420p/mkv/1280x720" in report["options"]["fewer-pixels"]["excluded_because"]
    assert "this size not checked" in contents_text(report)
    with pytest.raises(ValueError, match="WIDTHxHEIGHT"):
        preview_contents(
            tmp_path, device="TV", playback_checks=["h264/yuv420p/mkv=fails"], playback_evidence="x"
        )


def test_kept_facts_say_when_file_details_are_not_checked():
    current = kept_facts(preset()["settings"])["metadata"]
    old = kept_facts({**preset()["settings"], "version": 1})["metadata"]
    assert current.endswith("copied and checked")
    assert old.endswith("copied, but settings of version 1 do not check them")


@ffmpeg
def test_lost_facts_name_what_a_preset_removes_or_converts():
    assert lost_facts(preset()["settings"]) == []
    changed = {"pixel_format": "yuv420p10le", "timecode_mode": "drop", "audio_mode": "aac"}
    assert lost_facts(preset(**changed)["settings"]) == ["audio", "color", "timecode"]


@pytest.mark.parametrize("changed", ["--preset", "--fewer-pixels", "policy"])
def test_printed_command_refuses_other_settings(tmp_path, monkeypatch, capsys, changed):
    source = tmp_path / "project"
    clip(source / "a.mkv")
    clip(source / "b.mkv")
    files = {"--preset": tmp_path / "same.json", "--fewer-pixels": tmp_path / "fewer.json"}
    video = {"measured": False, "encoder": "libx264"}
    save(files["--preset"], preset(**video, quality=30))
    save(files["--fewer-pixels"], preset(**video, quality=30, resolution="1080p"))
    flags = [word for flag, path in files.items() for word in (flag, str(path))]
    flags += ["--pick=a.mkv=smaller", "--pick=b.mkv=fewer-pixels"]
    shown = json.loads(command(monkeypatch, capsys, "--json", "contents", str(source), *flags))
    create = ["--json", "job", "create", str(tmp_path / "job.json"), "--source", str(source)]
    create += ["--output", str(tmp_path / "out"), *flags, "--preview-id", shown["selection_id"]]
    if changed == "--preset":
        save(files[changed], preset(**video, quality=20))
    elif changed == "--fewer-pixels":
        save(files[changed], preset(**video, quality=30, resolution="720p"))
    else:
        create += ["--audio", "none"]
    with pytest.raises(SystemExit):
        command(monkeypatch, capsys, *create)
    assert "or their settings changed since the preview" in capsys.readouterr().err
    assert not (tmp_path / "job.json").exists()


def test_other_resolution_exception_needs_the_exact_name(tmp_path, monkeypatch):
    source = tmp_path / "project"
    source.mkdir()
    (source / "take.mkv").write_bytes(b"x")
    monkeypatch.setattr(jobs, "probe", lambda *_: {})
    fewer, stronger = preset(resolution="720p"), preset(quality=20)

    def inspect(action, document):
        exception = {"path": "Take.mkv", "action": action, "preset": document}
        job = create_job(source, tmp_path / "out", preset(), [exception])
        return inspect_job(job, hardware={}, alternatives=[])["files"][0]["exception"]

    with pytest.raises(ValueError, match="'Take.mkv'.*'take.mkv'"):
        inspect("other-resolution", fewer)
    # The older actions keep their rule; #102 owns the general letter-case question.
    monkeypatch.setattr(jobs, "stream_gaps", lambda *_: ["not tested here"])
    monkeypatch.setattr("archivebench.acceptance.preservation_gaps", lambda *_: ["not tested"])
    assert inspect("stronger-setting", stronger) == "stronger-setting"
    assert inspect("keep-original", None) == "keep-original"


@pytest.mark.skipif(os.name != "nt", reason="PowerShell 5.1 limit")
def test_double_quote_is_refused_before_a_command_is_printed(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit):
        command(monkeypatch, capsys, "contents", str(tmp_path), "--device", 'My 55" TV')
    assert "double quote" in capsys.readouterr().err
