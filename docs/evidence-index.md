# Keep a private index of past runs

[Back to the README](../README.md)

`archivebench evidence` copies facts from finished benchmark runs and archive jobs into one small file on your computer. You can then list, inspect or export what you measured for a client without opening each run folder.

Nothing is recorded unless you run `evidence import`. Benchmarks, archive jobs and the Web UI never write to the index, and no recommendation uses it yet.

## Import and look

```powershell
archivebench evidence import runs/scout "E:\Archive\Launch" --scope "Client A"
archivebench evidence list
archivebench evidence list --scope "Client A"
archivebench evidence inspect --scope "Client A" DOCUMENT_ID
archivebench evidence export --scope "Client A" --output client-a.json
```

- **Sources** are a run folder (`results.json`), an archive folder (`archive-manifest.json`) or a saved job file. ArchiveBench only reads them. It refuses a folder that a run is using.
- **A scope** is the client or project that owns the evidence. Every import needs one. Upper and lower case do not matter. `list` without a scope shows only names and document counts. `export --all-scopes` is the only command that returns several scopes without naming them, and it keeps each one separate.
- Importing several sources is all or nothing.

## What it stores

Each document is one record, a run or a job, as it was when you imported it. It never changes. It holds observations of four separate kinds:

| Kind | Examples |
| --- | --- |
| `predicted` | Estimates saved in a job's preset |
| `measured` | Trials, screens and archived files, including failed, skipped, unfinished and kept originals |
| `human-judgment` | Visual and editor decisions, including rejections |
| `approval` | Quality-tradeoff acceptance, accepted uncertain suitability |

An observation keeps the settings, footage section, numbers with units, tool build, machine and recorded status. Facts that the source does not contain are listed under `unknown`.

It stores text only from a fixed list of technical words, such as encoder names and statuses. Any other text becomes `other` or is left out. So the index holds no frames, prompts, paths, file names, labels, notes, reviewer names, variant names, processor names or error text. An error becomes a short reason code. References such as `trials/2` or `records/3` are positions in the original record. The scope name is stored as you typed it, so the file itself is private.

## Import again

Importing the same record again, also from a moved or copied folder, gives `unchanged`. Any other content gives `imported` and becomes another document, even for the same run. Nothing is replaced, and the import time does not say which record is newer.

`list --scope` shows each document with its kind, status, import time and number of observations. The index does not compare documents. It does not say which encodes repeat each other or which copies belong to one run.

It keeps the facts that such a comparison needs. Each measurement has these identities:

- `event`: one encode, from its output hash and exact times
- `source` and `section`: the file and the part of it
- `setting`, `build` and `machine`

An identity that the record does not prove is `null`. For example, fixed and target-tuned runs do not save which file they used, and an archive record does not name the tool build of each file. A run names its tool build only when its hashes are [identified as those of programs, not launchers](benchmark.md#which-ffmpeg-a-run-used); runs from older versions do not. No record shows whether two files come from the same shoot. Benchmarks and archive jobs identify files with different hashes, so the index cannot match a benchmark clip to an archived file. It also does not check whether reviewed media still matches.

When a record contradicts itself, the index stores the fact as unknown. A visual review names a trial only if it judged that trial's exact output in the same experiment; otherwise the review stays, without a trial. A file that waits in an archive job shows the settings of its own exception, not the job's default.

## Forget a client

```powershell
archivebench --json evidence forget --scope "Client A"
archivebench --json evidence forget --scope "Client A" --execute --preview-id ID_FROM_THE_PREVIEW
```

The first command is a preview. The second removes the scope and refuses it later, even after a rebuild or under another scope name, until you import it with `--readd`. If another scope also holds some of this evidence, its stored copy stays, but importing it there again needs `--readd` too.

This covers every SHA-256 and BLAKE3 value anywhere in the imported records, such as those of footage, encodes and experiments. A later import that contains one of them is refused. Hashes of the FFmpeg programs and the computer do not count, because every client shares them.

- A job that uses a preset made from a forgotten client's benchmark is refused too, because the preset names that benchmark. Add `--readd` if you want it.
- ArchiveBench cannot recognize the footage if the later record shares no hash with a forgotten one. For example, fixed and target-tuned runs save no hash of their source files. The same clip archived before and after the change to BLAKE3 also has two unrelated hashes, so forgetting one archive does not block the other. Import and forget both.

The index keeps only keyed hashes of what you forgot, not the name. Someone who has the file and guesses the exact name can still check the guess.

Forgetting does not cover:

- exports you already made
- the run folders, archive folders and jobs themselves
- backups or synced copies of the index file, or traces that disk recovery tools can find

## Rebuild, reset or repair

The index is `evidence.sqlite3` beside your saved eye profile: `%LOCALAPPDATA%\ArchiveBench` on Windows, or `~/.config/ArchiveBench` when that variable is not set. Your runs and jobs remain the real evidence, so you can always import them again.

```powershell
archivebench --json evidence rebuild
archivebench --json evidence rebuild --execute --preview-id ID_FROM_THE_PREVIEW
```

A rebuild empties the index and keeps the forget list. Import each scope again afterwards. A damaged index, or one from another ArchiveBench version, is reported and left alone until you approve a rebuild. A busy or unreadable file stops the rebuild.

Some cases need care:

- **The forget list lives only in this file.** If you delete the file, or the preview says `"forget_list": "unreadable"`, forget those scopes again before you import anything.
- If the file is empty or not recognizably an ArchiveBench index, no command changes it. Move it away yourself.
- If the preview says `"forget_list": "scope names only"`, the index comes from another version. Forgotten names stay refused, but their evidence is no longer recognized under another scope name.
- SQLite owns the names `evidence.sqlite3-journal`, `-wal` and `-shm` beside the index. Do not keep your own files under them, and move or delete them together with the index.

## Read it with other tools

The export is plain JSON. The index is a normal SQLite database with the tables `scope`, `document` and `observation`; `PRAGMA user_version` holds the format version. Open it read-only. The format can change between versions.
