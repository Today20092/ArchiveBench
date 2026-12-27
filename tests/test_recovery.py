import json
import shutil
import sys

import pytest

from archivebench.cli import main
from archivebench.core import digest, fingerprint
from archivebench.hashes import file_hash
from archivebench.jobs import create_job
from archivebench.recovery import export_inventory, history, recheck


@pytest.fixture
def archive(tmp_path):
    source = tmp_path / "originals"
    source.mkdir()
    root = tmp_path / "archive"
    (root / "cam").mkdir(parents=True)
    settings = {
        "version": 2,
        "type": "archive-settings",
        "encoder": "libx264",
        "quality": 30,
        "pixel_format": "source",
        "resolution": "original",
    }
    preset = tmp_path / "preset.json"
    preset.write_text(json.dumps(settings))
    job = create_job(source, root, preset)
    records = []
    for index, status in enumerate(("verified", "original_deleted")):
        name = f"cam/{index}.mov"
        path = root / (name + ".archive.mkv")
        path.write_bytes(bytes([index]))
        records.append(
            {
                "source": str(source / name),
                "output": str(path),
                "settings": settings,
                "status": status,
                "output_hash": digest(path),
                "source_hash": "a" * 64,
                "source_bytes": 12,
                "output_bytes": 1,
            }
        )
    records.append(
        {
            "source": str(source / "kept.mov"),
            "status": "keep_original",
            "source_hash": "a" * 64,
            "output_hash": "",
        }
    )
    manifest = {
        "version": 1,
        "job": job,
        "source_root": str(source),
        "output_root": str(root),
        "settings": settings,
        "records": records,
        "selected_sources": [row["source"] for row in records] + [str(source / "later.mov")],
        "replacement_acceptance": {"reviewer": "PRIVATE"},
    }
    (root / "archive-manifest.json").write_text(json.dumps(manifest))
    source.rmdir()
    return root


def test_export_and_recheck_another_copy_without_sources(archive, tmp_path):
    bundle = tmp_path / "catalogue" / "day1"
    manifest = archive / "archive-manifest.json"
    before = manifest.read_bytes()
    result = export_inventory(archive, bundle, "Day one")
    inventory = bundle / "inventory.json"
    raw = inventory.read_bytes()
    assert (
        b"PRIVATE" not in raw and b"originals" not in raw and b"replacement_acceptance" not in raw
    )
    assert json.loads(raw)["files"][1]["status"] == "original_deleted"
    guide = (bundle / "relink.txt").read_text()
    assert "separate project copy" in guide and "cam/1.mov -> cam/1.mov.archive.mkv" in guide
    copy = tmp_path / "restored"
    shutil.copytree(archive / "cam", copy / "cam")
    assert result["counts"] == {"match": 2, "keep_original": 1, "unarchived": 1}
    assert recheck(bundle, copy)["ok"]
    assert not result["complete"] and len(result["originals_needed"]) == 2
    assert "later.mov" in result["originals_needed"]
    first = copy / "cam/0.mov.archive.mkv"
    second = copy / "cam/1.mov.archive.mkv"
    first.write_bytes(second.read_bytes())
    check = recheck(bundle, copy)
    assert not check["ok"] and check["counts"]["changed"] == 1
    assert check["duplicates"][0]["duplicate"] == "cam/1.mov.archive.mkv"
    second.unlink()
    assert recheck(bundle, copy)["counts"]["missing"] == 1
    assert manifest.read_bytes() == before and inventory.read_bytes() == raw
    entry = history(bundle.parent, "DAY ONE")["entries"][0]
    assert entry["saved_bytes"] == 22 and entry["checked_at"] == result["checked_at"]
    assert history(bundle.parent, "libx264")["entries"] == [entry]
    assert history(bundle.parent, "no match") == {"entries": []}


