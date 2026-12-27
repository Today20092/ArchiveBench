"""Offload comparison: every expected number is a hand sum written in the test.

The job is one 1 GB source of 1000 source seconds whose output is 0.1 GB.
Local: 2 s of work per source second = 2000 s. At 80 Mbit/s, 1 GB takes 100 s and 0.1 GB takes 10 s.
"""

import json

import pytest

from archivebench.cli import build_parser, run_command
from archivebench.offload import calculate, format_text
from archivebench.ownership import GIB


def num(value, basis="measured"):
    return {"value": value, "basis": basis}


def computer(encode, verification=0.1, **extra):
    return {
        "decode": num(0),
        "encode": num(encode),
        "scoring": num(0),
        "verification": num(verification),
        "jobs_at_once": 1,
        "encoder_available": True,
        "free_scratch_gib": 100,
        "queue_wait_seconds": num(0),
        **extra,
    }


def base():
    return {
        "files": [{"gib": 1e9 / GIB, "source_seconds": 1000, "output_gib": num(1e8 / GIB)}],
        "link": {"up_mbps": num(80), "down_mbps": num(80)},
        "local": computer(1.9),
        "remote": computer(0.4, allows_this_footage=True),
    }


def test_fast_remote_wins_on_a_fast_link():
    result = calculate(base())
    local, remote = result["options"]["local"], result["options"]["remote"]
    assert local["finish_seconds"] == pytest.approx(2000)
    # 100 up + 500 work + 10 back + 100 local check.
    assert remote["finish_seconds"] == pytest.approx(710)
    assert remote["steps"]["local_check_seconds"] == pytest.approx(100)
    assert (local["bytes_moved"], remote["bytes_moved"]) == (0, pytest.approx(1.1e9))
    assert result["result"] == "remote"
    assert result["saving"] == {
        "seconds": pytest.approx(1290),
        "basis": "measured",
        "assumed": [],
    }
    # 1.1e9 bytes * 8 over the 1400 s left after work and local check.
    assert result["break_even_mbps"] == pytest.approx(1.1e9 * 8 / 1400 / 1e6)
    assert result["remote_result_verified"] is False


def test_fast_encoder_behind_a_slow_link_stays_local():
    doc = base()
    doc["link"] = {"up_mbps": num(4), "down_mbps": num(4)}
    result = calculate(doc)
    assert result["options"]["remote"]["finish_seconds"] == pytest.approx(2800)
    assert result["result"] == "local"


def test_faster_local_job_and_no_link_speed_is_enough():
    doc = base()
    doc["local"]["encode"] = num(0.1)
    result = calculate(doc)
    assert result["result"] == "local"
    assert result["break_even_mbps"] is None


def test_concurrency_splits_files_but_not_one_file():
    doc = base()
    doc["files"] *= 4
    doc["local"]["jobs_at_once"] = 4
    result = calculate(doc)
    assert result["options"]["local"]["finish_seconds"] == pytest.approx(2000)
    # 400 up + 4 * 500 work on one lane + 40 back + local check on four lanes (100).
    assert result["options"]["remote"]["finish_seconds"] == pytest.approx(2540)
    assert result["result"] == "local"


@pytest.mark.parametrize("allowed", [False, None, "yes"])
def test_no_permission_means_local(allowed):
    doc = base()
    doc["remote"]["allows_this_footage"] = allowed
    result = calculate(doc)
    assert result["result"] == "local"
    assert any("not allowed" in reason for reason in result["reasons"])


@pytest.mark.parametrize(
    "where",
    [
        ("remote", "encode"),
        ("local", "verification"),
        ("remote", "queue_wait_seconds"),
        ("remote", "jobs_at_once"),
        ("link", "down_mbps"),
        ("local", "encode"),
        ("remote", "free_scratch_gib"),
        ("remote", "encoder_available"),
    ],
)
def test_a_missing_number_is_unknown_and_local_wins(where):
    doc = base()
    del doc[where[0]][where[1]]
    result = calculate(doc)
    assert result["result"] == "local"
    assert any(f"{where[0]}.{where[1]}" in reason for reason in result["reasons"])


def test_unknown_output_size_is_unknown():
    doc = base()
    del doc["files"][0]["output_gib"]
    result = calculate(doc)
    assert result["result"] == "local"
    assert result["options"]["remote"]["bytes_moved"] is None
    assert result["break_even_mbps"] is None


@pytest.mark.parametrize(
    "key, value", [("free_scratch_gib", 1e9 / GIB), ("encoder_available", False)]
)
def test_too_little_space_or_no_encoder_there(key, value):
    doc = base()
    doc["remote"][key] = value  # The source alone fits; source and output do not.
    assert calculate(doc)["result"] == "local"


def test_a_tie_stays_local():
    doc = base()
    doc["remote"]["encode"] = num(1.6)  # 1910 s against 2000 s: less than a tenth saved.
    result = calculate(doc)
    assert result["result"] == "local"
    assert any("about equal" in reason for reason in result["reasons"])


def test_without_a_local_encoder():
    doc = base()
    doc["local"]["encoder_available"] = False
    result = calculate(doc)
    assert result["result"] == "remote"
    assert result["options"]["local"]["finish_seconds"] is None
    assert result["saving"]["seconds"] is None
    doc["remote"]["allows_this_footage"] = False
    assert calculate(doc)["result"] == "cannot decide"


def test_no_room_here_for_the_returned_files():
    doc = base()
    doc["local"]["free_scratch_gib"] = 0
    assert calculate(doc)["result"] == "cannot decide"


def test_a_saving_from_assumed_numbers_says_so():
    doc = base()
    doc["link"]["up_mbps"] = num(80, "assumed")
    result = calculate(doc)
    assert result["saving"]["basis"] == "assumed"
    assert result["saving"]["assumed"] == ["link.up_mbps"]
    assert "assumed" in format_text(result)


def test_power_cost_is_reported_only_when_given():
    doc = base()
    assert calculate(doc)["options"]["local"]["power_cost"] is None
    doc["local"]["power_cost_per_hour"] = 3.6
    doc["remote"]["power_cost_per_hour"] = 7.2
    options = calculate(doc)["options"]
    assert options["local"]["power_cost"] == pytest.approx(2.0)
    # 500 s there at 7.2 an hour + the 100 s check here at 3.6 an hour.
    assert options["remote"]["power_cost"] == pytest.approx(1.1)


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["local"].update(encode=1.0),
        lambda d: d["local"].update(encode={"value": 1.0, "basis": "guessed"}),
        lambda d: d["local"].update(encdoe=num(1)),
        lambda d: d["local"].update(jobs_at_once=0),
        lambda d: d["link"].update(up_mbps=num(0)),
        lambda d: d["files"][0].update(source_seconds=10**400),
        lambda d: d.update(files=[]),
        lambda d: d.pop("remote"),
    ],
)
def test_bad_input_is_refused(change):
    doc = base()
    change(doc)
    with pytest.raises(ValueError):
        calculate(doc)


def test_command_reads_a_file_and_writes_nothing(tmp_path, capsys):
    path = tmp_path / "offload.json"
    path.write_text(json.dumps(base()), encoding="utf-8")
    args = build_parser().parse_args(["--json", "offload", str(path)])
    run_command(args, lambda data: print(json.dumps(data)))
    assert json.loads(capsys.readouterr().out)["result"] == "remote"
    assert [p.name for p in tmp_path.iterdir()] == ["offload.json"]
