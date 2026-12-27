# Archive files and review cleanup

Reusable jobs enforce explicit suitability consent outside a preset's historical footage scope. Run `archivebench job inspect JOB.json` first. If it reports `acceptance-required`, explicitly accept that uncertainty with `archivebench job inspect JOB.json --accept-uncertain-suitability`, then use `archivebench job run JOB.json --execute`. The Web UI suitability checkbox records the same decision before encoding. This consent is separate from actual visual/editor review, replacement acceptance and deletion approval.

The consent-only `suitability-acceptance.json` records the immutable job, probed footage characteristics, source sizes and modification times; changes invalidate it. This is a stat/probe binding, not a content-hash attestation. Original/archive integrity and cleanup still require their existing hash checks. The manifest and offline summary record the executed suitability decision. Old saved jobs require an explicit decision when none is recorded.

Rejected preflights probe up to four bundled alternatives on the selected footage (one frame per file, 30 seconds per probe). CLI plans and TUI Settings report passed candidates and failed candidates/reasons. Choose an alternative explicitly, review its exact settings and policies and preflight a new job; the current job is never changed automatically. Quality and size/time remain untested/unknown. CLI `job create` also discovers destination jobs: matching selections/settings resume their saved snapshot, while conflicts explain which choices must be resumed or moved to another destination.

After approved cleanup of completed files, the same saved job can resume unfinished files. Deleted-original records remain in its immutable selection and history; preflight and execution recheck their replacement path, settings and hash before skipping them. Changed/missing replacements or other missing originals stop resume. Matching suitability consent for the remaining unchanged files survives approved cleanup.

