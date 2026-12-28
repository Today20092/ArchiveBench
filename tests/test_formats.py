import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from archivebench.archive import (
    archive,
    cleanup,
    verify_archive,
    verify_retention,
    validate_settings,
)
from archivebench.core import benchmark, digest, primary, probe, run, save
from archivebench.encoders import options
from archivebench.formats import output_video, retention, scale_filter, validate_formats


def test_output_choices_and_validation():
    video = {"width": 3840, "height": 2160, "pix_fmt": "yuv422p10le"}
    assert output_video(video, {"pixel_format": "source"}) == video
    scaled = output_video(video, {"pixel_format": "yuv420p", "resolution": "1080p"})
    assert scaled == {"width": 1920, "height": 1080, "pix_fmt": "yuv420p"}
    assert scale_filter(video, scaled) == "scale=1920:1080:flags=lanczos"
    portrait = output_video(
        {**video, "width": 2160, "height": 3840}, {"pixel_format": "source", "resolution": "720p"}
    )
    assert (portrait["width"], portrait["height"]) == (720, 1280)
    small = {**video, "width": 640, "height": 360}
    assert output_video(small, {"pixel_format": "source", "resolution": "1080p"}) == small
    with pytest.raises(ValueError, match="unsupported"):
        output_video({**video, "pix_fmt": "gbrp"}, {"pixel_format": "source"})
    args = options("hevc_vaapi", 25, "yuv420p10le", scale_filter(video, scaled))
    assert args.count("-vf") == 1 and "scale=1920:1080:flags=lanczos,format=p010le,hwupload" in args
    for key, value in [
        ("resolution", "1080"),
        ("audio_mode", "bad"),
        ("drop_audio_tracks", [0]),
        ("drop_audio_tracks", [1, 1]),
        ("drop_audio_tracks", [True]),
        ("audio_kbps_per_channel", 0),
        ("subtitles", "ignore"),
    ]:
        with pytest.raises(ValueError):
            validate_formats({"pixel_format": "source", key: value})
    assert retention({})["drop_audio_tracks"] == []
    assert retention({"type": "archive-settings", "version": 1})["drop_audio_tracks"] == [3, 4]


def test_metadata_and_attachment_loss_blocks_verification():
    import copy

    original: dict[str, Any] = {
        "streams": [{"codec_type": "video"}],
        "format": {"tags": {"title": "Keep me"}},
        "chapters": [{"start_time": "0", "end_time": "1", "tags": {"title": "Intro"}}],
    }
    encoded = copy.deepcopy(original)
    encoded["format"]["tags"] = {}
    with pytest.raises(ValueError, match="metadata"):
        verify_retention(original, encoded, Path("source"), Path("output"), retention({}), "ffmpeg")
    encoded = copy.deepcopy(original)
    encoded["chapters"][0]["end_time"] = "0.5"
    with pytest.raises(ValueError, match="chapter timing"):
        verify_retention(original, encoded, Path("source"), Path("output"), retention({}), "ffmpeg")
    original["streams"].append({"codec_type": "attachment", "extradata_hash": "SHA256:original"})
    encoded = copy.deepcopy(original)
    encoded["streams"][-1]["extradata_hash"] = "SHA256:changed"
    with pytest.raises(ValueError, match="attachment content"):
        verify_retention(original, encoded, Path("source"), Path("output"), retention({}), "ffmpeg")


def test_mov_omitted_und_language_and_per_stream_timecode_pass():
    original: dict[str, Any] = {
        "streams": [
            {"codec_type": "video", "tags": {"language": "und", "timecode": "15:32:19;28"}}
        ],
        "format": {"tags": {}},
    }
    encoded: dict[str, Any] = {
        "streams": [{"codec_type": "video", "tags": {}}],
        "format": {"tags": {}},
    }
    mov = {"container": "mov", "timecode_mode": "preserve"}
    verify_retention(original, encoded, Path("s"), Path("o"), retention({}), "ffmpeg", mov)
    original["format"]["tags"] = {"creation_time": "2026-12-04T19:37:48Z", "vendor.xml": "<x/>"}
    encoded["format"]["tags"] = {"creation_time": "2026-12-04T19:37:48Z;2026-12-04T19:37:48Z"}
    with pytest.raises(ValueError, match="vendor.xml"):
        verify_retention(original, encoded, Path("s"), Path("o"), retention({}), "ffmpeg", mov)
    encoded["format"]["tags"]["vendor.xml"] = "<x/>"
    verify_retention(original, encoded, Path("s"), Path("o"), retention({}), "ffmpeg", mov)
    encoded["streams"][0]["tags"] = {"language": "eng"}
    with pytest.raises(ValueError, match="language"):
        verify_retention(original, encoded, Path("s"), Path("o"), retention({}), "ffmpeg", mov)