def test_damaged_export_keeps_recorded_evidence(archive, tmp_path):
    bundle = tmp_path / "bundle"
    file = archive / "cam/1.mov.archive.mkv"
    original = file.read_bytes()
    file.write_bytes(b"new")
    assert export_inventory(archive, bundle, "Project")["counts"]["changed"] == 1
    file.write_bytes(original)
    assert recheck(bundle, archive)["ok"]


@pytest.mark.parametrize(
    "bad", ["../outside", "C:/file", "/root", r"..\file", "clip:stream", "CON", "a./b"]
)
def test_refuse_unsafe_paths_even_with_recomputed_checksum(archive, tmp_path, bad):
    bundle = tmp_path / "bundle"
    with pytest.raises(ValueError):
        export_inventory(archive, bundle, "Project", tmp_path, [bad])
    export_inventory(archive, bundle, "Project")
    inventory = bundle / "inventory.json"
    data = json.loads(inventory.read_text())
    del data["binding"]
    data["files"][0]["output"] = bad
    data["binding"] = fingerprint(data)
    inventory.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        recheck(bundle, archive)


@pytest.mark.parametrize(
    "field,value", [("output", "elsewhere"), ("settings", {}), ("output_hash", "")]
)
def test_reject_unbound_records(archive, tmp_path, field, value):
    path = archive / "archive-manifest.json"
    manifest = json.loads(path.read_text())
    manifest["records"][1][field] = value
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        export_inventory(archive, tmp_path / "bundle", "Project")


def test_companions_opt_in_no_overwrite(archive, tmp_path):
    bundle = tmp_path / "bundle"
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "private.txt").write_bytes(b"private")
    (assets / "edit.drp").write_bytes(b"project")
    with pytest.raises(ValueError):
        export_inventory(archive, bundle, "Project", assets, ["edit.drp", "edit.drp"])
    export_inventory(archive, bundle, "Project", assets, ["edit.drp"])
    copy = bundle / "companions/edit.drp"
    assert copy.read_bytes() == b"project" and not (copy.parent / "private.txt").exists()
    copy.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        export_inventory(archive, bundle, "Project", assets, ["edit.drp"])
    assert copy.read_bytes() == b"existing" and recheck(bundle, archive)["counts"]["changed"] == 1
    assert (assets / "edit.drp").read_bytes() == b"project"


def test_corrupt_copy_never_publishes_inventory(archive, tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    asset = tmp_path / "edit.drp"
    asset.write_bytes(b"project")
    monkeypatch.setattr(shutil, "copyfileobj", lambda src, dst: dst.write(b"truncated"))
    with pytest.raises(ValueError, match="verification failed"):
        export_inventory(archive, bundle, "Project", tmp_path, [asset.name])
    assert not (bundle / "inventory.json").exists()
    assert asset.read_bytes() == b"project"


def test_reject_edited_inventory_and_duplicate_mapping(archive, tmp_path):
    bundle = tmp_path / "bundle"
    export_inventory(archive, bundle, "Project")
    inventory = bundle / "inventory.json"
    data = json.loads(inventory.read_text())
    data["files"].append(data["files"][0])
    inventory.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="changed recovery inventory"):
        recheck(bundle, archive)
    del data["binding"]
    data["binding"] = fingerprint(data)
    inventory.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="Duplicate"):
        recheck(bundle, archive)


def test_symlink_refused(archive, tmp_path):
    bundle = tmp_path / "bundle"
    export_inventory(archive, bundle, "Project")
    copy = tmp_path / "copy"
    copy.mkdir()
    try:
        (copy / "cam").symlink_to(archive / "cam", target_is_directory=True)
    except OSError:
        pytest.skip("Cannot create symlinks on this host")
    with pytest.raises(ValueError, match="Linked"):
        recheck(bundle, copy)


