# Which analysis tools to reuse for footage observations

For [issue #52](https://github.com/Today20092/ArchiveBench/issues/52). Sources checked **2026-12-26**, measurements run **2026-12-27**. It feeds #70, #71, #73, #74, #75 and #76.

**All measurements use generated clips only.** They show what a tool can and cannot tell apart, and what it costs on one machine. They say nothing about how often a defect occurs in camera footage or how well a threshold carries over to it.

**Rule:** no tool score or inferred label may qualify a preset. Observations choose and describe sections; the quality floor, tuning and fresh validation sections, original files and approval rules are unchanged.

## Final verdicts

No new dependency is needed. Every "use" row runs in the FFmpeg the user already has. A missing filter gives an explicit "not measured" result, never a zero.

| Verdict | Capability | Tool | What the measurements showed |
| --- | --- | --- | --- |
| **Use now** | Exposure, change between frames | `signalstats` | Correct at 8 and 10 bits. Cannot say *why* contrast is low: 8 of 27 clips would be wrongly called haze |
| **Use now** | Added banding | libvmaf CAMBI, full-reference, **`max_log_contrast=5`** | Default settings score gross banding 0. Banding already in the source is not blamed on the encode |
| **Use now** | Known viewing look | `zscale` + `lut3d` | Exact on known patches |
| **Small adapter** | Hard cuts | `scdet` | 13 of 16 found, 6 false (4 flashes, 2 brightness steps). Store the score, not the verdict |
| **Small adapter** | Black, freeze | `blackdetect`, `freezedetect` | All found. Adapter closes intervals still open at the end of the file. Very dark picture reads as black; a slow sky reads as frozen |
| **Small adapter** | Blur, focus | `blurdetect` **on every 12th frame** | Finds the focus pull. Too slow on every frame. Compare only inside one shot at one exposure: haze and darkness look like blur |
| **Small adapter** | Added blocking | `blockdetect` on both sides of a pair | 1.1 to 46.7 on a blocky encode. Useless alone: uncompressed graphics score 10 to 45 |
| **Small adapter** | Camera shake | `vidstabdetect` | Was "documented gap". Found in all 3 shaken clips, also log-like; 2 false alarms (flicker, animated graphics) |
| **Small adapter** | Flicker | `signalstats` `YAVG` series | Found 2% and 6% flicker, no false alarm. Only one flicker clip |
| **Small adapter** | Camera-log viewing look | `ocio` | Needs FFmpeg 9.0+ built with it. Same patch values as `lut3d` |
| **Defer** | One report for everything | eko/qc | Good cuts and shake on normal pictures, blind on dark and log-like ones |
| **Defer** | Standards-compliant SI/TI | siti-tools | Only when that number itself is wanted |
| **Reject** | SI/TI | `siti` | About 0.6 s per 4K frame, a superseded method, and 4× larger numbers at 10 bits |
| **Reject** | Cuts, shake | PySceneDetect, OpenCV | No better than the filters above |
| **Gap** | Dissolves, haze, grain | none | No tool found the dissolve. Haze reads as low contrast and grain reads as motion |

## Measurements

Machine: AMD Ryzen 9 3950X (16 cores), 40 GB RAM, Windows 11 26200, SSD, software decoding. FFmpeg 9.1 full (gyan.dev) unless a line says otherwise. [`tests/measure_analysis_tools.py`](../../tests/measure_analysis_tools.py) makes the clips and repeats the first four parts:

```powershell
uv run tests/measure_analysis_tools.py             # detections against known defects, about 40 s
uv run tests/measure_analysis_tools.py pairs       # added loss, about 1 minute
uv run tests/measure_analysis_tools.py timing      # five alternating rounds, about 3 minutes, run alone
uv run tests/measure_analysis_tools.py scans       # sections, presets and weak spots, one round, about 4 minutes
```

`--ffmpeg PATH` selects another build and `--every 12` samples blur and block. `--keep FOLDER` leaves the clips for the other tools, which ran like this:

```powershell
uv run --no-project --python 3.15 --with scenedetect --with opencv-python python -c "from scenedetect import detect, AdaptiveDetector; print(detect('clip.mkv', AdaptiveDetector()))"
uv run --no-project --python 3.15 --with siti-tools siti-tools -q -n 50 -b 10 clip.mkv
docker run --rm --network none -v "${PWD}:/data:ro" ghcr.io/eko/qc:1.5.0 analyze /data/clip.mkv --quiet -f json
```

### Detections against known defects

27 clips of 10 s, 1280×720, 25 fps, lossless, 250 frames each (the variable-rate clip has 200). Five are 10-bit with lifted blacks and half contrast, a stand-in for ungraded log. A hit overlaps the known interval within 0.05 s. **The thresholds were chosen on these same clips, so these counts are a best case.**

| Signal and rule | Hit | Missed | False alarms (clips) | What went wrong |
| --- | ---: | ---: | ---: | --- |
| Hard cut, `scdet` score ≥ 10 | 13 | 3 | 6 (3) | Missed a cut between two dark shots (5.1), a log-like cut (9.6) and the dissolve (0.8). False on 4 flash edges, the end of haze and a brightness step |
| Black, `blackdetect` | 3 | 0 | 1 (1) | Picture at 5% brightness. Log-like black at code 128 was found |
| Freeze, `freezedetect` 0.5 s, -60 dB | 15 | 0 | 6 (1) | A smooth sky brightening by one 10-bit code a second |
| Blur, over 1.25× the clip's sharp level | 2 | 0 | 6 (6) | Haze (2.3 to 3.1), low light (5.0) and cuts to other pictures |
| Haze, contrast under 0.6× normal | 1 | 0 | 8 (8) | Any dark or flat picture |
| Shake, over 1 px left after removing the pan | 3 | 0 | 2 (2) | 6% flicker, and animated graphics on a static frame |
| Flicker, `YAVG` reversing 6 times a second | 1 | 0 | 0 | One clip only |

- **Clean controls:** the clean 8-bit, 10-bit, log-like and variable-rate clips gave no detection at all. A moving subject on a static background and a deliberate pan gave no shake.
- **No cut threshold works.** The missed cuts score 5.1 and 9.6, but haze (9.1), shake (6.3) and the start of a pan (5.7) lie between them.
- **Blur strength:** σ = 1, 2 and 4 px read about 2.3, 11 and 17 against 2.3 when sharp, so the mildest defocus was missed at 8 bits. On the log-like clip the same steps read 6.9, 9.9 and 13.5 against 2.9. At 5% brightness the value falls to 1.9, *sharper* than sharp. Values are not comparable across exposures.
- **Grain** at strength 20 raised `YDIF` from 0 to 6.8, but plain motion reads 13 to 16. Nothing here separates them.
- **Repeated frames** are visible: `YDIF` is 0 on every second frame. No freeze was reported.
- **Edgeless pictures** give `blur` = `nan` (gradient, sky, black). Store "unknown".
- **8.1.2 and sampling:** FFmpeg 8.1.2 with blur on every 12th frame gave the same hits, misses and false alarms. Blur edges moved by up to 0.4 s.

Shake strength, whole clip shaken at 6 and 7.3 Hz. Values are the median pixels per frame left after removing the pan:

| Amplitude, px | vid.stab | OpenCV phase correlation | eko/qc class |
| --- | ---: | ---: | --- |
| 0 (steady pan) | 0.0 | 0.0 | pan |
| 2 | 2.7 | 2.7 | static, not shaky |
| 4 | 5.4 | 5.4 | handheld, shaky |
| 8 | 10.6 | 10.6 | handheld, shaky |
| 8 during a pan | 10.6 | 10.6 | pan, shaky |
| 24 | 31.3 | 31.3 | handheld, shaky |
| 8, dark or log-like | 10.6 | 10.6 | **unknown** |

Other tools on the 25 of these clips that existed when they ran:

| Tool | Cuts: hit, missed, false | Freeze: hit, missed, false | Note |
| --- | --- | --- | --- |
| `scdet`, `freezedetect` | 13, 3, 6 | 15, 0, 6 | |
| eko/qc 1.5.0 | 15, 1, 7 | 11, 4, 3 | Ran in its Linux container with no network. Reports camera work per shot, so 4 s of shake inside a 10 s shot read "static" |
| PySceneDetect 0.7.4, adaptive | 14, 2, 3 | – | Found the log-like and dark cuts, missed a cut between two shots of the same texture |
| PySceneDetect 0.7.4, content | 14, 2, 4 | – | Same misses |

SI/TI on 50 frames of the clean clip, 8-bit then 10-bit: `siti` 43.7/20.8 then **175.2/83.1**; siti-tools in legacy mode 43.7/20.7 both times; siti-tools per P.910 07/22 26.0/10.8 both times.

### One decode against separate scans

100 frames of generated 3840×2160 10-bit HEVC (25 fps, all software), five rounds with the order alternating. Blur and block on every 12th frame. Seconds and CPU seconds are median (range).

| Run | Wall time, s | CPU, s | Peak memory, MiB |
| --- | ---: | ---: | ---: |
| Decode only | 3.17 (3.04–3.25) | 10.2 | 782 |
| **One shared decode, all seven filters** | **8.89 (8.52–9.21)** | **37.7** | **1019** |
| Seven separate scans, total | 25.08 (25.00–25.42) | 102.4 | 869 (largest) |
| – `scdet` | 3.20 (3.14–3.22) | 10.4 | 831 |
| – `blackdetect` | 3.16 (3.15–3.20) | 10.7 | 806 |
| – `freezedetect` | 3.16 (3.12–3.25) | 10.7 | 830 |
| – `signalstats` | 4.04 (3.98–4.16) | 22.8 | 863 |
| – `blockdetect`, sampled | 3.47 (3.41–3.52) | 11.1 | 839 |
| – `vidstabdetect` | 3.77 (3.73–3.82) | 24.8 | 869 |
| – `blurdetect`, sampled | 4.35 (4.24–4.41) | 12.3 | 848 |

- **The shared decode was 2.8 times faster** (2.7–2.9 in every round), reads the file once instead of seven times (94 MB against 657 MB) and writes 0.7 MB of text. It uses about 150 MiB more memory.
- It still ran at about 11 frames a second on 4K 10-bit, so a full pass over an hour at 25 fps would take about 2.2 hours here. That is a projection, not a run.
- **Blur must be sampled.** On 20 frames, five runs each: decode 2.1 s, `blockdetect` 3.0 s, `blurdetect` 6.5 s (6.3–7.1), `siti` 14.0 s (13.6–14.9). That is about 0.2 s per 4K frame for blur and 0.6 s for `siti`, all on one thread. The first version of this plan ran blur on every frame.

### Sparse scan, high-risk sections and full pass

A 140 s reel of 14 clips, 1280×720 10-bit HEVC, 3,500 frames, 133 MB. Each scan then chose three 5 s tuning sections, and ArchiveBench tuned libx264 to VMAF 93 with a fresh validation section, saved the preset and reloaded it. Median (range) of five alternating rounds, plus three scan-only rounds; every round gave the same sections and the same preset.

- **A, sparse:** the shipped sampler (`suggest_scenes`), two small frames in each of six windows, its own three picks.
- **B, high-risk:** the shared graph on the six 5 s windows with the most packet bytes; the top three tuned.
- **C, full pass:** the shared graph over the whole reel; busiest, flattest and darkest window tuned. This rule was written for this reel, so its result is a best case.

| | A, sparse | B, high-risk | C, full pass |
| --- | ---: | ---: | ---: |
| Scan, s | 2.6 (2.4–2.7) | 8.4 (8.0–10.7) | 28.3 (27.6–32.0) |
| Tune, validate, save and reload, s | 40.5 (38.6–45.1) | 35.3 (34.5–42.1) | 51.4 (50.5–56.4) |
| **Total to a reloaded qualified preset, s** | **43.0 (41.2–47.6)**, see note | **43.6 (42.8–52.8)** | **80.0 (79.0–85.1)** |
| Labelled sections looked at, of 14 | 5 | 4 | 14 |
| Named events (false alarms) | 0 (0) | 8 (3) | 55 (20) |
| Peak committed memory of the scan, all processes, MiB | 176 | 203 | 205 |
| Read, written, MB | 47, 0.04 | 244, 3.0 | 144, 9.9 |
| Preset found | q27 | q22 | q17 |
| Reel size at that preset, MB | 19.1 | 31.1 | 56.3 |
| **Sections of the reel under VMAF 93** | **3: grain 91.0, low light 88.2, repeats 92.9** | **1: low light 90.9** | **1: low light 92.9** |

- **Note on A's time:** the first harness called the sampler twice. Its scan was measured again in five rounds alternating with B, on an idle machine. A's total adds that median to its five measured tuning times; the totals of B and C were measured in one piece.
- **All three presets were reported as qualified**, with nothing skipped and a passing fresh section (95.1, 98.3 and 99.7). The fresh section did not reveal the weak ones, because it was not one of them. Section choice moved the answer by 10 quality steps and almost 3× in size.
- **Packet bytes find grain and motion only.** B never looked at low light, focus or gradients: those sections are cheap to store and still the weakest after encoding.
- **The full pass cost 37 s more** than the sparse scan. A had its worst section, low light, among its six windows but did not pick it.
- **Best next step for #74:** keep the sparse sampler and add "darkest" and "flattest" windows to its picks. This needs its own test on footage. [Tested on generated clips](#adding-the-darkest-section).
- **Operator review time was not measured.** No person took part. As a rough guide, A gives nothing to review, B 8 events and C 55.

### Adding the darkest section

Follow-up for #74, run 2026-12-27 with `uv run tests/measure_analysis_tools.py picks` (about 2 minutes). The 14 clips above, 5 s each, were joined in 12 different orders, with each clip played once (5 s sections) or twice (10 s sections). A reel's preset is the most compressed libx264 setting (CRF 14 to 29 in steps of 3) at which every chosen section reaches VMAF 93. Totals over 12 reels:

| Sections | Picks | Lifted over the floor | Left weak | Newly weak | Picks that changed nothing | Seconds encoded per setting |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 5 s | Three, as before | – | 27 | – | – | 180 |
| 5 s | **Plus darkest (shipped)** | 5 | 22 | 0 | 6 of 10 | 230 (+28%) |
| 5 s | Plus darkest and flattest | 6 | 21 | 0 | 10 of 15 | 255 (+42%) |
| 5 s | Same number, replacing similar picks | 6 | 33 | 12 | 9 of 15 | 180 |
| 10 s | Three, as before | – | 20 | – | – | 180 |
| 10 s | **Plus darkest (shipped)** | 1 | 19 | 0 | 5 of 6 | 210 (+17%) |
| 10 s | Plus darkest and flattest | 1 | 19 | 0 | 12 of 13 | 245 (+36%) |
| 10 s | Same number, replacing similar picks | 1 | 20 | 1 | 12 of 13 | 180 |

- **Most weak sections are still missed:** 41 of 47. The sampler looks at six moments, and a weak section between them stays unseen. Low light was the one left most often.
- **Flattest was dropped.** 11 of its 12 picks changed nothing. **Replacing was dropped:** it loses picks that were holding the quality up.
- "Darkest" is chosen before "flattest", so its rows come from the same run: in every reel with both, removing "flattest" left the preset as it was. The mode in the repository now measures only the shipped picks; the others are in commit `5fd571a`.
- **Scan time** on a 140 s 720p reel with both added: 2.01 s (1.88–2.06) against 1.58 s (1.57–1.64), five alternating rounds. The extra is two thumbnails, so one should cost about half; that was not timed on an idle machine.
- The 10 s layout was added after the 5 s result, because most 5 s windows straddled two clips.

### Adding the grainiest section

Follow-up for #74, run 2026-12-27. The 14 clips above plus five generated ones (two noisy stills or pans, dim noise, strong flicker and two pictures alternating every 6 frames), 5 s each, were joined in 24 orders, each clip played once or twice. Today's picks are the three usual ones plus darkest. A reel's preset and the weak sections are defined as in the test above, but encoded in 8-bit x264 `medium`. Each candidate added the window with its highest value, among the sampler's six, over the middle 640x360 of the frame.

| Added signal | 5 s: sections added, weak ones lifted | 10 s: added, lifted |
| --- | ---: | ---: |
| **Median-filter residual, one frame (chosen; shipped rule below)** | 7, 7 of 71 | 10, 10 of 67 |
| Median-filter residual, 25 frames | 8, 7 | 10, 10 |
| Temporal denoise residual (`hqdn3d`), 25 frames | 8, 4 | 6, 3 |
| Flicker (`signalstats` brightness second difference) | 10, 4 | 9, 7 |
| Cuts (`scdet` score 10 or more) | 5, 2 | 6, 0 |
| Frozen (share of frames with `YDIF` under 0.05) | 11, 1 | 15, 0 |
| Bit-plane noise (`bitplanenoise`, first test with 12 orders) | 1 and 2, 0 | |
| Grain then flicker | 16, 9 | 16, 10 |
| Grain then cuts | 12, 7 | 16, 10 |
| Grain then frozen | 16, 8 | 22, 10 |

- **Shipped rule:** skip when a pick is within 1% of the highest value. It added 5 sections for 7 lifted (5 s) and 8 for 10 (10 s). The 5% margin that `darkest` uses added 3 and 4 and lifted only 0 and 5.
- **Only the grain proxy was added.** Flicker's and frozen's extra lifts over it (2 and 1 in one layout, none in the other) cost 6 to 12 more encoded sections; cuts added nothing.
- The strong-flicker clip itself scored VMAF 98 or more at every quality, so flicker was never the hard part here. Flicker lifted only noisy and fast-changing sections.
- **The clips favour grain:** five of the 19 are noisy. Real footage is untested, and most weak sections are still missed.

### Added loss in matched pairs

Same clips, output against its source, middle of the clip (3–7 s). `cambi_full_reference` is the added banding.

| Output | Blur, source → output | Block, source → output | Added banding | Reading |
| --- | --- | --- | ---: | --- |
| Identical copy | 2.32 → 2.32 | 1.09 → 1.09 | 0 | Correct |
| x264 CRF 16 | 2.32 → 2.31 | 1.09 → 1.09 | 0 | Correct |
| x264 CRF 45, no deblocking | 2.32 → 5.36 | 1.09 → **46.7** | 0.3 | Blocking found |
| Softened, σ = 1.5 px | 2.32 → **5.50** | 1.09 → 1.04 | 0 | Softening found |
| Focus pull, CRF 16 | 14.25 → 14.36 | 1.05 → 1.19 | 0 | Existing blur not blamed on the encode |
| Grain, CRF 35 | 2.40 → 2.70 | 1.21 → 1.86 | 0.1 | `YDIF` 6.8 → 0: the grain is gone |
| 10-bit ramp, steps of 4 codes | `nan` | 2.20 → 5.75 | **17.9** | Banding found |
| 10-bit ramp, steps of 16 codes | `nan` | 2.20 → 5.40 | **0**, or 13.6 with `max_log_contrast=5` | **Missed at default settings** |
| Banded source, identical copy | `nan` | 5.75 → 5.75 | 0 | Existing banding not blamed |
| 10-bit sky to 8-bit CRF 35 | `nan` | 1.05 → `inf` | **12.5** | Banding found; block value unusable |

- `max_log_contrast=5` also finds the 4-code steps (18.0), so use it. The JSON key `cambi` then becomes `cambi_mlc_5`; `cambi_source` and `cambi_full_reference` keep their names.
- A clean 10-bit ramp scores 2.8 by itself (3.3 with the option). Use the full-reference value, not the plain one.
- Banding raises `blockdetect` too (2.2 to 5.8). Do not report it as blocking.
- FFmpeg 8.1.2 (libvmaf 60016fbd) and 9.1 (libvmaf db23fdd) gave identical numbers for every pair.

**Viewing transform:** a half-brightness LUT turned 10-bit patches of 256 and 768 into exactly 160 and 416 through both `lut3d` and `ocio`, and the source file hash did not change. The built-in V-Log to sRGB transform of `ocio` ran; its values were not checked against Panasonic's reference.

### Missing tools, old versions and broken runs

| Case | Result |
| --- | --- |
| FFmpeg 4.4.1 | Stops with "No such filter: 'blurdetect'" and exit code 1. It has `scdet`, `signalstats` and `vidstabdetect`. Check `-filters` first and drop the missing branch |
| Killed after 5 s | The two metadata files were **empty** and the motion file had 163 of 250 frames. Accept a report only if the exit code is 0 and all frame counts agree |
| Killed through a launcher | On this PC `ffmpeg` is a Chocolatey launcher. Killing it left the real FFmpeg running, and that process later overwrote the next run's report. Use a new folder for every run |
| Repeat | Two runs gave identical values |
| Acceleration off, automatic, CUDA | `signalstats` and `scdet` values were identical on the 4K clip |

## FFmpeg filters

The facts below come from the 8.1.2 source; the measurements above confirm the keys. The CI build is [gyan.dev 8.1.2 full](../../.github/actions/setup/action.yml). [gyan's builds](https://www.gyan.dev/ffmpeg/builds/) are GPLv3 and list `libvmaf`, `libvidstab` and `libzimg`. ArchiveBench only runs a user-installed FFmpeg, so using a filter adds no redistribution to this MIT project ([third-party notices](../../THIRD_PARTY_NOTICES.md)).

"First" is the release from the [Changelog](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/Changelog), or the first release tag holding the source file. Each filter name links to its 8.1.2 source, which gives formats and keys; [filter documentation](https://ffmpeg.org/ffmpeg-filters.html) gives options.

| Filter | First | 10-bit | Keys (`lavfi.` prefix) and units |
| --- | --- | --- | --- |
| [`blurdetect`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_blurdetect.c) | 5.1 | **No** | `blur`: mean edge width in pixels, higher is blurrier. No usable edges gives `nan` (measured) |
| [`blockdetect`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_blockdetect.c) | 5.1 | **No** | `block`: relative blockiness, unbounded; `inf` was measured on a flat 8-bit sky |
| [`signalstats`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_signalstats.c) | 2.3 | Yes, to 16 | `signalstats.YMIN/YLOW/YAVG/YHIGH/YMAX`, `UAVG`, `SATAVG`, `HUEAVG`, `YDIF`: code values at source depth (docs state 8-bit ranges). `BRNG` (with `stat=brng`): share of pixels, 0–1 |
| [`scdet`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_scdet.c) | 4.3 | Yes, to 12 | `scd.mafd`, `scd.score`: percent 0–100; score is `min(mafd, change in mafd)`; `scd.time` at or above threshold (default 10) |
| [`blackdetect`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_blackdetect.c) | 0.11 | Yes | `black_start`, `black_end`: seconds. No `black_end` frame key if black reaches the end |
| [`freezedetect`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_freezedetect.c) | 4.2 | Yes | `freezedetect.freeze_start/_duration/_end`: seconds. Noise floor 0–1 (default -60 dB), minimum 2 s. No end if frozen at end of file |
| [`siti`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_siti.c) | 5.1 | 4:2:0 and 4:2:2 only | `siti.si`, `siti.ti`. Superseded P.910 (11/21) method. 10-bit values are not rescaled: 4.0× the 8-bit numbers (measured) |
| [`cropdetect`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_cropdetect.c) | 0.8 | Yes | `cropdetect.x/y/w/h`: pixels |
| [`idet`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_idet.c) | 0.11 | Yes | `idet.single.*`, `idet.multiple.*`: class and cumulative counts |
| [`photosensitivity`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_photosensitivity.c) | 4.3 | **No**, RGB24 only | `photosensitivity.badness`: it edits video to reduce flashes. Not used |
| [`vidstabdetect`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_vidstabdetect.c) | 2.0 | **No** | Writes a file of local motions in pixels per frame, not frame metadata. Needs a GPL build with `libvidstab` |
| `ocio` ([documentation](https://ffmpeg.org/ffmpeg-filters.html#ocio)) | 9.0 | Yes, RGB formats | Applies a transform; measures nothing. In gyan 9.1 full, absent from gyan 8.1.2 full |

**One decode.** All of the measuring filters pass frames through, so they share one decode through `split`. Blur, block and shake accept 8-bit only, so each branch converts for itself and the other signals keep their depth.

## Other candidates

Checked 2026-12-26. The owner has since decided that a missing Windows release must not decide a choice and that dependencies may ship with ArchiveBench. Two verdicts had relied on packaging alone or mostly: OpenColorIO (no Python 3.15 Windows wheel) and, in part, eko/qc (no Windows release). Both are re-decided here on what they measured.

| Candidate, version (date) | Licence | Size, output | Dependencies, maintenance | Decision and reason |
| --- | --- | --- | --- | --- |
| [vid.stab](https://github.com/georgmartius/vid.stab) v1.1.2 (07-29) | [GPL-2+](https://github.com/georgmartius/vid.stab/blob/v1.1.2/LICENSE). Shipping a build with it means meeting the GPL for that FFmpeg | In gyan builds. Text file of local motions in pixels | Release and pushes in 2026 | **Use with an adapter** (was: defer). Right on 8-bit, dark and log-like clips |
| [eko/qc](https://github.com/eko/qc) v1.5.0 (12-23) | MIT | macOS and Linux binaries 5–7 MB; [container image](https://github.com/eko/qc/blob/v1.5.0/docs/install.md) 252 MB. JSON: shots, SI/TI, black, freeze, camera class, shake | cgo, libvmaf, FFmpeg. Active; 8 stars | **Defer** on results: [8-bit luma only](https://github.com/eko/qc/blob/v1.5.0/docs/analysis.md), camera class "unknown" on every dark or log-like clip, and it missed the 1 s freezes. Best single report otherwise |
| [PySceneDetect](https://github.com/Breakthrough/PySceneDetect) v0.7.4 (12-05) | BSD-3 | Wheel plus `opencv-python` (46 MB). Scene list, CSV/OTIO | NumPy, OpenCV, Click. Active. Runs on Python 3.15 | **Reject** for now: a second decode; it finds two cuts `scdet` misses, loses one `scdet` finds, and finds no dissolve |
| [siti-tools](https://github.com/VQEG/siti-tools) 0.7.0 (12-15) | MIT | JSON/CSV; SI/TI per P.910 07/22 and 10/23, HDR modes | SciPy (36 MB), NumPy, [PyAV](https://pypi.org/project/av/) (29 MB, bundles FFmpeg). Active. Runs on Python 3.15 | **Defer** until a standards-compliant SI/TI number is wanted. Same answer at 8 and 10 bits |
| [OpenCV](https://docs.opencv.org/4.x/d4/dee/tutorial_optical_flow.html) 5.1.0 (11-06) | Apache-2.0; [wheels ship LGPL FFmpeg](https://github.com/opencv/opencv-python#licensing) | `abi3` wheel 45 MB plus NumPy. Arrays | Active | **Reject** for shake: phase correlation gave the same numbers as vid.stab. Dense optical flow was not run |
| [libvmaf](https://github.com/Netflix/vmaf) v3.2.1 (09-14), [CAMBI](https://github.com/Netflix/vmaf/blob/v3.2.1/resource/doc/cambi.md) | [BSD-2-Clause-Patent](https://github.com/Netflix/vmaf/blob/v3.2.1/LICENSE) | Inside FFmpeg. JSON, 0–24, about 5 starts to annoy | Already required. Active | **Use now**, with `max_log_contrast=5` |
| [OpenColorIO](https://github.com/AcademySoftwareFoundation/OpenColorIO) 2.6.0 (10-01) | BSD-3 | [Python wheels stop at 3.14](https://pypi.org/project/opencolorio/#files), but FFmpeg 9.0 and later can include it as the `ocio` filter | C++ library. Active | **Use with an adapter** where the filter exists (was: defer); otherwise `lut3d` |
| [QCTools](https://mediaarea.net/QCTools) 1.4.1 | [GPL-3](https://github.com/MediaArea/qctools/blob/master/License.html) | [ZIP 38 MB](https://mediaarea.net/QCTools/Download/Windows), 2025-01. Graphs and XML from FFmpeg filters | Qt, FFmpeg. Repository active 2026-12 | Manual second opinion only: it reads the same filters. Not run |

## What #70 and #71 need from each tool

**Every observation in #70:**

- Asset identity, stream index, and `[start, end)` as source PTS plus timebase, never frame numbers (VFR).
- Raw key and value, unit, or `null` with a reason: not run, filter missing, `nan`, `inf`, partial.
- Analysed pixel format, bit depth, size and range, including the 8-bit conversion for blur, block and shake.
- Tool version and the exact filter graph. **`core.toolchain()` hashes the launcher, not FFmpeg, when `ffmpeg` is a launcher** (measured here: a 392 KB Chocolatey file). The version text still identifies the build; the hash does not.
- Coverage: windows examined, sampling step, and ranges not examined.
- Values, not verdicts, so a threshold can change without another decode.

| Tool | #70 stores | #71 uses |
| --- | --- | --- |
| `signalstats` | Per-frame `YMIN`, `YLOW`, `YAVG`, `YHIGH`, `YMAX`, `YDIF`, and bit depth | `YDIF` = 0 on a regular beat shows repeated frames *inside* a take, which is not a duplicate file |
| `scdet` | Every `mafd` and `score`, not only `time` | Nothing. A matching cut list is a hint for review, never proof |
| `blackdetect`, `freezedetect` | Interval, its options, and `open` if it ran to the end | Lets a similarity check ignore black and frozen parts, which match by accident |
| `blurdetect` | Value, sampled frames, 8-bit flag, shot it belongs to | Nothing on its own |
| `blockdetect`, CAMBI | Pair result with both identities, options (`max_log_contrast`), libvmaf version | Loss **against a known source**. Alone they cannot prove earlier compression: uncompressed graphics scored 45 and a clean ramp 3.3 |
| `vidstabdetect` | Per-frame median motion in pixels, analysed width, count of matched blocks | Nothing |
| `lut3d`, `ocio` | Hash of the LUT or config and the option string | Keep a viewing look out of identity: it never changes the source hash |

No tool here identifies a file. #71 still rests on full-file hashes and recorded lineage. Near-duplicate matching was not measured.

## Acceptance criteria of #52

| Criterion | State |
| --- | --- |
| Version, licence, output, units, dependencies, resources, maintenance, fallback and verdict per capability | Met. Not run: QCTools, dense optical flow. eko/qc was not timed: a container's speed is not comparable. Audio checks were not studied |
| Sparse scan, high-risk sections and full pass compared, with one decode reused | Met on synthetic footage for misses, false alarms, time to a reloaded qualified preset, memory and disk I/O. **Operator review time is not measured** |
| Quality floor, validation sections, originals and approvals preserved; every missing result explained | Met. No product code changed |

## Not proven

- Anything about real camera footage: thresholds, false alarm rates, real grain, real log curves, compressed camera noise. That needs separately authorised footage.
- Operator review time.
- The graph on Linux or macOS builds, and speed on other machines, with hardware decoding, or on long files.
- That adding dark and flat windows to the sampler helps on real footage.
- `ocio` colour accuracy for a real camera profile.
- eko/qc's claim that `siti` costs about 40 times a decode. Here it was roughly 7 to 100 times, depending on size and codec.
- Prediction and stopping (the last row of #52's table): this note did not compare eko/qc's rate-quality model with the measured search.
