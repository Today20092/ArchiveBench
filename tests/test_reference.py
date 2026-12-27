import json

import pytest

from archivebench.core import inspect_source, reference_sha, run, sample_reference


@pytest.mark.parametrize(
    "pix_fmt,declared_range",
    [("yuv420p", None), ("yuv420p10le", "tv"), ("yuv422p10le", "pc")],
)
def test_container_color_declaration_survives_without_changing_reference_pixels(
    tmp_path, monkeypatch, pix_fmt, declared_range
):
    from archivebench.core import encode_args, primary, probe, validate_output

    source = tmp_path / "untagged.mkv"
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i"]
        + [f"testsrc2=size=160x120:rate=10,format={pix_fmt}", "-t", "1"]
        + ["-c:v", "ffv1", str(source)]
    )
    video = inspect_source(source, 0, 1, "ffprobe")
    # Model a container that declares Rec.709 when the decoded frames carry no tags.
    tags = dict(color_primaries="bt709", color_space="bt709", color_transfer="bt709")
    if declared_range:
        tags["color_range"] = declared_range
    video.update(tags)

    def pixels(path):
        return run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "hash", "-"])

    def check_frame_tags(path):
        # Container and bitstream declarations can disagree. Check the frames a
        # decoder actually hands to the scorer as well as the stream summary.
        fields = "frame=" + ",".join(tags)
        frames = json.loads(
            run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_frames"]
                + ["-show_entries", fields, "-of", "json", str(path)]
            )
        )["frames"]
        assert len(frames) == 10
        for frame in frames:
            assert {key: frame.get(key) for key in tags} == tags

    original = pixels(source)
    for codec in ("h264", "ffv1"):
        if codec == "ffv1":
            monkeypatch.setattr("archivebench.scoring.x264_lossless_pix_fmts", lambda _: set())
        directory = tmp_path / codec
        reference = sample_reference(directory, source, 0, video, "ffmpeg", 60)
        stored = primary(probe(reference))
        assert stored["codec_name"] == codec and stored["pix_fmt"] == pix_fmt
        assert {key: stored.get(key) for key in tags} == tags
        check_frame_tags(reference)
        assert original == pixels(reference)
        assert sample_reference(directory, source, 0, video, "ffmpeg", 60) == reference
    for encoder in ("libx264", "libx265"):
        output = tmp_path / f"{encoder}.mkv"
        run(encode_args("ffmpeg", source, 0, 10, output, encoder, 24, video["pix_fmt"], video))
        validate_output(output, video, encoder, video["pix_fmt"], "ffprobe")
        check_frame_tags(output)
        with pytest.raises(ValueError, match="color_transfer"):
            validate_output(
                output,
                {**video, "color_transfer": "smpte170m"},
                encoder,
                video["pix_fmt"],
                "ffprobe",
            )


@pytest.mark.parametrize("old_policy", [None, "native-samples-v2"])
def test_rec709_legacy_reference_is_readable_but_cannot_seed_new_scores(tmp_path, old_policy):
    from archivebench import core

    directory = tmp_path / "sample"
    directory.mkdir()
    clip = directory / "reference.mkv"
    clip.write_bytes(b"intact")
    sha = core.digest(clip)
    marker = {"sha256": sha}
    if old_policy:
        marker["rec709_policy"] = old_policy
    core.save(clip.with_suffix(".json"), marker)
    video = dict(color_primaries="bt709", color_space="bt709", color_transfer="bt709")
    assert reference_sha(clip) == sha
    with pytest.raises(ValueError, match="new output folder"):
        sample_reference(directory, tmp_path / "source", 0, video, "ffmpeg", 5)
    video.pop("color_transfer")
    assert sample_reference(directory, tmp_path / "source", 0, video, "ffmpeg", 5) == clip


def test_sample_reference_is_made_once_and_rejected_after_tampering(tmp_path):
    source = tmp_path / "source.mkv"
    run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i"]
        + ["testsrc2=size=64x36:rate=10", "-t", "1", "-c:v", "ffv1", str(source)]
    )
    video = inspect_source(source, 0, 0.5, "ffprobe")
    directory = tmp_path / "sample-1"
    reference = sample_reference(directory, source, 0, video, "ffmpeg", 60)
    sha = reference_sha(reference)
    assert sha and not (directory / "reference.partial.mkv").exists()
    made = reference.stat().st_mtime_ns
    assert sample_reference(directory, source, 0, video, "ffmpeg", 60).stat().st_mtime_ns == made
    reference.write_bytes(reference.read_bytes() + b"x")
    assert reference_sha(reference) is None
    with pytest.raises(ValueError, match="Cached reference"):
        sample_reference(directory, source, 0, video, "ffmpeg", 60)


