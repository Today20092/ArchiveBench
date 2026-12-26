# ArchiveBench roadmap

[Guide](../README.md) · [Benchmark method](benchmark.md) · [Archiving](archiving.md) · [Editor acceptance](editor-acceptance.md)

An editor should be able to choose a preset for the current project, explain the weakest result and reopen the project from another drive. The items below describe the intended outcome and its acceptance test. See the linked guides for available commands and supported workflows.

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
