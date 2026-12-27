# How long an archive job takes

[Back to the README](../README.md) · [Archiving](archiving.md)

`archivebench job run JOB.json --execute` measures the encode and the verification of each file. Later jobs on the same computer use these measurements to predict their time. Before a file starts you see a prediction, and after a stage ends you see the measurement:

```text
Predicted: encode 40s to 55s from 4 runs; verification 12s to 15s from 4 runs
Measured encode: 47s
```

`job inspect` shows the predicted time for the files that are not yet archived, and why older runs were set aside. With `--files`, each file has its own `timing`.

## When the answer is unknown

A stage needs three comparable runs. The range goes from the fastest to the slowest of the last 20, in proportion to the duration of the footage. The project time is unknown until every waiting file has a range.

Runs compare only when all of these match:

- processor, logical processor count and graphics card names
- FFmpeg build
- graphics driver
- encoder settings
- source and output storage: the kind of drive and the volume
- source codec, resolution, pixel format and frame rate

A run that differs is set aside with the reason. Nothing is deleted, so a run counts again when you go back to the same conditions.

## What is recorded

Only finished, fresh work. Files that a resumed job skips, failed encodes and stopped encodes are left out. Each line holds the stage, the seconds, the seconds of footage, the kind of drive, and hashes of the other facts. It holds no paths or file names.

The file is `timing.jsonl` beside the saved eye profile (`%LOCALAPPDATA%\ArchiveBench` on Windows). Delete it to start again. `ARCHIVEBENCH_TIMING_PATH` moves it.

## Limits

- Other programs using the processor, graphics card or drive are not measured, and neither is the power plan. A busy computer makes the range wider.
- Only Windows names the kind of drive. Elsewhere it is `unknown`, and only the volume is compared.
- Decode, scoring and transfer are stages the record accepts, but nothing measures them yet. A slow network drive shows up inside encode and verification time.
- Benchmarks do not add measurements and have no prediction from them.
