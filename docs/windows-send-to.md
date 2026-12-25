# Windows Send to launcher

[Back to the README](../README.md#archive-projects) · [Web UI](web-ui.md) · [Archive jobs](archiving.md)

Select folders, clips or a mixture in Explorer, then choose **Send to > Archive footage**. Windows 11 may require **Show more options** first. Send to launches the local [Web UI](web-ui.md) with those sources loaded in the Archive workspace. Review preflight and click **Run verified archive**. It does not start a benchmark or delete originals.

## Install or update

On `main` (source checkout), the Web UI shortcuts replace the retired Textual TUI shortcuts. Finish running ArchiveBench jobs before installing or replacing the tool:

```powershell
uv tool install --python 3.15 --force .
uv tool update-shell
```

Open a new terminal if PATH changed, then install or refresh the shortcuts:

```powershell
archivebench-send-to --install --preset-directory "D:\Archive Presets"
```

Updating the installed tool and refreshing the shortcuts are separate operations. Keep FFmpeg, ffprobe and ArchiveBench on PATH. Without a preset-directory argument, the installer uses `ArchiveBench Presets` under your Windows Documents folder and creates it if missing. Export or save your chosen JSON presets there.

The installer creates these per-user shortcuts:

| Shortcut | Current behavior |
| --- | --- |
| Archive footage | Opens the Web UI Archive workspace (`--view archive`) with the selected sources. |
| Review originals for deletion | Opens the Web UI Cleanup workspace (`--view cleanup`) for acceptance checks and separate deletion review. |

Both shortcuts launch `archivebench-ui` directly with no PowerShell runtime wrapper. Updating removes the obsolete `Archive footage (terminal).lnk` shortcut if present.

## Legacy launchers

Pass `--legacy` to `archivebench-send-to --install --legacy` (or `-Legacy` to `windows/install-send-to.ps1`) to restore the older Tkinter selector for **Archive footage**, numbered PowerShell prompts for **Archive footage (terminal)**, and the legacy cleanup selector. See [the legacy desktop guide](archive-desktop.md).

## Remove the shortcuts

Open `shell:sendto` in Explorer and delete the three named shortcuts. Copied scripts under `%LOCALAPPDATA%\ArchiveBench\SendTo` can also be removed if no longer needed. Presets, jobs, archives and originals are unaffected. The installer removes older `ArchiveBench`, `ArchiveBench Desktop` and `ArchiveBench Cleanup` shortcut names when updating.

Automated shortcut and terminal checks do not establish that Explorer launching works on every installation. Verify an actual Explorer selection separately. Synthetic encode tests do not establish camera-footage quality or editor acceptance.