def test_wizard_saves_retention_and_video_choices(tmp_path, monkeypatch, capsys):
    import archivebench.cli as cli

    monkeypatch.setattr(
        cli, "availability", lambda _: {"checks": [], "verified_encoders": ["libx265"]}
    )

    source = tmp_path / "source.mov"
    source.touch()
    monkeypatch.setattr(
        cli,
        "probe",
        lambda _: {
            "format": {"duration": "30"},
            "streams": [
                {"codec_type": "video", "width": 3840, "height": 2160, "pix_fmt": "yuv422p10le"}
            ],
        },
    )
    answers = iter(
        [
            str(source),
            "1",
            "",
            "",
            "libx265,hevc_nvenc",
            "2",
            "80,90,95,97",
            "yuv420p10le",
            "1080p",
            "aac",
            "3,4",
            "128",
            "copy",
            "drop",
            "copy",
            "2",
            "0",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    config_path = tmp_path / "config.json"
    cli.wizard(config_path)
    config = json.loads(config_path.read_text(encoding="utf-8"))
    assert config["encode_repeats"] == 2
    assert config["target_vmafs"] == [80, 90, 95, 97]
    assert config["target_vmaf"] == 97
    assert config["pixel_format"] == "yuv420p10le" and config["resolution"] == "1080p"
    assert retention(config) == {
        "audio_mode": "aac",
        "drop_audio_tracks": [3, 4],
        "audio_kbps_per_channel": 128,
        "subtitles": "copy",
        "attachments": "drop",
        "metadata": "copy",
    }
    output = capsys.readouterr().out
    assert "3840x2160 yuv422p10le -> 1920x1080 yuv420p10le" in output
    assert "Measured encodes per setting: 2" in output


def test_wizard_defaults_to_only_match_source(tmp_path, monkeypatch, capsys):
    import archivebench.cli as cli

    monkeypatch.setattr(
        cli, "availability", lambda _: {"checks": [], "verified_encoders": ["libx265"]}
    )

    source = tmp_path / "source.mov"
    source.touch()
    monkeypatch.setattr(
        cli,
        "probe",
        lambda _: {
            "format": {"duration": "30"},
            "streams": [
                {"codec_type": "video", "width": 3840, "height": 2160, "pix_fmt": "yuv422p10le"}
            ],
        },
    )
    answers = iter([str(source), "1", "", "", "", "", "", "", "", "", "", "", "", "", "0"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    settings = tmp_path / "settings.json"
    cli.wizard(settings)
    config = json.loads(settings.read_text())
    assert config["encode_repeats"] == 1
    assert config["comparison"] == "initial"
    assert config["encoders"] == ["libx265"]
    assert config["variants"] == [
        {
            "id": "match-source",
            "label": "Match source",
            "pixel_format": "source",
            "resolution": "original",
        }
    ]
    assert "upper bound" in capsys.readouterr().out


@pytest.fixture
def media_source(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg integration test")
    root = tmp_path / "sources"
    root.mkdir()
    subtitle = tmp_path / "captions.srt"
    subtitle.write_text(
        "1\n00:00:00,000 --> 00:00:01,800\nRetain this caption.\n", encoding="utf-8"
    )
    attachment = tmp_path / "notes.txt"
    attachment.write_text("Retain this attachment.", encoding="utf-8")
    metadata = tmp_path / "chapters.txt"
    metadata.write_text(
        ";FFMETADATA1\ntitle=Archive test\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1800\ntitle=Opening\n",
        encoding="utf-8",
    )
    source = root / "source.mkv"
    run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1440x810:rate=12",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-i",
            str(subtitle),
            "-f",
            "ffmetadata",
            "-i",
            str(metadata),
            "-t",
            "2",
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-map",
            "1:a",
            "-map",
            "1:a",
            "-map",
            "1:a",
            "-map",
            "2:s",
            "-map_metadata",
            "3",
            "-map_chapters",
            "3",
            "-metadata:s:a:0",
            "language=eng",
            "-metadata:s:a:1",
            "title=Second microphone",
            "-c:v",
            "ffv1",
            "-pix_fmt",
            "yuv422p10le",
            "-c:a",
            "pcm_s16le",
            "-c:s",
            "srt",
            "-attach",
            str(attachment),
            "-metadata:s:t:0",
            "mimetype=text/plain",
            str(source),
        ]
    )
    return root, source


def test_scaled_benchmark_against_original(media_source, tmp_path):
    _, source = media_source
    config = {
        "version": 1,
        "profile": "compact",
        "mode": "quick",
        "pixel_format": "source",
        "resolution": "720p",
        "target_vmaf": 90,
        "budget_minutes": 3,
        "samples": [{"path": str(source), "start": 0, "seconds": 1}],
        "encoders": ["libx264"],
    }
    settings = tmp_path / "config.json"
    save(settings, config)
    result = benchmark(settings, tmp_path / "bench")
    assert result["trials"], result["skipped"]
    trial = result["trials"][0]
    assert (trial["width"], trial["height"], trial["pixel_format"]) == (1280, 720, "yuv422p10le")
    reference = primary(probe(tmp_path / "bench/sample-1/reference.mkv"))
    assert (reference["width"], reference["height"]) == (1440, 810)
    assert 0 < trial["vmaf"] < 100 and trial["ssim"] < 1
    assert len(benchmark(settings, tmp_path / "bench")["trials"]) == len(result["trials"])
    config["resolution"] = "original"
    save(settings, config)
    with pytest.raises(ValueError, match="changed"):
        benchmark(settings, tmp_path / "bench")


def test_named_variants_preserve_mixed_sources_and_separate_resume(media_source, tmp_path):
    _, source = media_source
    small = tmp_path / "small.mkv"
    run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=12",
            "-t",
            "1",
            "-c:v",
            "ffv1",
            str(small),
        ]
    )
    config = {
        "version": 1,
        "profile": "compact",
        "mode": "quick",
        "target_vmaf": 1,
        "tolerance": 5,
        "budget_minutes": 3,
        "encoders": ["libx264"],
        "variants": [
            {
                "id": "match-source",
                "label": "Match source",
                "pixel_format": "source",
                "resolution": "original",
            },
            {"id": "small", "label": "Small", "pixel_format": "yuv420p", "resolution": "720p"},
        ],
        "samples": [{"path": str(path), "start": 0, "seconds": 1} for path in (source, small)],
    }
    settings = tmp_path / "variants.json"
    save(settings, config)
    result = benchmark(settings, tmp_path / "variants")
    from archivebench.report import write_report

    report = write_report(result, tmp_path / "variants")
    assert "Match source" in report.read_text(encoding="utf-8")
    measured = {(row["variant"], row["sample"]): row for row in result["trials"]}
    assert len(measured) == 4, result["skipped"]
    assert len(result["samples"]) == 2
    assert [
        (measured[key]["width"], measured[key]["height"], measured[key]["pixel_format"])
        for key in [
            ("match-source", "sample-1"),
            ("match-source", "sample-2"),
            ("small", "sample-1"),
            ("small", "sample-2"),
        ]
    ] == [
        (1440, 810, "yuv422p10le"),
        (320, 180, "yuv420p"),
        (1280, 720, "yuv420p"),
        (320, 180, "yuv420p"),
    ]
    assert len({row["output"] for row in result["trials"]}) == len(result["trials"])
    resumed = benchmark(settings, tmp_path / "variants")
    assert [(row["id"], row["sha256"]) for row in resumed["trials"]] == [
        (row["id"], row["sha256"]) for row in result["trials"]
    ]


def test_unsupported_source_variant_does_not_silently_convert(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg integration test")
    source = tmp_path / "rgb.mkv"
    run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x180:rate=12",
            "-t",
            "1",
            "-c:v",
            "ffv1",
            "-pix_fmt",
            "gbrp",
            str(source),
        ]
    )
    config = {
        "version": 1,
        "profile": "compact",
        "mode": "quick",
        "budget_minutes": 1,
        "target_vmaf": 93,
        "encoders": ["libx264"],
        "samples": [{"path": str(source), "start": 0, "seconds": 1}],
        "variants": [
            {
                "id": "match-source",
                "label": "Match source",
                "pixel_format": "source",
                "resolution": "original",
            }
        ],
    }
    settings = tmp_path / "config.json"
    save(settings, config)
    result = benchmark(settings, tmp_path / "bench")
    assert not result["trials"]
    failure = next(row for row in result["skipped"] if row.get("sample") == "sample-1")
    assert failure["variant"] == "match-source"
    assert "unsupported" in failure["reason"]