def test_cli_json(archive, tmp_path, monkeypatch, capsys):
    bundle = tmp_path / "bundle"

    def invoke(*args):
        monkeypatch.setattr(sys, "argv", ["archivebench", "--json", "recovery", *map(str, args)])
        main()
        return json.loads(capsys.readouterr().out)

    assert invoke("export", archive, bundle, "--project", "Demo")["ok"]
    assert invoke("history", tmp_path, "--search", "demo")["entries"][0]["project"] == "Demo"
    assert invoke("check", bundle, archive)["ok"]
    (archive / "cam/0.mov.archive.mkv").unlink()
    with pytest.raises(SystemExit) as error:
        invoke("check", bundle, archive)
    assert error.value.code == 1 and json.loads(capsys.readouterr().out)["counts"]["missing"] == 1


def rewrite(bundle, change):
    path = bundle / "inventory.json"
    data = json.loads(path.read_text())
    del data["binding"]
    change(data)
    path.write_text(json.dumps({**data, "binding": fingerprint(data)}))


def test_version_1_inventory_still_checks(archive, tmp_path):
    bundle = tmp_path / "bundle"
    (tmp_path / "edit.drp").write_bytes(b"project")
    export_inventory(archive, bundle, "Project", tmp_path, ["edit.drp"])

    def version_1(data):
        data["version"] = 1
        for row in data["files"]:
            if "output" in row:
                row["sha256"], row["source_sha256"] = row.pop("hash"), row.pop("source_hash")
        for row in data["companions"]:
            del row["hash"]
            row["sha256"] = digest(tmp_path / "edit.drp")

    rewrite(bundle, version_1)
    before = (bundle / "inventory.json").read_bytes()
    result = recheck(bundle, archive)
    assert result["ok"] and result["counts"]["match"] == 3
    assert history(tmp_path)["entries"][0]["project"] == "Project"
    (archive / "cam/0.mov.archive.mkv").write_bytes(b"\x02")
    assert recheck(bundle, archive)["counts"]["changed"] == 1
    assert (bundle / "inventory.json").read_bytes() == before


def test_inventory_of_an_archive_with_both_algorithms(archive, tmp_path):
    path = archive / "archive-manifest.json"
    manifest = json.loads(path.read_text())
    file = archive / "cam/1.mov.archive.mkv"
    manifest["records"][1].update(output_hash=file_hash(file), source_hash="blake3:" + "a" * 64)
    path.write_text(json.dumps(manifest))
    bundle = tmp_path / "bundle"
    assert export_inventory(archive, bundle, "Project")["counts"]["match"] == 2
    data = json.loads((bundle / "inventory.json").read_text())
    assert data["version"] == 2 and data["files"][1]["hash"].startswith("blake3:")
    assert data["files"][0]["hash"] == digest(archive / "cam/0.mov.archive.mkv")
    for name in ("0", "1"):
        good = (archive / f"cam/{name}.mov.archive.mkv").read_bytes()
        (archive / f"cam/{name}.mov.archive.mkv").write_bytes(b"\x02")
        assert recheck(bundle, archive)["counts"]["changed"] == 1
        (archive / f"cam/{name}.mov.archive.mkv").write_bytes(good)
    assert recheck(bundle, archive)["ok"]

    rewrite(bundle, lambda data: data["files"][1].update(hash="xxh3:" + "a" * 64))
    with pytest.raises(ValueError, match="Unknown hash algorithm 'xxh3'"):
        recheck(bundle, archive)
    rewrite(bundle, lambda data: data.update(version=3))
    with pytest.raises(ValueError, match="Unsupported"):
        recheck(bundle, archive)


def test_unknown_algorithm_writes_no_bundle(archive, tmp_path):
    path = archive / "archive-manifest.json"
    manifest = json.loads(path.read_text())
    manifest["records"][0]["output_hash"] = "xxh3:" + "a" * 64
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="Unknown hash algorithm 'xxh3'"):
        export_inventory(archive, tmp_path / "bundle", "Project")
    assert not (tmp_path / "bundle").exists()
