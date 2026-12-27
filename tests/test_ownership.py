"""Ownership comparison: every expected number is a hand sum written in the test.

Fixture sizes are synthetic and in the owner's own units; no price here is a real rate.
Hand constants: 1 GiB = 2**30 bytes = 1,073,741,824; 1 GB = 10**9 bytes; 730 hours a month.
"""

import copy
import json

import pytest

from archivebench.cli import build_parser, run_command
from archivebench.ownership import GIB, calculate, format_text, load_assumptions, validate
from archivebench.timing import PARTS

# 100 GiB = 107,374,182,400 bytes = 107.3741824 GB; 10 GiB = 10,737,418,240 bytes.
# Local watts 10 -> 10 * 730 / 1000 = 7.3 kWh a month; at 0.2 per kWh = 1.46 a month.
# NAS watts 20 -> 14.6 kWh a month; at 0.2 per kWh = 2.92 a month.
# Cloud holds 100 GiB at 0.01 per GB-month -> 107.3741824 * 0.01 = 1.073741824 a month.
# Operator: encode 4 h + verify 1 h = 5 h at 10 per hour = 50 one-off.
# NAS disk: 4000 GB = 4e12 bytes; 10 GiB over 0 free -> 1 disk at 200 = 200 one-off.


def base():
    return {
        "months": 12,
        "currency": "EUR",
        "electricity_price_per_kwh": 0.2,
        "operator_rate_per_hour": 10,
        "encode_hours": 4,
        "verify_hours": 1,
        "originals": {"gib": 100, "place": "local"},
        "viewing": {"gib": 10, "place": "nas"},
        "backup": {"gib": 100, "place": "cloud", "kind": "full"},
        "places": {
            "local": {
                "cloud": False,
                "free_gib": 150,
                "disk_capacity_gb": 1000,
                "disk_price": 90,
                "watts": 10,
                "write_mbps": 800,
            },
            "nas": {
                "cloud": False,
                "free_gib": 0,
                "disk_capacity_gb": 4000,
                "disk_price": 200,
                "watts": 20,
                "write_mbps": 800,
            },
            "cloud": {
                "cloud": True,
                "cloud_price_per_gb_month": 0.01,
                "transfer_price_per_gb": 0.02,
                "retrieval_price_per_gb": 0.03,
                "watts": 0,
                "write_mbps": 40,
                "download_mbps": 80,
            },
        },
    }


def without(doc, *keys):
    doc = copy.deepcopy(doc)
    for key in keys:
        for place in [doc, *doc["places"].values()]:
            place.pop(key, None)
    return doc


def break_even_fixture():
    """Keeping 100 GiB in the cloud costs 10.73741824 a month; 10 GiB viewing sits on free local disk.

    Replace: 50 one-off (5 h at 10). Monthly saving 10.73741824 - 0 = 10.73741824.
    Month 1 saving: -50 + 10.73741824 < 0. Month 5: -50 + 5 * 10.73741824 = 3.6870912 >= 0.
    Month 4: -50 + 4 * 10.73741824 = -7.05 < 0. So break-even is month 5.
    """
    return {
        "months": 24,
        "currency": "EUR",
        "operator_rate_per_hour": 10,
        "encode_hours": 4,
        "verify_hours": 1,
        "originals": {"gib": 100, "place": "cloud"},
        "viewing": {"gib": 10, "place": "local"},
        "places": {
            "local": {"cloud": False, "free_gib": 50, "watts": 0, "write_mbps": 800},
            "cloud": {
                "cloud": True,
                "cloud_price_per_gb_month": 0.1,
                "transfer_price_per_gb": 0,
                "retrieval_price_per_gb": 0,
                "watts": 0,
                "write_mbps": 40,
                "download_mbps": 80,
            },
        },
    }


