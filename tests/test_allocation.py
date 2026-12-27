import itertools
import random
from types import SimpleNamespace
from typing import Any

import pytest

from archivebench import contents
from archivebench.allocation import GIB, allocate, fit_contents, fit_lines, preset_evidence
from archivebench.choices import option_presets
from archivebench.contents import contents_text, preview_contents, shorten
from test_choices import GB, preset, project, wedding  # noqa: F401  (pytest fixtures)


def option(name, size, **facts):
    return {"option": name, "bytes": size, **facts}


def example(free):
    """Issue #79: 20 GB protected and 10 GB reserved leave room for 70 GB plus 120 GB."""
    groups = {
        "a": [option("keep", 200 * GB), option("smaller", 70 * GB)],
        "b": [option("keep", 300 * GB), option("smaller", 120 * GB)],
    }
    return allocate(groups, free_bytes=free, protected_bytes=20 * GB, reserve_bytes=10 * GB)


def test_the_ticket_example_fits_exactly_and_one_unit_below_is_short():
    fits = example(220 * GB)
    assert fits["fits"] and fits["chosen"] == {"a": "smaller", "b": "smaller"}
    assert (fits["plan_bytes"], fits["spare_bytes"], fits["shortfall_bytes"]) == (190 * GB, 0, 0)
    short = example(219 * GB)
    assert not short["fits"] and short["chosen"] is None
    assert short["shortfall_bytes"] == GB
    assert short["smallest"] == {"a": option("smaller", 70 * GB), "b": option("smaller", 120 * GB)}
    assert example(220 * GB - 1)["shortfall_bytes"] == 1


def test_a_smaller_candidate_that_fails_a_required_section_is_never_chosen():
    groups = {
        "a": [
            option("keep", 100),
            option("smaller", 50, section_scores=[95.0, 96.0]),
            # The average passes the floor; one section does not.
            option("fewer-pixels", 10, section_scores=[99.0, 89.0]),
        ]
    }
    plan = allocate(groups, free_bytes=20, floor=93)
    assert not plan["fits"] and plan["shortfall_bytes"] == 30
    assert plan["excluded"] == [
        {
            "group": "a",
            "option": "fewer-pixels",
            "bytes": 10,
            "reason": "A required section is below 93",
        }
    ]
    # A section that could not be scored failed, with or without a floor; no score proves no floor.
    for facts, floor in (({"section_scores": [99.0, None]}, None), ({}, 93)):
        failed = {"a": [option("keep", 100), option("smaller", 10, **facts)]}
        assert not allocate(failed, free_bytes=20, floor=floor)["fits"]


def test_an_unknown_size_cannot_prove_a_fit():
    plan = allocate({"a": [option("keep", 100), option("smaller", None)]}, free_bytes=50)
    assert not plan["fits"] and plan["shortfall_bytes"] == 50
    assert plan["excluded"][0]["reason"] == "Its size is unknown"
    nothing = allocate({"a": [option("smaller", None)]}, free_bytes=50)
    assert not nothing["fits"] and nothing["shortfall_bytes"] is None


def test_protected_files_and_working_space_alone_can_be_short():
    assert allocate({}, free_bytes=10, protected_bytes=10)["fits"]
    short = allocate({}, free_bytes=10, protected_bytes=8, working_bytes=5)
    assert not short["fits"] and short["shortfall_bytes"] == 3
    with pytest.raises(ValueError, match="whole bytes"):
        allocate({}, free_bytes=1.5)  # ty: ignore[invalid-argument-type]


def test_next_gib_names_the_group_and_the_gain():
    groups = {
        "a": [option("keep", 9 * GIB), option("smaller", GIB)],
        "b": [option("keep", 3 * GIB), option("smaller", 2 * GIB)],
    }
    plan = allocate(groups, free_bytes=3 * GIB)
    assert plan["next"] == {
        "extra_bytes": GIB,
        "within_next_gib": True,
        "changes": [{"group": "b", "from": "smaller", "to": "keep", "added_bytes": GIB}],
    }
    assert allocate(groups, free_bytes=100 * GIB)["next"] is None


