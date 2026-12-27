# Use past results to order the next test

[Back to the README](../README.md)

`archivebench suggest` reads one client's [evidence index](evidence-index.md) and lists past settings in the order to test them on a new clip. It only reads. It starts no run, changes no floor and approves nothing: every setting still needs a fresh test.

```powershell
archivebench suggest clip.mov --scope "Client A" --goal smallest
archivebench suggest clip.mov --scope "Client A" --goal fastest --floor 93 --preset my-preset.json
```

```powershell
archivebench suggest clip.mov --scope "Client A" --goal smallest --10-bit --this-computer --purpose delivery
```

The result is JSON. `suggestions` is the ordered list, and `first_test` is the normal `bench` command to run. With no eligible history, the list is empty, `history` says why and you run `first_test` as usual. A preset you give with `--preset` is your own setting and is always first.

## What counts

- Only the named scope, with your corrections applied. Forgotten evidence stays out.
- Only full-precision tuning trials of completed or time-limited runs, at the original frame size. Failed, interrupted and unfinished work, screens, fresh validation sections and archive jobs are left out.
- Only settings that reached the floor on every section in at least one project.
- `--as-of` ignores evidence imported after that time. The index does not record when a run was measured, so the import time stands in for it.

## The order

1. Fewest differences between your clip and the closest past section: frame size, frame rate, pixel format, source codec, source bitrate (more than double or half), Rec.709 handling, machine and FFmpeg build.
2. The larger share of projects that reached the floor, then more projects with proven separate footage.
3. The goal: `size_of_original` (encoded bitrate over source bitrate) for `smallest`, encode seconds per source second for `fastest`. Times count only from this machine and FFmpeg build. An unknown value goes last.

## Filters

Each filter leaves settings out of `suggestions` and lists them in `filtered_out` with the reasons. Your own preset is filtered too, and then `first_test` does not use it.

- `--10-bit` keeps settings that write 10-bit. A setting that keeps the source's pixel format is judged by your clip. Unknown does not pass.
- `--this-computer` keeps settings whose encoder passes a short test encode of generated frames at your clip's size and frame rate. FFmpeg listing an encoder is not enough. A check that fails or cannot finish leaves the setting out. The results are cached.
- `--purpose` keeps settings with a past result from a run for that purpose. Your own preset without past results passes.

## Problem reports

Each suggestion lists `problem_reports`: your [problem reports](problem-reports.md) on the same setting (`same`), or on the same encoder within two quality steps (`similar`, with what `differs`). Each names the setting, the reason and the date it was first reported. It is a warning only: it hides and reorders nothing.

Reports are read only from evidence you have imported into the named scope, never from a folder directly and never from another scope. Import the archive folder again after you add, correct or retract a report. Retracted reports, and those attributed to `already-in-source` or `false-technical-flag`, do not warn.

## Read a suggestion

Each one names its `observations` (document and reference, for `evidence inspect`), its `mismatches` and why it is weak (`weak_because`). Copies, reimports and runs that share a source file, a run or an encode count as one project. Fixed and target-tuned runs do not record their footage, so they are never counted as independent. The index records no camera, so a result may come from a different one. A result marked [stale](evidence-index.md#repeats-and-stale-sources) still counts, and `weak_because` says so.

Whether this order saves any testing has not been measured. [`replay`](replay.md) checks the order on your saved results.