def test_keep_without_any_price_gives_bytes_and_hours_and_unknown_money():
    result = calculate(
        without(
            base(),
            "currency",
            "operator_rate_per_hour",
            "electricity_price_per_kwh",
            "disk_price",
            "cloud_price_per_gb_month",
            "transfer_price_per_gb",
            "retrieval_price_per_gb",
        )
    )
    keep = result["plans"]["keep"]
    # Local: 100 GiB fits in 150 GiB free, so no disk. Bytes are exact: 100 * 1,073,741,824.
    assert keep["places"]["local"]["stored_bytes"] == 100 * GIB == 107_374_182_400
    assert keep["places"]["local"]["disks_to_buy"] == 0
    assert keep["money"]["total_over_horizon"] is None
    assert any("cloud_price_per_gb_month not given" in reason for reason in keep["unknown"])
    assert result["currency"] is None
    # Add plan: work 4 + 1 = 5 hours is known without any rate; transfer 10 GiB at 800 Mbps.
    # 10 * 1,073,741,824 * 8 / (800 * 10**6) / 3600 hours.
    add = result["plans"]["add"]
    assert add["hours"]["work"] == 5
    assert add["hours"]["transfer"] == pytest.approx(10 * GIB * 8 / (800 * 10**6) / 3600)
    assert add["money"]["operator"] is None
    assert add["money"]["total_over_horizon"] is None


def test_add_plan_sums_by_hand():
    result = calculate(base())
    add = result["plans"]["add"]
    assert add["copies"] == ["originals", "viewing", "backup"]  # originals are never removed here
    # One-off: NAS disk 200 + operator 50 + transfer money 0 (NAS is not billed) = 250.
    assert add["money"]["one_off_total"] == pytest.approx(250)
    # Monthly: cloud storage 1.073741824 + local energy 1.46 + NAS energy 2.92 = 5.453741824.
    assert add["money"]["storage_per_month"] == pytest.approx(1.073741824)
    assert add["money"]["energy_per_month"] == pytest.approx(1.46 + 2.92)
    assert add["money"]["per_month_total"] == pytest.approx(5.453741824)
    # Over 12 months: 250 + 12 * 5.453741824 = 315.444901888.
    assert add["money"]["total_over_horizon"] == pytest.approx(315.444901888)
    assert result["break_even_vs_keep"]["add"] == {"status": "none under these inputs"}


def test_keep_and_replace_plans_sum_by_hand():
    result = calculate(base())
    keep = result["plans"]["keep"]
    # Monthly: cloud storage 1.073741824 + local energy 1.46 = 2.533741824; 12 months = 30.404901888.
    assert keep["money"]["per_month_total"] == pytest.approx(2.533741824)
    assert keep["money"]["total_over_horizon"] == pytest.approx(30.404901888)
    assert keep["hours"]["work"] == 0

    replace = result["plans"]["replace"]
    assert replace["copies"] == ["viewing", "backup"]
    assert replace["full_originals_kept"] is True  # the cloud backup is a full copy
    assert replace["places"]["local"]["stored_bytes"] == 0
    # One-off 250 (as in add). Monthly: cloud 1.073741824 + NAS energy 2.92 = 3.993741824.
    # Over 12 months: 250 + 12 * 3.993741824 = 297.924901888.
    assert replace["money"]["one_off_total"] == pytest.approx(250)
    assert replace["money"]["total_over_horizon"] == pytest.approx(297.924901888)
    # Replace costs more here: upfront 250 and monthly 3.99 against keep's 2.53.
    assert result["break_even_vs_keep"]["replace"] == {"status": "none under these inputs"}


def test_free_local_space_avoids_a_purchase_and_a_short_margin_buys_one_disk():
    # Keep holds 100 GiB locally. Free 100 GiB: nothing over, no disk.
    assert calculate(without_free(100))["plans"]["keep"]["money"]["purchase"] == 0
    # Free 80 GiB: 20 GiB over = 21,474,836,480 bytes, one 1000 GB = 1e12 byte disk at 90.
    result = calculate(without_free(80))
    assert result["plans"]["keep"]["places"]["local"]["disks_to_buy"] == 1
    assert result["plans"]["keep"]["money"]["purchase"] == pytest.approx(90)


def without_free(free_gib):
    doc = base()
    doc["places"]["local"]["free_gib"] = free_gib
    return doc


def test_disk_purchase_rounds_up_to_whole_disks():
    doc = base()
    doc["originals"] = {"gib": 4000, "place": "nas"}  # 4000 GiB = 4,294,967,296,000 bytes
    doc.pop("backup")
    result = calculate(doc)
    keep = result["plans"]["keep"]
    # 4.294967296e12 / 4e12 = 1.07 -> 2 disks of 4e12 bytes, 2 * 200 = 400, 8e12 bytes bought.
    assert keep["places"]["nas"]["disks_to_buy"] == 2
    assert keep["bytes"]["purchased"] == 8_000_000_000_000
    assert keep["money"]["purchase"] == pytest.approx(400)


