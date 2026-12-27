"""Suggestions from the evidence index, fed with generated records and one generated clip."""

import json
import shlex
import shutil
import subprocess
from typing import Any

import pytest
from test_evidence import (  # noqa: F401
    private_folder,
    run_record,
    sha,
    trial,
    write_job,
    write_run,
)

from archivebench import cli, evidence, suggest
from archivebench.presets import make_preset
from archivebench.problems import add_report, retract_report

SOURCE = "archivebench-fast-v1:" + "0" * 64
CLIP = {
    "width": 3840,
    "height": 2160,
    "fps": "25",
    "pixel_format": "yuv420p10le",
    "codec": "hevc",
    "bits_per_second": 100_000_000,
    "rec709": False,
    "source": SOURCE,
}
MACHINE = sha("one computer")


@pytest.fixture(autouse=True)
def clip(monkeypatch):
    facts = dict(CLIP)
    monkeypatch.setattr(suggest, "clip_facts", lambda *_: facts)
    monkeypatch.setattr(suggest, "current_identity", lambda *_: (MACHINE, None))
    return facts


def add(tmp_path, name, trials, scope="Client A", **changes):
    footage = changes.pop("footage", name)
    trials = [{"subsample": 1, **row} for row in trials]  # as progressive runs record it
    folder = write_run(tmp_path / name, run_record(trials, footage=footage, **changes))
    return evidence.import_evidence(scope, [folder])["documents"][0]["document"]


def ask(**changes: Any):
    options: dict[str, Any] = {"goal": "smallest", **changes}
    return suggest.suggest("clip.mov", "Client A", **options)


def qualities(value):
    return [row["setting"]["quality"] for row in value["suggestions"]]


def test_no_history_gives_the_normal_first_test(tmp_path):
    for value in (ask(),):
        assert value["suggestions"] == [] and "Nothing" in value["history"]
        assert value["first_test"][:3] == ["archivebench", "bench", "clip.mov"]
    add(tmp_path, "other client", [trial("b", 1.0)], scope="Client B")
    assert ask()["suggestions"] == []


def test_ranks_one_scope_and_counts_copies_once(tmp_path):
    rows = [trial("a", 1.0, quality=24, bytes=2000), trial("b", 2.0, quality=28, bytes=1000)]
    add(tmp_path, "one", rows)
    add(tmp_path, "one deeper", rows, footage="one", build="ffmpeg two")
    add(tmp_path, "two", [trial("c", 3.0, quality=28, bytes=1000, vmaf=94.0)])
    add(tmp_path, "secret", [trial("d", 4.0, quality=40, bytes=10)], scope="Client B")
    value = ask()
    assert qualities(value) == [28, 24]
    first = value["suggestions"][0]
    assert first["independent_projects"] == 2 and first["met_floor_in"] == 2
    assert {row["reference"] for row in first["observations"]} == {"trials/1", "trials/2"}
    assert any("camera" in reason for reason in first["weak_because"])
    assert first["timing_seconds_per_source_second"] is None  # tool build unknown here


def test_leaves_out_what_is_not_eligible(tmp_path):
    add(tmp_path, "failed", [trial("a", 1.0, quality=20)], status="failed")
    add(
        tmp_path,
        "rows",
        [
            trial("b", 1.0, quality=21, stage="validation"),
            trial("c", 1.0, quality=22, subsample=5),
            trial("d", 1.0, quality=23, vmaf=80.0),
        ],
    )
    assert ask()["suggestions"] == []
    assert ask(floor=80)["suggestions"]


def test_corrections_apply_and_newer_or_forgotten_evidence_does_not(tmp_path):
    key = add(tmp_path, "one", [trial("a", 1.0)])
    assert ask(as_of="2000-01-01T00:00:00+00:00")["suggestions"] == []
    evidence.correct("Client A", key, "facts.values.vmaf", 80, "trials/1")
    assert ask()["suggestions"] == []
    [correction] = evidence.inspect_document("Client A", key)["corrections"]
    evidence.retract("Client A", key, correction["id"])
    assert qualities(ask()) == [24]
    add(tmp_path, "one", [trial("a", 1.0)], scope="Client B")
    preview = evidence.forget("Client B", None)
    evidence.forget("Client B", preview["preview_id"])
    assert ask()["suggestions"] == []  # the same evidence, forgotten with another client


