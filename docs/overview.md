# Add up your archives

[Back to the README](../README.md)

`overview` adds up the archive folders you name. It reads each folder's `archive-manifest.json` and `problem-reports.json`, and the checks of any [recovery folder](recovery-inventory.md) you name with them. It opens no media and changes nothing.

```powershell
archivebench overview E:/Archive F:/Backup E:/Recovery/Shoot-A
archivebench overview E:/Archive F:/Backup --clients clients.json
archivebench overview E:/Archive F:/Backup --clients clients.json --client "Client A" --redact
```

| Line | Meaning |
| --- | --- |
| Input | Size of the originals |
| Copies made | Size of the archived copies |
| Extra storage used now | Copies whose originals are still recorded as kept |
| Potential saving | Original minus copy, for those files. It is not an approval to delete |
| Freed by cleanup | Size of the originals that `cleanup` deleted. The copies still take space |

Files are counted as original deleted, copy made with the original kept, kept without encoding, skipped (saving too small), failed or unfinished. "No saved acceptance" counts copies beside their originals that the saved acceptance does not cover. Cleanup checks the files again, so it can still refuse one that is counted as accepted.

## Counted once

The same folder given twice, a backup copy, or an older snapshot of a resumed job count as one archive. They are matched by the source folder, destination, settings and job saved in the manifest, not by folder name. The most advanced status of each file wins. The disk space that backups take is not added.

Two different archives of one original count its input and saving once (with the larger copy), and both copies as storage.

## "At least"

A folder that cannot be read, a damaged manifest or report file, a missing size or an unrecorded file selection makes the affected numbers "at least", and the reason is listed. Unknown values are never estimated.

## Groups

The same totals are broken down by archive date, drive kind, camera and footage format. Each breakdown adds up to the totals. An original with copies in two groups is listed once, as `A + B`.

Archive date (by month), camera and footage format come from each archive record. A record without them, such as one from an older version, shows `not recorded`. Drive kind is read from the folders you name, at the time you run the command. It is known on Windows only.

To group by client, name a client for each folder in a small JSON file of your own. Relative folders start beside the file. Keep it private. A folder it does not list is `not named`.

```json
{"E:/Archive": "Client A", "E:/Recovery/Shoot-A": "Client A", "F:/Backup": "Client B"}
```

## Problem reports and file checks

Open [problem reports](problem-reports.md) are counted against the setting that made the copy, next to the number of copies made with it. Below 5 copies the line says there is no conclusion. A copy without a report is unknown, not good.

For a recovery folder, the report shows the date of the last recorded [check](archive-health.md) and the latest recorded result of each listed file. Restore rehearsals are not saved, so no restore result is shown.

## A report for a client

`--redact` writes the report to give a client: originals still kept or deleted, sizes, exceptions, what was measured, and the date of the last check. It holds counts, sizes, dates and fixed sentences only: no folder, file name or note.

With `--clients`, only the folders of one client are read, so no other client's data reaches a total, note or error. Pass `--client` when the folders belong to more than one client. Without `--clients`, the report covers every folder you name, so name one client's folders only.

The picture quality line is the score of the preset on its test footage, not of each copy. The report is text or JSON.

For money, use [`archivebench ownership`](ownership-costs.md). There is no HTML page or chart.
