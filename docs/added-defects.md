# What the encode added

[Back to the README](../README.md)

`archivebench defects` compares a source section with its encode, frame by frame. For each signal it gives what the source already had, what the encode has, the difference, and the worst moments.

```powershell
archivebench --json defects clip.mov encode.mkv --start 12 --seconds 10
```

`encode.mkv` must hold exactly the source section that begins at `--start`. Leave out `--seconds` when the section runs to the end of the source, and both options when the encode holds the whole clip.

The command is **advisory**. It changes no score, quality floor, approval or cleanup, never writes over a file, and keeps nothing unless you ask. It prints values, not verdicts. No signal has a threshold yet, so watch the listed moments before you draw a conclusion.

## Pictures of the worst moments

```powershell
archivebench defects clip.mov encode.mkv --views review-pictures --save values.json
```

`--views` names a **new** folder. It gets `index.html`, an offline page with PNG files: source and encode side by side at native size, one crop (at most 640x360) for each worst moment, up to 12 moments. The page sends nothing anywhere. **A person still has to look at the pictures.**

- The crop is where the luma of the two differs most. Damage elsewhere in the frame, or in colour alone, can be outside it.
- Pictures are native size at 100% browser and screen zoom. Rotation and crop tags are not applied. An RGB PNG cannot certify source chroma or bit depth.
- The pictures show your footage. Look at the folder before you share it.

`--save` names a **new** file. It gets the same values as `--json`, plus the SHA-256 of the source and encode, and the ArchiveBench, FFmpeg, ffprobe and libvmaf versions. The file holds full paths. Nothing reads it back: it is a record for a person, never an input to scores, floors, approvals or cleanup.

## Signals

| Signal | Filter | Loss reads as |
| --- | --- | --- |
| `blocking` | `blockdetect`, one value for the whole section, no moments | `added` above 0 |
| `blur` | `blurdetect`, every 12th frame | `added` above 0 |
| `banding` | libvmaf CAMBI, full reference, `max_log_contrast=5` | `added` above 0 |
| `brightness`, `dark_level`, `bright_level` | `signalstats` | any change; a negative `dark_level` means darker shadows |
| `chroma_u`, `chroma_v` | `signalstats` | any change |
| `detail` | `siti` spatial information (SI) of 8-bit luma | `added` below 0: lost detail, texture or grain |
| `frame_change` | `signalstats` `YDIF` | `added` below 0: lost grain or noise, or a frozen frame |

Each measured signal has `source`, `encode` and `added` (means over the frames), `sampled_every`, `frames_unknown` and `worst` (up to three frames, with source seconds). Banding's `added` is CAMBI's full-reference value, so it is not exactly `encode - source`.

`blocking` is different: FFmpeg's `blockdetect` never clears its sums, so the value on a frame covers every frame before it (FFmpeg 8.1.2 and 9.1 source). Only the last value is reported, and `worst` is empty.

`black_and_frozen` counts the frames that are black, and the frames that repeat the one before, in the source and in the encode. `only_in_encode` counts those that the source does not have, with the first three moments. So a fade to black, or a freeze that the camera recorded, is not blamed on the encode. A frame counts as frozen only in the encode when the source changed by at least one 8-bit code value there. Strong compression of a nearly still scene can also repeat a frame. This is a look at the picture: it is separate from the [integrity check of an archive](archive-recovery.md), which compares hashes and decodes the file.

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

- A nearly transparent x264 CRF 16 encode of a test pattern adds 2.0 `blocking`.
- Heavy compression (x264 CRF 35) that removes grain or fine texture adds 22 and 5 `banding`. The loss is real, but it may not be bands.
- The same grain loss moves `dark_level` up 14 and `bright_level` down 12, though the tones did not change.

**Misses:**

- Blur on one frame between samples: only every 12th frame is measured.
- `blur` falls (reads sharper) when grain is removed. Read `frame_change` and `detail` for that.
- Softening lowers `blocking`, which hides blocking in an encode that is also soft.
- `frame_change` cannot tell lost grain from a freeze, and shows nothing on a still picture.
- Blocks and ringing are edges too, so they raise `detail` and can hide a loss: MPEG-4 at q 31 adds 14% on a soft picture and takes only 3.5% from grain.
- No signal here measures camera shake or flicker.

## How far `detail` separates

Change in SI against the source, measured on 2026-12-27 with FFmpeg 9.1 on generated 640x360 clips:

| Encode | Test pattern | Soft source (Gaussian blur 3) | Grain |
| --- | --- | --- | --- |
| lossless copy | 0% | 0% | 0% |
| x264 CRF 16 | -0.2% | -0.1% | -0.1% |
| x264 CRF 35 | -8% | -2% | -7% |
| Gaussian blur 1 | -30% | -6% | -31% |

So a blurred encode stands apart from a clean one, and a source that was already soft adds nothing. A soft source has little to lose, so its loss reads small. It is not a threshold.

## Not included yet

Saving values inside a benchmark run, motion overlays, and thresholds.
