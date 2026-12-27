"""Committed handoff fixture, the standalone reader and the optional SHA-256 lists."""

import ast
import hashlib
import json
import shutil
import subprocess
import sys
import unicodedata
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


def test_reader_agrees_on_names_that_differ_by_case_or_accents(tmp_path):
    # Two rows whose names differ only by letter case, and one with a composed accent.
    content = (FIXTURE / "archive" / SECOND).read_bytes()
    names = ["Clip.mov", "clip.mov", unicodedata.normalize("NFC", "Caf\u00e9.mov")]
    bundle, root = tmp_path / "bundle", tmp_path / "archive"
    shutil.copytree(FIXTURE / "v2", bundle)
    data = json.loads((bundle / "inventory.json").read_text())
    del data["binding"]
    row = data["files"][1]
    data["files"] = [row | {"source": n, "output": f"{n}.archive.mkv"} for n in names]
    data["binding"] = fingerprint(data)
    (bundle / "inventory.json").write_text(json.dumps(data))
    root.mkdir()
    upper, lower, accented = (root / f"{n}.archive.mkv" for n in names)
    upper.write_bytes(content)
    decomposed = root / unicodedata.normalize("NFD", accented.name)
    decomposed.write_bytes(content)

    def found():
        rows = both(bundle, root)["results"]
        return [(r["status"], r.get("found_as")) for r in rows if r.get("group") != "companions"]

    # The exact file of one row never stands in for the other.
    accent = ("match", decomposed.name)
    assert found() == [("match", None), ("missing", None), accent]
    # A third spelling belongs to whichever row comes first, and to only one.
    upper.rename(root / "CLIP.mov.archive.mkv")
    assert found() == [("match", "CLIP.mov.archive.mkv"), ("missing", None), accent]
    lower.write_bytes(b"other")
    if not (root / upper.name).exists():  # this disk keeps letter case
        assert found() == [("match", "CLIP.mov.archive.mkv"), ("changed", None), accent]


def test_sha256_list_names_the_file_on_this_disk(archive, tmp_path):  # noqa: F811
    (archive / "cam/0.mov.archive.mkv").rename(archive / "cam/0.MOV.archive.mkv")
    bundle = tmp_path / "bundle"
    export_inventory(archive, bundle, "Project", sha256_list=True)
    assert check_list(bundle / "archive.sha256", archive) == [
        "cam/0.MOV.archive.mkv",
        "cam/1.mov.archive.mkv",
    ]
    assert both(bundle, archive)["results"][0]["found_as"] == "cam/0.MOV.archive.mkv"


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
