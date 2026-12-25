param(
    [string]$PresetDirectory = (Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'ArchiveBench Presets'),
    [string]$InstallDirectory = (Join-Path $env:LOCALAPPDATA 'ArchiveBench\SendTo'),
    [string]$SendToDirectory = ([Environment]::GetFolderPath('SendTo')),
    [switch]$Legacy,
    [string]$UiExecutable
)
$ErrorActionPreference = 'Stop'
try {
    if (-not (Get-Command archivebench -CommandType Application -ErrorAction SilentlyContinue)) {
        throw 'Install the archivebench command on PATH before installing Send to.'
    }
    $presetRoot = [IO.Path]::GetFullPath($PresetDirectory)
    if ($presetRoot.Contains('"') -or $presetRoot.Contains("`n") -or $presetRoot.Contains("`r")) {
        throw 'Choose a valid Windows preset directory.'
    }
    New-Item -ItemType Directory -Path $presetRoot, $InstallDirectory, $SendToDirectory -Force | Out-Null
    $shell = New-Object -ComObject WScript.Shell

    if ($Legacy) {
        $installedScript = Join-Path ([IO.Path]::GetFullPath($InstallDirectory)) 'archivebench-send-to.ps1'
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'archivebench-send-to.ps1') -Destination $installedScript -Force
        $shortcut = $shell.CreateShortcut((Join-Path $SendToDirectory 'Archive footage (terminal).lnk'))
        $shortcut.TargetPath = Join-Path $env:SystemRoot 'System32\conhost.exe'
        $consoleCommand = '"' + (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') + '" '
        $shortcut.Arguments = $consoleCommand + '-NoProfile -NoExit -File "' + $installedScript + '" -PresetDirectory "' + $presetRoot + '"'
        $shortcut.WorkingDirectory = $InstallDirectory
        $shortcut.Description = 'Choose an archive preset and archive or resume one folder; originals are kept.'
        $shortcut.Save()

        $desktopScript = Join-Path ([IO.Path]::GetFullPath($InstallDirectory)) 'archivebench-desktop.ps1'
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'archivebench-desktop.ps1') -Destination $desktopScript -Force
        $desktop = $shell.CreateShortcut((Join-Path $SendToDirectory 'Archive footage.lnk'))
        $desktop.TargetPath = $shortcut.TargetPath
        $desktop.Arguments = $consoleCommand + '-NoProfile -STA -NoExit -File "' + $desktopScript + '" -PresetDirectory "' + $presetRoot + '" -Root'
        $desktop.WorkingDirectory = $InstallDirectory
        $desktop.Description = 'Archive selected folders, clips, or a mixture; add sources in the window.'
        $desktop.Save()

        $cleanup = $shell.CreateShortcut((Join-Path $SendToDirectory 'Review originals for deletion.lnk'))
        $cleanup.TargetPath = $shortcut.TargetPath
        $cleanup.Arguments = $consoleCommand + '-NoProfile -STA -NoExit -File "' + $desktopScript + '" -PresetDirectory "' + $presetRoot + '" -Cleanup -Root'
        $cleanup.WorkingDirectory = $InstallDirectory
        $cleanup.Description = 'Review accepted, verified originals before separately confirmed deletion.'
        $cleanup.Save()
    } else {
        if (-not $UiExecutable) {
            $UiExecutable = (Get-Command archivebench-ui -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
        }
        $UiExecutable = (Get-Item -LiteralPath $UiExecutable -ErrorAction Stop).FullName
        if ($UiExecutable.Contains('"')) { throw 'Invalid UI executable path.' }

        $archive = $shell.CreateShortcut((Join-Path $SendToDirectory 'Archive footage.lnk'))
        $archive.TargetPath = $UiExecutable
        $archive.Arguments = '--preset-directory "' + $presetRoot + '" --view archive'
        $archive.WorkingDirectory = $InstallDirectory
        $archive.Description = 'ArchiveBench Web UI: benchmark, manage presets, preflight, encode and resume.'
        $archive.Save()

        $cleanup = $shell.CreateShortcut((Join-Path $SendToDirectory 'Review originals for deletion.lnk'))
        $cleanup.TargetPath = $UiExecutable
        $cleanup.Arguments = '--preset-directory "' + $presetRoot + '" --view cleanup'
        $cleanup.WorkingDirectory = $InstallDirectory
        $cleanup.Description = 'ArchiveBench Web UI: review accepted, verified originals before deletion.'
        $cleanup.Save()

        $oldTerminal = Join-Path $SendToDirectory 'Archive footage (terminal).lnk'
        if (Test-Path -LiteralPath $oldTerminal) { Remove-Item -LiteralPath $oldTerminal }
    }

    foreach ($oldName in @('ArchiveBench.lnk', 'ArchiveBench Desktop.lnk', 'ArchiveBench Cleanup.lnk')) {
        $oldPath = Join-Path $SendToDirectory $oldName
        if (Test-Path -LiteralPath $oldPath) { Remove-Item -LiteralPath $oldPath }
    }
    Write-Host "Installed ArchiveBench shortcuts. Presets: $presetRoot"
} catch {
    Write-Error $_ -ErrorAction Continue
    exit 1
}
