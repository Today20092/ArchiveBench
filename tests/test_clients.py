"""Two clients with the same footage and the same file names, from generated records only."""

import json
import sys

import pytest
from test_acceptance import completed_job
from test_evidence import CLIENT_A, CLIENT_B, PRIVATE, run_record, sha, trial, write_job, write_run

from archivebench import cli, clients, evidence
from archivebench.acceptance import record_acceptance
from archivebench.archive import DetailedError, cleanup
from archivebench.core import save
from archivebench.presets import make_preset


@pytest.fixture(autouse=True)
def private_folder(tmp_path, monkeypatch):
    folder = tmp_path / "app data"
    monkeypatch.setenv("ARCHIVEBENCH_PROFILE_PATH", str(folder / "eye-profile.json"))
    return folder


def rules_file(path, *rules, client=CLIENT_A, **changes):
    listed = [{"rule": name, "value": value} for name, value in rules]
    save(path, {"type": "client-rules", "version": 1, "client": client, "rules": listed} | changes)
    return path


def preset(quality=24, resolution="original", **measured):
    return make_preset(
        {
            "type": "archive-settings",
            "version": 2,
            "encoder": "libx265",
            "quality": quality,
            "pixel_format": "source",
            "resolution": resolution,
            **measured,
        }
    )


VALIDATED = {"evidence_status": "validated", "vmaf": 96.5, "validation_vmaf": 95.2}


def job(path, base, exceptions=()):
    value = {"version": 1, "type": "archive-job", "source_root": PRIVATE, "output_root": "out"}
    save(path, value | {"preset": base, "exceptions": list(exceptions)})
    return path


def cleanup_preview(path, files=1):
    listed = [{"source": f"{PRIVATE}\\C{n}.mov"} for n in range(files)]
    value = {"executed": False, "preview_id": "0" * 16, "files": listed, "deleted": []}
    save(path, value | {"reclaimable_bytes": 2000 * files})
    return path


def reviewed_run(folder, name, quality, decision, encoder="libx265", **changes):
    """One reviewed and one unreviewed trial of the same clip; all names are the same each time."""
    done = trial(name, 10.125, encoder, quality, vmaf=95.5678)
    write_run(folder, run_record([done, trial(f"{name} 2", 11.5, encoder, quality + 1)], **changes))
    review = {
        "trial": done["id"],
        "decision": decision,
        "reviewer": "SmithSecret reviewer",
        "note": f"{PRIVATE} looks soft",
        "method": "native",
        "interval": {"start": 3.0, "seconds": 5.0},
        "candidate": {"path": f"{PRIVATE}\\a.mkv", "sha256": sha(name)},
        "time": "2026-12-26T09:00:00+00:00",
    }
    save(folder / "visual-reviews.json", [review])
    return folder


def refusal(call, *args):
    with pytest.raises((ValueError, OSError)) as caught:
        call(*args)
    return str(caught.value), getattr(caught.value, "details", None)


# --- Rules.


@pytest.mark.parametrize(
    ("rule", "base", "verdict"),
    [
        (("no_fewer_pixels", True), preset(), "fits"),
        (("no_fewer_pixels", True), preset(resolution="1080p"), "refused"),
        (("no_fewer_pixels", False), preset(resolution="1080p"), "fits"),
        (("minimum_vmaf", 95), preset(**VALIDATED), "fits"),
        (("minimum_vmaf", 96), preset(**VALIDATED), "refused"),
        (("minimum_vmaf", 90), preset(), "unknown"),
        (("minimum_vmaf", 90), preset(vmaf=96, evidence_status="provisional"), "unknown"),
        (("minimum_vmaf", 90), preset(vmaf=80, evidence_status="provisional"), "refused"),
        (("minimum_vmaf", 90), preset(vmaf=80, evidence_status="unmeasured-resolution"), "unknown"),
        (("keep_originals", True), preset(), "fits"),
        (("no_sharing", True), preset(), "fits"),
    ],
)
def test_a_job_is_checked_against_each_rule(tmp_path, rule, base, verdict):
    result = clients.check(rules_file(tmp_path / "r.json", rule), job(tmp_path / "j.json", base))
    assert (result["verdict"], result["ok"]) == (verdict, verdict == "fits")


def test_every_file_exception_is_checked_too(tmp_path):
    smaller = {"path": "day/C1.mov", "action": "other-resolution", "preset": preset(24, "720p")}
    kept = {"path": "day/C2.mov", "action": "keep-original"}
    plan = job(tmp_path / "j.json", preset(), [smaller, kept])
    result = clients.check(rules_file(tmp_path / "r.json", ("no_fewer_pixels", True)), plan)
    assert result["verdict"] == "refused"
    assert [(row["file"], row["status"]) for row in result["findings"]] == [
        (None, "met"),
        ("day/C1.mov", "broken"),
    ]


