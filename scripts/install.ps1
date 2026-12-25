# One-line Windows installer for ArchiveBench.
# Usage:
#   irm https://raw.githubusercontent.com/Today20092/ArchiveBench/main/scripts/install.ps1 | iex
# Local / parameterized:
#   pwsh -File scripts/install.ps1 -Workspace "$HOME\Documents\ArchiveBench Workspace" -WithSkill
[CmdletBinding()]
param(
    [string]$Source = "https://github.com/Today20092/ArchiveBench/archive/refs/heads/main.zip",
    [string]$Workspace = "",
    [switch]$NoSendTo,
    [switch]$WithSkill,
    [switch]$CheckOnly
)

$ErrorActionPreference = "Stop"

function Refresh-SessionPath {
    $machine = [System.Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [System.Environment]::GetEnvironmentVariable("Path", "User")
    $extra = @(
        "$env:USERPROFILE\.local\bin",
        "$env:USERPROFILE\.cargo\bin",
        "$env:LOCALAPPDATA\Microsoft\WinGet\Links"
    )
    $parts = @($machine, $user) + $extra | Where-Object { $_ }
    $env:Path = ($parts -join ";")
}

function Has-Cmd([string]$Name) {
    return $null -ne (Get-Command $Name -ErrorAction SilentlyContinue)
}

function Has-LibVmaf {
    if (-not (Has-Cmd "ffmpeg")) { return $false }
    try {
        $filters = & ffmpeg -hide_banner -filters 2>&1 | Out-String
        return $filters -match "\blibvmaf\b"
    } catch {
        return $false
    }
}

$status = [ordered]@{
    uv = Has-Cmd "uv"
    ffmpeg = Has-Cmd "ffmpeg"
    ffprobe = Has-Cmd "ffprobe"
    libvmaf = Has-LibVmaf
    archivebench = Has-Cmd "archivebench"
}

if ($CheckOnly) {
    Write-Output ($status | ConvertTo-Json -Depth 3)
    if ($status.uv -and $status.ffmpeg -and $status.ffprobe -and $status.libvmaf) {
        return
    }
    # throw, not exit: exit would close the terminal when run as a script block.
    throw "Missing prerequisites: see the false values above. Run without -CheckOnly to install them."
}

Write-Host "ArchiveBench installer (Windows)" -ForegroundColor Cyan

if (-not (Has-Cmd "uv")) {
    Write-Host "Installing uv (Python package & runtime manager)..."
    irm https://astral.sh/uv/install.ps1 | iex
    Refresh-SessionPath
    if (-not (Has-Cmd "uv")) {
        throw "uv was installed but is not on PATH yet. Open a new terminal and rerun this command."
    }
}

if (-not (Has-Cmd "ffmpeg") -or -not (Has-Cmd "ffprobe") -or -not (Has-LibVmaf)) {
    Write-Host "Installing full FFmpeg build with libvmaf..."
    if (Has-Cmd "winget") {
        winget install --id Gyan.FFmpeg --exact --accept-source-agreements --accept-package-agreements
        Refresh-SessionPath
    } elseif (Has-Cmd "scoop") {
        scoop install ffmpeg
        Refresh-SessionPath
    } else {
        throw "Install FFmpeg (with libvmaf) via winget or scoop, or download from https://www.gyan.dev/ffmpeg/builds/, then rerun."
    }
    if (-not (Has-LibVmaf)) {
        Write-Warning "FFmpeg installed, but libvmaf was not detected yet. Open a new terminal and check: archivebench doctor"
    }
}

Write-Host "Installing ArchiveBench with Python 3.15..."
& uv tool install --python 3.15 --force $Source
if ($LASTEXITCODE -ne 0) {
    throw "uv tool install failed (exit $LASTEXITCODE)"
}
& uv tool update-shell
Refresh-SessionPath

if (-not $NoSendTo -and (Has-Cmd "archivebench-send-to")) {
    Write-Host "Refreshing Windows Send to shortcuts..."
    & archivebench-send-to --install
    if ($LASTEXITCODE -ne 0) { Write-Warning "Send to shortcuts were not installed. Retry: archivebench-send-to --install" }
}

if ($WithSkill -and (Has-Cmd "archivebench-skill")) {
    $skillDest = Join-Path $env:USERPROFILE ".agents\skills"
    if (-not (Test-Path (Join-Path $skillDest "archivebench"))) {
        New-Item -ItemType Directory -Force $skillDest | Out-Null
        & archivebench-skill --destination $skillDest
    }
}

if ($Workspace) {
    Write-Host "Initializing ICM ArchiveBench workspace at $Workspace..."
    & archivebench --json workspace init $Workspace
}

Write-Host ""
Write-Host "Verifying setup..."
& archivebench --json doctor | Out-Null
Write-Host "Done! Open the Web UI with:  archivebench ui" -ForegroundColor Green
Write-Host "Or let an agent run:        archivebench --json matrix <path-to-clip>"
