"""Rules of a client that are part of one archive job, on one-second generated clips."""

import json
import shutil
import sys

import pytest
from test_acceptance import completed_job
from test_clients import CLIENT_A, preset, rules_file
from test_ui_server import _req, live_server  # noqa: F401  (pytest fixture)

from archivebench import cli, clients
from archivebench.acceptance import inspect_acceptance, record_acceptance
from archivebench.archive import DetailedError, cleanup
from archivebench.core import save
from archivebench.jobs import create_job, resume_destination, run_job
from archivebench.selection import selected_job


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def footage(tmp_path_factory):
    """One clip, made once: `completed_job` also proves that it can be archived."""
    return completed_job(tmp_path_factory.mktemp("clip"))[0]


@pytest.fixture
def project(tmp_path, footage):
    return shutil.copytree(footage, tmp_path / "source")


def create(monkeypatch, capsys, tmp_path, project, *rules, document=None, name="job.json", more=()):
    """`job create` as a person runs it; the rules file is gone afterwards."""
    save(tmp_path / "preset.json", document or preset(30))
    args = ["--source", project, "--output", tmp_path / "output", *more]
    args += ["--preset", tmp_path / "preset.json"]
    if rules:
        args += ["--client-rules", rules_file(tmp_path / "SmithSecret.json", *rules)]
    command = ["archivebench", "--json", "job", "create", tmp_path / name, *args]
    monkeypatch.setattr(sys, "argv", [*map(str, command)])
    cli.main()
    capsys.readouterr()
    (tmp_path / "SmithSecret.json").unlink(missing_ok=True)
    return tmp_path / name


def archived(tmp_path, project, **rules):
    """A finished, accepted job: everything cleanup asks for, except what the rules say."""
    job = create_job(project, tmp_path / "output", preset(30))
    if rules:
        clients.bind(job, rules)
    save(tmp_path / "job.json", job)
    run_job(tmp_path / "job.json", True, accept_uncertain_suitability=True)
    accept(tmp_path / "output")
    return tmp_path / "output"


def accept(output):
    record_acceptance(output, "quality-tradeoff", "accept", "Test user", note="Generated clip")


def refused(call, *args, **options):
    with pytest.raises(ValueError) as caught:
        call(*args, **options)
    return caught.value


def edit(path, change):
    value = load(path)
    change(value)
    save(path, value)


# --- Creating.


@pytest.mark.parametrize("more", [(), ("--container", "mov"), ("--pick", "clip.mkv=smaller")])
def test_a_job_keeps_the_strictest_rules_but_not_who_they_are_for(
    tmp_path, project, monkeypatch, capsys, more
):
    rules = [("minimum_vmaf", 80), ("minimum_vmaf", 95), ("keep_originals", True)]
    path = create(monkeypatch, capsys, tmp_path, project, *rules, more=more)
    assert load(path)["client_rules"]["rules"] == {"minimum_vmaf": 95, "keep_originals": True}
    text = path.read_text(encoding="utf-8")
    assert CLIENT_A not in text and "SmithSecret" not in text


@pytest.mark.parametrize("more", [(), ("--container", "mov")])
def test_without_the_option_the_job_is_the_same_as_before(
    tmp_path, project, monkeypatch, capsys, more
):
    plain = load(create(monkeypatch, capsys, tmp_path, project, name="a.json", more=more))
    ruled = create(
        monkeypatch, capsys, tmp_path, project, ("no_sharing", True), name="b.json", more=more
    )
    assert "client_rules" not in plain
    assert plain == {k: v for k, v in load(ruled).items() if k != "client_rules"}


def test_an_unreadable_rules_file_makes_no_job(tmp_path, project, monkeypatch, capsys):
    with pytest.raises(SystemExit):
        create(monkeypatch, capsys, tmp_path, project, ("keep_everything", True))
    assert not (tmp_path / "job.json").exists()


def test_a_started_job_keeps_its_rules_when_it_is_created_again(tmp_path, project):
    output = archived(tmp_path, project, keep_originals=True)
    saved = load(output / "archive-job.json")
    again = create_job(project, output, preset(30))
    assert resume_destination(again) == saved
    clients.bind(again, {"keep_originals": True})
    assert resume_destination(again) == saved
    looser = create_job(project, output, preset(30))
    clients.bind(looser, {"no_sharing": True})
    assert "rules" in str(refused(resume_destination, looser))


def test_rules_cannot_join_a_job_that_started_without_them(tmp_path, project):
    output = archived(tmp_path, project)
    names = ["clip.mkv"]
    rules = {"keep_originals": True}
    refused(selected_job, project, output, preset(30), names, {}, client_rules=rules)
    job = create_job(project, output, preset(30))
    clients.bind(job, rules)
    assert "rules" in str(refused(resume_destination, job))


# --- Inspecting and running.


