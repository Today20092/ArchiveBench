"""Suggestions from the evidence index, fed with generated records and one generated clip."""

import json
import shlex
import shutil
import subprocess
from typing import Any

import pytest
from test_evidence import private_folder, run_record, sha, trial, write_run  # noqa: F401

from archivebench import cli, evidence, suggest
from archivebench.presets import make_preset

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
