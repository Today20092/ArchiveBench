# Compare quality, space and time

## Progressive comparison (default)

Use the progressive CLI commands for new comparisons; they share one content-addressed cache and run fast hardware encoders first:

```powershell
archivebench --json matrix SOURCE
archivebench --json scenes SOURCE --count 3
archivebench --json bench SOURCE --output RUN --depth scout
archivebench --json pack RUN/results.json --save PRESETS_DIR
```

- `archivebench --json matrix` filters out unsupported/unknown-only encoders by default (pass `--all` to list every installed encoder) and reports `warnings` when 4:2:2 footage sidelines GPU/AV1 encoders. Never add `--lane 420-10-original` silently; surface the chroma reduction explicitly first.
- `archivebench --json scenes` omits base64 thumbnails unless `--thumbnails` is passed, keeping context small.
- `archivebench --json bench` auto-selects a smart hardware-first subset (pass `--encoder` or `--all-encoders` to override), emits `scoring_backends`, `pareto_analysis` (storage knee summary for a single format), `advisories` (Resolve Free 10-bit decode, HDR/Log preview limits, VFR sync risk, timecode/data preservation, HDD scratch, battery/heat-soak), `telemetry` (peak GPU/CPU temp, power, throttle flags from zero-admin OS/driver probes), `warnings`, and `next` commands. Pass `--scoring fast` to pre-screen with native `xpsnr` before scoring finalists with `libvmaf`; `auto` can use `libvmaf_cuda` when available and caps CPU `libvmaf` threads to avoid oversubscription. Always report `advisories` and throttling warnings before relying on short-sample speeds for long archive jobs.
- Personal quality threshold: run `archivebench --json calibrate prepare RUN/results.json` for side-by-side moving clips of up to five tested settings plus the original (tile order follows `stops`; 8-bit browser copies), ask the user for the smallest one they are okay with, or apply a chosen floor directly with `archivebench --json calibrate apply RUN/results.json --floor 90 --save-profile` and `archivebench --json pack RUN/results.json --quality-floor 90 --save PRESETS_DIR`.
- ICM archive folder: initialize once with `archivebench --json workspace init <folder>` and record results/jobs via `workspace record-bench` and `workspace record-job` so any human or local model can resume from plain Markdown files.
- Upgrade in place by re-running `bench` with the same `--output` folder and `--depth quick`, `standard`, or `thorough`; finished encodes are reused from cache.
- Inspect `RUN/report.html` offline or open it interactively with `archivebench ui --run RUN`.
- Check `saved[].path` and `warnings` after `pack --save`. An identical file is reused. Different contents can produce a numbered path and `requested_path`. An empty `saved` list means nothing was saved.

## Compare existing measurements

Check `scoring_notes` for reduced coverage. Compare one frame interval and scorer per format. Full-frame scores normally take precedence. Until the first fresh check can start, an unfinished progressive run at any depth uses its largest matching group. Resume unfinished rescoring within the authorized allowance. If Rec.709 reference handling changed, keep the old results for inspection and use a new folder to measure again.

Run `archivebench --json optimize RUN --priority time --tolerance 0.5` for the fastest choice within half a VMAF point of the best eligible score. Use the agreed priority (`balanced` by default, `time`, `quality` or `storage`) and limits (`--quality-floor`, `--max-hours-per-hour`, `--min-saving-pct`, `--max-minutes-per-gib`). The last limit compares extra minutes with the fastest option meeting the other limits. Use `--load-preferences` or `--save-preferences` with `keep`, `edit` or `client` only for the requested purpose. Saving replaces that purpose's local limits and priority.

For each format in `variants`, compare `exploration` with `validated`. Report `choices.personal`, `alternative`, `fastest`, `smallest` and `reason`. Quote the cost of the next measured step in sample seconds, size and weakest VMAF. Time and storage knees can differ or be absent. Never promote an alternative after a fresh failure. Report paired median intervals only with at least six independent matching sources. Copies and repeat timings add no independent evidence. An interval spanning zero is inconclusive.

