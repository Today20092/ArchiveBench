# How long an archive job takes

[Back to the README](../README.md) · [Archiving](archiving.md)

`archivebench job run JOB.json --execute` measures the encode and the verification of each file. Later jobs on the same computer use these measurements to predict their time. Before a file starts you see a prediction, and after a stage ends you see the measurement:

```text
Predicted: encode 40s to 55s, median 47s, from 4 runs; verification 12s to 15s, median 13s, from 4 runs
Measured encode: 47s
```

`job inspect` shows the predicted time for the files that are not yet archived, and why older runs were set aside. With `--files`, each file has its own `timing`.

## When the answer is unknown

A stage needs three comparable runs. The range goes from the fastest to the slowest of the last 20, with their median, in proportion to the duration of the footage. The project median is the sum of the medians of its files, and its run count is the smallest of theirs. The project time is unknown until every waiting file has a range.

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

## Check the predictions

`archivebench timing` changes nothing. It compares each prediction with the time its work then took:

```text
Predicted against actual time, for finished work:
  encode: actual inside the range 4 of 5 times, typical error 9%; 1 without a finished time
  verification: cannot decide (2 of 3 predictions needed); 0 without a finished time
```

Only a prediction saved before its stage started counts. It is saved in `timing.predictions.jsonl` beside `timing.jsonl`. The typical error is the median difference between the predicted median and the actual time, as a share of the actual time. Failed and stopped work has a prediction and no finished time.

## Stage times of benchmark runs

`archivebench timing RUN [RUN ...]` also reads the encode and scoring times that saved runs already hold. It groups sections only when all of these match: hardware and driver, FFmpeg build, storage, footage format, section length and settings. Scoring also needs the same scorer, sampling and thread count. Cached trials are left out.

The drive is the one that holds the saved encode now. If that file was moved or removed, the storage is `unknown` and the run is not grouped with another. These times never feed archive predictions.

## Limits

- Other programs using the processor, graphics card or drive are not measured, and neither is the power plan. A busy computer makes the range wider.
- Only Windows names the kind of drive. Elsewhere it is `unknown`, and only the volume is compared.
- Decode on its own, hashing, copying and transfer are not timed. A slow network drive shows up inside encode and verification time.
- Benchmarks have no time prediction from these records.
