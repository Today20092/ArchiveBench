from archivebench import core, hardware
from archivebench.telemetry import (
    TelemetrySampler,
    aggregate_telemetry,
    detect_fps_drift,
    parse_nvidia_csv,
    snapshot_sensors,
)


def test_parse_nvidia_csv_detects_normal_and_throttled():
    normal = "0, NVIDIA GeForce RTX 3070 Ti, 62, 1890, 148.5, Not Active, Not Active, Not Active\n"
    parsed = parse_nvidia_csv(normal)
    assert len(parsed) == 1
    assert parsed[0]["temp_c"] == 62.0
    assert parsed[0]["sm_mhz"] == 1890.0
    assert parsed[0]["power_w"] == 148.5
    assert parsed[0]["throttled"] is False
    assert parsed[0]["throttle_reasons"] == []

    throttled = "0, NVIDIA GeForce RTX 3070 Ti, 86, 1140, 210.0, Not Active, Active, Active\n"
    tp = parse_nvidia_csv(throttled)
    assert tp[0]["throttled"] is True
    assert set(tp[0]["throttle_reasons"]) == {"hw_thermal_slowdown", "sw_power_cap"}


def test_detect_fps_drift():
    steady = [(i * 3.0, 60.0) for i in range(8)]
    res = detect_fps_drift(steady)
    assert res["evaluated"] is True
    assert res["throttled"] is False

    dropping = [(i * 3.0, fps) for i, fps in enumerate([60, 59, 55, 50, 46, 44, 42, 40])]
    drop_res = detect_fps_drift(dropping)
    assert drop_res["evaluated"] is True
    assert drop_res["throttled"] is True
    assert drop_res["drop_ratio"] > 0.15

    short = [(i * 1.0, 60.0) for i in range(8)]
    short_res = detect_fps_drift(short)
    assert short_res["evaluated"] is False
    assert short_res["throttled"] is False


def test_snapshot_sensors_graceful_when_no_tools(monkeypatch):
    monkeypatch.setattr("archivebench.telemetry.shutil.which", lambda _name: None)
    monkeypatch.setattr("archivebench.telemetry._linux_cpu_temp_c", lambda: None)
    monkeypatch.setattr("archivebench.telemetry._macos_thermal_level", lambda: None)
    snap = snapshot_sensors()
    assert snap["available"] is False
    assert snap["throttled"] is False
    assert snap["gpus"] == []


def test_telemetry_sampler_and_aggregate(monkeypatch):
    seq = iter(
        [
            {
                "available": True,
                "gpus": [{"temp_c": 55.0, "sm_mhz": 1800.0, "power_w": 110.0}],
                "cpu_temp_c": None,
                "throttle_reasons": [],
            },
            {
                "available": True,
                "gpus": [{"temp_c": 68.0, "sm_mhz": 1650.0, "power_w": 195.0}],
                "cpu_temp_c": None,
                "throttle_reasons": ["sw_power_cap"],
            },
        ]
    )
    fallback = {
        "available": True,
        "gpus": [{"temp_c": 64.0, "sm_mhz": 1700.0, "power_w": 150.0}],
        "cpu_temp_c": None,
        "throttle_reasons": [],
    }
    monkeypatch.setattr(
        "archivebench.telemetry.snapshot_sensors",
        lambda: next(seq, fallback),
    )
    with TelemetrySampler(interval=10.0) as sampler:
        pass
    assert sampler.summary["samples"] >= 2
    assert sampler.summary["peak_gpu_temp_c"] == 68.0
    assert sampler.summary["peak_gpu_power_w"] == 195.0
    assert sampler.summary["throttled"] is True
    merged = aggregate_telemetry([sampler.summary])
    assert merged["peak_gpu_temp_c"] == 68.0
    assert "sw_power_cap" in merged["throttle_reasons"]


def test_core_machine_excludes_volatile_telemetry():
    inv = hardware.inventory()
    env = core.machine(inv)
    assert "telemetry" not in env
    assert "temp_c" not in env
