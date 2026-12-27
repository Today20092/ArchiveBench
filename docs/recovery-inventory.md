# Recovery inventory format

[Archiving](archiving.md#check-a-moved-archive) · [Back to the README](../README.md)

This page is for someone who writes their own reader of `inventory.json`, the file that `archivebench recovery export` makes. [read_recovery.py](examples/read_recovery.py) is a complete reader that imports nothing from ArchiveBench. [A small fixture](../tests/fixtures/recovery) holds version 1 and version 2 inventories of the same archive; its media files are stand-ins, not video.

```bash
python docs/examples/read_recovery.py tests/fixtures/recovery/v2 tests/fixtures/recovery/archive
```

It exits with code 1, because one file of the fixture is missing on purpose.

## A recovery folder

| Item | Contents |
| --- | --- |
| `inventory.json` | The record described here. |
| `relink.txt` | The same mapping as text, for a person. |
| `companions/` | Copies of the extra files that were selected at export. |
| `problem-reports.json` | Only when the archive holds [problem reports](problem-reports.md#recovery-folders) about these files. Not part of the inventory or its `binding`. Readers may ignore it. |
| `checks.json` | Only after [`recovery health --record`](archive-health.md). Readers may ignore it. |
| `archive.sha256`, `companions.sha256` | Only with [`--sha256-list`](#sha-256-lists). |

The archived media is not in this folder. The inventory holds no drive letter or absolute path: the reader is told where the archive root is now.

## Read it safely

1. Read `inventory.json` as UTF-8 JSON. Require `type` to be `"archive-recovery"` and `version` to be `1` or `2`. Refuse any other version.
2. Remove `binding` and compare it with the SHA-256 of the rest, serialized as Python's `json.dumps(data, sort_keys=True)` does it: keys sorted, `, ` and `: ` as separators, every non-ASCII character as `\uXXXX`, numbers as Python writes them (`30`, `23.5`). The file itself is indented differently, so do not hash its bytes. The binding finds accidental edits. **It is not a signature:** anyone can edit the file and compute a new one.
3. Treat every name as data. A name is relative, uses `/`, and has no empty, `.` or `..` part, no `\` or `:`, and no name that Windows reserves. Refuse the inventory otherwise. Do not follow links out of the chosen folder.
4. Compare names exactly: `Clip.mov` and `clip.mov` are two items. Refuse a repeated `source` or `output`.
5. Never write into the inventory. An edit breaks the binding and destroys the evidence of the export.

## Fields

| Field | Meaning |
| --- | --- |
| `project` | The label given at export. |
| `files` | One row for each selected source. |
| `companions` | One row for each file under `companions/`: `output` and its hash. |
| `selection_known` | `true` when the archive job saved which files were selected. |
| `settings` | The job's base settings. A row can differ. |
| `saved_bytes` | Original bytes minus archived bytes over the archived rows, or `null` when a size is unknown. |
| `checked_at`, `counts`, `ok`, `complete` | The result **at export**, not now. Early version 1 files may lack `complete`. |
| `binding` | See above. |

A row in `files`:

| Field | Meaning |
| --- | --- |
| `source` | The original's path below the original root. This is the identity of the item. |
| `status` | `verified` or `original_deleted`: archived. `original_deleted` says that ArchiveBench recorded a deletion, not that no copy of the original exists. |
| | `keep_original`, `not_worth_encoding`, `failed`, `pending`, `unarchived`: no replacement. The last three are unfinished; `unarchived` was selected and has no record. |
| `output` | Archived rows only: the archived file below the archive root. It is `source` + `.archive.` + `settings.container` (`mkv` when absent). |
| `settings` | Archived rows only: encoder, quality, formats and retention settings. |
| `at_export` | Archived rows only: `match`, `changed` or `missing` when exported. |
| hashes | Archived rows only: see the versions below. |

## Versions 1 and 2

Only the hash fields differ.

| | Version 1 | Version 2 |
| --- | --- | --- |
| Archived file | `sha256` | `hash` |
| Original | `source_sha256` | `source_hash` |
| Companion | `sha256` | `hash` |
| Value | 64 hex digits, always SHA-256 | `blake3:` and 64 hex digits, or 64 hex digits alone for SHA-256 |

Both algorithms give 64 hex digits, so never guess: a value without a name is SHA-256. One version 2 inventory can hold both. Refuse an unknown algorithm name.

## Check an archive

Find each archived row's `output` below the archive root, and each companion below `companions/`, as below. Hash it. The result is `match`, `changed` or `missing`. Rows without an `output` keep their status. Then:

- `ok`: nothing is missing or changed, and at least one archived file matched.
- `complete`: `ok`, `selection_known`, and no row without a replacement.
- `originals_needed`: the `source` of every row without a replacement.
- `duplicates`: files in one group with equal content and the same algorithm.

**Match files by their whole relative path, never by the file name alone.** Cameras repeat names in different folders.

### Find a file

Copying to another system can change a name's letter case, or how its accents are stored. So, for each `output`:

1. List the folders and collect every path that equals it when both are normalized to NFC, case-folded and normalized to NFC again, part by part.
2. If the exact name is among them, take it.
3. Otherwise drop each path that another row of the same group names exactly, or that an earlier row took. Take the path that remains only if there is exactly one. Else the file is `missing`.

When the name on the disk differs from `output`, the result carries it in `found_as`. Its hash still decides between `match` and `changed`. Use that name when you relink.

A file that was renamed or moved in any other way reads as `missing`; you can find it again by its hash.

## What is unknown

The inventory does not answer these questions. A reader must say "unknown", not guess.

- **Are the originals still there, and unchanged?** No check reads an original. You can compare a copy that you find with `source_hash`. Rows without a replacement have no hash at all: only their path identifies them.
- **What was not selected?** Sidecars, audio, project files and other video are absent unless they are companions or selected sources. When `selection_known` is `false`, even the list of selected files may be short.
- **Why is a file missing?** An unplugged drive, a wrong archive root and a deleted file look the same.
- **Does it play, look right or work in an editor?** A matching hash only says that the bytes are those that were recorded. The inventory carries no playback result, visual acceptance or deletion approval.
- **Timing.** No duration, frame rate, timecode or timebase is recorded, and nothing says that a time in the original is the same time in the archive. Do not carry a transcript or a marker across by file name.
- **Roles.** Nothing marks a proxy, a preview or another version of the same shot.
- **Sizes.** There is no size per file, only `saved_bytes`.
- **Where, who and whether.** No current drive location, owner, access permission or right to publish. A copy of an inventory grants none of them.

## SHA-256 lists

Windows, macOS and Linux can compute SHA-256 without extra software, but not BLAKE3. Add the lists at export:

```powershell
archivebench recovery export "D:\Project\Archived" "E:\Recovery\Shoot-A" --project "Shoot A" --sha256-list
```

`archive.sha256` names the archived files relative to the archive root. `companions.sha256`, made when you select companions, names them relative to `companions/`. Run each check **from that folder**.

Linux:

```bash
sha256sum -c /path/to/Shoot-A/archive.sha256
```

macOS:

```bash
shasum -a 256 -c /path/to/Shoot-A/archive.sha256
```

Windows PowerShell. No output means that every listed file matched:

```powershell
Get-Content -Encoding utf8 "E:\Recovery\Shoot-A\archive.sha256" | ForEach-Object {
  $expected, $name = $_ -split '  ', 2
  $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $name -ErrorAction SilentlyContinue).Hash
  if ($actual -ne $expected) { "FAILED  $name" }
}
```

- **The lists use the names that the files have on the disk at export.** If a later copy changes letter case or accents, a disk that keeps them reports those files as failed. Use `recovery check` or the reader, or export again from that copy.
- **The lists cover only archived files and companions.** A partial archive passes them. Read `complete` and `originals_needed` in the inventory.
- **A list is written only when every listed file matches its recorded hash.** Otherwise the export stops and publishes no inventory, because a shorter list would pass and hide the damaged file.
- The lists are plain text outside the `binding`. `recovery check` does not read them. Keep them with the folder, and use the inventory's hashes if the two disagree.
- For an archive with BLAKE3 hashes, each file's SHA-256 comes from the same read as its BLAKE3 check.
