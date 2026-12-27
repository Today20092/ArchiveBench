# Use past results to order the next test

[Back to the README](../README.md)

`archivebench suggest` reads one client's [evidence index](evidence-index.md) and lists past settings in the order to test them on a new clip. It only reads. It starts no run, changes no floor and approves nothing: every setting still needs a fresh test.

```powershell
archivebench suggest clip.mov --scope "Client A" --goal smallest
archivebench suggest clip.mov --scope "Client A" --goal fastest --floor 93 --preset my-preset.json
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

## Read a suggestion

Each one names its `observations` (document and reference, for `evidence inspect`), its `mismatches` and why it is weak (`weak_because`). Copies, reimports and runs that share a source file, a run or an encode count as one project. Fixed and target-tuned runs do not record their footage, so they are never counted as independent. The index records no camera, so a result may come from a different one.

Whether this order saves any testing has not been measured. [`replay`](replay.md) checks the order on your saved results.
