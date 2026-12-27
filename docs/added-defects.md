# What the encode added

[Back to the README](../README.md)

`archivebench defects` compares a source section with its encode, frame by frame. For each signal it gives what the source already had, what the encode has, the difference, and the worst moments.

```powershell
archivebench --json defects clip.mov encode.mkv --start 12 --seconds 10
```

`encode.mkv` must hold exactly the source section that begins at `--start`. Leave out `--seconds` when the section runs to the end of the source, and both options when the encode holds the whole clip.

The command is **advisory and read-only**. It changes no file, score, quality floor, approval or cleanup, and it keeps nothing. It prints values, not verdicts. No signal has a threshold yet, so watch the listed moments before you draw a conclusion.

## Signals

| Signal | Filter | Loss reads as |
| --- | --- | --- |
| `blocking` | `blockdetect` | `added` above 0 |
| `blur` | `blurdetect`, every 12th frame | `added` above 0 |
| `banding` | libvmaf CAMBI, full reference, `max_log_contrast=5` | `added` above 0 |
| `brightness`, `dark_level`, `bright_level` | `signalstats` | any change; a negative `dark_level` means darker shadows |
| `chroma_u`, `chroma_v` | `signalstats` | any change |
| `frame_change` | `signalstats` `YDIF` | `added` below 0: lost grain or noise, or a frozen frame |

Each measured signal has `source`, `encode` and `added` (means over the frames), `sampled_every`, `frames_unknown` and `worst` (up to three frames, with source seconds). Banding's `added` is CAMBI's full-reference value, so it is not exactly `encode - source`.

Values are code values at the source's bit depth. The encode is converted to the source's pixel format first, so a 10-bit source and its 8-bit encode use one scale. No viewing transform or tone mapping is applied.

## When there is no number

- `"comparison": "cannot_compare"`: size, pixel shape, rotation, crop, frame count, frame timing (more than 2 ms apart), range, transfer, matrix or primaries differ. `reason` says which.
- `"comparison": "unsupported"`: HDR, interlaced, or not planar YUV.
- A signal with `"status": "unsupported"`: the FFmpeg lacks the filter, or both sides of the picture are under 216 pixels (banding).
- A signal with `"status": "unknown"`: the filter gave no value, for example blur on a flat sky.

## Misses and false alarms

Measured on 2026-12-27 with FFmpeg 9.1 on generated 640×360 clips of 2 s. The tests use similar, shorter clips and also run on the FFmpeg 8.1.2 that CI pins. Nothing here shows how these signals behave on camera footage.

**Works:** an identical copy adds 0 to every signal. Softness and banding that the source already had add 0 in a lossless copy. A chroma shift of 8, darkening of 30, 4-code banding on a 10-bit ramp (CAMBI adds about 14) and a one-frame freeze (the worst `frame_change` moment) are found.

**False alarms:**

- A nearly transparent x264 CRF 16 encode of a test pattern adds 2.6 `blocking`.
- Heavy compression (x264 CRF 35) that removes grain or fine texture adds 22 and 5 `banding`. The loss is real, but it may not be bands.
- The same grain loss moves `dark_level` up 14 and `bright_level` down 12, though the tones did not change.

**Misses:**

- Blur on one frame between samples: only every 12th frame is measured.
- `blur` falls (reads sharper) when grain is removed. Read `frame_change` for that.
- Softening lowers `blocking`, which hides blocking in an encode that is also soft.
- `frame_change` cannot tell lost grain from a freeze, and shows nothing on a still picture.
- No signal here measures detail loss as such, camera shake or flicker.

## Not included yet

A side-by-side view at the worst moments, native-resolution crops, and saving these results with a run.
