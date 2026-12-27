# Report a problem with an archived clip

[Back to the README](../README.md)

Use this after an archive is made, when a copy looks or plays wrong, or when you want to note that it is good. A report is your observation. It changes no score, quality floor, acceptance, approval or cleanup, so a problem report does not block deletion: record a `reject` with `archivebench acceptance` for that.

```powershell
archivebench problem add --output ARCHIVE --clip shoot/a.mov.archive.mkv --time 12.5 --reason banding
archivebench problem list --output ARCHIVE
archivebench problem correct --output ARCHIVE --id 1 --attribution already-in-source
archivebench problem retract --output ARCHIVE --id 1 --note "Wrong display"
```

`--clip` is the archived file, relative to `ARCHIVE` (with `/`) or its full path. `--time` is seconds from the start of the clip.

| Field | Values |
| --- | --- |
| `--kind` | `problem` (default), `positive`, `tie` (you cannot tell copy and original apart) |
| `--reason` (problems, required) | `banding`, `blocking`, `lost-texture`, `shadow-noise`, `color`, `audio`, `playback`, `missing-assets`, `corrupted-media` |
| `--attribution` (problems) | `already-in-source`, `added-by-compression` (an encoder fault), `false-technical-flag`, `editorial-choice` (a visual preference), `unknown` (default) |
| Optional text | `--purpose`, `--display`, `--player`, `--look`, `--note` |

## What is kept

Reports are in `problem-reports.json` in the archive folder, apart from the manifest. Move the folder and they move with it. The originals are not needed.

Each report holds the clip's recorded output hash, source hash and settings from the manifest, and whether the copy matched, had changed or was missing when you reported it. `correct` and `retract` add a new state and keep the earlier ones. To change the kind, retract and add again.

`list` counts clips, not reports: several standing reports on one clip count once. Retracted reports do not count. A clip with no report is unknown, not good.

## Not covered

- No warning appears when you start a similar project later.
- ArchiveBench does not keep a private reference section of the footage.
- The Web UI has no report action, and recovery bundles hold no reports.
