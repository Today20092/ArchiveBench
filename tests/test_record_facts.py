"""`archived_at`, `camera` and `footage_format` describe a record and decide nothing."""

import copy
import json
import runpy
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from archivebench import archive as archiving
from archivebench.acceptance import inspect_acceptance, record_acceptance
from archivebench.archive import cleanup, source_facts
from archivebench.core import run
from archivebench.jobs import create_job, run_job
from archivebench.recovery import export_inventory, recheck

from test_acceptance import completed_job

READER = Path(__file__).parents[1] / "docs" / "examples" / "read_recovery.py"
FACTS = {"archived_at", "camera", "footage_format"}


def described(tags, container=None):
    video = {"codec_type": "video", "codec_name": "hevc", "width": 3840, "height": 2160}
    video |= {"avg_frame_rate": "24000/1001", "pix_fmt": "yuv422p10le", "tags": tags}
    return source_facts({"streams": [video], "format": {"tags": container or {}}})


def test_camera_is_only_what_the_file_states():
    assert described({}) == {
        "camera": None,
        "footage_format": "hevc 3840x2160 23.976 fps yuv422p10le",
    }
    assert described({}, {"make": "Sony", "model": "ILCE-7M4"})["camera"] == "Sony ILCE-7M4"
    apple = {"com.apple.quicktime.make": "Apple", "com.apple.quicktime.model": "iPhone 15 Pro"}
    assert described({}, apple)["camera"] == "Apple iPhone 15 Pro"
    assert described({"MODEL": "Canon EOS R5", "MAKE": "Canon"})["camera"] == "Canon EOS R5"
    lumix = "<Manufacturer>Panasonic</Manufacturer><ModelName>DC-S5M2X</ModelName>"
    note = {"com.panasonic.Semi-Pro.metadata.xml": lumix}
    assert described({}, note)["camera"] == "Panasonic DC-S5M2X"
    assert described({"model": " "}, {"encoder": "Lavf62"})["camera"] is None


@pytest.mark.parametrize("rate", ["0/0", "N/A", None])
def test_an_unusable_frame_rate_never_fails_a_finished_archive(rate):
    video = {"codec_type": "video", "codec_name": "hevc", "width": 64, "height": 36}
    video |= {"avg_frame_rate": rate, "pix_fmt": "yuv420p"} if rate else {"pix_fmt": "yuv420p"}
    facts = source_facts({"streams": [video], "format": {}})
    assert facts["footage_format"] == "hevc 64x36 unknown fps yuv420p"


ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")


def manifest(output):
    return json.loads((output / "archive-manifest.json").read_text(encoding="utf-8"))


@ffmpeg
def test_new_records_hold_the_facts_without_another_probe(tmp_path, monkeypatch):
    probes = []
    probe = archiving.probe

    def counted(path, *rest):
        probes.append(Path(path).name)
        return probe(path, *rest)

    monkeypatch.setattr(archiving, "probe", counted)
    before = datetime.now(UTC)
    source, output = completed_job(tmp_path)
    [record] = manifest(output)["records"]
    assert before <= datetime.fromisoformat(record["archived_at"]) <= datetime.now(UTC)
    assert record["archived_at"].endswith("+00:00")
    assert record["camera"] is None
    assert record["footage_format"] == "mpeg2video 64x64 10 fps yuv420p"
    assert probes.count("clip.mkv") == 2  # the run itself and its verification, as before


@ffmpeg
def test_a_discarded_result_has_no_archive_date(tmp_path):
    source, output = completed_job(tmp_path)
    settings = json.loads((tmp_path / "preset.json").read_text()) | {"minimum_saving": 0.5}
    job = create_job(source, tmp_path / "again", settings)
    (tmp_path / "job2.json").write_text(json.dumps(job))
    run_job(tmp_path / "job2.json", True, accept_uncertain_suitability=True)
    [record] = manifest(tmp_path / "again")["records"]
    assert record["status"] == "not_worth_encoding"
    assert "archived_at" not in record and record["footage_format"].startswith("mpeg2video")


@ffmpeg
def test_old_and_new_records_are_accepted_alike(tmp_path):
    source, output = completed_job(tmp_path, count=2)
    path = output / "archive-manifest.json"
    new = manifest(output)
    old = copy.deepcopy(new)
    for record in old["records"]:
        assert FACTS <= record.keys()
        for name in FACTS:
            del record[name]
    mixed = copy.deepcopy(new)
    mixed["records"][0] = old["records"][0]
    seen = []
    for number, value in enumerate((old, new, mixed)):
        path.write_text(json.dumps(value), encoding="utf-8")
        run_job(tmp_path / "job.json", True)  # Resumes: everything is finished.
        assert manifest(output)["records"] == value["records"]
        bundle = tmp_path / f"bundle-{number}"
        assert export_inventory(output, bundle, "Day")["ok"] and recheck(bundle, output)["ok"]
        inventory = json.loads((bundle / "inventory.json").read_text(encoding="utf-8"))
        reader = runpy.run_path(str(READER))
        assert reader["load"](bundle)["files"] == inventory["files"]
        accepted = record_acceptance(output, "quality-tradeoff", "accept", "T", note="N")
        assert inspect_acceptance(output)["eligible"]
        preview = cleanup(output, False, False)["preview_id"]
        seen.append((accepted["binding"], preview, inventory["files"]))
    assert seen[0] == seen[1] == seen[2]


@ffmpeg
def test_a_tagged_file_names_its_camera(tmp_path):
    clip = tmp_path / "clip.mov"
    run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=64x64:rate=10", "-t", "1"]
        + ["-c:v", "mpeg2video", "-metadata", "make=Sony", "-metadata", "model=ILCE-7M4"]
        + ["-movflags", "use_metadata_tags", str(clip)]
    )
    assert source_facts(archiving.probe(clip, "ffprobe"))["camera"] == "Sony ILCE-7M4"
