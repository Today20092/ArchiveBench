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

Each document (one run or one job) holds observations of four separate kinds:

| Kind | Examples |
| --- | --- |
| `predicted` | Estimates saved in a job's preset |
| `measured` | Trials, screens and archived files, including failed, skipped, unfinished and kept originals |
| `human-judgment` | Visual and editor decisions, including rejections |
| `approval` | Quality-tradeoff acceptance, accepted uncertain suitability |

An observation keeps the settings, footage section, numbers with units, tool build, machine and recorded status. Facts that the source does not contain are listed under `unknown`.

It stores text only from a fixed list of technical words, such as encoder names and statuses. Any other text becomes `other` or is left out. So the index holds no frames, prompts, paths, file names, labels, notes, reviewer names, variant names, processor names or error text. An error becomes a short reason code. References such as `trials/2` or `records/3` are positions in the original record. The scope name is stored as you typed it, so the file itself is private.

## What counts as the same measurement

Importing the same run again, or from a moved or copied folder, changes nothing. Each imported document reports one result:

| Result | Meaning |
| --- | --- |
| `imported` | New in this scope |
| `unchanged` | Already stored |
| `updated` | The record has everything that was stored, plus later facts |
| `kept newer` | The record is an older copy; the stored facts stay |
| `conflict` | The records differ and nothing proves which is newer; the stored facts stay |

A failed trial that later succeeded can also give a `conflict`. To accept the other record anyway, forget the scope and import its sources again with `--readd`.

If two runs have no finished encodes of their own, only identical records count as the same run.

`list --scope` counts how measurements relate:

- `measurements`: recorded encodes. A trial with three timings counts as three.
- `repeat_timings`: the same section, setting, tool build and machine, encoded again. A cached copy of an earlier timing is not a repeat.
- `source_files`, `settings`, `tool_builds`, `machines`: how many different ones were measured. Driver and tool changes also count as a different machine, because runs save one combined hardware identity.
- `cannot_be_compared`: measurements with a missing identity.

A different source file may come from the same shoot. The records cannot show that, so it stays unknown. Fixed and target-tuned runs do not save a source identity either, so only runs of the same experiment count as repeats there. Benchmarks and archive jobs identify files with different hashes, so the index cannot match a benchmark clip to an archived file. An archive record names the tools of its latest run only, so the tool build of each archived file is unknown. The index does not check whether reviewed media still matches.

## Forget a client

```powershell
archivebench --json evidence forget --scope "Client A"
archivebench --json evidence forget --scope "Client A" --execute --preview-id ID_FROM_THE_PREVIEW
```

The first command is a preview. The second removes the scope and refuses it later, even after a rebuild or under another scope name, until you import it with `--readd`. Evidence that another scope also holds stays in that scope.

This covers the measurements and the footage. A later import is refused if it contains any forgotten measurement, including a cached copy, or uses a forgotten source file. It cannot recognize footage in a run that saved no source identity and shares no measurement or experiment.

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

A rebuild replaces the index with an empty one and keeps the forget list. Import each scope again afterwards. A damaged index, or one from another ArchiveBench version, is reported and left alone until you approve a rebuild. A busy or unreadable file stops the rebuild.

Three cases need care:

- **The forget list lives only in this file.** If you delete the file, or the preview says `"forget_list": "unreadable"`, forget those scopes again before you import anything.
- If the file is empty or not recognizably an ArchiveBench index, no command changes it. Move it away yourself.
- If a leftover `evidence.sqlite3-journal` file stops a new index, move that file away yourself too.

## Read it with other tools

The export is plain JSON. The index is a normal SQLite database with the tables `scope`, `document` and `observation`; `PRAGMA user_version` holds the format version. Open it read-only. The format can change between versions.
