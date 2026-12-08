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
    assert inspected["records"] is None
    assert [row["action"] for row in inspected["plan"]["files"]] == ["encode"]
    accept = "--accept-uncertain-suitability"
    finished = cli_json(monkeypatch, capsys, "job", "run", str(job), "--execute", accept)
    # A tiny clip may save under the 10% minimum; either outcome passed verification.
    [record] = finished["records"]
    assert record["status"] in ("verified", "not_worth_encoding")
    assert (card / "C0001.MOV").exists()


def test_saved_presets_keep_working_after_the_source_label_change():
    document = json.loads(starter_paths()[0].read_text(encoding="utf-8"))
    assert document["encoder_options"][document["encoder_options"].index("-pix_fmt") + 1] == (
        "source"
    )
    legacy = {**document, "encoder_options": encoder_options(document["settings"], "yuv420p")}
    assert resolve_settings(legacy) == resolve_settings(document)
