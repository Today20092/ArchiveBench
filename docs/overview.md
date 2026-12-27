# Add up your archives

[Back to the README](../README.md)

`overview` adds up the archive folders you name. It reads each folder's `archive-manifest.json` and `problem-reports.json`. It opens no media and changes nothing.

```powershell
archivebench overview E:/Archive F:/Backup
archivebench --json overview E:/Archive --redact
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

## Sharing it

`--redact` keeps counts, sizes and fixed sentences only: no folder, file name or note.

For money, use [`archivebench ownership`](ownership-costs.md). There is no HTML page or chart.
