# RTX 3070 Ti HEVC tuning research

Research date: 2026-10-17. Documentation and experiment design only; this note does not implement hardware selection, change presets, or establish visual acceptance.

## Hardware and the important format boundary

The local inventory supplied for this investigation identifies a GeForce RTX 3070 Ti, PCI device `0x248210DE`, 8 GiB VRAM, driver 610.62. Preserve the actual inventory output in local experiment evidence; these observations are not a portable capability database.

NVIDIA's desktop RTX 3070 Ti row identifies **Ampere, seventh-generation NVENC, one encoder engine**. It supports HEVC 4:2:0, HEVC 4:4:4, 10-bit HEVC, and HEVC B-frames. It does **not** support HEVC 4:2:2 or AV1 encoding. The decoder table separately lists AV1 decoding: decode support must never imply encode support. [NVIDIA encode/decode support matrix](https://developer.nvidia.com/video-encode-decode-support-matrix)

For the current camera material, the fast candidate is therefore **source 4:2:2 → output 4:2:0: chroma reduced; 10 → 10 bits: preserved; 4096×2160 → 4096×2160: preserved**. Supporting 4:4:4 does not imply supporting 4:2:2; converting 4:2:2 to 4:4:4 does not recover additional captured color detail. Keeping the source's 4:2:2 layout needs a different supported encoder path. No silent format substitution is acceptable.

## Multipass and clip length

