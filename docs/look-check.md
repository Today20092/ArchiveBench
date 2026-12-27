# Compare a source and its encode under a look

[Back to the README](../README.md)

`archivebench look` applies one identical chain to a source section and its encode, then reports how much the two differ. Use it on Log or graded footage to see what a shadow lift or an exposure push does to the difference.

```powershell
archivebench --json look clip.mov encode.mkv --start 12 --seconds 10 --lut my.cube --lut-kind technical --source-state original
```

`encode.mkv` must hold exactly the source section that begins at `--start`, as for [`defects`](added-defects.md). The command writes nothing into a run, changes no score, quality floor, approval or cleanup, and gives no verdict. It does not say how far a later grade can go. Keep the original if the footage will be graded.

## Pictures and saved values

```powershell
archivebench look clip.mov encode.mkv --views review-pictures --save values.json
```

`--views` names a **new** folder for an offline page like the one [`defects`](added-defects.md#pictures-of-the-worst-moments) writes. Each step's worst moments show source and encode under that same conversion, LUT and step, four ways:

| View | What it is | What it is not |
| --- | --- | --- |
| picture | native-size crop | proof that nothing was lost |
| false colour | FFmpeg `pseudocolor` turbo map of luma | an exposure verdict |
| detail | `sobel` luma edges, 4 times | a focus or sharpness verdict |
| histogram | 8-bit luma of the whole frame | a grading verdict or bit-depth check |

The page holds at most 12 moments, and takes each step's worst before any step's second. **A person still has to look at them.**

`--save` names a **new** file with the values, the chain, the LUT's SHA-256, the source and encode SHA-256 and the tool versions. It holds full paths. Nothing reads it back, and it is never an input to scores, floors, approvals or cleanup.

## The chain `look-check-1`

1. YUV to 16-bit full-range RGB with the source's matrix and range. The encode gets the same conversion.
2. Your 3D LUT, if `--lut` is given. The result records its SHA-256.
3. One step at a time, each on top of the LUT:

| Step | What it does to the RGB code values |
| --- | --- |
| `look` | nothing |
| `shadow_lift` | gamma lift: `value ^ 0.625` |
| `contrast` | 1.5 times around the middle |
| `saturation` | 1.5 times, with Rec.709 luma weights |
| `exposure` | 2 times (one stop of code values, not of scene light) |

Each step gives `rms_difference` (the mean over the frames, in RGB code values at the source's bit depth) and `worst`: up to three frames with their source seconds.

## Questions and refusals

- **Untagged colour.** Without a transfer, matrix or range tag the result is `needs_input` and lists the questions. Answer with `--transfer`, `--matrix` and `--range`. An answer that contradicts a tag is an error. A camera or brand tag never means V-Log.
- **LUT kind.** `--lut` needs `--lut-kind technical` (Log to display) or `look`.
- **Already graded.** A technical LUT on a source you state as `baked-look` or `finished-export` is `refused`. `--allow-double-transform` applies it anyway and the result records that. The file cannot show a baked look, so this depends on `--source-state`.
- HDR, interlaced, non planar YUV, a size, tag, frame count or timing mismatch: refused as in [`defects`](added-defects.md#when-there-is-no-number).

## Why FFmpeg and not OpenColorIO

`lut3d`, `lutrgb` and `colorchannelmixer` work on 16-bit RGB, so 10-bit and 12-bit steps survive; a test checks this. `eq` is not used because it has 8-bit formats only and FFmpeg silently converts its input. `curves` is not needed. A single user LUT needs no OpenColorIO config.

## Limits

- The difference is over the whole frame, so a small damaged patch reads low. Watch the listed moments.
- Whether the LUT expects the source's transfer and gamut is not checked. Gamut is recorded from the tag and is not asked for; V-Gamut has no tag.
- Tested on generated clips only.

## Not included

Focus peaking over the picture, banding (CAMBI) under the look, OpenColorIO configs and viewing transforms, tests on real V-Log footage and human review.