def test_states_mismatches_times_this_machine_only_and_own_setting_first(
    tmp_path, clip, monkeypatch
):
    add(tmp_path, "one", [trial("a", 10.0, quality=28)])
    build = evidence.inspect_document(
        "Client A", evidence.list_documents("Client A")["documents"][0]["document"]
    )["observations"][0]["build"]
    monkeypatch.setattr(suggest, "current_identity", lambda *_: (MACHINE, build))
    clip.update(width=1920, height=1080, source=None)
    preset = tmp_path / "mine.json"
    settings: dict[str, object] = {"type": "archive-settings", "version": 2, "quality": 19}
    settings["encoder"] = "libx265"
    settings |= {"pixel_format": "source", "minimum_saving": 0.1, "audio_mode": "copy"}
    preset.write_text(json.dumps(make_preset(settings, "mine", "")), encoding="utf-8")
    own, past = ask(preset=preset)["suggestions"]
    assert own["from"] == "your saved setting" and own["setting"]["quality"] == 19
    assert own["observations"] == []
    assert past["timing_seconds_per_source_second"] == 2.0
    assert any("3840x2160" in text for text in past["mismatches"])
    monkeypatch.setattr(suggest, "current_identity", lambda *_: (sha("another"), build))
    assert ask()["suggestions"][0]["timing_seconds_per_source_second"] is None


def test_command_prints_json_and_changes_nothing(tmp_path, capsys, monkeypatch):
    add(tmp_path, "one", [trial("a", 1.0)])
    before = evidence.index_path().read_bytes()
    command = 'archivebench --json suggest clip.mov --scope "Client A" --goal smallest'
    monkeypatch.setattr("sys.argv", shlex.split(command))
    cli.main()
    assert json.loads(capsys.readouterr().out)["suggestions"]
    assert evidence.index_path().read_bytes() == before


@pytest.mark.skipif(not shutil.which("ffprobe"), reason="needs FFmpeg")
def test_reads_the_facts_of_a_clip(tmp_path, monkeypatch):
    monkeypatch.undo()
    path = tmp_path / "clip.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x64:r=25:d=0.2", path],
        check=True,
    )
    facts = suggest.clip_facts(path, "ffprobe")
    assert (facts["width"], facts["height"], facts["fps"]) == (64, 64, "25")
    assert facts["source"].startswith("archivebench-fast-v1:")


def reported_archive(tmp_path, name, quality=24):
    """An archive job with one report on its first file."""
    folder = write_job(tmp_path / name, ["verified"])
    manifest = json.loads((folder / "archive-manifest.json").read_text())
    manifest["records"][0]["settings"] = {**manifest["settings"], "quality": quality}
    (folder / "archive-manifest.json").write_text(json.dumps(manifest))
    (folder / "C0.mov.mkv").write_bytes(b"encoded")
    add_report(folder, "C0.mov.mkv", time=2, reason="banding", note="PRIVATE note")
    return folder


def test_warns_about_this_clients_reports_without_hiding_or_reordering(tmp_path):
    add(tmp_path, "one", [trial("a", 1.0, quality=24), trial("b", 2.0, quality=30, bytes=2000)])
    before = qualities(ask())
    other = reported_archive(tmp_path, "other client")
    evidence.import_evidence("Client B", [other])
    assert all(row["problem_reports"] == [] for row in ask()["suggestions"])

    folder = reported_archive(tmp_path, "mine", quality=25)
    evidence.import_evidence("Client A", [folder])
    value = ask()
    assert qualities(value) == before
    [warning] = value["suggestions"][0]["problem_reports"]
    assert (warning["match"], warning["reason"]) == ("similar", "banding")
    assert warning["setting"]["quality"] == 25 and "quality was 25" in warning["differs"]
    assert len(warning["reported_on"]) == 10
    assert value["suggestions"][1]["problem_reports"] == []
    assert b"PRIVATE note" not in evidence.index_path().read_bytes()

    retract_report(folder, 1)
    evidence.import_evidence("Client A", [folder])  # the older snapshot stays in the history
    assert ask()["suggestions"][0]["problem_reports"] == []


def test_filters_list_what_they_leave_out_and_why(tmp_path, monkeypatch):
    rows = [trial("a", 1.0, quality=24), trial("b", 1.0, quality=28, pixel_format="yuv420p")]
    add(tmp_path, "one", [*rows, trial("c", 1.0, encoder="hevc_nvenc", quality=30)])
    monkeypatch.setattr(suggest, "inventory", lambda *_: {})

    def probe(_, encoder, quality, target):
        assert target["width"] == 3840
        if encoder == "hevc_nvenc":
            return {"status": "unsupported", "reason": "No capable devices found"}
        return {"status": "verified"}

    monkeypatch.setattr(suggest, "probe_encode", probe)
    value = ask(ten_bit=True, this_computer=True)
    assert qualities(value) == [24]
    reasons = {row["setting"]["quality"]: row["reasons"] for row in value["filtered_out"]}
    assert "not 10-bit" in reasons[28][0] and "No capable devices" in reasons[30][0]
    value = ask(purpose="delivery")
    assert value["suggestions"] == [] and len(value["filtered_out"]) == 3
    assert "unknown" in value["filtered_out"][0]["reasons"][0]