@pytest.mark.parametrize(
    ("rule", "document", "verdict"),
    [
        (("no_fewer_pixels", True), preset(30, "720p"), "refused"),
        (("minimum_vmaf", 90), preset(30), "unknown"),
    ],
)
def test_a_broken_or_unknown_rule_stops_the_run_before_any_file(
    tmp_path, project, monkeypatch, capsys, rule, document, verdict
):
    path = create(monkeypatch, capsys, tmp_path, project, rule, document=document)
    plan = run_job(path, accept_uncertain_suitability=True)
    assert (plan["client_rules"]["verdict"], plan["client_rules"]["ok"]) == (verdict, False)
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["archivebench", "--json", "job", "inspect", str(path)])
    cli.main()
    assert json.loads(capsys.readouterr().out)["client_rules"] == plan["client_rules"]
    before = sorted(tmp_path.rglob("*"))
    error = refused(run_job, path, True, accept_uncertain_suitability=True)
    assert rule[0] in str(error) and error.details["cause"] == "client_rule"
    assert sorted(tmp_path.rglob("*")) == before


def test_a_job_that_fits_its_rules_runs(tmp_path, project):
    output = archived(tmp_path, project, keep_originals=True, no_fewer_pixels=True)
    assert [row["status"] for row in load(output / "archive-manifest.json")["records"]] == [
        "verified"
    ]


# --- Cleanup.


def test_keep_originals_stops_every_way_to_clean_up(tmp_path, project):
    output = archived(tmp_path, project, keep_originals=True)
    original = str(project / "clip.mkv")
    for options in (
        {"execute": False, "reviewed": False},
        {"execute": True, "reviewed": True},
        {"execute": True, "reviewed": True, "selected_sources": [original]},
        {"execute": True, "reviewed": True, "preview_id": "0" * 16},
    ):
        error = refused(cleanup, output, **options)
        assert isinstance(error, DetailedError) and error.details["cause"] == "client_rule"
    state = inspect_acceptance(output)
    assert state["mapping"] and state["eligible"] == []
    assert (project / "clip.mkv").exists()


def test_the_web_ui_refuses_at_preview_and_at_execution(
    tmp_path,
    project,
    live_server,  # noqa: F811
):
    base, state, _ = live_server
    output = archived(tmp_path, project, keep_originals=True)
    body = {"output_root": str(output)}
    delete = {
        "confirmation": "DELETE ORIGINALS",
        "reviewed": True,
        "selected_sources": [str(project / "clip.mkv")],
        "binding": inspect_acceptance(output)["binding"],
    }
    for path, value in (("preview", body), ("execute", body | delete)):
        code, answer = _req(
            f"{base}/api/cleanup/{path}", method="POST", body=value, token=state.csrf_token
        )
        assert code == 400 and "keep_originals" in answer["error"]
    assert (project / "clip.mkv").exists()


def in_manifest(change):
    return lambda output: edit(output / "archive-manifest.json", lambda m: change(m["job"]))


@pytest.mark.parametrize(
    "tamper",
    [
        in_manifest(lambda job: job["client_rules"]["rules"].update(keep_originals=False)),
        in_manifest(lambda job: job["client_rules"]["rules"].pop("keep_originals")),
        in_manifest(lambda job: job["client_rules"].pop("seal")),
        in_manifest(lambda job: job.pop("client_rules")),
        lambda output: edit(output / "archive-manifest.json", lambda m: m.pop("job")),
        in_manifest(lambda job: clients.bind(job, {})),
    ],
)
def test_an_edited_snapshot_never_deletes(tmp_path, project, tamper):
    output = archived(tmp_path, project, keep_originals=True)
    tamper(output)
    # Accepting again binds the acceptance to the edited job.
    try:
        accept(output)
    except ValueError:
        pass
    refused(cleanup, output, False, False)
    refused(cleanup, output, True, True)
    assert (project / "clip.mkv").exists()


def test_an_edited_job_file_does_not_run(tmp_path, project):
    job = create_job(project, tmp_path / "output", preset(30, "720p"))
    clients.bind(job, {"no_fewer_pixels": True})
    save(tmp_path / "job.json", job)
    edit(tmp_path / "job.json", lambda job: job["client_rules"]["rules"].clear())
    assert "changed" in str(refused(run_job, tmp_path / "job.json"))
    refused(run_job, tmp_path / "job.json", True, accept_uncertain_suitability=True)
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("rules", [{}, {"no_fewer_pixels": True}])
def test_without_keep_originals_cleanup_works_as_before(tmp_path, project, rules):
    output = archived(tmp_path, project, **rules)
    state, preview = inspect_acceptance(output), cleanup(output, False, False)
    assert "client_rule" not in state and len(state["eligible"]) == 1
    assert cleanup(output, True, True, preview_id=preview["preview_id"])["deleted"]
    assert not (project / "clip.mkv").exists()
