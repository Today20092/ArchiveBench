import json

import pytest

from archivebench.discovery import configure, search
from archivebench.presets import starter_paths


def plan(goal="smallest", **extra):
    return dict(goal=goal, quality_floor=93, samples=[{}, {}, {}], efforts=["balanced"], **extra)


SAMPLES = [{"id": s, "source_id": "A", "seconds": 5} for s in "abc"]


def row(score, size=100):
    return dict(vmaf=score, bytes=size, encode_seconds=1, subsample=1)


def test_strict_search_follows_later_miss_and_confirms_every_scene():
    calls = []

    def measure(s, e, effort, q):
        calls.append((s, q))
        return row(93 + (22 if s == "b" else 26) - q, 100 - q)

    result = search(plan(), SAMPLES, ["libx265"], measure, lambda: False)
    assert calls[:3] == [("a", 24), ("b", 24), ("b", 23)]
    assert ("c", 24) not in calls
    assert result["winner"]["quality"] == 22
    assert set(result["winner"]["scores"]) == set("abc")
    assert result["status"] == "shortlisted"
    assert len(calls) == 9


def test_preset_check_preserves_its_controls_without_reusing_evidence():
    document = json.loads(starter_paths()[1].read_text())
    config = plan()
    configure(config, goal="check", floor=93.5, preset=document)
    settings = document["settings"]
    assert config["variants"][0]["pixel_format"] == settings["pixel_format"]
    assert config["seed_quality"] == settings["quality"]
    result = search(config, SAMPLES, config["encoders"], lambda *_: row(93.5), lambda: False)
    assert len(result["attempts"]) == 1
    assert result["winner"]["quality"] == settings["quality"]
    assert "validated" not in config
    document["settings"]["quality"] += 1
    with pytest.raises(ValueError):
        configure(config, goal="check", floor=93.5, preset=document)


def test_check_reports_every_failed_section_and_inverted_direction():
    result = search(
        plan("check", seed_quality=70),
        SAMPLES,
        ["hevc_videotoolbox"],
        lambda s, e, f, q: row(93 if s == "a" or q >= 71 else 92.8),
        lambda: False,
    )
    assert result["attempts"][0]["scores"] == {"a": 93, "b": 92.8, "c": 92.8}
    assert result["winner"]["quality"] == 71


@pytest.mark.parametrize("value", [None, row(None), row(float("nan")), {**row(92), "subsample": 4}])
def test_missing_or_sparse_evidence_stops_without_inventing_a_quality_failure(value):
    result = search(plan(), SAMPLES, ["libx265"], lambda *_: value, lambda: False)
    assert result["status"] == "incomplete"
    assert result["winner"] is None


def test_byte_bound_does_not_drop_other_goals_or_compare_unlike_samples():
    def measure(s, e, f, q):
        return row(95, 100 if e == "libx265" else 1000)

    def run(goal, samples):
        return search(plan(goal), samples, ["libx265", "libx264"], measure, lambda: False)

    result = run("smallest", SAMPLES)
    assert result["winner"]["encoder"] == "libx265"
    assert result["unmeasured_sections"] > 0
    assert run("fastest", SAMPLES)["unmeasured_sections"] == 0
    mixed = [*SAMPLES[:2], {**SAMPLES[2], "source_id": "B"}]
    assert run("smallest", mixed)["unmeasured_sections"] == 0


def test_a_quality_limit_is_different_from_running_out_of_attempts():
    result = search(plan(), SAMPLES, ["librav1e"], lambda *_: row(90), lambda: False)
    assert len(result["attempts"]) == 7
    assert result["unfinished"] == [{"encoder": "librav1e", "effort": "balanced"}]
    assert result["status"] == "incomplete" and not result["search_complete"]


def test_no_pass_and_fastest_under_space_limit():
    result = search(plan(), SAMPLES, ["libx265"], lambda *_: row(92.9), lambda: False)
    assert result["winner"] is None
    assert result["status"] == "no passing setting"
    assert all(len(t["scores"]) == 1 for t in result["attempts"])
    assert len(result["attempts"]) <= 7
    result = search(
        plan("fastest", max_gib_hour=1),
        SAMPLES,
        ["libx264", "libx265"],
        lambda s, e, f, q: row(94, 10**8 if e == "libx264" else 1000),
        lambda: False,
    )
    assert result["winner"]["encoder"] == "libx265"


def test_local_history_orders_only_matching_purpose_and_mode(tmp_path):
    from archivebench.calibration import (
        clear_eye_profile,
        preference_scope,
        preferred_setting,
        save_eye_profile,
    )

    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"version": 1, "personal_vmaf_floor": 90}))
    video = dict(codec_name="hevc", width=1280, height=720, pix_fmt="yuv420p", fps="30")
    config = plan(purpose="edit", variants=[{"id": "source", "pixel_format": "source"}])
    result = {"samples": [{"video": video}], "config": config}
    choices = ["libx265", "libx264"]
    assert preferred_setting(result, choices, profile) is None
    setting = dict(encoder="libx264", effort="balanced", quality=19)
    for purpose, quality in [("edit", 19), ("client", 22)]:
        scope = preference_scope(result, purpose, "source")
        save_eye_profile(
            92, profile_path=profile, preference={**setting, "quality": quality, "scope": scope}
        )
    choice = preferred_setting(result, choices, profile)
    assert choice == setting
    failed = search(config, SAMPLES, choices, lambda *_: row(90), lambda: False, choice)
    assert failed["winner"] is None
    assert all(failed["attempts"][0][k] == v for k, v in setting.items())
    config["purpose"] = "client"
    client = preferred_setting(result, choices, profile)
    assert client and client["quality"] == 22
    assert preferred_setting(result, ["libx265"], profile) is None
    video["fps"] = "60"
    assert preferred_setting(result, choices, profile) is None
    video["fps"] = "30"
    config["seed_quality"] = 27
    assert preferred_setting(result, choices, profile) is None
    assert clear_eye_profile(profile)
    assert preferred_setting(result, choices, profile) is None


def test_partial_bytes_bound_still_brackets_smaller_neighbor():
    def measure(sid, encoder, effort, q):
        if encoder == "libx265":
            return row(93, 100)
        if q > 25:
            return row(92)
        return row(93, 94 if q == 25 else 151)

    result = search(plan(), SAMPLES, ["libx265", "libx264"], measure, lambda: False)
    second = [a for a in result["attempts"] if a["encoder"] == "libx264"]
    assert [a["quality"] for a in second] == [23, 24, 26, 25]
    assert second[0]["status"] == second[1]["status"] == "larger"
    assert result["winner"]["bytes"] == 282
    assert result["winner"]["quality"] == 25


def test_expired_search_distinguishes_passing_setting_from_full_comparison():
    calls = []

    def measure(sid, encoder, effort, q):
        calls.append(sid)
        return row(96)

    result = search(plan(), SAMPLES, ["libx264", "libx265"], measure, lambda: len(calls) >= 3)
    assert result["winner"] and result["winner"]["encoder"] == "libx264"
    assert result["search_complete"] is False


def test_curve_fit_needs_observed_neighbor_and_reduces_steps():
    def measure(sid, encoder, effort, q):
        return row(93.4 + (28 - q) * 0.8, 100 - q)

    result = search(plan(), SAMPLES, ["libx264"], measure, lambda: False)
    assert result["winner"]["quality"] == 28
    assert [a["quality"] for a in result["attempts"]] == [23, 29, 28]
    assert result["attempts"][1]["status"] == "below floor"
    assert result["search_complete"] is True