@pytest.mark.parametrize("mode", ["copy", "aac", "none"])
def test_archive_retention_and_cleanup_checks(media_source, tmp_path, mode):
    root, source = media_source
    original_hash = digest(source)
    settings = {
        "version": 2,
        "type": "archive-settings",
        "encoder": "libx264",
        "quality": 23,
        "pixel_format": "source" if mode == "copy" else "yuv420p",
        "resolution": "720p",
        "audio_mode": mode,
        "drop_audio_tracks": [2] if mode == "aac" else [],
        "audio_kbps_per_channel": 128,
        "subtitles": "drop" if mode == "none" else "copy",
        "attachments": "drop" if mode == "none" else "copy",
        "metadata": "drop" if mode == "none" else "copy",
    }
    validate_settings(settings)
    settings_path = tmp_path / "settings.json"
    save(settings_path, settings)
    out = tmp_path / "archive"
    archive(root, out, settings_path, False)
    assert not out.exists()
    archive(root, out, settings_path, True)
    manifest = json.loads((out / "archive-manifest.json").read_text())
    assert manifest["records"][0]["status"] == "verified"
    encoded_path = Path(manifest["records"][0]["output"])
    encoded = probe(encoded_path)
    assert (primary(encoded)["width"], primary(encoded)["height"]) == (1280, 720)
    audio = [s for s in encoded["streams"] if s["codec_type"] == "audio"]
    assert len(audio) == {"copy": 4, "aac": 3, "none": 0}[mode]
    if mode == "copy":
        assert all(s["codec_name"] == "pcm_s16le" for s in audio)
    if mode == "aac":
        assert all(s["codec_name"] == "aac" for s in audio)
    if mode == "none":
        assert not encoded.get("chapters")
        assert not any(s["codec_type"] in ("subtitle", "attachment") for s in encoded["streams"])
        assert "title" not in encoded["format"].get("tags", {})
    else:
        assert len(encoded["chapters"]) == 1
        with pytest.raises(ValueError, match="selection"):
            verify_archive(
                encoded_path, source, {**settings, "audio_mode": "none"}, "ffmpeg", "ffprobe"
            )
    cleanup(out, False, False)
    assert digest(source) == original_hash
    # Exercise the complete deletion guard only on this synthetic fixture.
    cleanup(out, True, True)
    assert not source.exists() and encoded_path.exists()


