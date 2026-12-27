"""Synthetic, hash-bound tuning scenes. No personal footage or preferences."""

import json
from pathlib import Path
import platform
import shutil

import pytest

from archivebench import blind, core
from archivebench.blind import BlindComparison


@pytest.fixture
def run(tmp_path, monkeypatch):
    root = tmp_path / "run"
    profile = tmp_path / "private" / "eye-profile.json"
    monkeypatch.setenv("ARCHIVEBENCH_PROFILE_PATH", str(profile))
    core.save(profile, {"personal_vmaf_floor": 91})
    video = {
        "codec_name": "ffv1",
        "width": 160,
        "height": 120,
        "pix_fmt": "yuv420p",
        "fps": "12",
        "frames": 12,
    }
    variant = {"id": "source", "pixel_format": "source", "resolution": "original"}
    result = {
        "identity": "measured",
        "status": "completed",
        "config": {"variants": [variant], "samples": [{}, {}]},
        "samples": [],
        "trials": [],
        "eye_calibration": {"purpose": "keep"},
        "reviews": [{"decision": "rejected"}],
    }
    for i, scores in enumerate([(94.250321, 94.500322, 95.825), (93.1, 96, 99)], 1):
        sid = f"sample-{i}"
        result["samples"].append(
            {"id": sid, "stage": "tuning", "start": i, "seconds": 1, "video": video}
        )
        ref = root / sid / "reference.mkv"
        ref.parent.mkdir(parents=True)
        ref.write_bytes(b"ref")
        core.save(ref.with_suffix(".json"), {"sha256": core.digest(ref)})
        for j, score in enumerate(scores, 1):
            q = 30 - j
            output = root / "source" / sid / f"libx264-balanced-q{q}" / "encoded.mkv"
            output.parent.mkdir(parents=True)
            output.write_bytes(bytes([i]) * j)
            result["trials"].append(
                {
                    "variant": "source",
                    "sample": sid,
                    "stage": "tuning",
                    "output": str(output),
                    "encoder": "libx264",
                    "quality": q,
                    "effort": "balanced",
                    "sha256": core.digest(output),
                    "pixel_format": "yuv420p",
                    "width": 160,
                    "height": 120,
                    "bytes": j,
                    "encode_seconds": 1,
                    "vmaf": score,
                }
            )
    core.save(root / "results.json", result)

    def render(_ffmpeg, clips, video, directory, _timeout):
        assert len(clips) == 2 and all(p.parent.parent.name == "sample-1" for p in clips)
        for name in ("normal", "zoom"):
            (directory / f"{name}.mp4").write_bytes(b"".join(p.read_bytes() for p in clips))
        return {name: {"width": 160, "height": 120} for name in ("normal", "zoom")}

    monkeypatch.setattr(blind, "_render_stops", render)
    monkeypatch.setattr(blind, "_matches_clip", lambda *_: True)
    return root


def request(ui, run, action, purpose="keep", **data):
    return ui.request(run, {"action": action, "run_id": "run", "purpose": purpose, **data})


def start(ui, run, purpose="keep"):
    summary = request(ui, run, "summary", purpose)
    prep = request(ui, run, "start", purpose, revision=summary["revision"])
    assert set(prep) == {"session", "views"}
    assert all(set(view) == {"width", "height"} for view in prep["views"].values())
    return prep["session"]


def watch(ui, run, token, purpose="keep"):
    ui.clip(token, "run", "normal")
    for side in ("A", "B"):
        request(ui, run, "seen", purpose, session=token, side=side)


def vote(ui, run, choice="tie", purpose="keep"):
    token = start(ui, run, purpose)
    watch(ui, run, token, purpose)
    return request(ui, run, "vote", purpose, session=token, choice=choice)


@pytest.mark.parametrize("reverse", [0, 1])
def test_actual_scene_hidden_order_single_use_and_no_side_effects(run, monkeypatch, reverse):
    ui = BlindComparison()
    monkeypatch.setattr(blind.secrets, "randbelow", lambda _: reverse)
    original = (run / "results.json").read_bytes()
    token = start(ui, run)
    with pytest.raises(ValueError):
        request(ui, run, "seen", session=token, side="A")
    assert ui.clip(token, "run", "zoom") == b"\x01" * 3
    request(ui, run, "seen", session=token, side="A")
    with pytest.raises(ValueError, match="both"):
        request(ui, run, "vote", session=token, choice="A")
    request(ui, run, "seen", session=token, side="B")
    for fields in [{"choice": "A", "gap": 1}, {"choice": "X"}, {"choice": "B", "purpose": "edit"}]:
        with pytest.raises(ValueError):
            request(ui, run, "vote", session=token, **fields)
    reply = request(ui, run, "vote", session=token, choice="A" if reverse else "B")
    assert reply["rounds"] == 1 and reply["status"] == "insufficient"
    assert reply["reveal"]["settings"][reverse]["vmaf"] == 94.250321
    assert reply["reveal"]["gap"] == 94.500322 - 94.250321
    with pytest.raises(ValueError):
        request(ui, run, "vote", session=token, choice="A")
    with pytest.raises(ValueError):
        ui.clip(token, "run", "normal")
    assert (run / "results.json").read_bytes() == original
    private = run.parent / "private"
    assert json.loads((private / "eye-profile.json").read_text()) == {"personal_vmaf_floor": 91}
    assert not list(private.glob("optimization*"))
    saved = json.loads(next((private / "blind").glob("*.json")).read_text())
    assert saved["counts"] == {"0-1": {"tie": 0, "higher": 1, "lower": 0}}
    assert set(saved) == {"scope", "counts"}


