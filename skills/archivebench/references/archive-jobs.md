# Run a reusable archive

Read `summary.project` from `archivebench --json job inspect JOB.json --files`. Report selected and kept originals, unselected video, recognized assets, estimated video and retained streams, scratch versus free space, encode and verification time and unknowns. Counting assets does not copy them. Separate potential savings from actual reclamation.

## Recovery

Export before moving a saved job archive. Use a new bundle outside originals and outputs. Copy only explicitly selected companion files with relative slash-separated names. Copy the archive media separately. An archive that has already moved, also from another system, can still be exported from its new folder; `job` and `cleanup` refuse it there.

```powershell
archivebench recovery export ARCHIVE BUNDLE --project Shoot --assets-from PROJECT --asset Edit.drp
archivebench recovery check BUNDLE MOVED_ARCHIVE
archivebench recovery history BUNDLE_PARENT --search Shoot
```

History shows export snapshots. Read check results even on exit 1. Check `complete` and `originals_needed`. Report missing, changed, duplicate and unarchived items and unknown selection. `found_as` names a matching file whose letter case or accents changed in the copy. If a job plan has `summary.name_clashes`, tell the user before encoding: those files cannot both be copied to Windows or another disk that ignores letter case. Keep originals for every gap even when `ok` is true. Restore companions separately. Use `relink.txt` on a project copy only. Reopen and verify paths, edits, sync, channels, color, timecode and metadata. The bundle grants no editor acceptance, replacement consent or deletion approval.

## Read-only checks

Run only the ones that answer the user's question. Add `--json`. None of them changes a file, a plan or an approval.

- `copies FOLDER [--records FOLDER]`: identical files and recorded compressed copies. Run it before compressing footage that may already hold copies.
- `selections FOLDER --edit EDIT.otio`: which files an edit uses. Never read "unused in this edit" as low value.
- `reframe SOURCE --delivery WxH --compare SIZE`: room left to crop. Run it before suggesting fewer pixels for footage that may be reframed. It says nothing about quality.
- `contents PROJECT --preset P --destination DIR --fit-reserve-bytes BYTES`: one option per group that fits, or the shortfall. Add `--fit-floor VMAF` for the user's quality minimum and `--fit-delivery WxH` to keep room to crop; never lower either to make it fit.
- `ownership ASSUMPTIONS.json`: costs from the user's own assumptions. Do not invent prices.
- `defects SOURCE ENCODE --start S --seconds D`: what the source already had and what the encode added.
- `look SOURCE ENCODE [--lut FILE]`: difference under one LUT and fixed stress steps. Answer its `questions` from the user, never from a camera tag. Both take `--views NEW_FOLDER` for an offline side-by-side page and `--save NEW_FILE` for the values; a person has to judge the pictures.

For finished archives and client work:

- `job run --size-limit-bytes BYTES`: stops before the next file when the archive is forecast to pass the limit. On `cause: size_limit`, ask the user for a larger limit, none, or a new job. Never lower a setting to fit.
- `job create` and `job inspect` warn when a selected file is already a compressed copy or is selected twice. Show the warning; add `--records FOLDER` for archives kept elsewhere.
- `recovery health BUNDLE ARCHIVE`: what is verified now and earlier. Add `--record` only when the user wants the check kept, `--decode` to play every file through FFmpeg (slow), and `--copy NAME` for the user's own name of that copy.
- `recovery rehearse BUNDLE ARCHIVE NEW_FOLDER --file NAME`: a restore test into a new folder.
- `overview FOLDER...`: totals across archives. For a client, use `--clients FILE --client NAME --redact`, which reads only that client's folders.
- `client check PLAN --rules FILE`: run it before proposing a job or cleanup for a client with a rules file; only `fits` passes. Create that client's jobs with `job create --client-rules FILE`: the run and cleanup then refuse what the rules forbid, and nothing overrides them. Never run `client share --execute` without the user's approval of that exact preview.
- `suggest CLIP --scope CLIENT --goal smallest`: test order from that client's history. It qualifies nothing; run its `first_test`. Show its `problem_reports` to the user; filter with `--10-bit`, `--this-computer` or `--purpose`.
- `replay --scope CLIENT --goal smallest`: whether that order would have worked on saved projects. Report `cannot decide` as it is and claim no speed-up.
- `offload FILE.json`: local against another computer, from the user's numbers. It sends nothing and permits no transfer.