Use [the Web UI](web-ui.md#projects) to open a project, choose a preset and destination, review output policies, and run or resume a job. It then takes you through checking the copies and freeing up space. [Windows Send to](windows-send-to.md) opens the same UI. The [legacy desktop workflow](archive-desktop.md) remains available with `--legacy`. Existing presets without a container still default to MKV; the text below describes those defaults.

For reusable folder jobs, follow [editor reopening and replacement acceptance](editor-acceptance.md). The job workflow requires an identity-bound replacement decision: actual visual/editor attestations or explicit quality-tradeoff acceptance without inspection, followed by separate cleanup approval after processing ends. Legacy manifests keep their existing documented handling.

## Built-in starter presets

Run `archivebench preset list` for installed paths, then export a starter to your own preset folder. These are research-informed **unmeasured starters**. They have no footage-specific quality, size or timing evidence and do not replace a short comparison or your review.

| Starter | Encoder and controls | Intended tradeoff |
| --- | --- | --- |
| Quality priority | CPU HEVC `libx265`, medium, CRF 20 | Prefer quality within the HEVC starter range; larger output is likely. |
| Balanced | CPU HEVC `libx265`, medium, CRF 24 | General starting point for comparing quality and storage. |
| Space priority | CPU HEVC `libx265`, medium, CRF 28 | More compression within that range; inspect detail and noise carefully. |
| Balanced (AVC alternative) | CPU H.264 `libx264`, medium, CRF 23 | An AVC option when that codec suits the playback or editing workflow. |
| Faster encoding (NVIDIA HEVC) | `hevc_nvenc`, p5, HQ, VBR, CQ 31 | A hardware option for supported source formats; verify availability locally. |
| AV1 alternative (CPU) | `libsvtav1`, preset 6, CRF 30 | A CPU AV1 option to compare for compression and encode time. |

All starters preserve source resolution, frame rate, bit depth and chroma and copy all audio tracks. A starter's encoder may not support the source format: for example, preserving 4:2:2 can rule out an NVIDIA HEVC device or the SVT-AV1 encoder. Choose a compatible encoder or an explicit format reduction; no starter silently converts 4:2:2 to 4:2:0. Numeric CRF/CQ values do not indicate equivalent quality across encoders. Hardware speed, file size, decoder support and editor compatibility must be checked on your machine and footage.

See [hardware availability](hardware.md) for the distinction between installed encoders, successful format probes and measured performance. Your existing saved presets and job snapshots retain their settings when the bundled catalog changes.

## Reusable project jobs

Once you have chosen presets, use these jobs on future folders without repeating the benchmark. The optional [Windows Send to launcher](windows-send-to.md) performs the same operation through Explorer.

The installed runner accepts any source and destination folders. A portable preset contains
settings and historical evidence; a local job contains folder paths, an embedded preset snapshot
and explicit file exceptions. Editing the original preset does not change an existing job.

After execution, open `archive-summary.html` in the destination. Read completed, failed,
kept-original and unfinished outcomes separately. Unfinished or failed work calls for inspection
and recovery with the same saved job; verified replacements still need a human acceptance
decision. When there is no suitable replacement, keep the originals. Potential savings describe
replacement sizes; space is reclaimed only when separately approved cleanup actually removes
originals. Encoding completion alone never authorizes that cleanup.

The summary is a snapshot of recorded verification, settings and historical preset evidence.
Reopening it does not recheck changed files or validate the preset on a new project. Use
`archivebench job inspect project-job.json` to inspect the saved job before restarting it;
execution retains its existing identity and verification checks. Completed verified files can
be reused, while an [interrupted file](#after-an-interruption) usually restarts from the beginning.

```powershell
archivebench job create project-job.json --source footage --output archive-output --preset accepted-preset.json --container mov --timecode preserve --data preserve --audio copy
archivebench job inspect project-job.json
# If required, only after explicitly accepting uncertain suitability:
archivebench job inspect project-job.json --accept-uncertain-suitability
archivebench job run project-job.json --execute
```

Run without `--execute` to inspect first. Preflight lists source/destination mappings, resolved
settings, unsupported preservation cases and a [project space estimate](#plan-project-space).
[Hardware/FFmpeg capability checks](hardware.md)
reject known unsupported combinations before scratch encoding. Remaining candidates, including
unknown hardware, still need short encode/mux probes before full encoding.
A successful probe does not certify editor compatibility or proprietary metadata.
Multiple video streams, and data streams or cover art without a tested preservation path,
produce a keep-original outcome. Camera data follows the job's data policy: `preserve` (MOV
output only, verified), `drop`, or `reject` to keep the original; cover art needs `drop`. Odd
frame sizes for 4:2:0/4:2:2 output, sizes above the NVENC encoder limit, variable frame rate,
HDR/Dolby Vision and audio-only files also keep their originals, with the reason in preflight.
Vertical clips keep their rotation, and MOV/MP4 output keeps a source crop box. Originals
remain intact.

`job create` sets the job's handling without editing the preset: `--container mov|mp4|mkv`, `--timecode preserve|reject|drop`, `--data preserve|reject|drop` (camera data; preserve needs MOV), `--audio copy|aac|none` and `--drop-audio-track N` (repeatable). With any of these flags the job selects every eligible file, the same job the desktop app builds. `job inspect` prints counts and GB to encode and to keep, grouped by a stable reason code with the flag or step that fixes it; `--files` adds per-file rows, and `--json` prints the same as one JSON document.

Optional `--exceptions exceptions.json` on `job create` accepts a JSON list:

```json
[
  {"path": "night/important.mov", "action": "keep-original"},
  {"path": "interview/detail.mov", "action": "stronger-setting", "preset": "stronger-preset.json"}
]
```

Paths identify exact eligible files relative to the source root; traversal, duplicates and
unmatched exceptions are rejected. Stronger settings preserve the same encoder/video/retention
policy and request higher quality. To give some files fewer pixels than others, [choose per group or
file](project-contents.md#choose-what-changes); such a job records `other-resolution` exceptions, which need the exact file name, including upper and lower case. The older actions also accept another letter case when only one file can be meant. Overrides are explicit, never selected automatically.
Create another job with another source/output pair to reuse the same preset for a second project.
Each output has its own `archive-manifest.json`. Resume checks the job snapshot, source hashes,
completed output hashes and settings. Keep-original files are excluded from encoding and cleanup;
files without useful actual savings retain their originals and are recorded as not worth encoding.
New workflow jobs require current replacement acceptance before separate cleanup. Timecode follows the explicit preserve/reject/drop job policy: preservation requires supported MOV/MP4 and verification; reject blocks timecoded input; drop explicitly removes timecode.

[Back to the README](../README.md) · [Configuration and retention options](configuration.md)

## Names that differ only by letter case

Most Linux disks keep `Clip.mov` and `clip.mov` as two files. Each can be chosen, excepted, archived, accepted and cleaned up on its own. Windows, and most USB drives, treat them as one name.

- **Before encoding,** ArchiveBench creates and removes empty files with these names in the destination. If that disk would merge them, nothing is encoded. Rename one original or choose another destination. A preview without `--execute` that cannot write there warns you instead; the encode still makes the check.
- **If the destination keeps both,** the plan warns you and names the files. You cannot copy that archive to Windows, or to another disk that ignores letter case, without losing one. In JSON the names are in `summary.name_clashes`.
- **Cleanup** deletes an original only when its name on the disk is exactly the recorded one, together with its hash and your approval. If you rename an original after archiving, even only its letter case, cleanup refuses. Restore the old name first.
- **Exceptions of a started job** stay with their files. If you add or remove a file with nearly the same name, so that an exception would move, the job stops before encoding.

## Plan project space

Archive jobs also [learn how long each step takes](timing.md) on your own computer.

Run `archivebench --json job inspect project-job.json --files`. Use `summary.project` for the project and the per-file estimates to find gaps.

- **Today.** The scan counts selected originals (including those to keep), unselected video and recognized assets under the source root. Examples include project files, audio, LUTs and sidecars. It skips proxies, archive folders and hidden items. It does not find every dependency or copy these files. Check scan errors and external assets separately.
- **During encoding.** Allow room for originals and outputs together. Compare scratch and available bytes. Scratch uses source sizes and can underestimate peak use. Historical video rates project video size and encode time. The plan adds retained audio, subtitles, attachments and camera data using available rates, AAC targets or attachment sizes. Container overhead is extra. Missing rates or verification timings mean unknown, never zero.
- **After cleanup.** Potential savings assume outputs below the minimum saving will be discarded. Hard links can make savings uncertain. Only completed deletions contribute to `actual_reclaimed_bytes`. A smaller verified copy still takes extra space while you keep both files.

### Stop at a size limit

`archivebench job run project-job.json --execute --size-limit-bytes 200000000000` stops before the next file when the finished archive files plus the estimate for the rest pass 200 GB. Exactly 200 GB still fits. Everything finished stays, originals are not touched and no setting is lowered.

- **What counts:** archive files in the destination. Originals, project assets and the unfinished file are not included, so leave a margin.
- **The estimate:** the preset's measurement for each file. A file without one uses the share that this job's finished files reached. Before the first file is finished, it counts as zero and the text says so. The total can therefore pass the limit by the size of the last finished files.
- **After a stop:** run the same job again with a larger limit, or without one. To use other settings or fewer files, create another job with another destination. The limit is not saved in the job, so give it on every run.
- Without `--execute`, the same option only shows the forecast, in `summary.size_limit` with `--json`.

## After an interruption

Run the same job or command again. Finished files are checked and skipped. The file that was being encoded starts again from the beginning, unless its encode was already verified:

- **A verified encode is used again.** ArchiveBench records its hash before it moves the file into place. A restart accepts the file only if it still has that hash, and checks its streams, duration and frames again.
- **Any other file in that place is refused.** The run stops, names the file and changes nothing. Move the file elsewhere and run again. This covers a file that appears while ArchiveBench encodes, a `.partial` file that no record explains, and an output that an older version finished but had not recorded a hash for, because nothing proves which file it is.
- **FFmpeg stops with ArchiveBench** on Windows and Linux, also when ArchiveBench is killed. A restart also deletes its own unfinished `.partial` file before it encodes. Windows refuses this while a program has the file open; the run then stops and says so.

An FFmpeg can still run on after a kill in three cases: on macOS, when Windows refuses the job object that ties the two together, and on Linux when `ffmpeg` is a wrapper script that starts the real program without `exec`. The checks above still protect the archive. Short read-only FFmpeg queries are not tied to ArchiveBench; they write no file and have time limits of 5 to 30 seconds.

## What a record says about a file

Each newly finished file's record in `archive-manifest.json` also holds `camera` (make and model as the file's own metadata states them, else `null`) and `footage_format` (source codec, size, frame rate and pixel format). A verified file also has `archived_at` (UTC). They only describe the file: no check, approval or cleanup reads them. Older records do not have them and stay valid.

## How files are hashed

`archive-manifest.json` keeps a hash of each original and each archived file. New hashes use BLAKE3 and are written as `blake3:` followed by 64 hex digits. A hash without a name is SHA-256, from an archive made before BLAKE3.

- **Existing archives** keep their SHA-256 hashes. Resume, acceptance, cleanup and recovery check each file with the algorithm that its record names, and never change a recorded hash. Approvals and cleanup previews stay valid. One manifest can hold both.
- **An unknown algorithm, or a missing or damaged hash,** stops the command before it changes a file. For an unknown algorithm, use the ArchiveBench version that made the archive, or a newer one.
- **An older ArchiveBench** cannot check a BLAKE3 archive. It reports the files as changed, or the recovery inventory as unsupported, and deletes nothing. Your files are not damaged; update ArchiveBench. Do not import such an archive into the evidence index with the older version, because it cannot remember those hashes when you forget the client.
- To check a file without ArchiveBench, run the `b3sum` tool from the [BLAKE3 project](https://github.com/BLAKE3-team/BLAKE3). Windows, macOS and Linux have no built-in BLAKE3 command. For a handoff, `recovery export --sha256-list` also writes [SHA-256 lists](recovery-inventory.md#sha-256-lists) that built-in tools can check.

## Check a moved archive

Export the inventory before you move a saved job's archive, with its job manifest intact. This lets you find damage from the copy. If the archive has already moved, you can still export from its new folder, even on another system: the manifest keeps the hashes. Choose a **new** bundle folder outside the archive and originals. This example also copies two files you select. Omit both `--assets-from` and all `--asset` options to export only the inventory and relink guide.

```powershell
archivebench recovery export "D:\Project\Archived" "E:\Recovery\Shoot-A" --project "Shoot A" --assets-from "D:\Project" --asset "Edit.drp" --asset "Color/Look.cube"
archivebench recovery history "E:\Recovery" --search "Shoot A"
```

Use forward slashes for paths relative to the asset root. Export verifies each selected copy under `companions/`. Keep `inventory.json` and `relink.txt` with that folder. Protect the bundle as project data. It contains filenames and may contain private material.

**Copy the archive media separately.** Keep its relative paths. On the destination, point `check` at the bundle first and the copied archive second. The source drive can be offline.

```powershell
archivebench recovery check "E:\Recovery\Shoot-A" "E:\Archived\Shoot-A"
```

To keep dated results of such checks, or to practise a restore, see [archive health checks](archive-health.md). The Web UI can also [make the recovery folder](web-ui.md#archive-health), without companion files.

Read the JSON even when the command exits with code 1. Export and check report `ok: false` for missing or changed files or no matching archived output. Restore affected items from a trusted copy and recheck. A duplicate means two files in a group have the same content; files hashed with different algorithms are not compared. Keep both paths if the project uses them.

An archive made on Windows can be checked on Linux, and the other way round. Copying can change a file name's letter case, or how its accents are stored. If exactly one file differs only in that way and its hash matches, the check reports `match` and gives the present name in `found_as`. Use that name when you relink, or restore the original name.

`job` commands and `cleanup` work only in the folders where the archive was made. They refuse a moved archive and change nothing.

Even when `ok` is true, inspect `complete`, `originals_needed` and the file statuses. The check compares the [recorded hashes](#how-files-are-hashed) of listed outputs and companions only. A partial archive can pass these checks. The result reports `complete` only when the selection is known and every listed source has a matching archived output. Keep originals for skipped, failed, pending or unarchived items. History searches immediate subfolders and shows settings, size differences and checks **at export**. A new check leaves that snapshot unchanged.

Use [a copy of the editing project](editor-acceptance.md#relink-a-project-copy) for relinking. The bundle carries no replacement acceptance or deletion approval.

## Review the settings

Select a measured configuration in the report and click **Export archive settings**. Optionally inspect the saved clips at native size and test grading or editing needs; alternatively explicitly accept the quality tradeoff without claiming inspection.

The exported settings carry the video format, resolution and retention choices selected during setup. Audio and other streams are excluded from benchmark size/time measurements. The runner writes MKV. It cannot guarantee proprietary metadata or editor relinking; test that compatibility separately.

The [configuration reference](configuration.md) describes retention defaults, optional AAC conversion and track removal, supported streams, verification and version 1 manifest behavior. Unsupported streams stop the job rather than being silently omitted.

## Encode a batch

First review the eligible files and settings. This command does not encode:

```powershell
uv run archivebench archive --source D:\Project\Originals --output E:\Project\Archived --settings archive-settings.json
```

After reviewing that list, explicitly execute the batch:

```powershell
uv run archivebench archive --source D:\Project\Originals --output E:\Project\Archived --settings archive-settings.json --execute
```

Originals remain in place. The runner validates outputs before marking them verified. Encodes saving less than 10% are discarded; originals stay intact. A batch failure stops the run and leaves its checkpoint for inspection or restart. Rerun with the same source, output and settings to continue. See [lock-file handling](benchmark.md#restart-and-budgets) after an abrupt shutdown.

## Run an overnight archive next to Originals

The existing runner can handle a full project after you choose and review benchmark settings. Use a neighboring `Archived` directory as the output:

```powershell
uv run archivebench archive --source D:\Project\Originals --output D:\Project\Archived --settings archive-settings.json
uv run archivebench archive --source D:\Project\Originals --output D:\Project\Archived --settings archive-settings.json --execute
```

The first command reviews the list; the second encodes it. Leave the computer awake with enough output space. Relative subfolders are retained, and outputs have an `.archive.mkv` suffix. You can choose another disk instead by changing `--output`.

If using the installed command, omit `uv run`. An agent can adapt the runner for your project, but it should keep the saved settings, checkpoint, hash/path/stream/decode checks and separate cleanup. A convenience scheduling wrapper is a possible future addition; the current runner executes when launched.

## Review and remove originals

**Cleanup permanently deletes the listed originals.** For new jobs, run it only after processing ends, current replacement acceptance and an explicit decision to remove the previewed files. Benchmarking or encoding alone is not permission to delete them.

Preview the cleanup list first:

```powershell
uv run archivebench cleanup --output E:\Project\Archived
```

The preview runs every check that deletion runs, so a damaged replacement shows up here. It ends with a preview ID for this exact list.

Only after current replacement acceptance and approval of the exact list:

```powershell
uv run archivebench cleanup --output E:\Project\Archived --execute --reviewed --preview-id PREVIEW_ID
```

If the preview ID no longer matches, nothing is deleted. Preview again and obtain fresh approval. Omitting `--preview-id` skips this comparison and produces a warning. Deletion cannot be undone.

If cleanup stops during deletion, inspect the manifest. In [JSON mode](terminal-workflow.md#read-command-results), look for `stopped_midway` in `cause`. Check the `deleted` and `remaining` lists before making another preview.

Cleanup requires matching source/output hashes, at least 10% actual savings, audio/video and retention validation, and full decode checks. It validates the whole selection before deleting any original and rechecks hashes before each deletion. The archive runner never deletes originals while encoding.

For immediate use without a benchmark, see [starter presets and job outcomes](terminal-workflow.md#immediate-use-and-job-outcomes). The TUI offers built-in starters and explains uncertain scope, optional sampling, destination resume and the offline job summary. Visual/editor review is optional; explicit quality-tradeoff acceptance records a different decision and never asserts inspection.