Input decoding needs its own capability check: NVIDIA's RTX 3070 Ti NVDEC row does
not support H.264 4:2:2 10-bit decoding. A supported HEVC output encoder therefore
does not imply that the current camera input can use hardware decoding. The current
benchmark command uses the software input decoder; measured encode time covers the
decode/conversion/encode/mux pipeline, not isolated NVENC engine throughput.
[NVIDIA decode matrix](https://developer.nvidia.com/video-encode-decode-support-matrix)

NVENC multipass operates **per frame**, not by scanning the entire file and then encoding it again. Its first pass estimates frame complexity; the second distributes bits within that frame. Quarter-resolution analysis can capture larger motion; full-resolution analysis provides more detailed statistics. NVIDIA highlights target-bitrate accuracy, especially CBR, and warns of lower performance. [NVENC API guide, multipass frame encoding](https://docs.nvidia.com/video-technologies/video-codec-sdk/13.0/nvenc-video-encoder-api-prog-guide/index.html#multi-pass-frame-encoding)

Consequently, a longer file is not inherently a better match for multipass. A longer **representative section** is nevertheless useful for this experiment: it contains more motion and complexity changes, more GOPs, and reduces startup/drain overhead as a fraction of elapsed encoding time. That is an experimental-design inference, not an NVIDIA promise of increased compression gain.

The existing preset uses quality-targeted VBR (`-rc vbr -cq 31 -b:v 0`), rather than a fixed average bitrate. FFmpeg's NVENC implementation clears average bitrate and VBV buffer size when CQ is active while retaining a supplied maximum rate. Thus, copying a bitrate-constrained streaming recipe does not establish an improvement to this preset. [FFmpeg NVENC implementation](https://github.com/FFmpeg/FFmpeg/blob/master/libavcodec/nvenc.c)

## Flags worth testing

The following option names, ranges, and defaults were checked against this machine's installed `ffmpeg -hide_banner -h encoder=hevc_nvenc` (FFmpeg 9.0.2). That help describes the build's interface, **not proof that this GPU accepts every advertised format or flag**. The current upstream definitions provide a cross-check, rather than a claim that upstream and this installed binary are identical. [FFmpeg HEVC NVENC options](https://github.com/FFmpeg/FFmpeg/blob/master/libavcodec/nvenc_hevc.c)

| Control | Available values / local default | Proposed use |
| --- | --- | --- |
| `-preset` | `p1`–`p7`; default `p4` | Start at current `p5`; test `p6` only after isolated controls. `p7` needs an additional demonstrated benefit to justify slowing Encode faster. |
| `-tune` | `hq`, `uhq`, `ll`, `ull`, `lossless`; default `hq` | Keep `hq` initially. Treat `uhq` as a separate combined quality mode. |
| `-rc`, `-cq` | VBR/CBR/const-QP; CQ 0–51, 0 auto | Keep VBR/CQ31/b0 fixed. Const-QP and bitrate targets change the experiment's objective. |
| `-multipass` | `disabled`, `qres`, `fullres`; default disabled | Compare modes first. Longer follow-up should prioritize baseline versus the best short-run candidate. |
| `-rc-lookahead` | Frame count; default 0 | Compare 0, 16, 32 separately on the selected multipass mode. |
| `-lookahead_level` | 0–3 or auto15; default -1 | Separate from lookahead depth; capability-gated. Leave untouched initially. |
| `-spatial-aq`, `-temporal-aq` | Both default false | Separate visual experiments; do not enable both together in this plan. |
| `-aq-strength` | 1–15; default 8 | Applies to spatial AQ; keep 8 for the first spatial-AQ comparison. |
| `-bf`, `-b_ref_mode` | B-frame count; reference mode disabled/each/middle, reference default -1 | Record effective baseline structure. Test B-frames/reference policy separately if worthwhile. |
| `-g`, `-no-scenecut`, `-b_adapt` | GOP length; scenecut suppression false; B-adapt true | Keep initial baseline policy; record actual keyframe spacing. Changing GOP can affect seeking and editing as well as size. |
| `-tf_level` | 0 or 4; default -1 | Defer: temporal filtering changes noise/detail and requires a separate visual decision. |

NVIDIA's current FFmpeg guide places HEVC UHQ on Turing and newer architectures, so Ampere is eligible in principle. UHQ automatically introduces lookahead and temporal filtering and increases memory demand. Temporal filtering requires at least four B-frames. The guide recommends spatial **or** temporal AQ and warns that spatial AQ can reduce objective scores while improving perceived quality. These modes need actual initialization and visual tests, not automatic promotion based on the GPU name or VMAF alone. [NVIDIA FFmpeg guide, tuning, filtering, and archiving](https://docs.nvidia.com/video-technologies/video-codec-sdk/13.1/ffmpeg-with-nvidia-gpu/)

Lookahead depth is a bounded future-frame window, up to 32 in the cited API guide; this differs from the newer lookahead-analysis level. [NVENC API guide, lookahead](https://docs.nvidia.com/video-technologies/video-codec-sdk/13.0/nvenc-video-encoder-api-prog-guide/index.html#look-ahead)

FFmpeg can inherit lookahead from the driver's preset configuration, including p6/p7, and can clip requested depth when surfaces/delay are insufficient. Its code checks hardware support for bit depth, lookahead, temporal AQ, B-frame reference modes, temporal filtering, and lookahead level. Capture verbose initialization messages and effective stream structure; a literal CLI value alone is insufficient evidence that every internal setting stayed fixed. [FFmpeg capability and encoder initialization code](https://github.com/FFmpeg/FFmpeg/blob/master/libavcodec/nvenc.c)

## Proposed bounded test sequence

These are proposed tests, not measurements or a new time allowance. Use the shared ArchiveBench runner and a new identity-bound run for each configuration change. Preserve originals and the current preset.

The parent investigation reports these completed, matched four-section results (four 5-second sections, one encode per setting), holding CQ31/p5/hq/VBR/b0 and requested lookahead0 fixed. These are preliminary short-sample measurements, not a long-section conclusion:

| Multipass | Video MiB | Encode elapsed seconds | Mean VMAF | Worst section VMAF fifth percentile |
| --- | ---: | ---: | ---: | ---: |
| Disabled | 28.2167 | 16.157 | 92.480446 | 89.442795 |
| qres | 27.6778 | 16.470 | 92.451701 | 89.430624 |
| fullres | 27.6413 | 17.375 | 92.447429 | 89.321008 |

Fullres saves approximately 0.13% against qres while taking approximately 5.5% longer in these measurements, with slightly lower measured quality. This supports prioritizing qres against baseline in the longer follow-up; it does not yet justify changing the preset. The parent also inspected one baseline output and found I1/B111/P38 across 150 frames, so the baseline already uses B-frames. Do not assume that unspecified `-bf` means zero B-frames. Canonical local run results remain the measurement authority; this table is a compact transcription for research planning.

1. Select one contiguous **30-second** section with meaningful motion/texture changes. Decode exactly the same frames for all candidates. Keep CQ31, p5, hq, VBR/b0, 10-bit output, full dimensions/frame rate, conversion, and GOP/B-frame policy fixed. Compare baseline multipass disabled with the short-run winner, initially qres. If qres/fullres were effectively tied on short samples, do not spend the first longer test repeating the slower mode without a reason.
2. On the selected mode, compare lookahead 16 and 32 against its existing depth-0 result. Record actual initialized depth and any clipping. Run no unrelated GPU encode concurrently.
3. Advance only a useful candidate to a fresh **60-second** section and compare it with a fresh baseline. If the second source is too short, use an independent interval from the longer source and state that this does not add a new camera/content family. Repeat baseline/finalist encodes at least twice in alternating order when judging a small timing difference.
4. Only if there is remaining authorized time and a useful open question, test p6, then one AQ mode or UHQ in separate stages. Each is a new combined configuration, not evidence attributable to multipass alone. Avoid the Cartesian product of all controls.

For every stage report bytes, duration/frames, mean and low-percentile quality, worst-section behavior, measured encode elapsed time, and successful/failed/unfinished attempts. Compare quality at similar size, or size at similar quality: a smaller file with lower quality at the same CQ is not automatically more efficient. Use a small CQ adjustment around the finalist only if the first result leaves that tradeoff unresolved.

Keep scoring/reference preparation and report/review generation time separate from encoding. Full CLI encode time can include source decode, conversion, transfers, and muxing; label it accordingly rather than claiming isolated NVENC throughput. Compare video-only size with video-only size; complete archive predictions must add retained audio and other streams. Prepare native stills and motion playback for the finalist, then require human visual/editor acceptance before treating the preset as accepted.

## Proposed hardware discovery behavior

This is a product-design recommendation, **not implemented hardware auto-selection**:

1. Inventory adapters, PCI identity, driver, and VRAM; use `nvidia-smi` where available and a Windows adapter inventory fallback. A missing tool means unknown capabilities, not unsupported hardware. Tie each result to a selected device, not an ambiguous first GPU.
2. Combine the official matrix's expected codec/format coverage with runtime NVENC enumeration: codec GUIDs, profiles, input formats, and `NvEncGetEncodeCaps`; check the driver-supported API version. NVIDIA exposes these queries specifically to discover current-device support. [NVENC API guide, encoder capability queries](https://docs.nvidia.com/video-technologies/video-codec-sdk/13.0/nvenc-video-encoder-api-prog-guide/index.html)
3. Execute a small real probe for the exact codec, pixel layout, bit depth, dimensions, frame rate, and control combination through the installed toolchain. Decode/probe the resulting bitstream and verify actual format. Do not let a global FFmpeg pixel-format list stand in for device support.
4. Represent expected support, runtime capability, successful probe, failed probe, and unknown as distinct evidence states. On failure, retain the reason and either exclude that combination or offer an explicitly labeled alternative. Never silently turn a preserved-4:2:2 request into reduced-4:2:0.
5. Save device identity, driver/API/build versions, exact flags, source/output format, probe timestamp/result, and diagnostics locally with the experiment. Invalidate cached probe evidence after relevant driver/toolchain/settings changes. Avoid collecting private media paths in a public support bundle.

No preset should be called optimal solely because it is supported. Hardware analysis narrows the feasible tests; matched measurements and human acceptance determine whether a supported configuration is useful.