def test_nas_that_is_also_the_backup_is_priced_once():
    doc = base()
    doc["backup"] = {"gib": 100, "place": "nas", "kind": "full"}
    result = calculate(doc)
    add = result["plans"]["add"]
    # NAS holds 10 + 100 = 110 GiB = 118,111,600,640 bytes: one 4e12 disk, bought once at 200.
    assert add["places"]["nas"]["stored_bytes"] == 110 * GIB
    assert add["places"]["nas"]["disks_to_buy"] == 1
    assert add["money"]["purchase"] == pytest.approx(200)
    # Energy counted once per place: local 1.46 + NAS 2.92 = 4.38 a month (cloud holds nothing).
    assert add["money"]["energy_per_month"] == pytest.approx(4.38)


def test_break_even_month_for_a_monthly_saving_and_none_for_add():
    result = calculate(break_even_fixture())
    assert result["plans"]["keep"]["money"]["total_over_horizon"] == pytest.approx(24 * 10.73741824)
    assert result["break_even_vs_keep"]["replace"] == {"status": "month", "low": 5, "high": 5}
    # Add keeps the 10.73741824 cloud cost and adds nothing monthly: the saving is zero, never a break-even.
    assert result["break_even_vs_keep"]["add"] == {"status": "none under these inputs"}


def test_month_range_gives_a_range_and_says_when_some_inputs_have_none():
    doc = break_even_fixture()
    doc["months"] = {"low": 4, "high": 24}
    result = calculate(doc)
    # Keep total over 4 to 24 months: 4 * 10.73741824 = 42.94967296 up to 24 * 10.73741824 = 257.69803776.
    assert result["plans"]["keep"]["money"]["total_over_horizon"] == {
        "low": pytest.approx(42.94967296),
        "high": pytest.approx(257.69803776),
    }
    # Replace total is 50 in every combination, so it is a single value.
    assert result["plans"]["replace"]["money"]["total_over_horizon"] == pytest.approx(50)
    # At 4 months month 5 is out of reach; at 24 months it is month 5.
    assert result["break_even_vs_keep"]["replace"] == {
        "status": "month",
        "low": 5,
        "high": 5,
        "none_under_some_inputs": True,
    }
    assert result["combinations"] == 2


def test_capped_cloud_upload_gives_hours_money_and_months_under_cap():
    doc = base()
    doc["viewing"] = {"gib": 10, "place": "cloud"}
    doc["places"]["cloud"]["monthly_upload_cap_gb"] = 500
    add = calculate(doc)["plans"]["add"]
    # 10 GiB = 10,737,418,240 bytes at 40 Mbps: 10 * 2**30 * 8 / 40e6 / 3600 hours.
    assert add["hours"]["transfer"] == pytest.approx(10 * GIB * 8 / (40 * 10**6) / 3600)
    # Transfer money: 10.73741824 GB at 0.02 = 0.2147483648.
    assert add["money"]["transfer"] == pytest.approx(0.2147483648)
    # Months under the cap: 10.73741824 GB / 500 GB = 0.02147483648.
    assert add["bytes"]["transfer_months_under_monthly_cap"] == pytest.approx(0.02147483648)


def test_restores_cost_money_and_hours_and_an_unavailable_source_is_unknown():
    doc = base()
    doc["restores"] = {"per_year": 2, "gib_each": 50, "source": "backup"}
    keep = calculate(doc)["plans"]["keep"]
    # Two 50 GiB restores a year = 100 GiB = 107.3741824 GB a year; a month is 1/12 of that.
    # Retrieval at 0.03 per GB: 107.3741824 / 12 * 0.03 = 0.268435456 a month.
    # Keep monthly: 1.073741824 + 1.46 + 0.268435456 = 2.80217728; 12 months = 33.62612736.
    assert keep["money"]["restore_per_month"] == pytest.approx(0.268435456)
    assert keep["money"]["total_over_horizon"] == pytest.approx(33.62612736)
    # Restore time over 12 months: 100 GiB * 8 bits / (80e6 bits per second) / 3600.
    assert keep["hours"]["restore_over_horizon"] == pytest.approx(
        100 * GIB * 8 / (80 * 10**6) / 3600
    )

    doc["restores"]["source"] = "originals"  # replace keeps no originals
    replace = calculate(doc)["plans"]["replace"]
    assert replace["restore"] == "unavailable: originals is not kept in this plan"
    assert replace["money"]["total_over_horizon"] is None
    assert any("not kept in this plan" in reason for reason in replace["unknown"])


