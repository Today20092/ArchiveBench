# Keep a private index of past runs

[Back to the README](../README.md)

`archivebench evidence` copies facts from finished benchmark runs and archive jobs into one small file on your computer. You can then list, inspect or export what you measured for a client without opening each run folder.

Nothing is recorded unless you run `evidence import`. Benchmarks, archive jobs and the Web UI never write to the index, and only [`archivebench suggest`](suggestions.md) reads it to order your next test.

**ArchiveBench keeps this history until you delete it.** No entry expires or is removed because of its age. To delete everything about one client, see [Delete one client](#delete-one-client).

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

A benchmark document also keeps `rec709_policy`, which names how Rec.709 footage was prepared for scoring. Do not compare scores from different policies as if they were the same measurement. Results that do not record it, and documents imported by an older version, show `null` (unknown). Importing the same record again does not fill it in.

It stores text only from a fixed list of technical words, such as encoder names and statuses. Any other text becomes `other` or is left out. So the index holds no frames, prompts, paths, file names, labels, notes, reviewer names, variant names, processor names or error text. An error becomes a short reason code. References such as `trials/2` or `records/3` are positions in the original record. The scope name is stored as you typed it, so the file itself is private.

## Repeats and stale sources

`inspect` and `export` add `marks` beside the documents, keyed by the observation (`export` prefixes its document id). They are worked out at each read and change no document. Trials with the same section and setting are related:

| Mark | Meaning |
| --- | --- |
| `copy_of` | The same encode, saved again or copied into a deeper run. |
| `repeat_of` | Another encode on the same FFmpeg build and machine: a true repeat. |
| `other_setup` | The same setting under another FFmpeg `build` or `machine`; `differs` says which. |
| `unknown_relation` | The records do not prove either. |

`stale` marks every observation of a source that an import found to be a `proxy` (in a `Proxy` or `Proxies` folder, or named like `clip_proxy`) or `source-changed`. Stale observations stay in the history.

- The check happens at import only, on the path the record names. The path is not stored. Import a run again to check its sources again.
- A benchmark source is compared by its quick fingerprint. An archive original is compared by size only, so a change that keeps the size is not seen.
- A missing or unreadable file is unknown, not changed. Another file put at the same path, such as the same name on a reused card, reads as changed.
- The mark stays after the file is restored.

## Problem reports

Importing an archive folder also reads its [problem reports](problem-reports.md): the setting, reason, attribution, first report date and whether it was retracted. Notes and other typed text are not copied. A corrected or retracted report becomes a new document when you import again; the earlier one stays.

## Import again

Importing the same record again, also from a moved or copied folder, gives `unchanged`. Any other content gives `imported` and becomes another document, even for the same run. Nothing is replaced, and the import time does not say which record is newer.

`list --scope` shows each document with its kind, status, import time and number of observations. The documents are not merged, and the index does not say which copies belong to one run.

It keeps the facts that such a comparison needs. Each measurement has these identities:

- `event`: one encode, from its output hash and exact times
- `source` and `section`: the file and the part of it
- `setting`, `build` and `machine`

An identity that the record does not prove is `null`. For example, fixed and target-tuned runs do not save which file they used, and an archive record does not name the tool build of each file. A run names its tool build only when its hashes are [identified as those of programs, not launchers](benchmark.md#which-ffmpeg-a-run-used); runs from older versions do not. No record shows whether two files come from the same shoot. Benchmarks and archive jobs identify files with different hashes, so the index cannot match a benchmark clip to an archived file. It also does not check whether reviewed media still matches.

When a record contradicts itself, the index stores the fact as unknown. A visual review names a trial only if it judged that trial's exact output in the same experiment; otherwise the review stays, without a trial. A file that waits in an archive job shows the settings of its own exception, not the job's default.

## Correct a fact

```powershell
archivebench evidence correct --scope "Client A" DOCUMENT_ID facts.settings.quality 22 --reference trials/1
archivebench evidence correct --scope "Client A" DOCUMENT_ID facts.purpose unknown
archivebench evidence retract --scope "Client A" DOCUMENT_ID CORRECTION_ID
```

A correction is a separate record beside the fact. The stored fact, your run folder and your jobs stay as they were. `inspect` and `export` list the corrections of each document under `corrections`, with the observation and field each one points to, the `original` value and the time it was recorded. `list --scope` counts the corrections of each document that are not withdrawn.

- The field is a path in what `inspect` shows: `status`, or a name under `facts`, such as `facts.values.vmaf`. Add `--reference` for one observation; without it the field belongs to the document.
- The value is a number, `true`, `false`, a technical word that ArchiveBench knows, or `unknown`. It must be the field's own kind, also when the record says unknown: an encoder name for `encoder`, a number for `quality`. Identities, hashes, times and free text cannot be entered.
- A new correction of the same field withdraws the earlier one. `retract` withdraws one without a replacement. A withdrawn correction stays listed with `retracted_at`.
- [`suggest`](suggestions.md) applies corrections. A tool that reads the export must look at `corrections` itself.

Corrections exist only in the index. A rebuild keeps them, and they reappear when you import their document again. Deleting the index file or rebuilding a damaged one loses them, so export first if you need them.

## Delete one client

```powershell
archivebench --json evidence forget --scope "Client A"
archivebench --json evidence forget --scope "Client A" --execute --preview-id ID_FROM_THE_PREVIEW
```

The first command is a preview. The second removes the scope with its corrections and refuses it later, even after a rebuild or under another scope name, until you import it with `--readd`. If another scope also holds some of this evidence, its stored copy stays, but importing it there again needs `--readd` too.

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

A rebuild empties the index and keeps the forget list and your corrections. Import each scope again afterwards. A damaged index, or one from another ArchiveBench version, is reported and left alone until you approve a rebuild. A busy or unreadable file stops the rebuild.

The forget list is a separate file beside the index, `evidence-forgotten.json`. Deleting or rebuilding the index does not touch it. An index from the version that held the list inside is moved to this layout by the first command that reads it; nothing needs to be imported again. An older ArchiveBench then refuses the index and asks you to update. **Do not rebuild it with that older version.** It does not know the list file, so it accepts forgotten evidence again, and the next upgrade drops the corrections.

Some cases need care:

- **Keep `evidence-forgotten.json`.** If it is missing or cannot be read, imports and `forget` stop and change nothing. Restore it. If it is lost, move any unreadable file away, approve a rebuild (its preview says `"forget_list": "missing"`), and forget those scopes again. If you delete both the list and the index, nothing remembers what you forgot.
- A rebuild empties the index, including what links a client to its footage. If you forget a client before importing it again, only its name is refused, not the same runs under another client. To block those too, import the client again first, then forget it.
- If the preview says `"forget_list": "unreadable"`, a damaged older index held the list and it is lost. Forget those scopes again before you import anything.
- If the file is empty or not recognizably an ArchiveBench index, no command changes it. Move it away yourself.
- If the preview says `"forget_list": "scope names only"`, the index comes from another version. Forgotten names stay refused, but their evidence is no longer recognized under another scope name.
- SQLite owns the names `evidence.sqlite3-journal`, `-wal` and `-shm` beside the index. Do not keep your own files under them, and move or delete them together with the index.

## Read it with other tools

The export is plain JSON. The index is a normal SQLite database with the tables `scope`, `document`, `observation` and `correction`; `PRAGMA user_version` holds the format version. Open it read-only. The format can change between versions.