def test_reference_rejects_damage_to_marker_or_a_change_during_verification(tmp_path, monkeypatch):
    from archivebench import core

    clip = tmp_path / "reference.mkv"
    clip.write_bytes(b"intact")
    marker = clip.with_suffix(".json")
    for text in ("invalid", "{}", "null"):
        marker.write_text(text)
        assert reference_sha(clip) is None
    original = core.digest(clip)
    core.save(marker, {"sha256": original})

    def change_during_read(path):
        path.write_bytes(b"changed")
        return original

    monkeypatch.setattr(core, "digest", change_during_read)
    assert reference_sha(clip) is None


def test_replacement_during_initial_hash_cannot_be_verified_on_resume(tmp_path, monkeypatch):
    from archivebench import core

    directory = tmp_path / "sample"
    clip = directory / "reference.mkv"
    video = dict(width=16, height=16, frames=5, pix_fmt="yuv420p", index=0)
    args = (directory, tmp_path / "source", 0, video, "ffmpeg", 5)
    digest = core.digest

    def prepare(*_):
        (directory / "reference.partial.mkv").write_bytes(b"expected")

    def replace_before_read(path):
        path.write_bytes(b"unexpected replacement")
        return digest(path)

    monkeypatch.setattr("archivebench.scoring.x264_lossless_pix_fmts", lambda _: set())
    monkeypatch.setattr(core, "run", prepare)
    monkeypatch.setattr(core, "digest", replace_before_read)
    with pytest.raises(ValueError, match="changed during preparation"):
        sample_reference(*args)
    monkeypatch.setattr(core, "digest", digest)
    assert reference_sha(clip) is None
    with pytest.raises(ValueError, match="Cached reference"):
        sample_reference(*args)


def test_machine_records_inventory_facts(monkeypatch):
    from archivebench import core

    monkeypatch.setattr(core, "run", lambda args, timeout=120: "cuda\n")
    hardware = {
        "platform": "Windows",
        "cpu": "x86",
        "logical_cpus": 8,
        "devices": [{"name": "RTX"}, {"name": "RTX"}],
    }
    facts = core.machine(hardware)
    assert facts["gpu_names"] == ["RTX"] and facts["logical_cpus"] == 8
    assert facts["hardware_identity"] == core.fingerprint(hardware)
    assert "hardware_accelerators" not in facts
    assert core.machine(hardware, "ffmpeg")["hardware_accelerators"] == "cuda"


def test_locked_refuses_a_second_writer_and_releases_on_error(tmp_path):
    from archivebench.core import locked

    with pytest.raises(RuntimeError):
        with locked(tmp_path):
            with pytest.raises(FileExistsError):
                with locked(tmp_path):
                    pass
            raise RuntimeError("stop")
    assert not (tmp_path / ".lock").exists()


def test_manifest_owned_is_the_single_ownership_rule(tmp_path):
    from pathlib import Path

    from archivebench.archive import manifest_owned

    src, out = Path("C:/src"), Path("D:/out")
    settings = {"encoder": "libx265", "quality": 24}
    manifest = {
        "version": 1,
        "source_root": str(src),
        "output_root": str(out),
        "settings": settings,
    }
    assert manifest_owned(manifest, src, out, {"quality": 24, "encoder": "libx265"}, None)
    assert not manifest_owned({**manifest, "version": 2}, src, out, settings, None)
    assert not manifest_owned(manifest, src, Path("E:/out"), settings, None)
    assert not manifest_owned(manifest, src, out, settings, {"id": "job"})


def test_cli_json_failure_names_reason_and_next_commands(tmp_path, monkeypatch, capsys):
    import json
    import sys

    from archivebench import cli

    config = tmp_path / "missing-job.json"
    argv = ["archivebench", "--json", "job", "run", str(config), "--execute"]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 1
    value = json.loads(capsys.readouterr().err)
    assert value["reason"] == "file_error" and value["message"]
    # Retrying cannot fix a missing job: the hint names `job create` and `next` is omitted.
    assert "job create" in value["hint"] and "next" not in value
    assert value["next_commands"][0]["ready"] is False


def test_cli_failure_reasons_cover_lock_and_tool_errors():
    import subprocess

    from archivebench.cli import failure

    locked = FileExistsError(17, "exists", "D:/out/.lock")
    assert failure(locked, ["archive", "--execute"])["reason"] == "folder_locked"
    assert (
        failure(RuntimeError("ffmpeg failed"), ["benchmark", "c.json"])["reason"] == "tool_failed"
    )
    assert failure(subprocess.TimeoutExpired("x", 1), ["status", "o"])["reason"] == "timeout"
    assert "next" not in failure(ValueError("bad"), ["plan", "c.json"])
    resumed = failure(RuntimeError("ffmpeg failed"), ["job", "run", "j.json", "--execute"])
    assert resumed["next"] == [
        "archivebench job run j.json",
        "archivebench job run j.json --execute",
    ]
    exists = failure(FileExistsError(17, "Job file exists", "j.json"), ["job", "create", "j.json"])
    assert exists["next"] == ["archivebench --json job inspect j.json"]