def test_a_cleanup_preview_cannot_pass_keep_originals_or_an_unproven_floor(tmp_path):
    plan = cleanup_preview(tmp_path / "cleanup.json")
    keep = rules_file(tmp_path / "keep.json", ("keep_originals", True))
    assert clients.check(keep, plan)["verdict"] == "refused"
    assert clients.check(keep, cleanup_preview(tmp_path / "none.json", 0))["verdict"] == "fits"
    floor = rules_file(tmp_path / "floor.json", ("minimum_vmaf", 80))
    assert clients.check(floor, plan)["verdict"] == "unknown"


def test_a_real_job_and_cleanup_preview_are_recognized(tmp_path):
    """The two documents ArchiveBench writes itself, from a one-second generated clip."""
    source, output = completed_job(tmp_path)
    record_acceptance(output, "quality-tradeoff", "accept", "Test user", note="Generated clip")
    preview = tmp_path / "cleanup.json"
    save(preview, cleanup(output, False, False))
    rules = rules_file(tmp_path / "r.json", ("keep_originals", True))
    assert clients.check(rules, tmp_path / "job.json")["verdict"] == "fits"
    result = clients.check(rules, preview)
    assert (result["plan"], result["verdict"]) == ("cleanup", "refused")
    assert list(source.iterdir())


def test_conflicting_rules_are_shown_and_the_stricter_one_applies(tmp_path):
    rules = [("minimum_vmaf", 97), ("minimum_vmaf", 80), ("no_fewer_pixels", False)]
    path = rules_file(tmp_path / "r.json", *rules, ("no_fewer_pixels", True))
    result = clients.check(path, job(tmp_path / "j.json", preset(24, "1080p", **VALIDATED)))
    assert result["conflicts"] == [
        {"rule": "minimum_vmaf", "values": [97, 80], "applied": 97},
        {"rule": "no_fewer_pixels", "values": [False, True], "applied": True},
    ]
    assert {row["status"] for row in result["findings"]} == {"broken"}


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        "[]",
        '{"type": "client-rules", "version": 2, "client": "A", "rules": []}',
        '{"type": "client-rules", "version": 1, "client": "A", "rules": {}}',
        '{"type": "client-rules", "version": 1, "client": "A", "rules": [], "rule": 1}',
        '{"type": "client-rules", "version": 1, "client": 5, "rules": []}',
        '{"type": "client-rules", "version": 1, "client": "A", "rules": [], "rules": []}',
        *(
            '{"type": "client-rules", "version": 1, "client": "A", "rules": [%s]}' % rule
            for rule in (
                '{"rule": "keep_everything", "value": true}',
                '{"rule": ["keep_originals"], "value": true}',
                '{"rule": "keep_originals"}',
                '{"rule": "keep_originals", "value": "yes"}',
                '{"rule": "keep_originals", "value": 1}',
                '{"rule": "keep_originals", "value": true, "value": false}',
                '{"rule": "minimum_vmaf", "value": true}',
                '{"rule": "minimum_vmaf", "value": 101}',
                '{"rule": "minimum_vmaf", "value": NaN}',
            )
        ),
    ],
)
def test_an_unreadable_or_unknown_rule_stops_everything(tmp_path, text):
    path = tmp_path / "r.json"
    path.write_text(text, encoding="utf-8")
    plan = job(tmp_path / "j.json", preset())
    for call, args in ((clients.check, (path, plan)), (clients.share, (path,))):
        message, details = refusal(call, *args)
        assert message and details["cause"] == "client_rules_unreadable"


def test_files_written_by_windows_tools_are_read(tmp_path):
    """Notepad adds a byte order mark, and `>` in Windows PowerShell writes UTF-16."""
    rules = rules_file(tmp_path / "r.json", ("keep_originals", True))
    plan = job(tmp_path / "j.json", preset())
    rules.write_bytes(b"\xef\xbb\xbf" + rules.read_bytes())
    plan.write_text(plan.read_text(encoding="utf-8"), encoding="utf-16")
    assert clients.check(rules, plan)["ok"]


def test_another_document_is_not_a_plan(tmp_path):
    other = tmp_path / "other.json"
    save(other, {"type": "archive-preset"})
    refusal(clients.check, rules_file(tmp_path / "r.json"), other)


# --- Sharing.


def test_a_share_holds_only_the_listed_fields_of_reviewed_observations(tmp_path):
    evidence.import_evidence(
        CLIENT_A,
        [
            reviewed_run(tmp_path / "run", "a", 24, "accept"),
            write_job(tmp_path / "job", ["verified"]),
        ],
    )
    preview = clients.share(rules_file(tmp_path / "r.json"))
    [row] = preview["file"]["observations"]
    assert set(row) == set(preview["fields"])
    assert (row["quality"], row["decisions"], row["vmaf"]) == (24, ["accept"], 95.5)
    text = json.dumps(preview["file"])
    for secret in ("Smith", "Secret", "clip", "Clients", "sample", "2026", "source-", "10.125"):
        assert secret not in text
    [stored] = evidence.export([CLIENT_A])["scopes"]
    hashes = set(evidence._hashes(stored)) | {d["document"] for d in stored["documents"]}
    assert hashes and not any(value in text for value in hashes)


