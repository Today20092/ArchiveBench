"""The FFmpeg programs behind package manager launchers.

`core.toolchain` hashes the file it starts, which can be a launcher that stays the same when the
program behind it changes. `core.py` is part of saved run identities, so an edit there would end
unfinished runs; the real program is found here instead.
"""

import json
import mmap
import re
import shutil
from collections.abc import Generator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any

from . import core
from .budget import capture

launched_toolchain = core.toolchain
# A shell script that only passes its arguments on. One that sets variables or adds arguments
# runs the program differently, so it is not the same tool.
PASS_ON = re.compile(r"""(?:exec\s+)?(?:'(/[^']+)'|"(/[^"$`\\]+)"|(/[\w@%+=:,./-]+))\s+"\$@";?""")
# ELF, then Mach-O: 32-bit, 64-bit and universal, in both byte orders.
UNIX_PROGRAMS = {
    bytes.fromhex(magic)
    for magic in "7f454c46 cefaedfe cffaedfe feedface feedfacf cafebabe cafebabf".split()
}
# Text inside each shim.exe that Scoop ships: 71 and kiennq, then scoopcs.
SCOOP_SHIMS = (
    b"Cannot open shim file for read.",
    b"Scoop helper program for shimming executables.",
)


def _native(data: bytes | mmap.mmap) -> bool:
    """Whether this is a compiled program for Windows, Linux or macOS, not a script or text."""
    header = int.from_bytes(data[60:64], "little")
    windows = data[:2] == b"MZ" and data[header : header + 4] == b"PE\0\0"
    return windows or data[:4] in UNIX_PROGRAMS


def _printed(path: Path, version: str) -> bool:
    """Whether this is a compiled program that holds the version and build options it printed.

    FFmpeg compiles them in, and the launchers seen so far do not hold them.
    """
    release = re.match(r"\S+ version (\S+)", version)
    options = re.search(r"^\s*configuration:[ \t]*(.*?)\s*$", version, re.MULTILINE)
    if not release or not options or not path.stat().st_size:
        return False
    with path.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
        return _native(data) and all(
            data.find(text.encode()) >= 0 for text in ("configuration:", release[1], options[1])
        )


def _target(path: Path) -> Path | None:
    """The program a launcher says it starts, when it starts it unchanged."""
    # An unrecognized program can be large; launchers are not.
    if path.stat().st_size > 4 * 1024 * 1024:
        return None
    data = path.read_bytes()
    if re.match(rb"#!.*\b(?:ba|da|k|z)?sh\b", data):
        lines = [line.strip() for line in data.decode("utf-8").splitlines()]
        commands = [line for line in lines if line and not line.startswith("#")]
        found = PASS_ON.fullmatch(commands[0]) if len(commands) == 1 else None
        return Path(next(filter(None, found.groups()))) if found else None
    if not _native(data):
        return None
    # Scoop: a copy of one shared shim.exe, with the path in a text file beside it.
    if any(text in data for text in SCOOP_SHIMS):
        lines = path.with_suffix(".shim").read_text(encoding="utf-8-sig").splitlines()
        fields = [tuple(map(str.strip, line.partition("=")[::2])) for line in lines if line.strip()]
        # Other fields add arguments or environment variables.
        return Path(fields[0][1].strip('"')) if [name for name, _ in fields] == ["path"] else None
    # Chocolatey: every shim explains itself without starting its program, and then exits with 1.
    if "shimgen-noop".encode("utf-16-le") in data:
        text = capture([str(path), "--shimgen-noop"], 10).stdout
        program = re.search(r"^\s*path to executable: (.+?)\s*$", text, re.MULTILINE)
        added = re.search(r"^\s*command \(optional\):[ \t]*(\S?)", text, re.MULTILINE)
        return Path(program[1]) if program and added and not added[1] else None
    return None


def _program(path: Path, version: str) -> Path | None:
    """The file that printed `version`, or None when that cannot be proven."""
    try:
        for _ in range(5):  # A launcher can start another launcher, or itself.
            path = path.resolve()
            if _printed(path, version):
                return path
            target = _target(path)
            if target is None or not target.is_absolute():
                return None
            path = target
    except OSError, ValueError, RuntimeError:
        pass
    return None


def toolchain(ffmpeg: str, ffprobe: str, recorded: Any = None) -> dict[str, dict[str, str]]:
    """`core.toolchain` with the hash of each real program, and `identity_of` saying whether that
    was proven ("program") or the hash is of a "launcher".

    `recorded` is what an unfinished run saved. A run from before `identity_of` keeps its own
    rule and record, so it can resume and never claims a program that nobody checked.
    """
    tools = launched_toolchain(ffmpeg, ffprobe)
    if recorded == tools:
        return tools
    for name, executable in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe)):
        launched = Path(shutil.which(str(executable)) or executable)
        program = _program(launched, tools[name]["version"])
        if program and program != launched.resolve():
            tools[name]["sha256"] = core.digest(program)
        tools[name]["identity_of"] = "program" if program else "launcher"
    return tools


def comparable(tools: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """`tools` as older versions recorded a program, so that their measurements still match."""
    return {
        name: {key: tool[key] for key in tool if key != "identity_of"}
        if tool.get("identity_of") == "program"
        else tool
        for name, tool in tools.items()
    }


def cache_identity(tools: dict[str, dict[str, str]], run: Path) -> dict[str, Any]:
    """The tools a cached score belongs to; without two proven programs, only this run's own."""
    proven = all(
        tools.get(name, {}).get("identity_of") == "program" for name in ("ffmpeg", "ffprobe")
    )
    return comparable(tools) if proven else {**tools, "run": str(run.resolve())}


@contextmanager
def identified(output: Path) -> Generator[None]:
    """Give the engines whose own code is part of run identities this toolchain as well."""
    try:
        recorded = json.loads((output / "results.json").read_text(encoding="utf-8"))["tools"]
    except OSError, ValueError, KeyError, TypeError:
        recorded = None
    # shortcut: swaps a module attribute, so only the single-threaded CLI may use this; when
    # core.py and fixed.py may change, move this rule into `core.toolchain`.
    setattr(core, "toolchain", partial(toolchain, recorded=recorded))
    try:
        yield
    finally:
        setattr(core, "toolchain", launched_toolchain)