`optimize` does not save presets. Open `archivebench ui --run RUN` for **Find your balance → Save to preset library**. In the offline report, **Inspect personal choice** selects the default analysis choice and pins a matching alternative. Check the exact controls and evidence before exporting. A blind vote belongs to the person using the Web UI. Its optional tolerance applies only after **Use tolerance**. It cannot approve quality, replacement or cleanup.

## One goal

Inspect `archivebench --json scenes SOURCE --count 3 --thumbnails`. Report omitted groups and sources. From `--count 2` up, the darkest and the grainiest section can each add one scene (six in all). `scan` reports outliers, uncovered parts and windows that the time limit left out; report them. If `darkest.scene` is null, report its `reason`. Most weak sections are still missed, so review the footage too. Review motion, detail and shadows. Packet volume and even spacing are fallback suggestions. Reserve distinct fresh intervals.

```powershell
archivebench --json bench SOURCE --output CHECK --preset PRESET.json --floor 93 --budget 45
archivebench --json bench SOURCE --output SMALL --goal smallest --floor 93 --purpose keep
archivebench --json bench SOURCE --output FAST --goal fastest --floor 93 --max-gib-hour 12
```

Run only the agreed search. Use Thorough and one format. A preset fixes encoder, effort and format. Compare its first attempt with any proposed change. Rank by tuning video bytes or encode time. The optional cap covers tuning video only. Only the user's moving-slider selection can teach a compatible camera and purpose preference (`keep`, `edit`, `client`). It changes trial order only. A preset overrides it. `calibrate profile --clear` clears slider preferences and the personal floor. Optimization preferences and blind counts remain.

For Smallest or Fastest only, `--search bayesian` (with `--project-hours` for payback advice on a larger project) ranks proposals by expected reduction in passing bytes or encode seconds per second of evaluation. Optional `--min-improvement-pct` accepts 0–100 (default 0 disables the percentage stop). This is an estimate. Keep the hard floor and cap. Report `discovery.stops` and compare predictions with measurements. A compatible single-format progressive `--prior-run RUN` can suggest a starting setting without `--preset`. Match purpose, recording modes, output policy, hardware and tools. Never reuse old validation as new evidence.

Report `discovery` attempts, weakest section, full tuning and fresh coverage, and the status at the requested floor. Require one full score on every required section for the exact variant, encoder, effort and quality. A fresh 93.5 fails 95. Keep partial, failed and provisional choices out of recommendations. Never tune from fresh scores. Use `optimize --quality-floor` for a stricter check. Only the validated frozen choice can be saved through `pack`. Use a new run for a different goal or floor.

Repeat the same command within the authorized budget to resume a frozen choice. Each invocation has a new allowance. Change the search in a new folder. Use `session_timing` for phase times, first score, provisional and qualified milestones and trial reuse. Separate cached encode and scoring times from elapsed time and preset save/reload.

When `discovery.search_complete` is false, report the untested scope even if the frozen choice passed. Resume only the frozen choice in that folder. For a wider comparison, start a new run. If the fresh interval cannot fit, select shorter tuning sections or a longer clip.

For Fastest, read `search_payback` from `archivebench --json optimize RUN`. It compares the first complete tuning pass with the validated winner. Net seconds saved = `seconds_saved_per_hour` × similar input hours − `extra_search_seconds`. Report `break_even_source_seconds`, or no measured gain when that field is null. If the whole estimate is null, report it as unavailable. Cached or resumed trials cannot support it. The optional 5% or 9% stops estimate a gain on the next test, never project payback.

When `change` is present, report `faster_sections` out of `sections`, `size_change_pct` and `gib_change_per_hour`. In `hours_saved_per_source_hour`, positive values mean time saved. If this field is null or the interval is inconclusive, explain that there is no reliable speed advantage yet. For a paired interval on a new run use `--scenes 6` with six independent clips within the agreed scope and budget.