def test_a_file_is_written_only_for_the_approved_preview(tmp_path):
    rules, target = rules_file(tmp_path / "r.json"), tmp_path / "share.json"
    evidence.import_evidence(CLIENT_A, [reviewed_run(tmp_path / "one", "a", 24, "accept")])
    preview = clients.share(rules, target)
    assert not preview["executed"] and not target.exists()
    evidence.import_evidence(CLIENT_A, [reviewed_run(tmp_path / "two", "b", 30, "reject")])
    assert refusal(clients.share, rules, target, preview["preview_id"])[1]["cause"] == (
        "preview_changed"
    )
    assert not target.exists()
    preview = clients.share(rules, target)
    assert clients.share(rules, target, preview["preview_id"])["executed"]
    assert json.loads(target.read_text(encoding="utf-8")) == preview["file"]
    before = target.read_bytes()
    refusal(clients.share, rules, target, preview["preview_id"])
    assert target.read_bytes() == before


def test_an_approval_for_one_client_does_not_work_for_another(tmp_path):
    run = reviewed_run(tmp_path / "run", "a", 24, "accept")
    for client in (CLIENT_A, CLIENT_B):
        evidence.import_evidence(client, [run])
    mine = clients.share(rules_file(tmp_path / "a.json"))
    theirs = rules_file(tmp_path / "b.json", client=CLIENT_B)
    assert mine["file"] == clients.share(theirs)["file"]
    refusal(clients.share, theirs, tmp_path / "share.json", mine["preview_id"])
    assert not (tmp_path / "share.json").exists()


def test_a_no_sharing_rule_wins_over_an_approval(tmp_path):
    evidence.import_evidence(CLIENT_A, [reviewed_run(tmp_path / "run", "a", 24, "accept")])
    rules, target = rules_file(tmp_path / "r.json"), tmp_path / "share.json"
    approved = clients.share(rules)["preview_id"]
    rules_file(rules, ("no_sharing", False), ("no_sharing", True))
    assert refusal(clients.share, rules, target, approved)[1]["cause"] == "client_rule"
    assert not target.exists()


def test_nothing_reviewed_means_nothing_to_share(tmp_path):
    folder = write_run(tmp_path / "run", run_record([trial("a", 10.125)]))
    evidence.import_evidence(CLIENT_A, [folder])
    preview = clients.share(rules_file(tmp_path / "r.json"))
    assert (preview["file"]["observations"], preview["not_reviewed"]) == ([], 1)
    refusal(clients.share, tmp_path / "r.json", tmp_path / "share.json", str(preview["preview_id"]))


def test_a_corrected_fact_is_shared_as_corrected_and_marked(tmp_path):
    evidence.import_evidence(CLIENT_A, [reviewed_run(tmp_path / "run", "a", 24, "accept")])
    [document] = evidence.list_documents(CLIENT_A)["documents"]
    key, rules = document["document"], rules_file(tmp_path / "r.json")
    approved = clients.share(rules)["preview_id"]
    evidence.correct(CLIENT_A, key, "facts.settings.quality", 22, "trials/1")
    made = evidence.correct(CLIENT_A, key, "facts.values.vmaf", None, "trials/1")
    [row] = clients.share(rules)["file"]["observations"]
    assert (row["quality"], row["vmaf"], row["corrected"]) == (22, None, ["quality", "vmaf"])
    refusal(clients.share, rules, tmp_path / "share.json", approved)
    evidence.retract(CLIENT_A, key, made["id"])
    [row] = clients.share(rules)["file"]["observations"]
    assert (row["vmaf"], row["corrected"]) == (95.5, ["quality"])
    evidence.correct(CLIENT_A, key, "status", None, "reviews/1")
    assert clients.share(rules)["file"]["observations"] == []


def test_one_encode_in_two_snapshots_is_shared_once(tmp_path):
    first = reviewed_run(tmp_path / "one", "a", 24, "accept")
    second = reviewed_run(tmp_path / "two", "a", 24, "accept", status="interrupted")
    assert evidence.import_evidence(CLIENT_A, [first, second])["results"] == {"imported": 2}
    assert len(clients.share(rules_file(tmp_path / "r.json"))["file"]["observations"]) == 1


# --- Isolation.


