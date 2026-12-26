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
        SAMPLES, ["hevc_videotoolbox"],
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


def test_no_pass_and_fastest_under_space_limit():
    result = search(plan(), SAMPLES, ["libx265"], lambda *_: row(92.9), lambda: False)
    assert result["winner"] is None
    assert result["status"] == "no passing setting"
    assert all(len(t["scores"]) == 1 for t in result["attempts"])
    assert len(result["attempts"]) <= 7
    result = search(
        plan("fastest", max_gib_hour=1), SAMPLES, ["libx264", "libx265"],
        lambda s, e, f, q: row(94, 10**8 if e == "libx264" else 1000), lambda: False,
    )
    assert result["winner"]["encoder"] == "libx265"
