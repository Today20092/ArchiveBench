from __future__ import annotations

import json
import platform
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_installer_scripts_exist_and_have_safe_markers():
    ps1 = ROOT / "scripts" / "install.ps1"
    sh = ROOT / "scripts" / "install.sh"
    assert ps1.is_file()
    assert sh.is_file()
    ps1_text = ps1.read_text(encoding="utf-8")
    sh_text = sh.read_text(encoding="utf-8")
    assert "Gyan.FFmpeg" in ps1_text
    assert "uv tool install" in ps1_text
    assert "CheckOnly" in ps1_text
    assert "uv tool install" in sh_text
    assert "git+" not in ps1_text + sh_text  # Git is not a prerequisite
    assert "archivebench-send-to --install" in ps1_text
    assert "--check-only" in sh_text


@pytest.mark.skipif(platform.system() != "Windows", reason="PowerShell syntax & CheckOnly test")
def test_powershell_installer_parses_and_checkonly_runs():
    ps1 = ROOT / "scripts" / "install.ps1"
    parse_cmd = (
        f"$errors = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{ps1}', [ref]$null, [ref]$errors); "
        f"if ($errors -and $errors.Count -gt 0) {{ $errors | ForEach-Object {{ $_.Message }}; exit 1 }}"
    )
    parsed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", parse_cmd],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert parsed.returncode == 0, parsed.stderr + parsed.stdout

    check = subprocess.run(
        ["powershell", "-NoProfile", "-File", str(ps1), "-CheckOnly"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    payload = json.loads(check.stdout)
    for key in ("uv", "ffmpeg", "ffprobe", "libvmaf", "archivebench"):
        assert key in payload
    assert check.returncode in (0, 1)


@pytest.mark.skipif(not shutil.which("sh"), reason="POSIX sh required")
def test_posix_installer_syntax():
    sh = ROOT / "scripts" / "install.sh"
    proc = subprocess.run(["sh", "-n", str(sh)], capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0, proc.stderr
