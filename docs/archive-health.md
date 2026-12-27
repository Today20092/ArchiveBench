# Archive health checks

[Archiving](archiving.md#check-a-moved-archive) · [Recovery inventory](recovery-inventory.md) · [Back to the README](../README.md)

These two commands work from a [recovery folder](recovery-inventory.md) and the archived files. They need no originals, no evidence database and not the computer that made the archive.

The Web UI has both under [**Archive health**](web-ui.md#archive-health) on a project page. It always records the check. It has no copy names, companion files or status words from the tables below; use the commands for those.

## Check what is known

```powershell
archivebench recovery health "E:\Recovery\Shoot-A" "E:\Archived\Shoot-A"
```

This reads and hashes every listed file and writes nothing. It exits with code 1 unless every listed file matches now.

To keep the result, add `--record`. It adds a dated entry to `checks.json` in the recovery folder. Earlier entries stay. A recorded hash is never changed, and no file is repaired.

```powershell
archivebench recovery health "E:\Recovery\Shoot-A" "E:\Archived\Shoot-A" --record --next-review 2028-01-15
```

`--next-review` is your own choice of date, kept with the record. The result shows `review_due` from that day. Nothing runs by itself. The Web UI's project list shows when a check is due, for a recovery folder that was made there.

### Decode the files

```powershell
archivebench recovery health "E:\Recovery\Shoot-A" "E:\Archived\Shoot-A" --decode
```

This decodes each archived file that is there, from start to end, with the FFmpeg on your `PATH`: the first video stream and all audio, as archive verification does. It can take as long as playing the files, or longer. The result also names the FFmpeg version. `--record` keeps both.

| `decoding.result` | Meaning |
| --- | --- |
| `decodes now` | FFmpeg reached the end and printed no error. |
| `fails` | FFmpeg stopped or printed an error; `reason` holds its last line. The command exits with code 1. |
| `cannot check here` | This FFmpeg lacks a decoder for the file. This says nothing about damage. |
| `not checked` | The file was not read. Companion files are never decoded. |

The decode result and the hash result are separate: a changed file can still decode, and a file can match its hash and fail to decode.

### Name your copies

```powershell
archivebench recovery health "E:\Recovery\Shoot-A" "F:\Shoot-A" --record --copy "Drive B"
```

`--copy` saves your own name for the copy that was read. No serial number and no path is saved. The result lists each name with `last_verified`, the last check in which every archived file of that copy matched. When a file is changed or missing, `last_matched_in` names the other copies whose last recorded read of it matched; check such a copy again before you rely on it.

With `--copy`, `status`, `last_verified` and `changed_on` come from that copy's own records, plus any unnamed record of a difference. **The names are yours.** ArchiveBench does not know whether two names are two drives, or whether two copies can fail together.

### Status of each file

| `status` | Meaning |
| --- | --- |
| `verified now` | Read now; the bytes match the inventory. |
| `verified earlier` | Not read now. The last recorded read matched, on `last_verified`. |
| `changed or corrupt` | The bytes differ now, or they differed at the last recorded read and the file cannot be read now. |
| `missing` | The folder is there; this file is not. |
| `not mounted` | The archive folder is absent or empty, and no earlier read is recorded. A wrong path looks the same. |
| `unknown` | The system could not read the file, and no earlier read is recorded. |
| `keep_original`, `failed` and other archive states | The file has no replacement in this archive. |

`now` always shows what this run saw. `changed_on` keeps the last date of a recorded difference, also after a good copy matches again. Only recorded checks are remembered.

### Separate facts

| Fact | Values | What it says |
| --- | --- | --- |
| `integrity` | `verified now`, `failed`, `unknown` | Whether the bytes are the recorded ones. |
| `completeness` | `complete`, `incomplete`, `unknown` | Whether every selected original has a replacement and every listed file is there. |
| `decoding` | `decodes now`, `fails`, `cannot check here`, `not checked` | Only with [`--decode`](#decode-the-files). |
| `playback` | `problem reported`, `unknown` | From your [playback problem reports](problem-reports.md) in the archive folder. A matching hash never says that a file plays on your device. |

## Rehearse a restore

```powershell
archivebench recovery rehearse "E:\Recovery\Shoot-A" "E:\Archived\Shoot-A" "D:\Rehearsal" --file "day1/C0001.mov" --file "companions/Edit.drp"
```

Name originals as the inventory lists them, and companions as `companions/NAME`. The chosen files are copied into the target and hashed there. This restores the archived replacement, not the original.

- The target must be new or empty, and outside the archive and the recovery folder.
- The command stops before it writes when the drive has too little free space.
- Nothing is overwritten. A copy that was interrupted keeps the ending `.partial`. Delete that folder yourself, or choose another.
- A copy that does not match is kept and reported as `changed or corrupt`.
- The check reads the new copy, which the computer may still hold in memory. It does not prove that the drive stored it.
- Open the copies in your player or editor yourself; only that shows that they play.

## Limits

- Without `--copy`, a record does not say which copy was read, and the newest entry can come from any copy.
- The file is not signed, so anyone who can write the folder can edit it.
- Nothing finds copies for you, proves that they are independent, or analyses picture or audio.
