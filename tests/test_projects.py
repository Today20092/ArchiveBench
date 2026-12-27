import json
import subprocess
import threading
from pathlib import Path

import pytest

from archivebench import projects
from archivebench.defects import compare
from archivebench.ui import create_server

from test_recovery import archive  # noqa: F401
from test_ui_server import _req


@pytest.fixture
def server(tmp_path):
    server, state = create_server(
        port=0, preset_directory=tmp_path / "presets", runs_root=tmp_path / "runs"
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def post(action, **body):
        return _req(
            f"{base}/api/project/{action}", method="POST", body=body, token=state.csrf_token
        )

    try:
        yield base, state, post
    finally:
        state.close_subscribers()
        state.work.close()
        server.shutdown()
        server.server_close()


def finish(state, project, kind):
    state.work.thread.join(120)
    return state.work.of(project)[kind]


def manifest_of(root):
    return json.loads((root / "archive-manifest.json").read_text(encoding="utf-8"))


def save_manifest(root, manifest):
    (root / "archive-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_list_remembers_each_archive_and_forgets_only_the_entry(tmp_path):
    source = tmp_path / "shoot"
    source.mkdir()
    first = projects.open_path(source)
    assert first["output"] is None and projects.status(first)["step"] == "look"
    # A job that never ran is replaced, a started archive keeps its own entry.
    assert projects.remember(source, tmp_path / "a")["id"] == first["id"]
    assert projects.remember(source, tmp_path / "b")["id"] == first["id"]
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "archive-manifest.json").write_text("{}")
    assert projects.remember(source, tmp_path / "c")["id"] != first["id"]
    assert len(projects.listing()) == 2
    # The unreadable manifest is reported on its own row.
    broken = next(row for row in projects.listing() if row["id"] == first["id"])
    assert broken["error"]
    projects.forget(first["id"])
    assert [row["output"] for row in projects.listing()] == [str(tmp_path / "c")]
    assert (tmp_path / "b").is_dir()
    with pytest.raises(ValueError, match="no longer in your list"):
        projects.find(first["id"])
    # Opening it again brings the same entry back, with its recovery folder.
    assert projects.remember(source, tmp_path / "b")["id"] == first["id"]
    assert len(projects.listing()) == 2


def test_next_step_follows_the_saved_records(archive):  # noqa: F811
    entry = projects.open_path(archive)
    manifest = manifest_of(archive)
    assert entry["source"] == manifest["source_root"] and entry["output"] == str(archive)
    status = projects.status(entry, details=True)
    assert status["step"] == "archive" and status["counts"]["unfinished"] == 1
    assert status["source_bytes"] == 24 and status["freed_bytes"] == 12
    assert [clip["original"] for clip in status["clips"]] == [True, False]

    manifest["selected_sources"].pop()
    save_manifest(archive, manifest)
    assert projects.status(entry)["step"] == "check"
    manifest["records"][0]["status"] = "original_deleted"
    save_manifest(archive, manifest)
    assert projects.status(entry)["step"] == "done"


def test_moved_archive_is_found_again_only_for_its_own_project(archive, tmp_path):  # noqa: F811
    entry = projects.open_path(archive)
    moved = archive.with_name("moved")
    archive.rename(moved)
    assert projects.status(entry)["output_exists"] is False
    with pytest.raises(ValueError, match="holds no ArchiveBench archive"):
        projects.relocate(entry["id"], tmp_path)
    assert projects.status(projects.relocate(entry["id"], moved))["moved"] is True
    manifest = manifest_of(moved)
    manifest["source_root"] = str(tmp_path / "other")
    save_manifest(moved, manifest)
    with pytest.raises(ValueError, match="another project"):
        projects.relocate(entry["id"], moved)


def test_health_and_reports_over_http(archive, server, tmp_path):  # noqa: F811
    base, state, post = server
    assert _req(f"{base}/api/project/open", method="POST", body={})[0] == 403
    code, project = post("open", path=str(archive))
    assert code == 200
    key = project["id"]
    assert _req(f"{base}/api/projects")[1]["projects"][0]["id"] == key

    assert post("check", id=key)[0] == 200
    assert "recovery folder first" in finish(state, key, "check")["error"]
    assert post("protect", id=key)[0] == 200
    assert finish(state, key, "protect")["status"] == "completed"
    health = post("status", id=key)[1]["health"]
    assert health["checks"] == 0 and {row["state"] for row in health["files"]} == {"match"}

    (archive / "cam/1.mov.archive.mkv").write_bytes(b"damaged")
    post("check", id=key)
    assert finish(state, key, "check")["result"]["integrity"] == "failed"
    health = post("status", id=key)[1]["health"]
    assert [row["state"] for row in health["files"]] == ["match", "changed"]
    target = tmp_path / "ArchiveBench restore test"
    post("rehearse", id=key, path=str(tmp_path), names=["cam/0.mov"])
    assert finish(state, key, "rehearse")["result"]["ok"] is True
    assert (target / "cam/0.mov.archive.mkv").read_bytes() == b"\0"
    # A second test does not touch the first one.
    post("rehearse", id=key, path=str(tmp_path), names=["cam/0.mov"])
    again = finish(state, key, "rehearse")["result"]
    assert again["ok"] is True and again["target"] == f"{target} 2"

    # A benchmark or an archive job waits for running project work.
    release = threading.Event()
    state.work.start(key, "check", lambda progress: release.wait(10))
    with pytest.raises(ValueError, match="project check"):
        state.require_no_project_work()
    release.set()
    finish(state, key, "check")

    clip = "cam/0.mov.archive.mkv"
    fields = {"time": 3, "reason": "banding"}
    assert post("report", id=key, clip=clip, kind="problem", fields=fields)[0] == 200
    assert post("report", id=key, clip=clip, kind="problem", fields={"nonsense": 1})[0] == 400
    assert post("status", id=key)[1]["problems"] == 1
    assert post("retract", id=key, number=1)[0] == 200
    assert post("status", id=key)[1]["problems"] == 0
    assert post("nonsense", id=key)[0] == 400

    state.archive_running = True
    assert "running benchmark or archive" in post("check", id=key)[1]["error"]
    state.archive_running = False


def test_pictures_come_only_from_this_session(server):
    base, state, _ = server
    folder = state.work.image_folder()
    (folder / "0").mkdir()
    (folder / "0" / "0-0-source.png").write_bytes(b"png")
    (folder / "0" / "secret.txt").write_text("no")
    name = f"{folder.name}/0/0-0-source.png"
    assert state.work.image(name).read_bytes() == b"png"
    for bad in ("", "../x", f"{folder.name}/0/secret.txt", f"{folder.name}/../0/0-0-source.png"):
        assert _req(f"{base}/api/project-image?name={bad}")[0] == 400
    state.work.close()
    assert not folder.exists()


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


@pytest.fixture
def media(archive, tmp_path):  # noqa: F811
    """The archive with real clips: a 14 second original and a poor copy of all of it."""
    source = tmp_path / "source" / "cam"
    manifest = manifest_of(archive)
    source = Path(manifest["records"][0]["source"])
    source.parent.mkdir(parents=True)
    copy = Path(manifest["records"][0]["output"])
    graph = "testsrc2=size=320x240:rate=30000/1001:duration=14,format=yuv420p"
    ffmpeg("-f", "lavfi", "-i", graph, "-c:v", "libx264", "-qp", "0", "-f", "mov", source)
    ffmpeg("-i", source, "-c:v", "libx264", "-crf", "45", copy)
    return archive, source, copy


def test_worst_moments_compare_the_same_section_of_two_whole_files(media, server):
    archive, source, copy = media  # noqa: F811
    _, state, post = server
    key = post("open", path=str(archive))[1]["id"]
    assert post("moments", id=key)[0] == 200
    found = finish(state, key, "moments")
    clip = found["result"]["clips"][0]
    assert clip["reason"] is None and clip["seconds"] == 5 and 4.4 < clip["from"] < 4.6
    moment = clip["moments"][0]
    assert 4.4 <= moment["seconds"] <= 9.6 and moment["signals"]
    for name in moment["images"].values():
        assert state.work.image(f"{found['result']['set']}/{name}").read_bytes()[:4] == b"\x89PNG"
    post("moments", id=key, clip=copy.relative_to(archive).as_posix(), start=99)
    assert "seconds long" in finish(state, key, "moments")["result"]["clips"][0]["reason"]


def test_same_cut_pairs_equal_frames(media):
    _, source, _ = media
    at, seconds = projects._section(source, 3)
    result = compare(source, source, start=at, seconds=seconds, same_cut=True, detail_step=12)
    assert result["signals"]["detail"]["frames_measured"] == 13
    assert result["comparison"] == "compared" and result["frames"] == 150
    assert result["signals"]["brightness"]["added"] == 0


def test_start_page_and_styles(server, tmp_path):
    base, state, _ = server
    assert state.initial_view == "projects"
    clip = tmp_path / "clip.mov"
    clip.write_bytes(b"x")
    other, other_state = create_server(
        port=0, preset_directory=tmp_path / "presets", initial_paths=[clip]
    )
    other.server_close()
    assert other_state.initial_view == "bench"


def test_recovery_folder_goes_beside_a_project_that_holds_its_archive(tmp_path, monkeypatch):
    source = tmp_path / "shoot"
    made = []

    def export(root, folder, name):
        made.append((folder, name))
        return {"ok": True, "counts": {}}

    monkeypatch.setattr(projects, "export_inventory", export)
    (tmp_path / "shoot Recovery").mkdir()
    entry = projects.remember(source, source / "Archived Footage")
    projects.protect(entry)
    projects.protect(entry | {"output": str(tmp_path / "elsewhere")})
    assert made == [
        (tmp_path / "shoot Recovery 2", "shoot"),
        (tmp_path / "elsewhere Recovery", "shoot"),
    ]
