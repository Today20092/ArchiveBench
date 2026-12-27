import pytest


@pytest.fixture(autouse=True)
def private_timing_history(tmp_path_factory, monkeypatch):
    """Archive runs in tests must not add to the timing history of this computer."""
    path = tmp_path_factory.mktemp("timing") / "timing.jsonl"
    monkeypatch.setenv("ARCHIVEBENCH_TIMING_PATH", str(path))


@pytest.fixture(autouse=True)
def private_project_list(tmp_path_factory, monkeypatch):
    """The Web UI in tests must not add to the project list of this computer."""
    path = tmp_path_factory.mktemp("projects") / "projects.json"
    monkeypatch.setattr("archivebench.projects.registry_path", lambda: path)
