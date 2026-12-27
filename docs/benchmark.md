# Running and interpreting a benchmark

Start with [Scout](../README.md#quick-start) to compare several goals. Use a [fixed comparison](quick-comparison.md) for a list of exact settings. The `setup` sections below cover custom plans.

[Back to the README](../README.md) · [Configuration](configuration.md) · [Archiving](archiving.md)

## Check a preset or search for one goal

Use the [Web UI](web-ui.md#check-one-goal) or pick **one** of these searches. Replace the paths with your files. Each search needs its own output folder.

```powershell
archivebench --json scenes "D:\Project\Originals" --count 3 --thumbnails
archivebench bench "D:\Project\Originals" --output runs/check --goal check --preset preset.json --floor 93
archivebench bench "D:\Project\Originals" --output runs/small --goal smallest --floor 93.5 --purpose keep
archivebench --json bench "D:\Project\Originals" --output runs/fast --goal fastest --floor 93 --max-gib-hour 12 --budget 30
```

| Goal | How to read the result |
| --- | --- |
| `check` | The first attempt uses the saved encoder, effort, quality and format across the tuning scenes. If it misses the floor, compare the failing scenes with the proposed setting. A pass at a different quality applies only to that alternative. Save it separately. |
| `smallest` | Compares total tuning video bytes. Encode time breaks ties. |
| `fastest` | Compares measured tuning encode time. Video bytes break ties. |

`--preset` alone selects `check`. For either other goal it fixes the encoder, effort and format and supplies the first quality. Omit encoder, effort and lane flags with a preset. Without one, choose one format (default `match-source`) and optionally repeat `--encoder` or `--effort`. Use the four-goal pack to compare formats.

Each goal defaults to Thorough, full-frame VMAF, a 45-minute allowance and up to three suggested scenes, plus one each for the [darkest and grainiest parts](#check-scene-coverage). The CLI uses five seconds per scene unless you set `--sample-seconds`. The floor defaults to 93 (75 to 99 in half steps). An optional positive GiB/hour limit applies to the combined tuning video. Allow extra space for retained streams and container overhead. Use `--purpose keep`, `edit` or `client` to try a [compatible local preference](web-ui.md#manage-local-preferences) first.

The search varies one integer quality control per encoder and effort. The same number can mean different things across encoders. Some encoders offer only Balanced. Check unsupported efforts, failed hardware probes and skipped formats separately. The model cannot tune custom FFmpeg flags, choose a different format or predict how the footage will grade.

The search tries up to seven quality settings per encoder and effort. After a clear miss it can skip the remaining scenes for that setting. For equal-length sections of one source, Smallest can also stop when the partial bytes already equal or exceed the best total. Read the result as the best passing choice found within the search. The runner freezes that choice before fresh checks. A failed fresh check cannot select a replacement.

When the first setting comfortably exceeds the floor, Smallest can try a more compressed setting several steps away. A curve fitted to scores on one scene can suggest the next quality control. Only measured scores count. A prediction near the target never rounds a miss up to a pass.

For Smallest or Fastest, [Bayesian search](optimization.md#choose-the-next-test) can weigh the likely improvement against the time to measure it. For an existing run, [compare the measured tradeoffs](optimization.md#set-your-limits) without another search.

### Reuse a starting setting

With `--search bayesian`, the CLI accepts `--prior-run RUN` or a path to its `results.json`. Use a single-format progressive run with complete, full-frame tuning measurements for an available encoder and effort. Match the recording modes, output pixel format and resolution policy, purpose (including omitted), hardware and tools. If the run is incompatible, omit the flag and start in a new folder.

ArchiveBench chooses the prior setting with the smallest shortfall from the new floor, then the lowest cost for the new goal. It can estimate a starting quality from that encoder's tuning curve. The new plan stores the controls and a scope fingerprint. Old holdout scores and approvals do not carry over. A prior run takes precedence over slider history and cannot accompany `--preset`.

The separate progressive cache indexes measurements by reference content, output properties, encoder controls, tools and environment. Reusing a score requires the same frame interval and a compatible scorer. Otherwise ArchiveBench can reuse the hash-checked encode and score it again. A new output folder can still use the cache. Cache entries can contain local paths. Keep them private along with run files. The default cache lives in `%LOCALAPPDATA%\ArchiveBench\measurements` or `~/.cache/ArchiveBench/measurements` without `LOCALAPPDATA`. Set `ARCHIVEBENCH_CACHE_DIR` to change it.

During preparation, `bench` hashes each lossless tuning or fresh reference once and uses that SHA-256 for the trial lookup. On reuse it reads the reference again and checks the saved hash, even if the file size is unchanged. Keep the original run intact if verification fails.

If ArchiveBench says that Rec.709 reference handling changed, choose a new output folder. When the container declares Rec.709 primaries, transfer and matrix but decoded frames lack those tags, older lossless references could contain converted pixels or the wrong range label. ArchiveBench now preserves the decoded samples when it labels those references and excludes older measurements for that color declaration from cache reuse. A matching hash alone cannot detect a conversion that happened while creating the file. Older runs remain readable in `optimize`, `pack` and `--prior-run`. Repeat an affected comparison before relying on its scores.

For that declaration, H.264 and HEVC outputs carry the matrix and declared full or limited range in their video headers. This handling does not cover other codecs or incomplete color tags. If a color check fails, keep the original. A passing metadata check alone cannot establish the appearance of a grade or a log recording. Check a representative section in your editor before committing to a preset.

### Check scene coverage

`scenes` groups clips by recording mode, including camera model when available. It samples across groups before taking more clips from a group. Check `group`, `reason`, `selection_method`, `observations`, `untested_groups` and `untested_sources`. Counts describe the suggestions. Check the actual selected sections again after changing them.

At up to six positions per selected clip, two small grayscale frames give clues about brightness, detail, motion and variation in shadows. Texture and motion can look like noise. If frames are unavailable, suggestions use packet volume or even spacing. Inspect the thumbnails for low light, noise, action and fine detail. Use the UI to pick scenes or `setup` for exact intervals. Leave room for non-overlapping fresh sections.

Low light is cheap to store, so it rarely looks demanding, yet it can be the weakest section after encoding. When you ask for two or more scenes, the darkest position looked at is added to the usual picks, up to six scenes in all. Its `role` is `darkest`, and `reason` says how many positions were compared. This uses the same frames, with no extra scan. The added scene is encoded and scored too, so allow more time. `bench` lists the real number of sections before it starts, and the Web UI plan counts the scenes you ticked. A request for one scene stays at one.

Read `darkest` for the outcome. `scene` names the scene that covers it, or is null with a `reason`: no usable images, only black frames, the limit was reached, or no room would remain for a fresh section. `clips_not_measured` counts selected clips without usable images. When a usual pick is within 5% of the darkest, no scene is added.

Grain averages away in the small frames, so one more frame is read at each position: the middle of one full-size frame, and what a 3x3 median filter removes from it. The position with the most is added as `grainiest`, unless a pick is within 1% of it, under the same limits, and `grainiest` reports the outcome. Very fine texture raises the number too. It is a reason to test the section, not proof that it compresses badly.

Every scene carries the same `scan` report; `scenes --json` shows it once, and `bench` prints a summary:

- `seconds` is the time the scan took. After `limit_seconds` (30, a sixth of a Scout run's allowance) no further position is opened, and `not_looked_at` lists those left out. A clip without its frames falls back to packet volume or even spacing.
- `uncovered` lists, for each sampled file, the parts no suggested section covers. The fresh check is chosen later from parts the tuning scenes leave free. `files_without_a_section` counts the other files and names up to 20.
- `outliers` names sections, and whole files, that differ strongly from others of the same recording mode, with the numbers. Test them separately. It needs at least four sections or three files, and it never changes what is suggested.

**Most weak sections are still missed.** In a [test on generated clips](research/2026-12-26-analysis-tool-reuse.md#adding-the-darkest-section), the darkest scene lifted 5 of 27 weak sections with five-second shots and 1 of 20 with ten-second shots. In [a second test](research/2026-12-26-analysis-tool-reuse.md#adding-the-grainiest-section) with more noisy clips, the grainiest scene then lifted 7 of 71 and 10 of 67. Real footage is untested. A dark moment between the positions stays unseen, and neither brightness nor grain is comparable between a log and a standard recording. Pick known difficult scenes yourself. The comparison never changes the quality floor, retention or the fresh check. It is not an SI/TI measurement or a difficulty score.

Single-goal suggestions leave an interval at the end of each source when possible. The fresh check needs twice the length of that source's longest tuning scene, up to 60 seconds. For example, a five-second scene needs another ten seconds clear of all tuning scenes. Where there is room, the check stops 0.1 seconds before the end of the clip, so that it never asks for a frame the clip does not have. Runs saved before this rule keep their old sections. If such a run failed with `Scoring frame count mismatch`, start again in a new folder. If there is no room, the search stops before encoding. Choose shorter scenes or longer clips. In the Web UI, refresh the suggestions after choosing a goal.

### Read a result before saving

In `results.json` compare `discovery.attempts` with the tuning `winner`, `weakest` section and `fresh_scores` when available. The nearest tested quality may have fewer measurements. Check the status and both coverage counts before you export.

**Validated** requires one matching score per required tuning and fresh section for the same format, encoder, effort and quality. Missing, duplicate or mismatched evidence cannot pass. A fresh score of 93.5 can support 93 but fails 95, even if the average exceeds 95. A measured starting point or provisional choice still needs fresh evidence. Report incomplete checks and failures separately. No result means no recommendation.

```powershell
archivebench pack runs/check/results.json --save "D:\Archive Presets"
archivebench pack runs/scout/results.json --quality-floor 94
archivebench calibrate apply runs/scout/results.json --floor 94
```

The first command saves the frozen choice only if it passed fresh checks. A workspace record also skips saving an unqualified goal. The second previews a different floor for an existing Scout pack. The third updates that pack and its report. Balanced, Smallest and Fastest use the personal floor. Quality priority can aim higher. Smallest can disappear if nothing qualifies.

`pack --save` reuses an identical preset file. If the name holds different content, it tries numbered names such as `-2.json`. Check `saved[].path` and `warnings` before creating a job. `requested_path` shows a name conflict. A missing slot or variant can leave `saved` empty. Use `--overwrite` only to replace existing files deliberately.

For a single goal, `calibrate apply` and point refinement are unavailable. A stricter `optimize --quality-floor` can reject the frozen choice. A lower floor cannot rescue it. Start a new search to tune for a different floor.

### Resume and read the clock

Repeat the same `bench` command and output path with an authorized `--budget` in minutes. Each invocation gets a new allowance. Keep the single-goal inputs unchanged. A frozen choice stays fixed on restart. Use a new folder for a changed search. Fast scoring, point refinement and shallower depths apply only to the broader comparison.

Check `discovery.search_complete` separately from the score. A setting can pass fresh validation even if the time allowance cut the comparison short. Read `discovery.stops` when present. An untested quality control differs from an unmeasured section of an attempted setting. If `frozen` is true, resuming checks the same choice. To compare the remaining settings, start a new search in another output folder. ArchiveBench can reuse matching verified measurements.

For a pack, upgrade from Scout to Quick, Standard and Thorough in the same folder. Keep the original samples. Quick adds target predictions, Standard adds eligible effort profiles and Thorough reserves 30% of the remaining time for fresh checks. Allow time for preparation, scoring, the pack and report. Check `budget_overrun_seconds` and unfinished work.

Before resuming or measuring another point in a pack, ArchiveBench checks the recorded source fingerprints, machine and toolchain. Use a new output folder if they changed. You can still explore the saved measurements without encoding.

### Which FFmpeg a run used

A run records the version text and SHA-256 of `ffmpeg` and `ffprobe`. Chocolatey and Scoop put a small launcher on PATH, and Linux systems can use a wrapper script. ArchiveBench looks behind these when it recognizes them, and hashes the real program, so a launcher and a direct path to the same program count as the same tool. Symbolic links, which winget and most Linux systems use, need no extra step.

In `results.json`, each tool says what its hash is of:

- `"identity_of": "program"`: the hash is of a compiled program that contains the version and build options it printed. FFmpeg has them built in, and the known launchers do not. This is strong evidence, not proof: a compiled launcher that also contains that text would pass.
- `"identity_of": "launcher"`: the real program was not found. This happens when the launcher adds arguments, sets variables or is of an unknown kind. A new FFmpeg build with the same version text then goes unnoticed within that run, so its scores are never reused in another run. To avoid that, set the `ffmpeg` and `ffprobe` fields of the config, or PATH, to the real programs.
- No `identity_of`: an older version made the run, and its hash can be of a launcher. The run can still resume, and keeps that record and the older check. It does not share cached scores with other runs.

A run started through a launcher in an older version cannot guide a new run with `--prior-run`, and its cached scores are not reused. The machine facts still name the launched file, so do not switch between a launcher and a direct path within one run. The hash covers the program file only, not shared FFmpeg libraries that a Linux distribution installs separately.

The [JSON](terminal-workflow.md#read-command-results) upgrade suggestion in `next_commands` carries forward the lanes, encoders, effort and scene options, scoring mode and any explicit budget. Review these before upgrading. For example, `--effort balanced` limits Standard to that effort. Earlier formats can remain in the results even when only selected formats receive new tests. Use a new folder to change the output policy of a named format.

In the same folder, a shallower run keeps the finest frame interval already measured. For example, adding an encoder in Quick after Standard still scores every second frame. The time budget stays the same. In a new folder, ArchiveBench can reuse a verified encode from another run and rescore it at the requested interval.

Restarting or stopping early keeps earlier fresh checks, including failures. ArchiveBench chooses the next candidates from tuning scenes alone. A superseded candidate keeps its history and cannot qualify on an earlier pass. If an attempted recheck times out, it stays incomplete until it succeeds. Use a new folder if new tuning scenes would overlap the saved fresh section or change its interval.

```powershell
archivebench bench "D:\Project\clip.mov" --output runs/scout --depth quick --budget 10
archivebench bench "D:\Project\clip.mov" --output runs/scout --depth thorough --budget 45
```

Use `session_seconds` for this invocation. In `session_timing`, read `phase_seconds` and `trial_counts` alongside the elapsed times to first score, pack and qualified pack. A missing qualification time means no qualified slot at pack creation. Counts distinguish new encodes (`miss`), previous trials (`resume`), shared cache hits (`cache`) and rescoring (`upgrade-rescore`). Trial `encode_seconds` and `scoring_seconds` can come from earlier measurements. Adding them does not give current elapsed time. Preset saving reports `save_reload_seconds` separately.

When measured, `first_provisional_seconds` marks the first passing tuning choice or shortlist. The first score can arrive earlier. Read `summary.md` for the single-goal verdict and `report.html` for the underlying trials.

## Choose samples

Start with `archivebench setup --config comparison.json`, then `archivebench plan comparison.json`. Setup defaults to a bounded initial comparison. Choose `--comparison comprehensive` explicitly for the existing wider search; old saved configs retain that behavior. Review selected encoders and controls, intervals, format variants, quality levels, measured repeat count, and work/time bounds before starting. Initial comparisons may leave a quality level unanswered; inspect the evidence and name the remaining comparison before expanding in a new config/output folder.

During a run, `archivebench status OUTPUT_FOLDER` reads a small `progress.json` alongside canonical `results.json`. It distinguishes initialization/source hashing, reference preparation, compatibility screens, pilots, measured encoding, scoring, validation and review generation. Counts identify completed scored trials, full measured encodes, completed/failed screens, and known remaining screens. Adaptive encoding work has an upper bound, not an exact remaining count. Once a validation shortlist is frozen its required trial count is shown; cached successful trials are not re-encoded. Older runs show the available result counts with unavailable telemetry labeled unknown. Status is the last saved observation; it does not certify that a process is still alive after a forced kill.

Actual one-second pilot timing supplies a per-setting sample estimate. Startup overhead, scene complexity and other stages make it approximate; it is not a promised project finish time. Budget exhaustion, incomplete validation and an initial comparison reaching its attempt cap remain explicit. “Completed” means processing finished, not that every requested target qualified. Compare codecs at a common accepted quality, and compare quality changes within an encoder. Conversions stay named separately; storage savings are not additively attributed to codec, speed and quality.

Select short sections with motion, fine detail and dark or noisy footage. Similar clips add less information than varied scenes. Setup lists eligible clips and asks which to include; it does not infer scene diversity. Proxy and generated archive folders are excluded.

Use the saved configuration and canonical `results.json` as the experiment record. JSON, CSV and Markdown results accompany the HTML report. Report controls reinterpret saved measurements; they do not encode new candidates.

## Screening and tuning

This section describes `setup --strategy tune`, not the default fixed comparison. It uses tuning samples to find settings and fresh validation samples to check the finalists.

![Target tuning: measure settings on tuning samples, require every sample to pass, freeze finalists, then check fresh validation samples.](diagrams/recommendation-flow.svg)

[Open the target-tuning diagram](diagrams/recommendation-flow.html). A fixed comparison does not include these fresh-validation checks. Visual acceptance remains a separate decision.

Configured H.264, H.265, AV1 and VP9 encoders are checked against [native driver and FFmpeg capability evidence](hardware.md), with bundled manufacturer specifications as fallback, before runtime probes. Known impossible combinations are excluded; unknown support retains runtime checks. Eligible candidates get a one-second compatibility/quality screen. Hardware encoders must actually encode the selected format. Unconfigured or failing implementations are reported.

| Mode | Finalists | Quality attempts per finalist per target | Timed encodes per attempt |
| --- | ---: | ---: | --- |
| Quick | Up to 4 | Up to 2 | `encode_repeats`, default 1 |
| Thorough | Up to 8 | Up to 4 | `encode_repeats`, default 1 |

Setup asks how many measured encodes to run per setting and saves `encode_repeats`. Choose 1 for one timing measurement, or 2, 3 or another positive integer to measure timing variability. The runner prints this count before measurements. It applies to both tuning and validation, and timing uses the median of the recorded values. Repeating an identical setting does not improve its picture quality. Short compatibility screens and pilots still run separately, and scoring takes additional time.

Compression tuning is different from repeating a timing measurement: it tries different compression settings toward the shared VMAF target. This compares size and speed at a chosen measured quality rather than treating unrelated encoder quality numbers as equivalent. One repeat still allows multiple quality attempts; it does not mean one encode for the whole experiment.

Screens favor near-target quality, then size and time. This heuristic can miss useful encoders; raw screen results are retained. A budget-limited run is a partial search, not proof that the best possible settings were found.

Each quality discovered during tuning becomes a shared candidate. Within the budget, the runner measures that exact encoder, quality and format variant across every prepared tuning sample. The report requires successful measurements meeting the target on every planned sample; averages cannot hide a weak scene. It shows the weakest scene and completed/required coverage. These choices remain provisional pending fresh-footage validation.

Setup offers VMAF 80, 90, 95 and 97, or a single/custom list. These are adjustable model-score targets, not guarantees of viewing quality or grading latitude. Identical measurements and references are reused across levels; additional levels can still add distinct quality attempts and validation candidates. The report compares measured size, quality and time at each level, with missing/unmet targets explicit. Quality-control values are not interchangeable between encoders. Recommend only measured settings that meet the target. Exact encoder commands are defined by the adapters described in the [configuration reference](configuration.md).

## Fresh-footage validation and visual review

Setup proposes separate, non-overlapping sections from each selected source for you to review. After tuning, the runner freezes the smallest and fastest qualifying candidates for each target and variant, deduplicates identical choices, and tests those exact settings on the fresh sections. A setting becomes validated at a target only after it meets that target on every required tuning and validation sample. Passing at 80 does not mean passing at 97. Failed, incomplete and provisional candidates stay visible with their evidence status.

Thirty percent of the budget is reserved for validation by default. Resuming an incomplete run continues the frozen shortlist; validation results never tune its settings. Raising the report's target checks the saved validation scores too.

The report includes matched native-size stills from up to three separated low-scoring moments. Use the crop and zoom controls to inspect detail. Companion playback provides shared play, pause and seek controls; synchronization is approximate in a browser. Playback previews are converted to H.264 8-bit 4:2:0 for compatibility. Review the exact encoded files before accepting color, editing or archive fidelity.

## Scoring and projections

VMAF is a model score, not a percentage of original quality. SSIM provides another comparison against the reference. Review motion and detail in the saved clips at native size before accepting a setting.

Scores use original-resolution VMAF, with `vmaf_4k_v0.6.1` at source widths of 3840 or more and `vmaf_v0.6.1` otherwise. Reduced-resolution candidates are upscaled against the original reference for scoring, so downscaling loss remains part of the comparison. The scorer aligns timestamps by frame index.

| Workflow | Frames used for VMAF |
| --- | --- |
| New progressive `bench` run | Every fourth frame in Scout and Quick, every second frame in Standard, every frame in Thorough |
| Fixed comparison | Every frame |
| Target-tuned `benchmark` plan | Every second frame in Quick, every frame in Thorough |

Check the scoring note when reopening an upgraded progressive run. The folder can retain a finer frame interval. Fresh checks in a progressive run use every frame.

Reference chroma is converted to the requested output format. Scores therefore do not measure all color-detail loss when converting original 4:2:2 footage to 4:2:0. Use named format variants within one experiment to compare format or resolution choices.

Benchmark encodes are video-only. Timing includes decoding, scaling, encoding and disk I/O. It excludes scoring, hashing, previews and archive verification. Duration projections are linear estimates; they exclude audio and other retained streams. Source complexity, machine load, drivers and encoder builds can change actual size and time. Stable trial order, warm-up probes and repeated timings do not eliminate thermal or system-load bias.

Full-source projections average measured rates within each distinct source, then multiply by its full duration and sum the sources. Multiple sections from one file contribute to its average without counting that file twice. The report starts with the selected sources' total duration; the duration control scales that source mix. Older results without full durations retain labeled sample-duration extrapolation. See the [configuration reference](configuration.md) for evidence and export labels.

HDR, interlaced and variable-frame-rate sources are rejected. Supported format choices are listed in the [configuration reference](configuration.md).

## Restart and budgets

For progressive `bench` runs, see [Resume and read the clock](#resume-and-read-the-clock). For a saved `setup` plan, rerun the same `benchmark` command to resume. Successful trials and screening outputs are hashed and reused. Source content, offsets, settings, runner/adapter code, environment and FFmpeg/ffprobe fingerprints bind the cache. Changes require a new output folder. Interrupted trials restart. Completed trials remain.

The time budget applies per invocation, including encoding, scoring and reference creation. Source hashing, preflight and process teardown can add wall-clock time. Repeated invocations can continue a budget-limited experiment. Screen timeouts are recorded as failures.

After an interruption, check `archivebench --json status RUN`. `checkpoint_status` and `last_updated` describe the last save. `activity` is `unknown`. Resume a progressive run with the original `bench` command and a saved plan with `benchmark`. An interrupted fixed or progressive run can retain its last saved measurements even if report generation did not finish.

Only one writer may use a run or archive folder at a time. A `.lock` file records the process ID and `.lock-owner` identifies the computer. The next writer can clear a lock if it confirms that a local process has stopped. If `folder_locked` reports `running: null`, the owner is uncertain. Check every computer and container sharing the folder before removing a lock.

On Linux, a lock is cleared only if this computer's host name is in its record and one of these is true:

- Since the last restart: the run used the same set of process IDs (process ID namespace), and its ID is now unused or belongs to a program that started at another time.
- After a restart: the machine ID is the same, and both the run and the next writer use the system's main set of process IDs. Most containers have their own set, so their locks stay. WSL can have its own too.

Every other lock stays with `running: null`, for example from an older version or on a drive that refuses the folder lock that recovery needs. If nothing uses the folder, delete `.lock` yourself.

**Limit:** two computers with the same host name and the same machine ID, such as cloned disks, look like one restarted computer. If they share a folder, one can clear the other's running lock. Give each its own host name or machine ID before they share a folder.

## Share a report

The HTML report includes results, embedded fallback previews and bundled charts. It opens from disk without a server or network requests. Keep the adjacent `review/` folder with it for companion playback and native stills.

The report replaces configured source paths and omits source fingerprints, local optimization profiles and blind votes. It can still contain identifying labels, camera metadata, machine details, review decisions and images. Inspect the HTML and companion assets before sharing. Keep raw `results.json` and cache records private.