def test_repeated_ties_persist_and_reset_by_purpose(run, monkeypatch):
    ui = BlindComparison()
    for _ in range(3):
        assert vote(ui, run)["tolerance"] is None
    reply = vote(ui, run)
    assert reply["pairs"] == 2 and reply["ties"] == 4 and reply["status"] == "tentative"
    assert reply["tolerance"] == 94.500322 - 94.250321
    ui = BlindComparison()
    assert request(ui, run, "summary")["revision"] == reply["revision"]
    assert request(ui, run, "summary", "edit")["rounds"] == 0
    assert vote(ui, run, purpose="edit")["rounds"] == 1
    with pytest.raises(ValueError):
        request(ui, run, "apply", "edit", revision=reply["revision"])
    assert request(ui, run, "apply", revision=reply["revision"]) == {
        "tolerance": reply["tolerance"]
    }
    monkeypatch.setattr(blind.secrets, "randbelow", lambda _: 0)
    assert vote(ui, run, "B")["status"] == "tentative"  # Larger gap was visible.
    assert vote(ui, run, "A")["status"] == "conflict"  # Opposite preference.
    assert vote(ui, run)["tolerance"] is None  # All pairs seen, still playable.
    with pytest.raises(ValueError):
        request(ui, run, "apply", revision=reply["revision"])
    current = request(ui, run, "summary")
    reset = request(ui, run, "reset", revision=current["revision"])
    assert reset["rounds"] == 0 and reset["tolerance"] is None
    assert request(ui, run, "summary", "edit")["rounds"] == 1


def test_one_pair_never_suffices_and_inconsistent_votes_block(run, monkeypatch):
    data = json.loads((run / "results.json").read_text())
    data["trials"][2]["stage"] = "validation"
    core.save(run / "results.json", data)
    ui = BlindComparison()
    for _ in range(5):
        assert vote(ui, run)["tolerance"] is None
    monkeypatch.setattr(blind.secrets, "randbelow", lambda _: 0)
    assert vote(ui, run, "B")["status"] == "conflict"


@pytest.mark.parametrize(
    "change",
    [
        "hash",
        "timing",
        "format",
        "scene",
        "score",
        "run",
        "missing",
        "validation",
        "backend",
        "preview",
        "other_scene",
    ],
)
def test_stale_or_unmatched_round_cannot_vote(run, change):
    ui = BlindComparison()
    token = start(ui, run)
    watch(ui, run, token)
    path = run / "results.json"
    data = json.loads(path.read_text())
    first = data["trials"][0]
    match change:
        case "hash":
            Path(first["output"]).write_bytes(b"x")
        case "timing":
            data["samples"][0]["seconds"] = 1.1
        case "format":
            first["width"] += 2
        case "scene":
            data["samples"][0]["start"] += 1
        case "score":
            first["vmaf"] += 0.001
        case "run":
            data["identity"] = "different"
        case "missing":
            Path(first["output"]).unlink()
        case "validation":
            first["stage"] = "validation"
        case "backend":
            for trial in data["trials"]:
                trial["scoring_backend"] = "libvmaf_cuda"
        case "preview":
            assert ui.pending is not None
            (Path(ui.pending["temp"].name) / "normal.mp4").write_bytes(b"changed after playback")
        case "other_scene":
            data["trials"][-1]["vmaf"] -= 0.01
    core.save(path, data)
    with pytest.raises(ValueError):
        request(ui, run, "vote", session=token, choice="tie")
    assert not (run.parent / "private" / "blind").exists()


@pytest.mark.parametrize("change", ["results", "clip", "reference", "history"])
def test_preparing_does_not_lock_the_run_or_publish_stale_clips(run, monkeypatch, change):
    ui = BlindComparison()
    summary = vote(ui, run)
    render = blind._render_stops
    probe = blind._matches_clip
    results = run / "results.json"
    data = json.loads(results.read_text())
    history = next((run.parent / "private" / "blind").glob("*.json"))

    def check(*args):
        assert not (run / ".lock").exists()
        return probe(*args)

    def concurrent_update(*args):
        views = render(*args)
        with core.locked(run):
            if change == "results":
                data["trials"][0]["vmaf"] += 0.1
                core.save(results, data)
            elif change == "clip":
                Path(data["trials"][0]["output"]).write_bytes(b"x")
            elif change == "reference":
                (run / "sample-1" / "reference.mkv").write_bytes(b"new")
            else:
                history.unlink()
        return views

    monkeypatch.setattr(blind, "_matches_clip", check)
    monkeypatch.setattr(blind, "_render_stops", concurrent_update)
    with pytest.raises(ValueError):
        request(ui, run, "start", revision=summary["revision"])
    assert ui.pending is None