def test_preflight_probe_runs_the_archive_command_cut_short():
    from archivebench.archive import encode_command
    from archivebench.core import encode_args

    video: dict[str, Any] = {"index": 0, "codec_type": "video", "width": 320, "height": 180}
    video |= {"pix_fmt": "yuv420p", "fps": "30/1", "disposition": {"default": 1}}
    video.update(color_primaries="bt709", color_transfer="bt709", color_space="bt709")
    audio = {"index": 1, "codec_type": "audio", "channels": 2, "disposition": {}}
    info = {"streams": [video, audio], "format": {"tags": {}}}
    settings = {"version": 2, "encoder": "libx265", "quality": 24, "container": "mov"}
    settings["pixel_format"] = "yuv420p10le"
    full = encode_command("ffmpeg", Path("in.mov"), info, video, settings, Path("out.mov"))
    limit = ("-frames:v", "1")
    short = encode_command("ffmpeg", Path("in.mov"), info, video, settings, Path("p.mov"), limit)
    at = short.index("-frames:v")
    assert short[:at] == full[:at] and short[at + 2 : -1] == full[at:-1]
    assert full[-1] == "out.mov" and "+use_metadata_tags" in full
    sample = encode_args(
        "ffmpeg", Path("in.mov"), 0, 1, Path("test.mkv"), "hevc_nvenc", 31, "yuv420p10le", video
    )
    for command in (sample, short, full):
        assert "-colorspace" not in command
        assert command[command.index("-bsf:v:0") + 1] == (
            "hevc_metadata=colour_primaries=1:transfer_characteristics=1:matrix_coefficients=1"
        )