def test_missing_rate_and_energy_are_unknown_not_zero():
    doc = base()
    del doc["places"]["cloud"]["cloud_price_per_gb_month"]
    keep = calculate(doc)["plans"]["keep"]
    assert keep["places"]["cloud"]["stored_bytes"] == 100 * GIB  # bytes still reported
    assert keep["money"]["storage_per_month"] is None
    assert keep["money"]["per_month_total"] is None
    assert any("cloud_price_per_gb_month not given" in r for r in keep["unknown"])

    doc = base()
    del doc["places"]["local"]["watts"]
    add = calculate(doc)["plans"]["add"]
    assert add["money"]["energy_per_month"] is None
    assert any("local: watts not given" in r for r in add["unknown"])


def test_size_range_gives_low_and_high_for_each_place():
    doc = base()
    doc["originals"]["gib"] = {"low": 50, "high": 100}
    result = calculate(doc)
    assert result["plans"]["keep"]["places"]["local"]["stored_bytes"] == {
        "low": 50 * GIB,
        "high": 100 * GIB,
    }
    assert result["combinations"] == 2


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.update(encode_hour=4),  # typo: unknown key is refused, not ignored
        lambda d: d.update(months=True),
        lambda d: d.update(months={"low": 24, "high": 12}),
        lambda d: d.pop("currency"),  # a price without a currency
        lambda d: d["places"]["cloud"].pop("cloud"),
        lambda d: d["places"]["local"].update(cloud_price_per_gb_month=0.01),
        lambda d: d.update(backup={"gib": 1, "place": "cloud"}),  # kind is required
        lambda d: d["places"]["nas"].update(write_mbps=0),
    ],
)
def test_bad_assumptions_are_refused(change):
    doc = base()
    change(doc)
    with pytest.raises(ValueError):
        validate(doc)


def test_nan_in_the_file_is_refused(tmp_path):
    path = tmp_path / "assumptions.json"
    path.write_text(json.dumps(base()).replace('"months": 12', '"months": NaN'), encoding="utf-8")
    with pytest.raises(ValueError):
        load_assumptions(path)


def test_cli_prints_json_and_text(tmp_path, capsys):
    path = tmp_path / "assumptions.json"
    path.write_text(json.dumps(base()), encoding="utf-8")
    seen = []
    run_command(build_parser().parse_args(["--json", "ownership", str(path)]), seen.append)
    assert seen[0]["plans"]["replace"]["money"]["total_over_horizon"] == pytest.approx(
        297.924901888
    )

    run_command(build_parser().parse_args(["ownership", str(path)]), seen.append)
    text = capsys.readouterr().out
    assert "Replace originals after approval" in text
    assert "Break-even, add viewing copy against keeping: none under these inputs" in text
    assert format_text(seen[0]) == text.rstrip("\n")


def test_next_hour_uses_recorded_times_and_given_prices():
    # Runs like the latest one: encode 0.5 and verification 0.5 seconds per footage second, so one
    # hour of work covers one hour of footage. The footage is 2 hours, so it covers half the set.
    facts = dict.fromkeys(PARTS, "x")
    runs = [
        {"stage": stage, "seconds": 5, "source_seconds": 10, **facts}
        for stage in ("encode", "verification")
    ] * 3
    other = {"stage": "verification", "seconds": 500, "source_seconds": 10, **facts, "tool": "y"}
    result = calculate(base() | {"footage_hours": 2}, [other, *runs])
    ahead = result["next_hour"]
    plans = result["plans"]
    assert ahead["status"] == "estimate" and ahead["footage_hours"] == 1
    assert ahead["bytes_saved"] == 45 * GIB
    keep, replace = (plans[name]["money"]["total_over_horizon"] for name in ("keep", "replace"))
    assert ahead["money_saved_over_horizon"] == pytest.approx((keep - replace) / 2)
    assert "Next hour of encoding: saves 48,318,382,080 bytes" in format_text(result)

    no_price = base() | {"footage_hours": 2}
    del no_price["operator_rate_per_hour"]
    ahead = calculate(no_price, runs)["next_hour"]
    assert ahead["bytes_saved"] == 45 * GIB and ahead["money_saved_over_horizon"] is None

    for doc, observed in ((base(), runs), (base() | {"footage_hours": 2}, runs[:4])):
        ahead = calculate(doc, observed)["next_hour"]
        assert ahead["status"] == "unknown" and ahead["bytes_saved"] is None and ahead["reasons"]