def test_the_allocator_matches_exhaustive_enumeration():
    random.seed(79)
    for _ in range(500):
        groups = {
            str(number): [
                option(str(level), random.choice([None, random.randint(0, 40)]))
                for level in range(random.randint(1, 3))
            ]
            for number in range(random.randint(0, 4))
        }
        free = random.randint(0, 100)
        plans = [
            (sum(level for level, _ in picks), sum(row["bytes"] for _, row in picks))
            for picks in itertools.product(*(list(enumerate(rows)) for rows in groups.values()))
            if all(row["bytes"] is not None for _, row in picks)
        ]
        fitting = [plan for plan in plans if plan[1] <= free]
        found = allocate(groups, free_bytes=free)
        assert found["fits"] == bool(fitting)
        if fitting:
            chosen = [
                next((i, r) for i, r in enumerate(rows) if r["option"] == found["chosen"][name])
                for name, rows in groups.items()
            ]
            assert (sum(i for i, _ in chosen), found["plan_bytes"]) == min(fitting)
        else:
            assert found["shortfall_bytes"] == (
                min(size for _, size in plans) - free if plans else None
            )


def test_contents_fits_groups_on_the_destination(wedding, tmp_path, monkeypatch):  # noqa: F811
    presets = option_presets(preset(), None)

    def preview(free):
        monkeypatch.setattr(contents.shutil, "disk_usage", lambda path: SimpleNamespace(free=free))
        return preview_contents(
            wedding.root, presets=presets, destination=tmp_path, fit_reserve_bytes=GB
        )

    # 150 GB of takes, a 2 GB film copy, 1 GB margin and the largest take as working space.
    fit = preview(453 * GB)["fit"]
    assert fit["fits"] and fit["plan_bytes"] == 152 * GB and fit["working_bytes"] == 300 * GB
    assert fit["chosen"] == {"camera_clips": "smaller", "finished_exports": "smaller"}
    assert fit["next"]["extra_bytes"] == 8 * GB
    # Keeping every original encodes nothing, so it needs no working space.
    kept = preview(511 * GB)["fit"]
    assert set(kept["chosen"].values()) == {"keep"} and kept["working_bytes"] == 0
    report = preview(453 * GB - 1)
    assert report["fit"]["shortfall_bytes"] == 1 and report["choices"] is None
    assert "Not enough space: 1 B short" in contents_text(shorten(report))


def test_contents_fit_stays_unknown_without_a_destination_drive(wedding, tmp_path, monkeypatch):  # noqa: F811
    presets = option_presets(preset(), None)

    def disk_usage(path):
        if not path.exists():
            raise FileNotFoundError
        return SimpleNamespace(free=200 * GB)

    monkeypatch.setattr(contents.shutil, "disk_usage", disk_usage)
    moved = preview_contents(
        wedding.root, presets=presets, destination=tmp_path / "moved", fit_reserve_bytes=0
    )["fit"]
    assert moved == {
        "fits": None,
        "unknown_because": "The destination folder is offline or missing",
    }
    with pytest.raises(ValueError, match="--destination"):
        preview_contents(wedding.root, presets=presets, fit_reserve_bytes=0)
    with pytest.raises(ValueError, match="--prefer"):
        preview_contents(
            wedding.root,
            presets=presets,
            prefer="smaller",
            destination=tmp_path,
            fit_reserve_bytes=0,
        )


def measured(floor_scores, fresh=None, **settings):
    """A preset as a run records it: weakest tuning and fresh section over complete coverage."""
    return {
        "settings": {
            "vmaf": floor_scores,
            "coverage": 2,
            "expected": 2,
            "validation_vmaf": fresh,
            "validation_coverage": 0 if fresh is None else 1,
            "validation_expected": 1,
            "evidence_status": "provisional" if fresh is None else "validated",
            **settings,
        }
    }


def test_preset_evidence_counts_only_complete_sections():
    assert preset_evidence(measured(96.0, 94.5)) == (
        [96.0, 94.5],
        "checked on fresh sections (1 of 1, weakest 94.50 VMAF)",
    )
    assert preset_evidence(measured(96.0)) == ([96.0], "not checked on fresh sections")
    for unproven in (
        measured(96.0, coverage=1),
        measured(96.0, evidence_status="incomplete"),
        measured(96.0, evidence_status="failed"),
        # A resolution given to a measured preset copies its scores, which prove nothing.
        measured(96.0, 95.0, evidence_status="unmeasured-resolution"),
        {"settings": {}},
    ):
        assert preset_evidence(unproven)[0] is None
    # The offline report records one tuning section, so only a passed target bounds all of them.
    exported = {"vmaf": 99.0, "validation_target": 93, "evidence_status": "validated"}
    assert preset_evidence({"settings": exported})[0] == [93]
    exported["evidence_status"] = "provisional"
    assert preset_evidence({"settings": exported})[0] is None