## Quick fixed comparison (custom config)

Before launching or resuming, read [wait-what](wait-what.md) and show a concise brief from the saved config, plan and local discovery. This disclosure is required even when execution is already authorized; reuse that authorization rather than adding a confirmation gate.

**Availability table:** one row per discovered supported encoder, with codec, exact encoder name, CPU/GPU and device, availability evidence, and selected/not selected with reason. Distinguish FFmpeg-listed, native driver evidence, manufacturer fallback, excluded, successfully tested for this device/format, failed and unknown. Include relevant requested encoders that are missing or lack an adapter. Listing, native capability or manufacturer support is not proof of runtime compatibility. Report known exclusions without retrying impossible combinations or silently reducing chroma/bit depth. Use current discovery results; label historical checks as historical.

**Test-plan table:** one row per selected encoder/format, with clip label and interval, format policy, exact speed/quality controls, setting count, timing repeats, planned encode count, estimated encode-plus-score time, and estimate basis/confidence. Name any additional preparation, probes, tuning, validation or review work outside that count. For adaptive refinement, show bounds rather than an exact count. For resume, distinguish completed work from pending work.

End the brief with total planned work, approximate total elapsed time or unknown, the separate time allowance, scratch needs, stop/resume behavior, and deliverables (report, visual pairs when ready, reusable starting presets). Estimates must use comparable local measurements and include preparation/scoring/review overhead. Without evidence, write **unknown until measured**; a ten-minute allowance is not a ten-minute ETA. Update estimates after completed measurements. State that original files remain intact and that the user decides visual acceptance.

**Format disclosure:** in both plan and results tables, each row must show source → output chroma and explicitly say **preserved** or **reduced** (for example `4:2:2 → 4:2:0 — reduced`). Also show bit depth and dimensions, with any change named. Resolve “source” from actual metadata; split mixed-source policies into distinct rows. State reductions in the opening summary, not only a footnote. Preserve source chroma unless the user's agreed scope explicitly includes conversion; ask only when that choice is unresolved. Keep compression and format conversion distinct when interpreting savings. A VMAF score alone does not establish chroma fidelity.

1. Use `archivebench setup --strategy fixed --config CONFIG`. Select CPU/GPU implementations or `all` supported installed candidates, explicit formats, a representative section (default five seconds), and a separate time allowance (suggest 30 minutes). Listed encoders still need a successful encode on this hardware and format. Done when saved sources, intervals and encoders match the user's choices.
2. Inspect `fixed_settings` and run `archivebench plan CONFIG`. Default to two encoder-specific quality settings and one timing repeat. Quality numbers are not equivalent across encoders. The first scene tests one setting per encoder before further settings; extra scenes explore the measured frontier. Preserve dimensions, frame rate, bit depth and chroma unless a conversion is explicitly selected. Done when the plan exposes settings, encode count, scratch needs and known/unknown estimates.
3. Run `archivebench benchmark CONFIG --output RUN`. Preparation, hashing, encoding, scoring and review preparation consume the allowance. Scores are observations, with no target search. Use `archivebench status RUN` and canonical `results.json` for completed, failed and unfinished work. Verify process identity before treating a checkpoint as running. Done when execution finishes, reaches its allowance, is stopped, or encounters an actionable blocker.

Run without competing editing/export work for meaningful timing. Record automatic encoder threading and scoring calibration; claim throughput improvements only from measurements. Timeouts are unfinished evidence, not proof of incompatibility. Preserve stopped runs and their saved config/output paths. Restart reuses verified completed measurements; an interrupted encode starts again, with no mid-file resume. Resume grants another allowance only when authorized; changed settings, sources or toolchain require a new output folder. Keep older evidence separate.

## Interpretation and review

