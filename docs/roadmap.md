# ArchiveBench roadmap

[Guide](../README.md) · [Benchmark method](benchmark.md) · [Archiving](archiving.md) · [Editor acceptance](editor-acceptance.md)

An editor should be able to choose a preset for the current project, explain the weakest result and reopen the project from another drive. The items below describe the intended outcome and its acceptance test. See the linked guides for available commands and supported workflows.

Items 01–12 have implementations and synthetic regression coverage. For 13, the original timing comparison below covers one software encoder and one generated clip. It leaves real camera performance open. Item 14 needs a person to check a copy of a real project. Item 15 covers review, testing and publication.

The [optimization guide](optimization.md) covers the follow-up work in [#42](https://github.com/Today20092/ArchiveBench/issues/42) and its subissues [#43](https://github.com/Today20092/ArchiveBench/issues/43), [#44](https://github.com/Today20092/ArchiveBench/issues/44), [#45](https://github.com/Today20092/ArchiveBench/issues/45), [#46](https://github.com/Today20092/ArchiveBench/issues/46), [#47](https://github.com/Today20092/ArchiveBench/issues/47), [#48](https://github.com/Today20092/ArchiveBench/issues/48) and [#49](https://github.com/Today20092/ArchiveBench/issues/49).

## 1. Get the answer right

| Work | Acceptance test |
| --- | --- |
| 01 · Qualification | A score of 93.5 on fresh footage can support 93 but cannot support 95. Missing, duplicate and incomplete sections cannot pass. |
| 02 · Report and export | Two effort profiles at the same quality never share evidence. The saved preset, Web UI and offline report agree on the target, weakest section and coverage. |
| 03 · Upgrade | Scout to Quick adds target search, Standard adds eligible efforts, and Thorough adds fresh validation. Show the agreed time limit and retain previous samples. |
| 04 · Timing | Separate preparation, tuning, scoring, validation, report and export. Show incomplete work and distinguish current elapsed time from cached measurements. |

## 2. Spend less time finding a preset

| Work | Acceptance test |
| --- | --- |
| 05 · Check my preset | Test the saved controls, show the first scene that needs a stronger setting and test the final choice on every required scene. Freeze the selection before validation. |
| 06 · Strict search | Stop testing a setting after a definitive miss for that single goal. Skip a larger candidate only when a valid lower bound rules it out. Retain the same winner on replay. |
| 07 · Camera and purpose | Keep independent preferences for footage to keep, edit and deliver. A previous winner can go first, but needs new evidence on a new project. |
| 08 · Scene coverage | Suggest distinct scenes from across a folder, flag uncovered groups and let the user choose. Include low light, noise, detail and motion. |
| 09 · Guided result | Show exact controls, coverage, the weakest scene and the next alternative. Make any stronger per-file setting an explicit choice. Preserve the full comparison path. |

## 3. Bring a project back

| Work | Acceptance test |
| --- | --- |
| 10 · Storage plan | Account for retained streams, originals, supporting assets, verification time and peak scratch use. Identify unknowns and distinguish potential savings from space actually reclaimed. |
| 11 · Portable verification | Verify a moved copy without the source drive. Identify missing and changed files and provide a relink map. A copied inventory carries no deletion approval. |
| 12 · Preservation and history | Check the hashes of explicitly copied project assets and sidecars. Find past projects, settings, savings and checks. Preserve existing files. |

## 4. Prove the result

**13 · Performance.** Aim for 100× less time from selecting footage to a qualified preset saved and reloaded. Record time to the first provisional answer separately. Compare at least five alternating pairs with the same inputs, hardware, build, encoder scope, time allowance, quality requirements and fresh sections. Report median and range, errors, no-answer cases, missed winners and extra bytes. Separate cold runs, exact reuse and new projects from known cameras. Measure shared decode, sparse screening and scheduling separately. Keep timing-sensitive measurements isolated. A reduction in trial count alone cannot establish a wall-clock gain.

**14 · Editor recovery.** Use a copy of an actual project. Check relinking, sync, edits, color, rotation, timecode, audio channels and camera metadata in the editor. Record human observations separately from automated checks. Keep originals for unmet requirements.

**15 · Delivery.** Review the README, relevant guides, examples and packaged skill. Run the [development checks](development.md#run-checks) including offline browser, playback, bundle freshness and installed-wheel checks. A merge to main changes the one-line installers.

### Repeat the synthetic comparison

Run the [timing harness](../tests/time_discovery.py) from the checkout with FFmpeg, libx264 and libvmaf available. Leave the machine free of other encoding work.

```powershell
uv run --python 3.15 tests/time_discovery.py
```

The harness generates a four-second 320×180 clip at 24 fps. Each path gets two one-second tuning sections, a separate two-second holdout, libx264 balanced, the same source format, a VMAF floor of 93 and a two-minute allowance. It alternates the order of five pairs, then repeats the comparison with the saved runs. A cold run starts with an empty ArchiveBench cache. The operating system can still cache files.

The comparison uses the Smallest slot of the four-goal Thorough pack and a single Smallest search. Both must qualify at the same floor, save the preset and reload it. The pack also looks for other goals. Timing starts at the runner after the samples have been chosen. This excludes scene selection, fixture generation, human review, full archive encoding and editor work. Check the selected controls, passing scores and bytes alongside elapsed time. Include failures and missing answers.

### Windows results on 26 December 2026

The first run on a busy machine exposed extra work. The initial single-goal search needed 11 new measurements and took a median 12.48 seconds through reload. The pack needed eight and took 10.47 seconds. The search now tries a more compressed anchor when the first score comfortably clears the floor. It fits a curve on a single scene to propose a setting and verifies it on the required footage.

The repeat on revision `12da706` used a Ryzen 9 3950X, Python 3.15.3 and FFmpeg 9.1 on Windows. The test suite had finished. Background applications were active. The figures below show median seconds with the minimum and maximum in parentheses across five runs per row.

| Run | First score | Same setting passes both tuning scenes | Qualified | Saved and reloaded |
| --- | ---: | ---: | ---: | ---: |
| Cold pack | 4.36 (3.98–4.48) | 6.69 (6.22–6.78) | 10.32 (9.59–12.14) | 10.35 (9.62–12.17) |
| Cold single goal | 4.31 (4.13–4.66) | 5.04 (4.86–5.32) | 9.73 (9.37–9.97) | 9.76 (9.39–10.00) |
| Resumed pack | 2.96 (2.83–3.22) | 2.97 (2.84–3.24) | 3.63 (3.34–3.86) | 3.66 (3.36–3.89) |
| Resumed single goal | 3.06 (2.79–3.12) | 3.06 (2.79–3.12) | 3.64 (3.27–3.81) | 3.66 (3.29–3.83) |

All 20 runs saved and reloaded libx264 balanced Q28 for Smallest. The two tuning sections totaled 39,431 video bytes and the lowest tuning VMAF was 93.45. The fresh section scored 94.57. There were no failures, skips, missing answers, different winners or extra bytes. Each cold pack used eight measurements and validated two settings. Each cold single-goal run used seven measurements and validated one setting. Neither resumed path needed a new encode.

The first complete tuning pass arrived earlier in all five cold pairs, by a median 1.68 seconds. The single-goal save finished earlier in four of five cold pairs, by a median 0.54 seconds across all pairs. The ranges overlap. Results for cached runs were mixed. This small synthetic comparison cannot establish a general speedup or a 100× gain on camera footage.

## Compare search accuracy

**Bayesian search without a percentage stop found more exact winners, at higher simulated cost.** It can keep testing for faster encodes after finding the quality boundary. A higher minimum expected gain can cut that work and miss better choices.

The [simulation](../tests/compare_search.py) compares four searches against every allowed libx265 quality setting for Smallest and Fastest at a floor of 93. The stress test includes three sections, noise and some size caps. Of 64 cases, 48 had a passing setting. All 58 single-section grid cases had one.

| Test | Search | Exact / missed best | Settings tried | Sections tested | Cost vs default | Worst excess |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Stress | Default | 44 / 4 | 321 | 618 | 0% | 21.767% |
| Stress | Bayesian | 46 / 2 | 357 | 752 | +22.705% | 1.132% |
| Stress | Bayesian 5% | 43 / 5 | 294 | 607 | −1.212% | 6.859% |
| Stress | Bayesian 9% | 41 / 7 | 291 | 600 | −2.486% | 8.873% |
| Grid | Default | 42 / 16 | 298 | 298 | 0% | 28.800% |
| Grid | Bayesian | 58 / 0 | 330 | 330 | +12.833% | 0% |
| Grid | Bayesian 5% | 32 / 26 | 196 | 196 | −34.766% | 7.200% |
| Grid | Bayesian 9% | 26 / 32 | 185 | 185 | −38.565% | 18.136% |

Exact and missed counts cover feasible cases. Work totals include every case. Cost sums simulated encoding and scoring time for sections actually tried. Worst excess measures how much larger or slower the chosen setting was than the true best passing one. A 9% stop still allowed an 18.136% gap on the grid.

Every search found a passing setting when one existed. None reported a false pass or falsely claimed a complete Fastest search. These simulations measure neither fresh validation nor elapsed time on a computer. See [how to repeat the checks](development.md#remeasure-optimization).