To hand a plan to another agent, use `explain job JOB.json` or `explain contents FOLDER`. For a finished run or archive, use `explain record FOLDER`; it opens no media, so it never proves that files are intact now. Add `--full-paths` to the first two only when the user wants names in it. It approves and starts nothing.

After archiving, record what the user saw with `problem add`. It grants no acceptance or deletion. `job inspect` reports `summary.timing`; report `unknown` as unknown. Add `--sha256-list` to `recovery export` when another tool must check the copy. `evidence forget` removes one client from the private history and `evidence correct` records a correction; use them only when the user asks.

## Job execution

For human-driven archival, launch `archivebench ui` (or `archivebench-ui`) with `--preset-directory` and one project folder, which opens as a project with the steps Look, Choose, Archive, Check and Free up space. Only the first path is used. `--view archive PROJECT` opens the Choose step and `--view cleanup ARCHIVE_FOLDER` the Check step. The user records acceptance in Check and deletes in Free up space; the worst moments shown there are hints and accept nothing. The project page also has Archive health and Problems. Review preflight before running. Stop waits for the active file to finish; completed records remain and interrupted clips restart. Use the noninteractive CLI below for agent automation. Cleanup remains separate. Do not infer Explorer compatibility from a direct launch test.

For interactive Windows selection, use `archivebench-desktop --root PROJECT`. It selects an Original Footage subtree by default, proposes Archived Footage, and exposes explicit MOV/MP4/MKV, audio, data and timecode policies. Review the selected file list and chroma statement. The GUI saves an immutable shared job; preflight and a typed ARCHIVE confirmation precede full encoding. Use the CLI for automation. Desktop jobs display encode progress and continue individual encode/verification failures while preserving originals; identity conflicts and storage problems stop the batch. Legacy Proxy Watcher jobs remain with their old runner.

To explain what a finished folder holds or what space a copy would free, run `archivebench --json contents SOURCE --copy-gb GB --destination FOLDER`. It is read-only. Present `groups` as suggestions and ask about the `review` list. Totals are null unless `status` is `complete`. `potential_savings_bytes` is never reclaimed space or permission to delete. Pass `--copy-gb` only with a size the user or a measurement gave you.

To let the user choose per project, group or file, add `--preset PRESET.json --fewer-pixels 1080p` (or a preset measured at fewer pixels) and show both `options` with their `keeps`, `stay_unchanged` and sizes; a null size is unknown, so never estimate one. Ask once for the intended use and playback device (`--use`, `--device`); "unknown" is a valid answer. Record a `--playback-check` only as the user's own report. Then pass the user's `--prefer`, `--group GROUP=CHOICE` and `--pick FILE=CHOICE`; files in `unknown` stay unchanged unless the user picks them. `next_commands` holds the matching `job create`, which saves the choices and approves no deletion. Keep its `--preview-id`: it refuses when the chosen files or their settings changed since the preview. Then show the new preview to the user; do not drop the option to get past it. A playback result names one size and says nothing about another.

Use the shared reusable job commands. A job snapshots its preset and keeps paths, exceptions and resume state separate from historical preset evidence:

```powershell
archivebench --json job create JOB.json --source SOURCE --output DESTINATION --preset PRESET.json `
    --container mov --timecode preserve --data preserve --audio copy