Quick mode delivers the measurements report with detailed browser assets deferred. Interpret it first; use exact native comparison directly, or `review prepare --results RUN/results.json --trial ID --seconds 120` for a selected candidate's browser stills and previews. Explain and budget that separate work. Original previews are shared within the run. Request `review_mode: "full"` only when automatic frontier visuals are wanted; measurements still appear first. Inspect asset status instead of assuming preparation succeeded.

Read `results.json`, `summary.md` and `report.html`. Compare matching sections and explicit formats. Explain observed quality, video savings versus source, encode time and Pareto choices. Video-only projections exclude retained audio and other streams. Attribute differences to actual compared settings, rather than invented additive percentages for codec, speed and quality. VMAF is a model score, not a percentage of retained quality.

Offer successful quick measurements as **measured starting points**, with sample scope, missing coverage and estimates visible. Export portable presets from the report for later folders; visual acceptance and fresh validation remain separate evidence. Partial reports leave unfinished tests unfinished. Keeping originals is a valid choice.

Use `archivebench review inspect --results RUN/results.json` for trial IDs and exact aligned pairs. `review launch --results RUN/results.json --trial ID` opens optional video-compare. Browser conversions and stills are aids, not proof of source bit-depth or chroma fidelity. Native display conversion and monitor fidelity also matter. The viewer is silent.

After the user reviews a pair, `review record --results RUN/results.json --trial ID --decision accept --reviewer NAME --method native` records their attestation. Rejections can add `--objections "0.5,1.2" --note TEXT`. Opening the viewer alone is not acceptance. Regenerate presentation with `archivebench report RESULTS` when needed.

Completion: offered settings have measured evidence and scope; uncertainty and the user's choice are explicit. For future folders, read [preset reuse](preset-reuse.md); for requested encoding, read [archive jobs](archive-jobs.md).

## Analyze every report and propose the next step

1. Read canonical results and account for all planned tests, failures, missing review assets and evidence scope. Present format-explicit results with size/savings, encode time, mean VMAF and low-tail scores when available. Explain fastest, smallest and quality tradeoffs only for comparable sections. Done when the user knows what the run establishes and what remains unknown.
2. Separate encoding, scoring, shared preparation and review/report time. Retain measured timings in the run; use them as historical baselines for subsequent estimates, naming source run, hardware, section, controls and format. Count shared preparation once. For a new quality value or format, provide a clearly provisional range, not a measured promise. If a phase has no separate timing, label the gap; avoid assigning aggregate overhead to one operation. Done when estimates have an explicit basis and excluded/unknown work is visible.
3. Recommend the smallest next experiment that resolves a decision. Provide a table with exact encoder/settings, section, source → output chroma, test count, reason, expected decision and approximate time/basis. Favor one changed variable and existing evidence over broad sweeps. Consider preserved-chroma comparisons, a neighboring quality setting, or a second difficult scene based on actual gaps and user visual feedback. Exact VMAF searches are optional, not the default response to a score gap. Distinguish a proposed test from an authorized run.
4. End with a concrete recommendation: review named moments, run the proposed small follow-up, save an accepted starting preset, or stop with sufficient evidence. A completed report requires agent interpretation, not just a link. More data is useful only when it can change the user's choice; formatting complaints alone do not justify more encodes. Record review-generation bottlenecks separately from codec performance and label proposed tool optimizations as unimplemented until verified.

## Optional target refinement

Use `setup --strategy tune` when the user requests exact-target refinement. Legacy configurations without a strategy also tune. Inspect targets, tuning sections, separate fresh holdouts, screen/pilot work, repeats, scratch and budget before running. A tuning section cannot also be its fresh holdout. Multiple targets can add substantial work despite shared measurements.

Qualify target-based recommendations only with complete required tuning and fixed-setting fresh-validation coverage. Report failed probes, below-target scenes and missing validation. Metric passes remain separate from visual acceptance and editor reopening/relinking. Expand only to resolve an unanswered choice within the authorized scope.
