"""Tool identities behind package manager launchers, with small fake launchers."""

import json
import os
import shutil
import sys
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from archivebench import cli, core, fixed, programs, progressive

VERSION = "ffmpeg version 8.1.2-full Copyright\nbuilt with gcc\nconfiguration: --enable-libvmaf"
PROGRAM = b"MZ\0configuration:\0--enable-libvmaf\0%s version 8.1.2-full\0"
SHIMGEN = "--shimgen-noop".encode("utf-16-le")
NOTE = (
    "[shim]: Set up Shim to run with the following parameters:\n"
    "  path to executable: {target}\n  working directory: C:\\work\n"
    "  is gui? False\n  wait for exit? True\n  command (optional): {added}\n"
)


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode())
    path.chmod(0o755)
    return path


def chocolatey(path, target, added=""):
    write(path.with_suffix(".note"), NOTE.format(target=target, added=added))
    return write(path, b"MZ launcher" + SHIMGEN)


def scoop(path, target, more=""):
    write(path.with_suffix(".shim"), f'path = "{target}"\r\n{more}')
    return write(path, b"MZ the same shim.exe for every program")


def link(path, target):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.symlink_to(target)
    except OSError:
        pytest.skip("Symbolic links need a permission here")
    return path


def script(path, target, body='exec "{}" "$@"'):
    if os.name == "nt":
        pytest.skip("Shell wrappers are for Linux")
    return write(path, "#!/bin/sh\n# made by hand\n" + body.format(target) + "\n")


LAUNCHERS = {"chocolatey": chocolatey, "scoop": scoop, "winget or link": link, "script": script}


@pytest.fixture
def tools(tmp_path, monkeypatch):
    """Real programs in `apps`, and commands that answer as FFmpeg and Chocolatey's shims do."""

    def run(args, timeout=120):
        return {"-version": VERSION, "-filters": " .. libvmaf"}[args[1]]

    def explain(args, timeout):
        assert args[1:] == ["--shimgen-noop"]
        note = Path(args[0]).with_suffix(".note").read_text()
        return CompletedProcess(args, 1, note, "")

    monkeypatch.setattr(core, "run", run)
    monkeypatch.setattr(programs, "capture", explain)
    apps = tmp_path / "apps with space"
    return [write(apps / f"{name}.exe", PROGRAM + name.encode()) for name in ("ffmpeg", "ffprobe")]


def identity(*paths, **recorded):
    return programs.toolchain(*map(str, paths), **recorded)


def launch(make, folder, targets, *more):
    return [make(folder / target.name, target, *more) for target in targets]


@pytest.mark.parametrize("make", LAUNCHERS.values(), ids=LAUNCHERS)
def test_a_launcher_has_the_identity_of_its_program(tmp_path, tools, make):
    launchers = launch(make, tmp_path / "bin", tools)
    found = identity(*launchers)
    assert found == identity(*tools)
    assert found["ffmpeg"] == {
        "version": VERSION,
        "sha256": core.digest(tools[0]),
        "identity_of": "program",
    }
    tools[0].write_bytes(PROGRAM + b"another build with the same version text")
    changed = identity(*launchers)
    assert changed["ffmpeg"]["sha256"] == core.digest(tools[0]) != found["ffmpeg"]["sha256"]
    assert changed["ffprobe"] == found["ffprobe"]


def test_a_launcher_of_a_launcher(tmp_path, tools):
    inner = launch(scoop, tmp_path / "inner", tools)
    assert identity(*launch(chocolatey, tmp_path / "outer", inner)) == identity(*tools)


UNKNOWN = {
    "chocolatey adds arguments": lambda path, target: chocolatey(path, target, "-hide_banner"),
    "scoop adds arguments": lambda path, target: scoop(path, target, "args = -hide_banner\r\n"),
    "scoop sets a variable": lambda path, target: scoop(path, target, "AV_LOG = 1\r\n"),
    "scoop note is not Scoop's": lambda path, target: scoop(path, target, "path = twice\r\n"),
    "target is gone": lambda path, target: scoop(path, target.with_name("gone.exe")),
    "target is another build": lambda path, target: scoop(
        path, write(path.with_name("old.bin"), PROGRAM.replace(b"8.1.2", b"8.1.1"))
    ),
    "starts itself": lambda path, target: scoop(path, path),
    "unrecognized": lambda path, target: write(path, b"MZ some other launcher"),
    "script sets a variable": lambda path, target: script(
        path, target, 'export LD_LIBRARY_PATH=/x\nexec "{}" "$@"'
    ),
    "script adds arguments": lambda path, target: script(path, target, '"{}" -v error "$@"'),
    "script finds its folder": lambda path, target: script(path, target, '"$(dirname $0)/x" "$@"'),
}


