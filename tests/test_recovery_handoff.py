"""Committed handoff fixture, the standalone reader and the optional SHA-256 lists."""

import ast
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from archivebench.cli import main
from archivebench.core import fingerprint
from archivebench.recovery import export_inventory, recheck

from test_recovery import archive  # noqa: F401  (pytest fixture)

FIXTURE = Path(__file__).parent / "fixtures" / "recovery"
READER = Path(__file__).parents[1] / "docs" / "examples" / "read_recovery.py"
FIRST, SECOND, GONE = (
    f"{name}.mov.archive.mkv" for name in ("day1/C0001", "day2/C0001", "day1/C0002")
)


def read(bundle, root):
    run = subprocess.run(
        [sys.executable, "-I", str(READER), str(bundle), str(root)],
        capture_output=True,
        encoding="utf-8",
    )
    if run.returncode == 2:
        return run.stderr
    result = json.loads(run.stdout)
    assert run.returncode == (0 if result["ok"] else 1)
    return result


def both(bundle, root):
    official = recheck(bundle, root)
    del official["checked_at"]
    assert read(bundle, root) == official
    return official


def statuses(result):
    return {
        row.get("output", row.get("source")): row["status"]
        for row in result["results"]
        if row.get("group") != "companions"
    }


def tree(root):
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_reader_agrees_on_the_fixture(version, tmp_path):
    before = tree(FIXTURE)
    bundle = FIXTURE / version
    result = both(bundle, FIXTURE / "archive")
    assert statuses(result) == {
        FIRST: "match",
        SECOND: "match",
        GONE: "missing",
        "day2/C0002.mov": "keep_original",
        "day2/C0003.mov": "pending",
    }
    assert not result["ok"] and not result["complete"]
    assert result["originals_needed"] == ["day2/C0002.mov", "day2/C0003.mov"]

    # A renamed storage root, then two equal names with each other's bytes.
    moved = tmp_path / "other drive"
    shutil.copytree(FIXTURE / "archive", moved)
    assert both(bundle, moved)["counts"] == result["counts"]
    (moved / FIRST).write_bytes((moved / SECOND).read_bytes())
    swapped = both(bundle, moved)
    assert statuses(swapped)[FIRST] == "changed" and statuses(swapped)[SECOND] == "match"
    # A drive that is not there.
    assert both(bundle, tmp_path / "unplugged")["counts"]["missing"] == 3
    assert tree(FIXTURE) == before


@pytest.mark.parametrize(
    "change",
    [
        None,  # edited without a new binding
        lambda data: data.update(version=3),
        lambda data: data["files"][0].update(hash="xxh3:" + "a" * 64),
        lambda data: data["files"][0].update(output="../outside"),
        lambda data: data["companions"][0].update(output="CON"),
        lambda data: data["files"].append(data["files"][0]),
        lambda data: data["files"][3].update(output="x"),
        lambda data: data["files"][0].pop("source_hash"),
    ],
)
def test_reader_refuses_what_the_check_refuses(change, tmp_path):
    bundle = tmp_path / "bundle"
    shutil.copytree(FIXTURE / "v2", bundle)
    path = bundle / "inventory.json"
    data = json.loads(path.read_text())
    if change is None:
        data["project"] = "Other"
    else:
        del data["binding"]
        change(data)
        data["binding"] = fingerprint(data)
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        recheck(bundle, FIXTURE / "archive")
    assert isinstance(read(bundle, FIXTURE / "archive"), str)


def test_reader_does_not_use_archivebench():
    names = set()
    for node in ast.walk(ast.parse(READER.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add((node.module or ".").split(".")[0])
    assert names - set(sys.stdlib_module_names) == {"blake3"}


def check_list(path, root):
    lines = path.read_bytes().decode().split("\n")
    assert lines.pop() == ""
    for line in lines:
        value, name = line.split("  ", 1)
        assert hashlib.sha256((root / name).read_bytes()).hexdigest() == value
    if tool := shutil.which("sha256sum"):
        subprocess.run([tool, "-c", str(path.absolute())], cwd=root, check=True)
    return [line.split("  ", 1)[1] for line in lines]


def test_optional_sha256_lists(archive, tmp_path, monkeypatch, capsys):  # noqa: F811
    from archivebench.hashes import file_hash

    # One BLAKE3 record and one older SHA-256 record, plus a companion with spaces in its name.
    manifest = json.loads((archive / "archive-manifest.json").read_text())
    manifest["records"][1]["output_hash"] = file_hash(archive / "cam/1.mov.archive.mkv")
    (archive / "archive-manifest.json").write_text(json.dumps(manifest))
    (tmp_path / "my edit é.drp").write_bytes(b"project")

    plain = tmp_path / "plain"
    export_inventory(archive, plain, "Project")
    assert not list(plain.glob("*.sha256"))

    bundle = tmp_path / "bundle"
    argv = ["archivebench", "recovery", "export", str(archive), str(bundle), "--sha256-list"]
    argv += ["--project", "Project", "--assets-from", str(tmp_path), "--asset", "my edit é.drp"]
    monkeypatch.setattr(sys, "argv", argv)
    main()
    capsys.readouterr()
    assert check_list(bundle / "archive.sha256", archive) == [
        "cam/0.mov.archive.mkv",
        "cam/1.mov.archive.mkv",
    ]
    assert check_list(bundle / "companions.sha256", bundle / "companions") == ["my edit é.drp"]
    keys = [set(json.loads((b / "inventory.json").read_text())) for b in (plain, bundle)]
    assert keys[0] == keys[1]


@pytest.mark.parametrize("damage", ["changed", "missing"])
def test_no_sha256_list_of_a_damaged_archive(archive, tmp_path, damage):  # noqa: F811
    file = archive / "cam/1.mov.archive.mkv"
    file.write_bytes(b"new") if damage == "changed" else file.unlink()
    bundle = tmp_path / "bundle"
    with pytest.raises(ValueError, match="without --sha256-list"):
        export_inventory(archive, bundle, "Project", sha256_list=True)
    assert not list(bundle.iterdir())
