# Windows Send to launcher

[Back to the README](../README.md#archive-projects) · [Web UI](web-ui.md) · [Archive jobs](archiving.md)

Select a project folder in Explorer, then choose **Send to > Archive footage**. Windows 11 may require **Show more options** first. The local [Web UI](web-ui.md) opens the folder as a project, at the step where you [choose what becomes smaller](web-ui.md#choose-what-becomes-smaller). A single clip opens [Archive single clips](web-ui.md#archive-single-clips) instead. It starts no benchmark and deletes no originals.

Send one folder or one clip at a time. If you select several, the page uses only the first one.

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
| Archive footage | Opens the selected project folder at its Choose step (`--view archive`). |
| Review originals for deletion | Opens the selected archive folder at its Check step (`--view cleanup`). Use it on the folder that holds the copies, not on the project folder. Deletion is a separate step after you accept the copies. |

Both shortcuts launch `archivebench-ui` directly with no PowerShell runtime wrapper. Updating removes the obsolete `Archive footage (terminal).lnk` shortcut if present.

## Legacy launchers

Pass `--legacy` to `archivebench-send-to --install --legacy` (or `-Legacy` to `windows/install-send-to.ps1`) to restore the older Tkinter selector for **Archive footage**, numbered PowerShell prompts for **Archive footage (terminal)**, and the legacy cleanup selector. See [the legacy desktop guide](archive-desktop.md).

## Remove the shortcuts

Open `shell:sendto` in Explorer and delete the three named shortcuts. Copied scripts under `%LOCALAPPDATA%\ArchiveBench\SendTo` can also be removed if no longer needed. Presets, jobs, archives and originals are unaffected. The installer removes older `ArchiveBench`, `ArchiveBench Desktop` and `ArchiveBench Cleanup` shortcut names when updating.

Automated shortcut and terminal checks do not establish that Explorer launching works on every installation. Verify an actual Explorer selection separately. Synthetic encode tests do not establish camera-footage quality or editor acceptance.