@pytest.mark.parametrize("encoder", ["libx264", "libx265", "hevc_vaapi"])
def test_full_range_metadata_does_not_replace_scaling_or_hardware_upload(encoder):
    from archivebench.archive import encode_command
    from archivebench.core import encode_args

    video: dict[str, Any] = dict(
        index=0,
        codec_type="video",
        width=1920,
        height=1080,
        fps="30/1",
        pix_fmt="yuv420p10le",
        color_primaries="bt709",
        color_transfer="bt709",
        color_space="bt709",
        color_range="pc",
    )
    settings = dict(
        version=2, encoder=encoder, quality=24, pixel_format="source", resolution="720p"
    )
    source, output = Path("in.mkv"), Path("out.mkv")
    target = output_video(video, settings)
    sample = encode_args(
        "ffmpeg", source, 0, 10, output, encoder, 24, video["pix_fmt"], video, target
    )
    full = encode_command("ffmpeg", source, {"streams": [video]}, video, settings, output)
    for command in (sample, full):
        assert command.count("-vf") == 1
        filters = command[command.index("-vf") + 1].split(",")
        assert filters[:2] == ["setparams=range=pc", "scale=1280:720:flags=lanczos"]
        if encoder == "hevc_vaapi":
            assert filters[2:] == ["format=p010le", "hwupload"]
        assert "video_full_range_flag=1" in command[command.index("-bsf:v:0") + 1]


@pytest.mark.parametrize("declared", ["tv", "pc", "unknown"])
def test_amd_hevc_labels_frames_because_its_header_breaks_the_metadata_filter(declared):
    from archivebench.archive import encode_command
    from archivebench.core import encode_args

    video: dict[str, Any] = dict(
        index=0,
        codec_type="video",
        width=1920,
        height=1080,
        fps="30/1",
        pix_fmt="yuv420p10le",
        color_primaries="bt709",
        color_transfer="bt709",
        color_space="bt709",
        color_range=declared,
    )
    source, output = Path("in.mkv"), Path("out.mkv")
    settings = dict(version=2, encoder="hevc_amf", quality=24, pixel_format="source")
    sample = encode_args("ffmpeg", source, 0, 10, output, "hevc_amf", 24, video["pix_fmt"], video)
    full = encode_command("ffmpeg", source, {"streams": [video]}, video, settings, output)
    labels = "colorspace=bt709:color_primaries=bt709:color_trc=bt709"
    if declared != "unknown":
        labels = f"range={declared}:{labels}"
    for command in (sample, full):
        assert "-bsf:v:0" not in command
        assert command[command.index("-vf") + 1] == f"setparams={labels}"
        assert "-colorspace" not in command and "-color_range" not in command


def test_no_invented_color_tags():
    from archivebench.core import color_args

    video = dict(
        color_range="pc", color_transfer="bt709", color_primaries="bt709", color_space="bt709"
    )
    assert "-bsf:v:0" not in color_args(video, "av1")
    assert "-bsf:v:0" not in color_args(video)
    for codec in ("hevc", "h264"):
        for declared, flag in (("pc", 1), ("tv", 0), ("unknown", None)):
            args = color_args({**video, "color_range": declared}, codec)
            assert "-color_range" not in args
            bsf = args[args.index("-bsf:v:0") + 1]
            if flag is None:
                assert "video_full_range_flag" not in bsf
            else:
                assert bsf.endswith(f":video_full_range_flag={flag}")
    assert color_args(video, "ffv1") == [
        "-vf",
        "setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=pc",
        "-color_range",
        "pc",
    ]
    unknown = color_args({**video, "color_range": "unknown"}, "ffv1")
    assert "-color_range" not in unknown and "range=" not in unknown[1]
    for field in ("color_transfer", "color_primaries", "color_space"):
        for value in (None, "unknown", "unspecified", "bt470bg"):
            assert "-bsf:v:0" not in color_args({**video, field: value}, "hevc")
            assert "-vf" not in color_args({**video, field: value}, "ffv1")


def test_odd_sizes_and_nvenc_limits_give_actionable_reasons():
    video = {"width": 1081, "height": 1921, "pix_fmt": "yuv420p"}
    with pytest.raises(ValueError, match=r"1081x1921 is odd; yuv420p10le needs an even width"):
        output_video(video, {"pixel_format": "yuv420p10le"})
    # A resolution preset rounds to even sizes, so the same source encodes.
    assert (
        output_video(video, {"pixel_format": "yuv420p10le", "resolution": "1080p"})["width"] % 2
        == 0
    )
    big = {"width": 6144, "height": 3456, "pix_fmt": "yuv420p"}
    assert output_video(big, {"pixel_format": "source", "encoder": "hevc_nvenc"})["width"] == 6144
    with pytest.raises(ValueError, match="exceeds h264_nvenc's 4096px limit"):
        output_video(big, {"pixel_format": "source", "encoder": "h264_nvenc"})