def fit_project(free, fewer_pixels_score=None, source="3840x2160", target="1920x1080", **inputs):
    """Ten 100-byte clips; `smaller` halves them, `fewer-pixels` leaves a tenth."""
    rows: list[dict[str, Any]]
    width, height = (int(part) for part in source.split("x"))
    info = {"streams": [{"codec_type": "video", "width": width, "height": height}]}
    rows = [{"path": f"{n}.mp4", "bytes": 100, "group": "camera_clips"} for n in range(10)]
    effect = {"kept_because": None, "measured_footage": True}
    one = {
        "smaller": {
            **effect,
            "output_bytes": 50,
            "fewer_pixels": False,
            "format": f"hevc/yuv420p/mkv/{source}",
        },
        "fewer-pixels": {
            **effect,
            "output_bytes": 10,
            "fewer_pixels": True,
            "format": f"hevc/yuv420p/mkv/{target}",
        },
    }
    found = {str(row["path"]): one for row in rows}
    small = {"settings": {}} if fewer_pixels_score is None else measured(fewer_pixels_score)
    presets = {"smaller": measured(96.0, 95.0), "fewer-pixels": small}
    return fit_contents(
        rows,
        found,
        presets,
        free_bytes=free,
        reserve_bytes=0,
        videos={str(row["path"]): info for row in rows},
        **inputs,
    )


def test_a_floor_drops_options_without_evidence_and_keeps_the_shortfall():
    # Working space is one clip.
    assert fit_project(600)["chosen"] == {"camera_clips": "smaller"}
    for score in (None, 90.0):
        plan = fit_project(300, score, floor=93)
        assert not plan["fits"] and plan["shortfall_bytes"] == 300
        assert plan["floor"] == 93 and [x["option"] for x in plan["excluded"]] == ["fewer-pixels"]
    proposed = fit_project(300, 94.0, floor=93)
    assert proposed["chosen"] == {"camera_clips": "fewer-pixels"}
    assert proposed["checks"] == {"camera_clips": "not checked on fresh sections"}
    assert (
        "checked on fresh sections (1 of 1" in fit_project(600, floor=93)["checks"]["camera_clips"]
    )
    with pytest.raises(ValueError, match="--fit-floor"):
        fit_project(600, floor=float("nan"))


def test_a_floor_needs_evidence_for_this_footage():
    rows = [{"path": "a.mp4", "bytes": 100, "group": "camera_clips"}]
    effect = {"kept_because": None, "output_bytes": 50, "fewer_pixels": False}
    found = {"a.mp4": {"smaller": {**effect, "measured_footage": False}}}
    presets = {"smaller": measured(96.0, 95.0)}
    plan = fit_contents(rows, found, presets, free_bytes=60, reserve_bytes=0, floor=93)
    # Only keeping is left, so no working space is added to the shortfall.
    assert not plan["fits"] and plan["shortfall_bytes"] == 40
    assert "did not measure" in plan["excluded"][0]["reason"]


def test_delivery_crop_drops_sizes_with_too_little_room():
    # A portrait 1080x1920 crop of a 1920x1080 picture would be enlarged.
    short = fit_project(300, delivery="1080x1920")
    assert not short["fits"] and "too little room" in short["excluded"][0]["reason"]
    assert fit_project(300, delivery="640x360")["chosen"] == {"camera_clips": "fewer-pixels"}
    # Near the edge the window is too small even for a delivery that fits in the middle.
    near_edge = fit_project(300, delivery="640x360", position=(0.05, 0.5))
    assert near_edge["excluded"][0]["option"] == "fewer-pixels"


def test_contents_passes_the_fit_limits_through(wedding, tmp_path, monkeypatch):  # noqa: F811
    presets = option_presets(preset(), None)
    monkeypatch.setattr(contents.shutil, "disk_usage", lambda path: SimpleNamespace(free=453 * GB))
    fit = preview_contents(
        wedding.root, presets=presets, destination=tmp_path, fit_reserve_bytes=GB, fit_floor=93
    )["fit"]
    assert not fit["fits"] and fit["shortfall_bytes"] > 0 and fit["floor"] == 93
    text = "\n".join(fit_lines(fit, str, dict.fromkeys(("camera_clips", "finished_exports"), "g")))
    assert "not encoded" in text
    with pytest.raises(ValueError, match="need --fit-reserve-bytes"):
        preview_contents(wedding.root, presets=presets, fit_floor=93)
    with pytest.raises(ValueError, match="needs --fit-delivery"):
        preview_contents(wedding.root, fit_position=(0.5, 0.5), fit_reserve_bytes=0)