@pytest.mark.parametrize("make", UNKNOWN.values(), ids=UNKNOWN)
def test_an_unproven_program_is_recorded_as_a_launcher(tmp_path, tools, make):
    launcher = make(tmp_path / "bin/ffmpeg.exe", tools[0])
    found = identity(launcher, tools[1])
    assert found["ffmpeg"]["identity_of"] == "launcher"
    assert found["ffmpeg"]["sha256"] == core.digest(launcher)
    assert found["ffprobe"]["identity_of"] == "program"


def test_a_run_from_before_this_rule_keeps_its_record(tmp_path, tools):
    launchers = launch(scoop, tmp_path / "bin", tools)
    old = core.toolchain(*map(str, launchers))
    assert identity(*launchers, recorded=old) == old
    launchers[0].write_bytes(b"MZ a new shim")
    assert identity(*launchers, recorded=old) != old
    direct = core.toolchain(*map(str, tools))
    assert identity(*tools, recorded=direct) == direct == programs.comparable(identity(*tools))
    unproven = identity(*launchers[:1], write(tmp_path / "x.exe", b"MZ"))
    assert programs.comparable(unproven)["ffprobe"]["identity_of"] == "launcher"


def test_an_unfinished_progressive_run_resumes(tmp_path, tools, monkeypatch):
    launchers = launch(scoop, tmp_path / "bin", tools)
    monkeypatch.setattr(progressive, "inventory", lambda *a: {})
    monkeypatch.setattr(core, "machine", lambda *a: {})
    config = dict(zip(("ffmpeg", "ffprobe"), map(str, launchers))) | {"samples": []}

    def checked(recorded):
        return progressive._checked_inputs({"config": config, "tools": recorded})[2]

    old, new = core.toolchain(*map(str, launchers)), identity(*launchers)
    assert checked(old) == old and checked(new) == checked({}) == new
    tools[0].write_bytes(PROGRAM + b"another build")
    with pytest.raises(ValueError, match="Toolchain changed"):
        checked(new)


@pytest.mark.parametrize("started_by", ["an older version", "this version"])
def test_an_unfinished_fixed_run_resumes(tmp_path, tools, monkeypatch, started_by):
    launchers = launch(scoop, tmp_path / "bin", tools)
    source = write(tmp_path / "clip.mov", b"sample")
    plan = {
        "strategy": "fixed",
        "ffmpeg": str(launchers[0]),
        "ffprobe": str(launchers[1]),
        "samples": [{"path": str(source), "start": 0, "seconds": 5}],
        "budget_minutes": 1,
        "encoders": ["libx265"],
        "fixed_settings": {"libx265": [24]},
        "pixel_format": "yuv420p",
        "resolution": "source",
    }
    config = write(tmp_path / "config.json", json.dumps(plan))
    folder = tmp_path / "run"
    monkeypatch.setattr(core, "validate_config", lambda config: None)
    monkeypatch.setattr(core, "machine", lambda *a: {})
    monkeypatch.setattr(fixed, "inventory", lambda *a: {})

    def stop(*args, **kwargs):
        raise KeyboardInterrupt("reached the measurements")

    monkeypatch.setattr(fixed, "availability", stop)

    def saved():
        return json.loads((folder / "results.json").read_text())

    def resume():
        command = ["archivebench", "benchmark", str(config), "--output", str(folder)]
        monkeypatch.setattr(sys, "argv", command)
        with pytest.raises((KeyboardInterrupt, SystemExit)):
            cli.main()
        assert core.toolchain is programs.launched_toolchain
        return json.loads((folder / "progress.json").read_text())["error"]

    if started_by == "an older version":
        with pytest.raises(KeyboardInterrupt):
            core.benchmark(config, folder)
    else:
        assert resume() == "reached the measurements"
    first = saved()
    new = first["tools"]["ffmpeg"].get("identity_of") == "program"
    assert new == (started_by == "this version")
    assert resume() == "reached the measurements"
    assert saved()["tools"] == first["tools"] and saved()["identity"] == first["identity"]
    tools[0].write_bytes(PROGRAM + b"another build")
    changed = resume()
    assert ("Source/toolchain changed" in changed) == new


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_the_installed_ffmpeg_is_recognized(tmp_path):
    direct = programs.toolchain("ffmpeg", "ffprobe")
    assert {tool["identity_of"] for tool in direct.values()} == {"program"}
    if os.name != "nt":
        paths = [Path(shutil.which(name) or "").resolve() for name in ("ffmpeg", "ffprobe")]
        for number, make in enumerate((link, script)):
            assert identity(*launch(make, tmp_path / str(number), paths)) == direct