@pytest.mark.parametrize("change", ["results", "clip"])
def test_writer_during_vote_invalidates_recording(run, monkeypatch, change):
    ui = BlindComparison()
    token = start(ui, run)
    watch(ui, run, token)
    results = run / "results.json"

    def refine(trial, *_):
        with core.locked(run):
            if change == "clip":
                Path(trial["output"]).write_bytes(b"replaced during probe")
            else:
                data = json.loads(results.read_text())
                data["trials"][0]["vmaf"] += 0.01
                core.save(results, data)
        return True

    monkeypatch.setattr(blind, "_matches_clip", refine)
    with pytest.raises(ValueError, match="changed"):
        request(ui, run, "vote", session=token, choice="tie")
    assert not (run.parent / "private" / "blind").exists()


def test_dead_local_locks_allow_read_only_preview_and_recover_vote_history(run, monkeypatch):
    from archivebench import locks

    history = run.parent / "private" / "blind"
    history.mkdir(parents=True)
    for directory in (run, history):
        (directory / ".lock").write_text("123")
        core.save(directory / locks.OWNER, {"pid": 123, "host": platform.node()})
    monkeypatch.setattr(locks, "process_alive", lambda *_: False)
    vote(BlindComparison(), run)
    assert (run / ".lock").read_text() == "123"
    assert (run / locks.OWNER).is_file()
    assert not (history / ".lock").exists() and not (history / locks.OWNER).exists()
    assert len(list(history.glob("*.json"))) == 1


def test_busy_run_rejects_vote(run):
    ui = BlindComparison()
    token = start(ui, run)
    watch(ui, run, token)
    with core.locked(run), pytest.raises(ValueError, match="finish"):
        request(ui, run, "vote", session=token, choice="tie")
    assert not (run.parent / "private" / "blind").exists()


def test_replaced_preview_and_invalid_local_counts(run):
    ui = BlindComparison()
    vote(ui, run)
    token = start(ui, run)
    assert ui.pending is not None
    (Path(ui.pending["temp"].name) / "normal.mp4").write_bytes(b"replaced")
    with pytest.raises(ValueError):
        ui.clip(token, "run", "normal")
    path = next((run.parent / "private" / "blind").glob("*.json"))
    data = json.loads(path.read_text())
    data["counts"]["0-1"]["tie"] = True
    core.save(path, data)
    summary = request(ui, run, "summary")
    assert summary["status"] == "invalid" and summary["tolerance"] is None
    with pytest.raises(ValueError):
        request(ui, run, "apply", revision=summary["revision"])
    assert request(ui, run, "reset", revision=summary["revision"])["rounds"] == 0


def test_cancel_and_late_cancel_cannot_vote_or_disrupt_a_new_round(run):
    ui = BlindComparison()
    old = start(ui, run)
    watch(ui, run, old)
    request(ui, run, "cancel", session=old)
    with pytest.raises(ValueError):
        request(ui, run, "vote", session=old, choice="tie")
    new = start(ui, run)
    request(ui, run, "cancel", session=old)
    assert ui.clip(new, "run", "normal")
    request(ui, run, "cancel", session=new)


def test_skip_mismatched_encodes_or_explain_when_too_few_remain(run, monkeypatch):
    ui = BlindComparison()
    monkeypatch.setattr(blind, "_matches_clip", lambda trial, *_: trial["quality"] != 29)
    assert request(ui, run, "summary")["available"] == 1
    monkeypatch.setattr(blind, "_matches_clip", lambda *_: False)
    with pytest.raises(ValueError, match="two intact encodes"):
        request(ui, run, "summary")


def test_equal_scores_do_not_establish_a_positive_threshold(run):
    path = run / "results.json"
    result = json.loads(path.read_text())
    result["trials"][0]["vmaf"] = result["trials"][1]["vmaf"]
    result["trials"][2]["stage"] = "validation"
    core.save(path, result)
    ui = BlindComparison()
    reply = vote(ui, run)
    assert reply["reveal"]["gap"] == 0 and reply["tolerance"] is None
    assert vote(ui, run, "A")["status"] == "conflict"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_measured_clip_packet_alignment(tmp_path):
    path = tmp_path / "encoded.mkv"
    core.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x120:rate=12",
            "-t",
            "1",
            "-c:v",
            "libx264",
            str(path),
        ]
    )
    trial = {
        "output": str(path),
        "encoder": "libx264",
        "pixel_format": "yuv420p",
        "width": 160,
        "height": 120,
    }
    assert blind._matches_clip(trial, {"fps": "12", "frames": 12}, "ffprobe")
    assert not blind._matches_clip(trial, {"fps": "12", "frames": 11}, "ffprobe")
    assert not blind._matches_clip(trial, {"fps": "24", "frames": 12}, "ffprobe")
