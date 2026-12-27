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

## Time to a saved preset on Windows

**The 5% stop shortened the search for Fastest. Regular search found a smaller file than the 9% stop for Smallest.** The regular search remains the default. A quicker test can lead to a larger file or a slower final encode.

For [the search comparison](development.md#remeasure-optimization), we used revision `341b8d7` on Windows with a Ryzen 9 3950X, Python 3.15.3 and FFmpeg 9.1. Each method used libx264 balanced on the same four-second, 320×180, 24 fps generated clip. We set a floor of 93, two one-second tuning sections, a separate two-second check and a two-minute budget per search. Each group of four searches rotated the order so each method ran in each position twice over eight groups. We repeated the same runs with their saved measurements.

Times below cover starting the runner through saving and reloading the validated preset. They exclude choosing footage, making the test clip and encoding a whole project. Cold means an empty ArchiveBench cache. A replay reopens the **same** study. It tells us little about a new project shot on the same camera.

| Goal | Search | Cold seconds, median (range) | Replay seconds, median (range) | Cold change vs regular | Earlier / 8 |
| --- | --- | ---: | ---: | ---: | ---: |
| Fastest | Regular | 11.958 (10.734–14.044) | 3.180 (3.045–3.613) | — | — |
| Fastest | Bayesian | 13.073 (12.381–14.052) | 3.401 (3.117–3.506) | +1.264 s (+10.47%) | 0 |
| Fastest | Bayesian 5% | 9.603 (8.366–10.995) | 3.115 (2.997–3.559) | −2.597 s (−21.50%) | 8 |
| Fastest | Bayesian 9% | 9.723 (8.197–10.791) | 3.281 (3.095–3.602) | −2.393 s (−19.85%) | 8 |
| Smallest | Regular | 8.667 (7.899–11.359) | 3.263 (3.078–3.580) | — | — |
| Smallest | Bayesian | 9.698 (9.060–11.050) | 3.276 (3.005–3.531) | +0.989 s (+11.16%) | 2 |
| Smallest | Bayesian 5% | 9.954 (9.178–10.857) | 3.350 (3.094–3.535) | +1.338 s (+15.77%) | 1 |
| Smallest | Bayesian 9% | 8.432 (7.711–9.958) | 3.246 (3.093–3.563) | −0.165 s (−1.84%) | 4 |

We subtracted regular search time within each group, then took the median across groups. Negative means earlier. Percentages use each group's regular time as the baseline. The paired medians can differ from comparing the two columns of medians.

All 64 cold runs and 64 replays saved and reloaded a validated preset. There were no failures, skips, missing answers or changed controls on replay. Section counts include fresh validation. Background activity and the operating system cache were uncontrolled.

### Fastest

Both percentage stops finished earlier than the regular search in all eight groups. The 5% stop saved 0.562–5.163 seconds per group. The 9% stop saved 0.865–4.167 seconds. With the percentage stop off, Bayesian search took 0.008–2.194 seconds longer. Every Fastest search left some settings untested.

| Search | Median settings tried | New section measurements across eight runs | Winners (count) | Median seconds to encode both tuning sections |
| --- | ---: | ---: | --- | ---: |
| Regular | 6 | 88 | Q23 (3), Q24 (3), Q26, Q28 | 0.4650 |
| Bayesian | 7 | 109 | Q12, Q18, Q21 (2), Q23 (2), Q24, Q28 | 0.4395 |
| Bayesian 5% | 4 | 63 | Q12 (2), Q23 (3), Q24 (3) | 0.4795 |
| Bayesian 9% | 4 | 65 | Q23, Q24 (5), Q28 (2) | 0.4675 |

The 5% stop chose a different setting from the regular search in all eight groups. Its median paired change was +5,058 video bytes and +0.0025 seconds to encode the two tuning sections. For 9%, five controls changed and the median changes were zero bytes and +0.005 seconds. For Bayesian without a percentage stop, seven changed and the medians were +8,772.5 bytes and −0.016 seconds. Differences this small on two seconds of footage make long-project estimates sensitive to startup and timing noise.

Q23 passed first in all 32 cold searches. In five of the eight 5% searches, extra tests found a faster measured setting. In the other three, the first setting won, so extra testing saved no encoding time. Compare [the payback calculation](optimization.md#did-the-extra-testing-pay-off) with the time to find a setting.

### Smallest

Regular search, Bayesian without a percentage stop and Bayesian 5% all chose Q28. The 5% rule never triggered. Those two Bayesian variants needed four controls and nine section measurements each per run, compared with three controls and seven measurements for regular search. They reached the quality boundary.

**The 9% stop missed the smaller passing setting in all eight groups.** It stopped at Q27 after three controls and seven measurements each time. The best remaining expected improvement was 8.058%, below 9%. The setting used 3,071 more video bytes (+7.79%) than Q28. The paired change in waiting time ranged from 3.027 seconds earlier to 1.523 seconds later. The median time to encode both tuning sections was 0.4835 seconds for regular, 0.4790 for Bayesian, 0.4610 for 5% and 0.5010 for 9%.

### Quality and size of the selected controls

These figures cover the generated clip only. Tuning bytes cover two seconds of video. The fresh score comes from the held-out two seconds.

| Selected control | Lowest tuning VMAF | Fresh VMAF | Tuning bytes |
| --- | ---: | ---: | ---: |
| Q12 | 99.70 | 99.91 | 119,792 |
| Q18 | 98.92 | 99.60 | 85,738 |
| Q21 | 98.22 | 98.96 | 69,691 |
| Q23 | 97.19 | 97.98 | 61,186 |
| Q24 | 96.63 | 97.55 | 56,128 |
| Q26 | 95.68 | 96.40 | 47,088 |
| Q27 | 94.15 | 95.75 | 42,502 |
| Q28 | 93.45 | 94.57 | 39,431 |

The largest selected setting used more than three times the bytes of the smallest. Both passed the same quality floor. Use a size limit if a fast encode with a large output would be unacceptable.

### Change priorities without encoding again

On the same Windows build, [the fixed comparison](../tests/measure_tradeoffs.py) took 39.561 seconds for six generated patterns, seven libx264 settings and three timings per section. That produced 42 measurements and 126 encode timings. Reopening the saved JSON and recomputing the choice took a median **8.271 milliseconds** over 30 calls (7.984–8.792 ms), excluding HTTP and display time. This answers a different question from finding a new preset. It can only compare settings already measured.

With a floor of 93 and storage priority, tolerances of 0 and 0.5 picked Q14 at 96.402 weakest VMAF and 158,124 video bytes. A tolerance of 1 picked Q16 at 95.698 and 137,895 bytes. That saved 12.8% for a loss of 0.704 points on the weakest section. The storage knee across all points was Q24 at 89.145, below the floor. Two efficient time points were too few for a time knee.

Moving from Q16 to Q14 gave a median change of +0.227 VMAF across six matched patterns (95% sign interval +0.042 to +0.704). The median change in encoding hours per input hour was +0.00537 (−0.00312 to +0.01220). That interval includes zero, so the time difference was inconclusive. The median within-section coefficient of variation was 2.70% for Q16 and 4.71% for Q14. The patterns illustrate the calculation. They cannot establish variation across shoots or validate a preset on fresh footage.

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
