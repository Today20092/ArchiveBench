import pytest


@pytest.fixture(autouse=True)
def private_timing_history(tmp_path_factory, monkeypatch):
    """Archive runs in tests must not add to the timing history of this computer."""
    path = tmp_path_factory.mktemp("timing") / "timing.jsonl"
    monkeypatch.setenv("ARCHIVEBENCH_TIMING_PATH", str(path))