archivebench --json job inspect JOB.json          # summary: encode and keep counts/GB, keep reasons with fixes
archivebench --json job inspect JOB.json --files  # add per-file rows with reason codes
archivebench job run JOB.json
# Only after the user explicitly accepts uncertain suitability shown by preflight:
archivebench job inspect JOB.json --accept-uncertain-suitability
archivebench job run JOB.json --execute
```

Set the job's handling with flags on `job create`, never by editing the preset (an edited preset fails its fingerprint check): `--container mov|mp4|mkv`, `--timecode preserve|reject|drop`, `--data preserve|reject|drop` (camera data such as Sony lens/gyro tracks; preserve needs MOV), `--audio copy|aac|none`, and `--drop-audio-track N` (repeatable). With any of these flags the job selects every eligible file, the same job the desktop app builds. Without them, the preset's own policies apply.

`job inspect --json` prints `summary` first: `{"encode": {"files", "gb"}, "keep": [{"reason", "files", "gb", "fix", "example"}]}`. `reason` is a stable code (for example `timecode_policy`, `camera_data_policy`, `variable_frame_rate`, `hdr`, `unreadable`); `fix` is the `job create` flag or step that resolves it, or null when only keeping the original fits. Fix a reason by creating a new job with the named flag; do not edit the saved job. The summary also lists `pixel_format_changes` (report any `reduces_chroma` to the user), total `estimates`, and `acceptance_required`: when true, `job run --execute` needs `--accept-uncertain-suitability`, which only the user can grant.

The flags select every eligible file under `--source`, including edited exports and renders; mark files to leave alone as `keep-original` in an `--exceptions` file. Preflight writes one-frame probe files to a temporary folder next to `--output` (on the destination drive) and removes each one.

Create a separate job/output root per project. Inspection runs short scratch encode/mux compatibility probes, but does not run full archive encodes. Execution probes, encodes and verifies; repeating it resumes matching inputs. Use `--exceptions EXCEPTIONS.json` on job creation for a list such as `[{"path":"night/clip.mov","action":"keep-original"}]`. A stronger-setting exception also provides `"preset":"stronger.json"`; only an explicitly stronger setting with the same format/retention policy is allowed. Never silently choose overrides.

Creation discovers a saved job at the destination and reuses its immutable snapshot when the source, selected files, settings and exceptions match. Conflicts require resuming the saved choices or choosing another destination. CLI creation selects all eligible files outside the destination; use an existing selection job to resume a subset.

Resume the same saved job after approved cleanup of completed originals. Deleted-original records retain their selection/history and are skipped only after their replacement mapping, settings and hash are checked again; other missing originals or changed/missing replacements refuse resume. Unfinished files still process normally, and prior suitability consent survives only for the unchanged remaining scope.

Preflight reports `suitability.status`. An `acceptance-required` job cannot encode until the user explicitly accepts uncertain suitability: use `--accept-uncertain-suitability` with inspect/run, or check the suitability checkbox in the Web UI before running. The consent-only `suitability-acceptance.json` binds that decision to the immutable job, actual probed footage characteristics, source sizes and modification times. Changed settings, selection, scope or source identity require a fresh decision; older jobs receive no invented consent. This stat/probe binding is not a content-hash attestation. Archive and cleanup hash verification remains authoritative. The executed decision appears in the manifest and offline summary, separately from visual/editor and replacement/deletion acceptance.

On rejection, preflight can try up to four bundled alternatives on the selected footage, one frame per file with a 30-second limit per probe. It skips these probes for gaps that every bundled choice shares. Execution probes only the selected plan. Both passed candidates and failed candidates/reasons appear in the CLI plan and Web UI preflight table. These are technical compatibility probes; quality and size/time estimates remain untested/unknown. Offer the actual passed choices for explicit selection, then create/review a job with that exact preset and policy and preflight again. Never select, convert or replace the current snapshot automatically. A failed current choice continues to keep originals.

The legacy runner writes `.archive.mkv`, rejects unsupported streams and discards encodes below its savings threshold. Check timecode, data streams, sidecars and proprietary metadata before replacement. Reusable jobs can preserve camera data streams such as Sony `rtmd` (lens/gyro) with `data_mode: preserve` and MOV output; MP4/MKV cannot carry them. Vertical clips keep their stored frame and rotation; MOV crop boxes are kept in MOV/MP4 output. Variable frame rate, HDR, odd sizes and frames above NVENC limits keep the original with a specific reason. Container or filename changes can affect project relinking. Unsupported cases keep originals until a tested adaptation exists; a converted video playing successfully does not certify an editing project.

Report actual bytes and savings including retained streams. Run `archivebench acceptance inspect --output DESTINATION` for the mapping and evidence gaps. For optional actual human review, use `acceptance record --output DESTINATION --kind visual --decision accept --reviewer NAME`. Record the separate editor check with `--kind editor --decision accept --reviewer NAME --editor "NAME VERSION" --project-copy COPY`. Never fabricate attestations. Unsupported editor workflows remain unverified.

Alternatively record the user's explicit decision with `acceptance record --output DESTINATION --kind quality-tradeoff --decision accept --reviewer NAME --note REASON`. This asserts no visual/editor inspection and cannot waive preservation gaps or integrity checks. After processing ends, explain `archive-summary.html`, resume and separate deletion preview/approval. Completion: each authorized file has a verified output or an explicit kept-original, failed or unfinished outcome; actual savings and potentially reclaimable storage are distinct.
