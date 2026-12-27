# Archive completed projects from the terminal

For an interactive interface with scene suggestions, the Hardware × Format Matrix, live charts, Preset Packs, archiving, and cleanup review, use [the Web UI](web-ui.md). This guide covers the command-line and scripted workflow.

The command and agent skill share one engine, preset format and job records. No agent or API key is needed here. Install the current revision using [installation](installation.md); the initial published 0.1.0 wheel may lack these commands. Check `archivebench --help`.

![Six steps: check the computer, choose footage, set the comparison, run the benchmark, review and save a preset, then archive future projects while keeping originals.](diagrams/user-flow.svg)

For [one goal](benchmark.md#check-a-preset-or-search-for-one-goal), use `bench --preset` to check existing settings or `bench --goal smallest` or `bench --goal fastest` to search. After archiving, [export a recovery inventory](archiving.md#check-a-moved-archive) before moving the files.

## Read command results

Start with `archivebench bench --help` for a working example. For scripts, `archivebench --json status runs/scout` and `archivebench status runs/scout --json` are equivalent. Read one result from standard output. Progress goes to standard error. Check the exit code and the result. For example, `recovery check` returns a report with `ok: false` and exits with code 1 if the copy fails verification.

- On a usage error (exit 2) or command exception, read the last JSON line on standard error. Check `reason`, `hint` and any `cause` or `closest` suggestion. `setup` still asks questions. Use `bench` for an unattended comparison.
- Check `warnings` and `next_commands` when present. Each suggestion has `run`, `ready` and `needs`. Fill in missing values and check the action before running it. A deletion command still needs separate approval of the exact preview.
- `bench` and `benchmark` show up to 20 skipped items with shortened reasons. Read `skipped_count` and follow `results` for full details. `bench --full` restores repeated pack fields listed in `omitted`. It does not expand the skipped list.

## Compare a small sample

```powershell
archivebench doctor
archivebench scan FOOTAGE_FOLDER
archivebench setup --config comparison.json
archivebench plan comparison.json
archivebench benchmark comparison.json --output comparison-run
archivebench status comparison-run
```

Inspect the saved configuration before running. Setup defaults to `strategy: "fixed"`, five-second sections, two settings per encoder, one timing repeat and a 30-minute wall-clock allowance. Select encoders or enter `all`. Scores are observed without target tuning; the first scene gives an early CPU/GPU comparison. The report lists coverage, unfinished work and estimates. Preserve source format/resolution and all audio unless you explicitly choose a transformation. Use `setup --strategy tune` for advanced target searches and fresh validation. See [quick comparison](quick-comparison.md). Changed experiments need a new output folder.

Open `comparison-run/report.html` beside its companion media. At your acceptable quality, compare fastest/smallest measured choices. VMAF is not a quality percentage or grading guarantee. Projections cover video only; actual archive savings include retained streams. Incomplete measurements cannot establish a recommendation.

## Compare existing measurements

```powershell
archivebench optimize comparison-run --quality-floor 93 --priority time --tolerance 0.5
archivebench --json optimize comparison-run/results.json --priority storage
archivebench ui --run comparison-run
```

The first two commands [compare measured choices](optimization.md) without writing a preset. In JSON, inspect `variants` by format, then `exploration` and `validated`. Read `choices.personal`, `choices.alternative` and `choices.reason`. The third command opens the run in the app. Use [Find your balance](web-ui.md#find-your-balance) for custom limits and **Save to preset library**. The separate `pack --save` command saves pack slots from progressive runs.

For a [Fastest run](benchmark.md#check-a-preset-or-search-for-one-goal), try `archivebench optimize runs/fast`. The [payback estimate](optimization.md#did-the-extra-testing-pay-off) compares extra testing time with projected encoding savings. In JSON, `search_payback` is null when the comparison lacks evidence.

Offline, open **Measured tradeoffs by format** in `report.html`. It uses the run's floor and default analysis preferences. Changing projected footage length leaves the sample totals intact. If filters hide the analysis, use **Quality filters and chart display → Reset exploration** to restore all sections, encoders and default limits.

Select the format, Tab to **Inspect personal choice** and press Enter. This selects the matching setting and pins its alternative when available. Check **Your selection → Review footage** before **Use these settings**. The report can export inspected settings even when the evidence is provisional. Check the evidence label before reuse. The offline report cannot load local preferences, run a blind round or start a search.

## Review and save reusable settings

```powershell
archivebench review inspect --results comparison-run/results.json
archivebench review launch --results comparison-run/results.json --trial TRIAL_ID
```

The optional native viewer receives aligned exact files. Inspect movement, texture, noise and intended editing needs. It is silent; check audio separately. Browser previews are converted aids. Record only your actual decision using `review record` (see `--help`). Rejections can include objection timestamps. Regenerate the report with `archivebench report comparison-run/results.json` to include decisions.

Use **Export reusable preset** for the settings, tested scope and evidence. **Copy message** prepares a request for an agent. Attach the file from **Export archive settings** if you use that message. To import those legacy settings, run the following commands.

```powershell
archivebench preset import archive-settings.json --output preset.json --name "HEVC archive" --description "Reason for choosing these settings"
archivebench preset inspect preset.json
```

Legacy imports start with unknown/unreviewed evidence. A codec name alone cannot reproduce settings. On different footage, inspect scope with `--context observations.json` and consider a short confirmation comparison. Historical evidence is not current-project validation. Keeping originals is valid.

## Apply one preset to different folders

To see what a finished project holds before you make a job, run [`archivebench contents PROJECT_A`](project-contents.md). It changes nothing. The same command compares smaller files with [fewer pixels](project-contents.md#choose-what-changes), and `job create` saves your choices.

This is the everyday archival stage. Reuse the chosen preset without another benchmark; each folder receives its own job. Windows users can alternatively install the [Send to launcher](windows-send-to.md).

```powershell
archivebench job create project-a.json --source PROJECT_A --output ARCHIVE_A --preset preset.json --exceptions exceptions-a.json
archivebench job inspect project-a.json
archivebench job run project-a.json --execute
archivebench job create project-b.json --source PROJECT_B --output ARCHIVE_B --preset preset.json
archivebench job inspect project-b.json
archivebench job run project-b.json --execute
```

Omit exceptions when none are needed. A list such as `[{"path":"night/important.mov","action":"keep-original"}]` retains that file. See [archiving](archiving.md) for stronger-setting exceptions. Each job snapshots settings and has independent checkpoint state. Rerun the same job to resume; changed sources, outputs or settings are refused. Preflight identifies unsupported preservation cases and unknown estimates. Outputs must pass hash, format, stream, savings and decode checks.

## Review replacement before reclaiming space

```powershell
archivebench acceptance inspect --output ARCHIVE_A
archivebench cleanup --output ARCHIVE_A
```

After processing ends, inspect the mapping. Follow [replacement acceptance](editor-acceptance.md) to record either actual visual/editor decisions or explicit quality-tradeoff acceptance without inspection. Without current acceptance, cleanup preview lists zero eligible replacements; execution cannot bypass missing acceptance. Encoding success cannot supply job acceptance. Cleanup remains a separately requested operation, dry-run by default. Keep-original exceptions remain intact.

Current evidence covers Windows and the narrow synthetic Resolve path in that guide. Proprietary camera metadata, other NLEs, Log/HDR grading and physical 10-bit monitor fidelity are not certified.
## Immediate use and job outcomes

For a first project, a representative-footage comparison is recommended, or use a built-in starter immediately:

```powershell
archivebench preset list
archivebench preset export STARTER_PATH_FROM_LIST --output starter.json
archivebench job create project.json --source FOOTAGE_FOLDER --output EXTERNAL_OR_PROJECT_ARCHIVE --preset starter.json
archivebench job inspect project.json
archivebench job run project.json --execute
```

The [starter catalog](archiving.md#built-in-starter-presets) includes Quality priority, Balanced, Space priority, an AVC alternative, NVIDIA HEVC and CPU AV1. These are unmeasured settings, not quality guarantees or measured size/time estimates. They preserve resolution, frame rate, bit depth and chroma by default and copy all audio tracks. Select format reductions or audio conversion explicitly. Technical incompatibility blocks that file; choose another compatible preset explicitly. If historical footage scope differs, a short comparison is optional; the Web UI requires explicit acceptance of uncertain suitability.

Select video footage only: this workflow does not back up editing projects, graphics, music or sidecars. Destinations may be within the project, on an external drive or at an arbitrary path. Relative footage paths are retained; generated archives are excluded from discovery. Keep enough free space for originals and replacements. CRF/CQ output sizes are uncertain; historical estimates exclude retained streams and verification and cannot promise fit.

After a run, open `ARCHIVE_FOLDER/archive-summary.html` offline beside `archive-manifest.json`, the saved job and logs. It distinguishes verified, failed, kept-original, insufficient-saving and unfinished work. Replacement size reduction and potentially reclaimable original bytes are separate from net storage reclaimed after cleanup. Originals remain throughout encoding. The adjustable minimum-saving default is 10%.

Rerun the same job command to resume; verified matching files are reused and interrupted files restart from their beginning. The guided UI loads an existing destination job by default. Conflicting settings or selections require resolving the conflict or choosing another destination. Recoverable per-file failures retain affected originals and continue; job-wide storage failures stop safely. After an interrupted run, resolve unfinished work before cleanup.
