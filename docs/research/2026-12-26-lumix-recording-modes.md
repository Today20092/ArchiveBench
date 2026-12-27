# Lumix recording modes ffprobe could be matched against

Sourcing half of [issue #73](https://github.com/Today20092/ArchiveBench/issues/73), checked **2026-12-26**. Covers DC-S5M2, DC-S5M2X and DC-GH7. The first recognition code is described in [recording modes](../recording-modes.md).

**Status:** from manufacturer documents and FFmpeg source reading. On 2026-12-27, original DC-S5M2X files were probed as well; see [what original files showed](#what-original-files-showed). Every other entry is still unchecked, and none may promote a preset.

**Rule:** values, not verdicts. Keep what the file reports, what it could be, and what the user says as three separate things. A camera name, a high bitrate or a flat picture is never proof of Log. Nothing here may qualify a preset.

## Sources

Page numbers are PDF page numbers. In the base chapters they equal the printed page. Firmware chapters print `F-` numbers, given in brackets.

| Key | Title | Document number | Revision or date | Firmware chapters included |
| --- | --- | --- | --- | --- |
| S2 | [Operating Instructions / Owner's Manual \<Complete Guide\>, DC-S5M2](https://eww.pavc.panasonic.co.jp/dscoi/DC-S5M2/pdf/DC-S5M2_DVQP2839_full_eng.pdf) | DVQP2839ZK (F1222AJ9036) | No printed date; PDF modified 2026-02-17 | Up to Ver. 3.7 |
| SX | [Same title, DC-S5M2X](https://eww.pavc.panasonic.co.jp/dscoi/DC-S5M2X/pdf/DC-S5M2X_DVQP2992_full_eng.pdf) | DVQP2992ZH (F0423NT7036) | No printed date; PDF modified 2026-02-17 | Up to Ver. 2.7 |
| G7 | [Same title, DC-GH7](https://eww.pavc.panasonic.co.jp/dscoi/DC-GH7/pdf/DC-GH7_DVQP3109_full_eng.pdf) | DVQP3109ZE (F0624KN4046) | No printed date; PDF modified 2026-03-24 | Up to Ver. 1.7 |
| VL | [V-Log/V-Gamut Reference Manual](https://content.connect.panasonic.com/jp-ja/fai/file/73781) | none printed | Rev.1.0, 2014-11-28 | not applicable |

SHA-256 of the files read, to notice a silent replacement at the same URL:

| Key | SHA-256 |
| --- | --- |
| S2 | `b95b3c624b354aa88dee245c81a9bb0dd96f58f6b5f9188d64ad66c15b15a089` |
| SX | `e67b636c80295fc1da638312a1889b21116c26ed03de1dee9924153ad054856c` |
| G7 | `02aca9d3318e6c45a76b5db58025524551ee1737ce95a4d4a7f0abd9f71e0e70` |
| VL | `d8a1837725abcca5da348b2dc6f212446db6a598cb61b093891af7ecbc0c8dcc` |

The base recording tables state no firmware range. Do not read "no range stated" as "all firmware".

### Firmware changes that matter

| Change | S5M2 | S5M2X | GH7 |
| --- | --- | --- | --- |
| `MP4(Lite)` format added | Ver. 3.2, p. 923–925 (F-119–121) | Ver. 2.2, p. 973–975 (F-96–98) | Ver. 1.3, p. 985–987 |
| Proxy recording | Added Ver. 3.0, p. 843 (F-39) | Added Ver. 2.0, p. 892 (F-15) | In base text, p. 164 |
| 17:9 proxy sizes | Ver. 3.4, p. 970 (F-166) | Ver. 2.4, p. 1027 (F-150) | Ver. 1.5, p. 1020 (F-43) |
| Paid upgrade key | DMW-SFU2 adds HDMI RAW output (Ver. 2.0 chapter, p. 811–812) | HDMI RAW in base text, p. 475 | DMW-SFU3A adds ARRI LogC3, a second Log curve, p. 483 |

## Mode table

Transcribed from the tables. "Rate" shows the printed value, then the rational used for matching. The rational is this project's convention, not manual text: 23.98p = 24000/1001, 29.97p = 30000/1001, 59.94p = 60000/1001.

Bit depth, chroma and GOP come from the legend above each format's table (MP4: S2 p. 135, SX p. 137, G7 p. 144; MOV: S2 p. 136, SX p. 138, G7 p. 145). "All-I" is printed "ALL-Intra"; "Long" is printed "Long GOP". All three manuals say recording uses VBR (S2 p. 140, SX p. 145, G7 p. 155), so every bitrate is nominal.

`yes¹`: the Log Recording section says setting Photo Style to V-Log enables Log recording and prints no per-quality restriction (S2 p. 428, SX p. 438, G7 p. 483). "Selectable" says nothing about whether a given file used it.

| ID | Pages (model p.) | Name as printed | Container | Codec | Width x height | Rate | System | Bits | Chroma | Mbps | GOP | V-Log |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A1 | S2 135, SX 137, G7 144 | `4K/10bit/72M/30p` | MP4 | HEVC | 3840x2160 | 29.97p, 30000/1001 | 59.94 Hz | 10 | 4:2:0 | 72 | Long | yes¹ |
| A2 | S2 135, SX 137, G7 144 | `4K/8bit/100M/30p` | MP4 | AVC | 3840x2160 | 29.97p, 30000/1001 | 59.94 Hz | 8 | 4:2:0 | 100 | Long | yes¹ |
| A3 | S2 135, SX 137, G7 144 | `4K/10bit/72M/24p` | MP4 | HEVC | 3840x2160 | 23.98p, 24000/1001 | 59.94 Hz | 10 | 4:2:0 | 72 | Long | yes¹ |
| A4 | S2 135, SX 137, G7 144 | `4K/8bit/100M/24p` | MP4 | AVC | 3840x2160 | 23.98p, 24000/1001 | 59.94 Hz | 8 | 4:2:0 | 100 | Long | yes¹ |
| A5 | S2 135, SX 137, G7 144 | `FHD/8bit/24M/24p` | MP4 | AVC | 1920x1080 | 23.98p, 24000/1001 | 59.94 Hz | 8 | 4:2:0 | 24 | Long | yes¹ |
| B1 | S2 137, SX 139, G7 146 | `4K/60p/422/10-L` | MOV | AVC | 3840x2160 | 59.94p, 60000/1001 | 59.94 Hz | 10 | 4:2:2 | 200 | Long | yes¹ |
| B2 | S2 137, SX 139, G7 146 | `4K/30p/422/10-L` | MOV | AVC | 3840x2160 | 29.97p, 30000/1001 | 59.94 Hz | 10 | 4:2:2 | 150 | Long | yes¹ |
| B3 | S2 137, SX 139, G7 146 | `4K/30p/420/10-L` | MOV | HEVC | 3840x2160 | 29.97p, 30000/1001 | 59.94 Hz | 10 | 4:2:0 | 150 | Long | yes¹ |
| B4 | SX 139, G7 146 | `4K/30p/422/10-I` | MOV | AVC | 3840x2160 | 29.97p, 30000/1001 | 59.94 Hz | 10 | 4:2:2 | 400 | All-I | yes¹ |
| B5 | G7 146 | `4K/30p/420/8-L` | MOV | AVC | 3840x2160 | 29.97p, 30000/1001 | 59.94 Hz | 8 | 4:2:0 | 100 | Long | yes¹ |
| B6 | S2 137, SX 139, G7 146 | `4K/24p/422/10-L` | MOV | AVC | 3840x2160 | 23.98p, 24000/1001 | 59.94 Hz | 10 | 4:2:2 | 150 | Long | yes¹ |
| B7 | S2 137, SX 139, G7 146 | `4K/24p/420/10-L` | MOV | HEVC | 3840x2160 | 23.98p, 24000/1001 | 59.94 Hz | 10 | 4:2:0 | 150 | Long | yes¹ |
| B8 | SX 139, G7 146 | `4K/24p/422/10-I` | MOV | AVC | 3840x2160 | 23.98p, 24000/1001 | 59.94 Hz | 10 | 4:2:2 | 400 | All-I | yes¹ |
| B9 | S2 137, SX 139, G7 146 | `C4K/24p/422/10-L` | MOV | AVC | 4096x2160 | 23.98p, 24000/1001 | 59.94 Hz | 10 | 4:2:2 | 150 | Long | yes¹ |
| B10 | SX 139, G7 146 | `4K/60p/422/10-I(H)` | MOV | AVC | 3840x2160 | 59.94p, 60000/1001 | 59.94 Hz | 10 | 4:2:2 | 800 | All-I | yes¹ |
| B11 | SX 139, G7 146 | `4K/60p/422/10-I(L)` | MOV | AVC | 3840x2160 | 59.94p, 60000/1001 | 59.94 Hz | 10 | 4:2:2 | 600 | All-I | yes¹ |
| B12 | S2 137, SX 140, G7 147 | `FHD/30p/420/10-L` | MOV | HEVC | 1920x1080 | 29.97p, 30000/1001 | 59.94 Hz | 10 | 4:2:0 | 100 | Long | yes¹ |
| B13 | G7 147 | `FHD/30p/420/8-L` | MOV | AVC | 1920x1080 | 29.97p, 30000/1001 | 59.94 Hz | 8 | 4:2:0 | 25 | Long | yes¹ |
| B14 | S2 136, SX 138 | `6K/24p/420/10-L` | MOV | HEVC | 5952x3968 | 23.98p, 24000/1001 | 59.94 Hz | 10 | 4:2:0 | 200 | Long | yes¹ |
| B15 | S2 136, SX 138 | `6K/24p/420/10-L` (same name as B14) | MOV | HEVC | 5952x3136 | 23.98p, 24000/1001 | 59.94 Hz | 10 | 4:2:0 | 200 | Long | yes¹ |
| B16 | S2 136, SX 138 | `3.3K/24p/420/10-L` | MOV | HEVC | 3328x2496 | 23.98p, 24000/1001 | 59.94 Hz | 10 | 4:2:0 | 150 | Long | yes¹ |
| B17 | G7 145 | `5.7K/24p/420/10-L` | MOV | HEVC | 5728x3024 | 23.98p, 24000/1001 | 59.94 Hz | 10 | 4:2:0 | 200 | Long | yes¹ |
| B18 | SX 139 | `C4K/30p/422/10-L` | MOV | AVC | 4096x2160 | 29.97p, 30000/1001 | 59.94 Hz | 10 | 4:2:2 | 150 | Long | yes¹ |
| B19 | SX 140 | `FHD/30p/422/10-L` | MOV | AVC | 1920x1080 | 29.97p, 30000/1001 | 59.94 Hz | 10 | 4:2:2 | 100 | Long | yes¹ |
| B20 | SX 140 | `FHD/30p/422/10-I` | MOV | AVC | 1920x1080 | 29.97p, 30000/1001 | 59.94 Hz | 10 | 4:2:2 | 200 | All-I | yes¹ |
| C1 | S2 139, SX 142, G7 150 | `4K/24p/420/10-L` | MOV | HEVC | 3840x2160 | 24.00p, 24/1 | 24.00 Hz | 10 | 4:2:0 | 150 | Long | yes¹ |
| C2 | S2 139, SX 142, G7 150 | `4K/24p/422/10-L` | MOV | AVC | 3840x2160 | 24.00p, 24/1 | 24.00 Hz | 10 | 4:2:2 | 150 | Long | yes¹ |
| C3 | S2 138, SX 141, G7 148 | `4K/25p/422/10-L` | MOV | AVC | 3840x2160 | 25.00p, 25/1 | 50.00 Hz | 10 | 4:2:2 | 150 | Long | yes¹ |
| D1 | SX 143, G7 152 | `C4K/24p/422 HQ` | MOV² | Apple ProRes 422 HQ | 4096x2160 | 23.98p, 24000/1001 | 59.94 Hz | not stated | not stated | 778 | not stated | yes¹ |
| D2 | SX 143, G7 152 | `C4K/24p/422` | MOV² | Apple ProRes 422 | 4096x2160 | 23.98p, 24000/1001 | 59.94 Hz | not stated | not stated | 519 | not stated | yes¹ |
| D3 | G7 152 | `C4K/24p/RAW` | MOV² | Apple ProRes RAW | 4096x2160 | 23.98p, 24000/1001 | 59.94 Hz | not stated | not stated | 1.1 Gbps | not stated | yes¹ |
| E1 | S2 925, SX 975 | `3.8K/10bit/50M/30p` | MP4(Lite) | HEVC | 3840x2560 | 29.97p, 30000/1001 | 59.94 Hz | 10 | 4:2:0 | 50 | Long | not stated |
| E2 | G7 987 | `3.8K/10bit/50M/30p` | MP4(Lite) | HEVC | 3840x2880 | 29.97p, 30000/1001 | 59.94 Hz | 10 | 4:2:0 | 50 | Long | not stated |
| P1 | S2 846, SX 895, G7 164 (17:9 pages above) | Proxy `[H]`, 30p, 16:9 | not stated | HEVC | 1920x1080 | 30p as printed; "same as the original" | not stated | 10 | 4:2:0 | 12 | not stated | not stated |
| R1 | S2 816 (key needed), SX 477 | HDMI `5.9K/24p/16:9`, to an external recorder | recorder's choice | RAW signal, recorder encodes | 5888x3312 | 23.98p, 24000/1001 | 59.94 Hz | 12 | not stated | not stated | not stated | fixed to V-Log (S2 819, SX 480) |

² The MOV container for ProRes is from the specification pages (SX p. 857, G7 p. 958), not the recording table. MP4(Lite) "V-Log: not stated" means its chapter does not say; the general Log text predates the format.

Audio, useful for telling containers and proxies apart while the original audio is still there: MP4 is AAC 48 kHz/16 bit; MOV is LPCM 24 bit (S2 p. 784, SX p. 857, G7 p. 958; G7 also offers 32-bit float with an XLR adaptor). Proxy audio is LPCM 48 kHz/16 bit (pages in P1).

**Left out:** the MP4, MOV, ProRes and MP4(Lite) tables hold 465 model-and-quality entries (S5M2 93, S5M2X 177, GH7 195; a mode on three models counts three times). Rows A1–E2 cover 73; **392 are left out**. Rows B18–B20 were added from original files and looked up only in SX, so S5M2 and GH7 may print them too. These include most C4K, 3.3K, 5.7K, 5.8K, 4.4K and FHD modes, all interlaced modes (ArchiveBench rejects interlaced), high frame rates, and most 50 Hz and 24 Hz entries. Proxy and HDMI RAW are represented by one row each. S&Q, variable frame rate, HLG, live crop and anamorphic use are not listed as separate modes.

## What ffprobe can and cannot show

ArchiveBench's [`core.probe()`](../../archivebench/core.py) reads streams, format and chapters. `inspect_source()` uses `color_transfer`, `side_data_list`, `field_order`, `avg_frame_rate`, `r_frame_rate` and frame timestamps. It does not read picture types today.

| Manual fact | ffprobe field | Limit |
| --- | --- | --- |
| Width x height | `width`, `height` | Two printed names can share a size across models, and one name can have two sizes (B14, B15). Apply the existing rotation and crop handling first |
| Frame rate | `avg_frame_rate`, `r_frame_rate` | Compare as fractions. 24000/1001 and 24/1 are different modes. Never round |
| System frequency | none | Only implied by the rate in these tables |
| Codec | `codec_name`: `h264`, `hevc`, `prores`, `prores_raw` | `prores_raw` needs FFmpeg 8.0 or newer |
| ProRes HQ or not | `profile`, `codec_tag_string` ([profile names](https://github.com/FFmpeg/FFmpeg/blob/n8.1/libavcodec/profiles.c)) | |
| Bit depth and chroma | `pix_fmt`: expected `yuv420p`, `yuv420p10le`, `yuv422p10le` | `yuvj420p` is 8-bit 4:2:0 full range. The mapping from Panasonic files is unverified |
| H.264/HEVC profile | `profile` | Which profile or intra flag Panasonic writes is unverified. Do not rely on a profile name for ALL-Intra |
| MP4 or MOV | `format_name` is `mov,mp4,m4a,3gp,3g2,mj2` for both ([source](https://github.com/FFmpeg/FFmpeg/blob/n8.1/libavformat/mov.c)). Check `format.tags.major_brand` and the original audio codec for clues | Brand values are unverified. A remux can change the brand while keeping the audio stream intact |
| Stated bitrate | `bit_rate` | Measured average of a VBR recording, not the menu setting. It can differ either way, is affected by scene content and remuxing, and may be absent. It is weak evidence for ranking, never for proof or conflict on its own |
| GOP | per-frame `pict_type`, `key_frame` (`-show_frames`), or packet `flags` (`-show_packets`) | See below |
| Audio | `codec_name`, `sample_rate`, `channels` | Often stripped or converted in copies |
| Photo Style, Log | usually nothing | See below |

**GOP.** Judge it from frames or packets over a window of several seconds, never from bitrate. Any P or B picture means not ALL-Intra. All-I and all-keyframe over the window is consistent with ALL-Intra. An I picture is not necessarily a keyframe, and `has_b_frames` is not a GOP test.

**Same facts, different meaning.** The manual says S&Q records at a different frame rate to the file's recording frame rate, so slow motion can have the same video facts as a normal take (S2 p. 410, SX p. 419). The manual also says audio cannot be recorded in that mode (SX p. 426); whether the file has no audio stream or a silent one is unverified.

### V-Log and V-Gamut signalling

- VL defines the curve (p. 4) and gamut. The camera manuals say the camera curve follows Rev.1.0 (S2 p. 430, SX p. 440). Neither the VL pages read nor the manuals' Log sections say what tag, if any, is written to the file.
- The standard code points FFmpeg follows (H.273) have none for V-Log or V-Gamut. FFmpeg 8.1 added private values printed as `color_transfer=vlog` and `color_primaries=vgamut` ([`pixfmt.h`](https://github.com/FFmpeg/FFmpeg/blob/n8.1/libavutil/pixfmt.h)); 8.0 does not have them.
- The only Panasonic path to those values found in FFmpeg is **internal ProRes RAW**: its [parser](https://github.com/FFmpeg/FFmpeg/blob/n8.1/libavcodec/prores_raw_parser.c) sets `vlog`/`vgamut` when the vendor header is `peac`, and `linear` transfer with unspecified primaries when it is `atm0` (an Atomos recorder). In this scope only the GH7 records ProRes RAW internally. Unverified against a file.
- For H.264, HEVC and ProRes 422, what Lumix writes for a V-Log take is **unverified**. A `bt709` or missing transfer tag is not evidence against V-Log, and is not evidence for it.
- A look can be baked over a V-Log base: `REAL TIME LUT` applies a LUT to the V-Log Photo Style when recording (SX p. 312), and with `Vlog_709` the file is video range (SX p. 933, F-56). "Base style was V-Log" does not mean "the pixels are V-Log".
- `V-Log View Assist` can also put a LUT on the HDMI output (SX p. 442), so an external recording may carry a baked look.
- On the GH7, `ARRI LogC3` is a second Log curve (p. 483). Flat footage from a GH7 is not necessarily V-Log.
- FFmpeg also maps some MXF colour labels to these values; MXF is outside this scope.

Store observed tags, a user-stated profile and a preview LUT as separate fields.

## Constructed test cases

**Constructed by hand from the table above, not captured from real files.** Field values such as `pix_fmt`, audio codecs, bitrates and tags are assumptions. "User states" is input from the person, not from ffprobe.

A catalog entry is one model and mode. Results: **match** (one entry fits), **ambiguous** (two or more fit), **conflict** (an observation or a user statement contradicts the only candidate), **unknown** (no entry fits, or the camera is outside the catalog). Log profile is reported separately from the mode.

All cases are progressive. `gop` summarises frame evidence.

| # | ffprobe-shaped facts | User states | Expected |
| --- | --- | --- | --- |
| 1 | `h264`, 3840x2160, `30000/1001`, `yuv422p10le`, `bit_rate` 230000000, no frame evidence | S5M2X | Mode **ambiguous**: B2, B4. Adding `gop` with P/B pictures gives match B2; all I gives match B4 |
| 2 | `hevc`, 3840x2160, `24/1`, `yuv420p10le`, `gop` Long | S5M2 | **Match** C1. Not A3 or B7, which are `24000/1001` |
| 3 | `h264`, 3840x2160, `60000/1001`, `yuv422p10le`, `gop` all I, `bit_rate` 690000000 | S5M2X | **Ambiguous**: B10, B11. Do not pick the nearer bitrate |
| 4 | `h264`, 3840x2160, `30000/1001`, `yuv422p10le`, `gop` Long, no `color_transfer` | S5M2 | Mode **match** B2. Profile **unknown**; missing tag is not Rec.709 and not V-Log |
| 5a | Case 4 with `color_transfer` `bt709`; take shot in V-Log | S5M2 | Match B2, profile **unknown** (user may set V-Log, stored as user input) |
| 5b | Identical facts; a LUT was baked in while recording | S5M2 | Same result as 5a. The two cannot be separated from these facts |
| 6 | `hevc`, 3840x2560, `30000/1001`, `yuv420p10le` | S5M2, firmware 3.1 | **Conflict**: E1 was added in 3.2. Firmware 3.2 gives match E1; no firmware stated gives match E1 with firmware unchecked |
| 7 | `prores_raw`, 5888x3312, `24000/1001`, `color_transfer` `linear` | "S5M2X, card recording" | **Conflict** with "card recording": no internal entry. Record as external-recorder candidate (R1 signal size), not a camera mode |
| 8 | Same facts as case 4 | "Other make, model X" | **Unknown**. Never borrow a Lumix entry because the numbers agree |
| 9 | `h264`, 3840x2160, `30000/1001`, `yuv420p`, `gop` Long | GH7 | **Ambiguous**: A2, B5. With `pcm_s24le` audio, match B5; with `aac`, match A2 (both depend on untouched audio) |
| 10 | `hevc`, 1920x1080, `30000/1001`, `yuv420p10le`, `bit_rate` 14000000, no audio | S5M2X | **Ambiguous**: P1 proxy, B12 original. With `pcm_s16le` audio, proxy is the only fit |

## Pairs ffprobe facts alone cannot separate

- **Bodies.** A1–A5, B1–B3, B6, B7, B9, B12 and C1–C3 are printed identically for two or three models. E1 is identical on S5M2 and S5M2X; B4, B8, B10, B11, D1 and D2 on S5M2X and GH7; B14–B16 on S5M2 and S5M2X.
- **B10 and B11** (800 and 600 Mbps ALL-Intra), and every other `(H)`/`(L)` pair: only VBR bitrate differs.
- **B12 and P1** (FHD original and `[H]` proxy). Without the original audio, their nominal bitrates alone cannot identify the file. The proxy's container and GOP still need verification.
- **A2 and B5** (GH7 MP4 and MOV 8-bit). Both specify 100 Mbps. If the original audio and container brand are lost, the listed video fields cannot distinguish them.
- **V-Log, any other Photo Style, and a baked LUT** in H.264, HEVC and ProRes 422, unless a real file shows a tag.
- **S&Q and normal takes** at the same Rec Quality, apart from a possible audio difference.
- **External and internal ProRes 422** with the same size and rate: not checked whether any tag differs.

## What original files showed

On 2026-12-27, original DC-S5M2X files were probed with their owner's permission. Only facts about the format are kept here. All were MOV, H.264 and V-Log. Their firmware is unknown: the files do not record it.

| Checked | Seen in the files |
| --- | --- |
| Modes | B1, B2, B4, B18, B19 and B20. Each file fits exactly one entry, with the nominal bitrate from the camera's note |
| Streams | `yuv422p10le`, progressive, `major_brand` `qt`, `compatible_brands` with `pana`, four mono `pcm_s24be` tracks and a `tmcd` track |
| Profile name | `High 4:2:2` for Long GOP, `High 4:2:2 Intra` for ALL-Intra |
| Frame types, first 3 seconds of one file per mode | Long GOP: an I picture every 15 frames. B1, B2 and B18 had no B pictures, B19 had them. ALL-Intra: every frame is an I keyframe |
| Colour tags for V-Log | `color_range` `pc`, and `bt709` for matrix, primaries **and transfer**. The tags alone would mislead |
| Camera note | The format tag `com.panasonic.Semi-Pro.metadata.xml` states maker, model, codec with nominal bitrate, `CaptureGamma` `V-Log` and `CaptureGamut` `V-Gamut` |

The note can also hold a clip ID, dates and other private details, so ArchiveBench reads only the fields in this table. No file with another Photo Style or a baked look was found, so what the note says for those is still unknown.

## Unverified, and what a real file must confirm

Before any entry is promoted, probe an original file from that model, mode and stated firmware and confirm:

1. `codec_name`, `profile`, `pix_fmt`, size, both frame rates and `field_order`.
2. Frame types over several seconds for a Long GOP and an ALL-Intra mode, including whether every ALL-Intra frame is a keyframe.
3. `major_brand`, handler and maker tags, audio layout. Whether any tag names the model, firmware or Photo Style; do not depend on one that has not been seen.
4. Colour tags and range for V-Log, a normal style and a baked LUT of the same flat scene, per codec.
5. GH7 ProRes RAW reports `vlog`/`vgamut` with FFmpeg 8.1; an Atomos ProRes RAW file reports `linear`.
6. How far `bit_rate` falls below nominal on a static scene.
7. S&Q stream layout, and proxy container.

Also unverified:

- The firmware version each base table applies from, and current regional or newer manual revisions.
- Whether the Japanese or other-region manuals differ.
- MP4(Lite) V-Log availability, and proxy GOP.
- DC-GH6 was not read.
- Table rows were extracted from the PDFs' text layer. Page images were viewed only for SX p. 138, 139, 143, 438 and 933 and G7 p. 146, so footnote icons and availability marks elsewhere were not checked.