def test_nothing_of_one_client_shows_in_anything_of_the_other(tmp_path, monkeypatch, capsys):
    """Everything one client can see is the same with and without the other's evidence."""
    evidence.import_evidence(
        CLIENT_A,
        [
            reviewed_run(tmp_path / "A" / "run", "a", 24, "accept"),
            write_job(tmp_path / "A" / "job", ["verified", "failed"]),
        ],
    )
    [document, _] = evidence.list_documents(CLIENT_A)["documents"]
    rules = rules_file(tmp_path / "a.json", ("minimum_vmaf", 90))
    plan = job(tmp_path / "plan.json", preset(24, "1080p", **VALIDATED))
    # Named before it exists, so that the errors can be compared.
    stranger = rules_file(tmp_path / "b.json", ("no_fewer_pixels", True), client=CLIENT_B)

    def cli_run(*args):
        monkeypatch.setattr(sys, "argv", ["archivebench", "--json", *map(str, args)])
        try:
            cli.main()
        except SystemExit:
            pass
        return capsys.readouterr()

    def seen_by_a(other_document):
        scope = ("--scope", CLIENT_A)
        missing = cli_run("evidence", "inspect", *scope, other_document)
        assert missing.err
        return [
            cli_run("evidence", "list", *scope),
            cli_run("evidence", "inspect", *scope, document["document"]),
            cli_run("evidence", "export", *scope),
            cli_run("evidence", "forget", *scope),
            missing,
            cli_run("evidence", "retract", *scope, document["document"], "1"),
            cli_run("client", "share", "--rules", rules),
            cli_run("client", "share", "--rules", rules, "--execute", "--preview-id", "0" * 16),
            cli_run("client", "check", plan, "--rules", rules),
        ]

    alone = seen_by_a("0" * 16)
    assert refusal(clients.share, stranger)[1]["cause"] == "unknown_scope"
    evidence.import_evidence(
        CLIENT_B,
        [
            reviewed_run(tmp_path / "B" / "run", "b", 31, "reject", "libsvtav1"),
            write_job(tmp_path / "B" / "job", ["verified", "verified"]),
        ],
    )
    theirs = evidence.list_documents(CLIENT_B)["documents"][0]["document"]
    evidence.correct(CLIENT_B, theirs, "facts.settings.quality", 33, "trials/1")
    assert seen_by_a(theirs) == [
        *alone[:4],
        # The command that failed is the only place that may repeat what was typed.
        alone[4]._replace(err=alone[4].err.replace("0" * 16, theirs)),
        *alone[5:],
    ]
    # The same plan, with opposing policies.
    assert clients.check(rules, plan)["ok"]
    assert not clients.check(stranger, plan)["ok"]
    [row] = clients.share(stranger)["file"]["observations"]
    assert (row["encoder"], row["quality"], row["decisions"]) == ("libsvtav1", 33, ["reject"])


def test_a_removed_client_leaves_the_other_and_shares_nothing_more(tmp_path):
    for client, name in ((CLIENT_A, "a"), (CLIENT_B, "b")):
        folder = reviewed_run(tmp_path / client, name, 24, "accept")
        evidence.import_evidence(client, [folder])
    rules = [
        rules_file(tmp_path / f"{client}.json", client=client) for client in (CLIENT_A, CLIENT_B)
    ]
    kept = clients.share(rules[1])
    evidence.forget(CLIENT_A, evidence.forget(CLIENT_A)["preview_id"])
    assert refusal(clients.share, rules[0])[1]["cause"] == "unknown_scope"
    assert clients.share(rules[1]) == kept


def test_commands_ask_for_approval_and_fail_on_a_refused_plan(tmp_path, monkeypatch, capsys):
    evidence.import_evidence(CLIENT_A, [reviewed_run(tmp_path / "run", "a", 24, "accept")])
    rules, target = rules_file(tmp_path / "r.json", ("no_fewer_pixels", True)), tmp_path / "s.json"

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["archivebench", "--json", "client", *map(str, args)])
        cli.main()
        return json.loads(capsys.readouterr().out)

    with pytest.raises(SystemExit) as stopped:
        run("check", job(tmp_path / "j.json", preset(24, "720p")), "--rules", rules)
    assert stopped.value.code == 1
    assert json.loads(capsys.readouterr().out)["verdict"] == "refused"
    preview = run("share", "--rules", rules, "--output", target)
    [command] = preview["next_commands"]
    assert not command["ready"] and command["needs"] and not target.exists()
    share = ("share", "--rules", rules, "--output", target, "--execute")
    with pytest.raises(SystemExit):
        run(*share)
    capsys.readouterr()
    assert run(*share, "--preview-id", preview["preview_id"])["executed"] and target.exists()


def test_the_refusal_says_which_rule_stopped_it(tmp_path):
    with pytest.raises(DetailedError, match="keep_everything"):
        clients.load_rules(rules_file(tmp_path / "r.json", ("keep_everything", True)))
