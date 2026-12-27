# Which analysis tools to reuse for footage observations

Research half of [issue #52](https://github.com/Today20092/ArchiveBench/issues/52), checked **2026-12-26** from official documentation, source and release pages. It feeds #70, #73, #74, #75 and #76.

**Status:** source reading only. No tool, command or clip below has been run. Nothing here is a finding about speed, memory or accuracy.

**Rule:** no tool score or inferred label may qualify a preset. Observations choose and describe sections; the quality floor, tuning and fresh validation sections, original files and approval rules are unchanged.

## Verdicts

Use the user's existing FFmpeg first. A missing tool or filter gives an explicit "not measured" result, never a zero.

| Capability | Tool | Verdict | Reason | Fallback |
| --- | --- | --- | --- | --- |
| Blur, focus | `blurdetect` | Reuse | Built in; per-frame `lavfi.blur`. 8-bit only; compare within one clip | Current sampler `detail` |
| Exposure | `signalstats` | Reuse | Luma min, 10th percentile, mean, 90th, max at native depth | Sampler `brightness` |
| Cuts | `scdet` | Reuse | Built in, per-frame score. PySceneDetect adds a second decode, OpenCV and NumPy | Sampler with no cut claim |
| Black, freeze | `blackdetect`, `freezedetect` | Small adapter | Close intervals still open at end of file; re-derive events from stored values | Mark unknown |
| Complexity | Packet bytes (PR #41), `signalstats` `YDIF`, `scdet` `mafd` | Small adapter | All come free with existing reads. `siti`: defer until timed | Packet bytes |
| Camera motion, shake | none | Documented gap | No built-in filter reports global motion as metadata. `vid.stab`, OpenCV and eko/qc deferred | Report "motion, cause unknown" |
| Flicker | `signalstats` `YAVG` series | Small adapter | Named gap: no filter reports periodic flicker. The adapter only reads the series | Mark unknown |
| Banding (added) | `libvmaf` CAMBI, full-reference | Reuse | Same library ArchiveBench already requires | Visual review |
| Added degradation | Existing VMAF, XPSNR, SSIM; `blockdetect` on both sides | Reuse | No new composite score | Existing scores |
| Viewing transform | `zscale` + `lut3d` | Reuse | Applies a known `.cube`. OpenColorIO has no Python 3.15 Windows wheel: defer | Show untransformed and say so |

No new dependency is recommended. Custom code is proposed only for the two adapters' gaps (open intervals, flicker series) and parsing.

## FFmpeg filters

The CI build is [gyan.dev 8.1.2 full](../../.github/actions/setup/action.yml). [gyan's builds](https://www.gyan.dev/ffmpeg/builds/) are GPLv3 and list `libvmaf`, `libvidstab` and `libzimg`. ArchiveBench only runs a user-installed FFmpeg, so using a filter adds no redistribution to this MIT project ([third-party notices](../../THIRD_PARTY_NOTICES.md)).

"First" is the release from the [Changelog](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/Changelog), or the first release tag holding the source file. Each filter name links to its 8.1.2 source, which gives formats and keys; [filter documentation](https://ffmpeg.org/ffmpeg-filters.html) gives options.

| Filter | First | 10-bit | Keys (`lavfi.` prefix) and units |
| --- | --- | --- | --- |
| [`blurdetect`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_blurdetect.c) | 5.1 | **No** | `blur`: mean edge width in pixels, higher is blurrier. No usable edges divides by zero (expect `nan`) |
| [`blockdetect`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_blockdetect.c) | 5.1 | **No** | `block`: relative blockiness, unbounded |
| [`signalstats`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_signalstats.c) | 2.3 | Yes, to 16 | `signalstats.YMIN/YLOW/YAVG/YHIGH/YMAX`, `UAVG`, `SATAVG`, `HUEAVG`, `YDIF`: code values at source depth (docs state 8-bit ranges). `BRNG` (with `stat=brng`): share of pixels, 0–1 |
| [`scdet`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_scdet.c) | 4.3 | Yes, to 12 | `scd.mafd`, `scd.score`: percent 0–100; score is `min(mafd, change in mafd)`; `scd.time` at or above threshold (default 10) |
| [`blackdetect`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_blackdetect.c) | 0.11 | Yes | `black_start`, `black_end`: seconds. No `black_end` frame key if black reaches the end |
| [`freezedetect`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_freezedetect.c) | 4.2 | Yes | `freezedetect.freeze_start/_duration/_end`: seconds. Noise floor 0–1 (default -60 dB), minimum 2 s. No end if frozen at end of file |
| [`siti`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_siti.c) | 5.1 | 4:2:0 and 4:2:2 only | `siti.si`, `siti.ti`. Superseded P.910 (11/21) method. From the source, 10-bit values are not rescaled, so expect about 4× the 8-bit numbers |
| [`cropdetect`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_cropdetect.c) | 0.8 | Yes | `cropdetect.x/y/w/h`: pixels |
| [`idet`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_idet.c) | unverified | Yes | `idet.single.*`, `idet.multiple.*`: class and cumulative counts |
| [`photosensitivity`](https://github.com/FFmpeg/FFmpeg/blob/n8.1.2/libavfilter/vf_photosensitivity.c) | 4.3 | **No**, RGB24 only | `photosensitivity.badness`: it edits video to reduce flashes. Not used |

**One decode.** All of these pass frames through and attach metadata, so they chain. [`metadata=mode=print:file=`](https://ffmpeg.org/ffmpeg-filters.html#metadata_002c-ametadata) writes every key with `pts_time`; [`ffprobe -f lavfi`](https://ffmpeg.org/ffprobe.html) can return the same keys as `frame_tags` in JSON. Because the blur and block filters accept 8-bit only, put them on a `split` branch with `format=yuv420p`; a single chain risks converting every signal to 8-bit.

## Other candidates

All checked 2026-12-26. "Declared dependency" means ArchiveBench would not ship it.

| Candidate, version (date) | Licence | Windows, size | Output and units | Dependencies, maintenance | Decision |
| --- | --- | --- | --- | --- | --- |
| [eko/qc](https://github.com/eko/qc) v1.5.0 (12-23) | MIT | **No Windows release asset** ([releases](https://github.com/eko/qc/releases)); macOS/Linux 5–7 MB. Source build on Windows unverified | JSON report: shots, SI/TI on 8-bit scale, black/freeze runs, camera-work class and shake | cgo, libvmaf, FFmpeg ([install](https://github.com/eko/qc/blob/v1.5.0/docs/install.md)). Active; 8 stars | Defer. [Analyses 8-bit luma only](https://github.com/eko/qc/blob/v1.5.0/docs/analysis.md). Optional comparison on a Linux host |
| [PySceneDetect](https://github.com/Breakthrough/PySceneDetect) v0.7.4 (12-05) | BSD-3 | MSI/ZIP about 180 MB; pip wheel needs `opencv-python` (45 MB) | Scene list, CSV/OTIO; timecodes | NumPy, OpenCV, Click. Active | Comparison for dissolves and fades only |
| [siti-tools](https://github.com/VQEG/siti-tools) 0.7.0 (12-15) | MIT | Pure Python wheel | JSON/CSV; SI/TI per P.910 07/22 and 10/23, HDR modes | SciPy, NumPy, [PyAV](https://pypi.org/project/av/) (bundles FFmpeg with x264/x265, [build](https://github.com/PyAV-Org/pyav-ffmpeg)). Active | Reference for checking `siti`, in the experiment only. Python 3.15 install unverified |
| [OpenCV](https://docs.opencv.org/4.x/d4/dee/tutorial_optical_flow.html) optical flow, 5.1.0 (11-06) | Apache-2.0; [wheels ship LGPL FFmpeg](https://github.com/opencv/opencv-python#licensing) | `abi3` wheel 45 MB plus NumPy | Arrays in pixels; we would write global motion and shake ourselves | Active | Defer until the shake gap is shown to matter |
| [vid.stab](https://github.com/georgmartius/vid.stab) v1.1.2 (07-29) | [GPL-2+](https://github.com/georgmartius/vid.stab/blob/v1.1.2/LICENSE); needs a GPL FFmpeg | In gyan builds | `vidstabdetect` writes a transform file of local motions in pixels, not frame metadata | Release and pushes in 2026 | Defer; measure as the cheapest shake option |
| [libvmaf](https://github.com/Netflix/vmaf) v3.2.1 (09-14), [CAMBI](https://github.com/Netflix/vmaf/blob/v3.2.1/resource/doc/cambi.md) | [BSD-2-Clause-Patent](https://github.com/Netflix/vmaf/blob/v3.2.1/LICENSE) | Inside FFmpeg; `vmaf.exe` 4 MB | JSON. CAMBI 0–24, about 5 starts to annoy; full-reference is `max(0, distorted - source)`. 8–16 bit | Already required. Active | Reuse. libvmaf version inside the CI build unverified |
| [OpenColorIO](https://github.com/AcademySoftwareFoundation/OpenColorIO) 2.6.0 (10-01) | BSD-3 | [Wheels stop at CPython 3.14](https://pypi.org/project/opencolorio/#files) | Transforms; can bake LUTs | C++ library. Active | Defer. A user can bake a `.cube` elsewhere for `lut3d` |
| [QCTools](https://mediaarea.net/QCTools) 1.4.1 | [GPL-3](https://github.com/MediaArea/qctools/blob/master/License.html) | [ZIP 38 MB](https://mediaarea.net/QCTools/Download/Windows), dated 2025-01; repository active 2026-12 | Graphs and XML reports built on FFmpeg filters | Qt, FFmpeg | Manual second opinion only. Headless `qcli` on Windows unverified |

## Windows measurement plan (not yet run)

PowerShell, FFmpeg 8.1.2 full build. Use a new folder under ignored `runs/`. No personal footage.

### 1. Analysis graph: one decode

Not yet run.

```powershell
@'
[0:v:0]split=2[hi][lo];
[hi]signalstats=stat=brng,scdet=threshold=10,blackdetect=d=0.1,freezedetect=n=-60dB:d=0.5,metadata=mode=print:file=hi.txt[a];
[lo]format=yuv420p,blurdetect=block_width=32:block_height=32:block_pct=80,blockdetect,metadata=mode=print:file=lo.txt[b]
'@ | Set-Content -Encoding ascii graph.txt

ffmpeg -hide_banner -nostdin -v info -i reel.mkv -an -sn -dn -/filter_complex graph.txt -map "[a]" -fps_mode passthrough -f null - -map "[b]" -fps_mode passthrough -f null - 2> run.log
```

Keep `run.log`: end-of-file black intervals appear only there. Relative file names avoid escaping a drive colon inside the graph.

Timed separately, so their cost is visible (not yet run):

```powershell
ffmpeg -nostdin -i reel.mkv -an -vf "siti=print_summary=1,metadata=mode=print:file=siti.txt" -f null -
ffmpeg -nostdin -i reel.mkv -an -vf "idet,cropdetect=round=2,metadata=mode=print:file=shape.txt" -f null -
ffmpeg -nostdin -i shake.mkv -an -vf "vidstabdetect=shakiness=8:result=shake.trf:fileformat=ascii" -f null -
```

Added banding and degradation on a matched pair, distorted input first (not yet run):

```powershell
ffmpeg -nostdin -i banded.mkv -i gradient.mkv -lavfi "[0:v]settb=AVTB,setpts=PTS-STARTPTS[d];[1:v]settb=AVTB,setpts=PTS-STARTPTS[r];[d][r]libvmaf=feature=name=cambi\\:full_ref=true:log_fmt=json:log_path=cambi.json" -f null -
```

### 2. Synthetic clips

Each is 10 s, 1280×720, 25 fps, FFV1. Not yet run.

```powershell
function Clip($name, $graph, $pix = 'yuv420p') {
  ffmpeg -y -v error -filter_complex "$graph,format=$pix[v]" -map "[v]" -fps_mode passthrough -c:v ffv1 -level 3 "$name.mkv"
}
# One textured still, looped; crop moves over it.
$B = "testsrc2=s=2560x1440:r=25,trim=end_frame=1,format=yuv420p,noise=alls=40:allf=u:all_seed=1,loop=loop=-1:size=1,setpts=N/25/TB,trim=duration=10"
$S = "$B,crop=1280:720:640:360"          # static
$M = "$B,crop=1280:720:x='t*40':y=360"   # slow steady motion
$font = "C\:/Windows/Fonts/consola.ttf"

Clip text    "$S,drawtext=fontfile='$font':text='ArchiveBench 0123456789 Il1O0':fontsize=18:fontcolor=white:box=1:boxcolor=black:x=40:y=40"
Clip haze    "$M,eq=contrast=0.35:brightness=0.12:enable='between(t,3,6)'"
Clip grain   "$S,noise=alls=20:allf=t+u:all_seed=7:enable='between(t,3,7)'"
Clip shake   "$B,crop=1280:720:x='640+between(t,3,7)*24*sin(2*PI*6*t)':y='360+between(t,3,7)*18*sin(2*PI*7.3*t)'"
Clip pan     "$B,crop=1280:720:x='clip((t-2)*160,0,960)':y=360"
Clip focus   "$M,gblur=sigma=1:enable='gte(t,2)*lt(t,3)+gte(t,7)*lt(t,8)',gblur=sigma=2:enable='gte(t,3)*lt(t,4)+gte(t,6)*lt(t,7)',gblur=sigma=4:enable='gte(t,4)*lt(t,6)'"
Clip cuts    "testsrc2=s=1280x720:r=25:d=2[a];smptebars=s=1280x720:r=25:d=2[b];rgbtestsrc=s=1280x720:r=25:d=2[c];color=c=0x808080:s=1280x720:r=25:d=2[d];$M,trim=duration=2[e];[a][b][c][d][e]concat=n=5:v=1:a=0"
Clip flashes "$M,drawbox=c=white:t=fill:enable='eq(n,75)+eq(n,150)+between(n,200,201)'"
Clip lowlight "$M,lutyuv=y='16+(val-16)*0.2':enable='lt(t,5)',lutyuv=y='16+(val-16)*0.05':enable='gte(t,5)'"
Clip blackfreeze "$M,loop=loop=25:size=1:start=150,setpts=N/25/TB,trim=duration=10,drawbox=c=black:t=fill:enable='between(n,50,74)'"
Clip repeats "testsrc2=s=1280x720:r=25/2:d=10,fps=25"
Clip gradient "color=s=1280x720:r=25:d=10,format=yuv420p10le,geq=lum='256+X*128/W':cb=512:cr=512" yuv420p10le
Clip sky     "color=s=1280x720:r=25:d=10,format=yuv420p10le,geq=lum='500+Y*120/H+N/25':cb=600:cr=440" yuv420p10le
Clip vfr     "$M,select='not(between(n,75,149)*mod(n,3))'"
Clip tenbit  "$M" yuv420p10le
ffmpeg -y -v error -i gradient.mkv -vf "lutyuv=y='floor(val/16)*16':enable='between(t,3,7)'" -c:v ffv1 -level 3 banded.mkv

# Known viewing transform: halve RGB.
@"
LUT_3D_SIZE 2
0 0 0
0.5 0 0
0 0.5 0
0.5 0.5 0
0 0 0.5
0.5 0 0.5
0 0.5 0.5
0.5 0.5 0.5
"@ | Set-Content -Encoding ascii half.cube
Clip patches "color=s=1280x720:r=25:d=10,format=yuv420p10le,geq=lum='if(lt(X,W/2),256,768)':cb=512:cr=512" yuv420p10le
ffmpeg -y -v error -i patches.mkv -vf "zscale=rangein=limited:matrixin=709:range=full:matrix=gbr,format=gbrp10le,lut3d=half.cube,zscale=rangein=full:range=limited:matrix=709,format=yuv420p10le" -c:v ffv1 -level 3 viewed.mkv
```

| Clip | Expected detection, seconds |
| --- | --- |
| `text` | Low `blur`; freeze 0–10. A static title must not count as a defect |
| `haze` | `YHIGH-YLOW` narrows 3–6; `blur` roughly unchanged; no cut (onset false alarms likely at 3 and 6) |
| `grain` | `YDIF` up 3–7; freeze 0–3 and 7–10 only |
| `shake` | `YDIF`/TI up 3–7; no cut; **no tool names it shake** (gap) |
| `pan` | Freeze 0–2 and 8–10; `YDIF` up 2–8; no cut |
| `focus` | `blur` steps up 2–6, down 6–8; no cut |
| `cuts` | `scd.time` at 2, 4, 6, 8 and nowhere else; freeze in the static parts is true |
| `flashes` | `YAVG` spikes at 3.0, 6.0, 8.00–8.08. Count any `scd.time` there as a false cut |
| `lowlight` | Low `YAVG`; no black 0–5. Black 5–10 is probably reported: record it as a false alarm |
| `blackfreeze` | Black 2–3; freeze 6–7 |
| `repeats` | `YDIF` 0 on every second frame; no 0.5 s freeze |
| `gradient` / `banded` | `cambi_full_reference` above 0 only 3–7; `cambi_source` near 0. Exact JSON names unverified |
| `sky` | `blur` undefined or unstable; low SI; no cut |
| `vfr` | `pts_time` gaps of 0.12 s in 3–6; no freeze or cut |
| `tenbit` | `signalstats` values on 0–1023; blur branch only is 8-bit |
| `patches` / `viewed` | `viewed` luma about 160 (left) and 416 (right), from 256 and 768; source untouched |

### 3. Compare three scans

Join the constant-rate clips into a reel, so sampling has something to miss. Ground truth is the table above plus each clip's offset (10 s each, in this order). Run `vfr` alone. Not yet run.

```powershell
$names = 'text','haze','grain','shake','pan','focus','cuts','flashes','lowlight','blackfreeze','repeats','gradient','sky','tenbit'
$in = $names | ForEach-Object { '-i'; "$_.mkv" }
$n = $names.Count
$graph = ((0..($n-1) | ForEach-Object { "[$($_):v]format=yuv420p10le,setsar=1[v$_];" }) -join '') + ((0..($n-1) | ForEach-Object { "[v$_]" }) -join '') + "concat=n=${n}:v=1:a=0[v]"
ffmpeg -y -v error @in -filter_complex $graph -map "[v]" -c:v ffv1 -level 3 reel.mkv
```

- **A, sparse:** the [PR #41](https://github.com/Today20092/ArchiveBench/pull/41) sampler at `d651e1b` (at most six 5 s windows per source, two 64×36 gray frames each). From that checkout: `uv run python -c "import json,pathlib; from archivebench.progressive import suggest_scenes as s; print(json.dumps(s([pathlib.Path('reel.mkv')], count=6)))"`. Also record the #51 baseline `8c31243`.
- **B, short high-risk sections:** run the graph with `-ss <start> -t 5` before `-i` on the six windows with the most packet bytes; add `<start>` to each `pts_time`.
- **C, fuller pass:** the graph once over the whole reel.

Measure each run three times with this wrapper (not yet run). The I/O counters include cached reads and are the last one-200 ms sample.

```powershell
function Measure-Run($argLine) {
  $sw = [Diagnostics.Stopwatch]::StartNew()
  $p = Start-Process ffmpeg -ArgumentList $argLine -PassThru -NoNewWindow -RedirectStandardError run.log
  $peak = 0; $io = $null
  while (-not $p.HasExited) {
    $p.Refresh(); if (-not $p.HasExited) { $peak = [Math]::Max($peak, $p.PeakWorkingSet64) }
    $s = Get-CimInstance Win32_Process -Filter "ProcessId=$($p.Id)"; if ($s) { $io = $s }
    Start-Sleep -Milliseconds 200
  }
  [pscustomobject]@{ seconds = $sw.Elapsed.TotalSeconds; peakBytes = $peak; readBytes = $io.ReadTransferCount; writeBytes = $io.WriteTransferCount }
}
Measure-Run '-hide_banner -nostdin -i reel.mkv -an -/filter_complex graph.txt -map [a] -f null - -map [b] -f null -'
```

Record per scan:

- labelled sections with no overlapping detection or chosen window (missed);
- detections outside any label (false alarms);
- wall time, peak working set, read and write bytes (the wrapper covers FFmpeg only; time A's Python run with `Measure-Command`);
- **wall time through a saved and reloaded qualified preset:** scan, then `archivebench bench` on the chosen sections with their fresh validation sections per the [agent workflow](../agent-workflow.md), export and reload; include failures and unmet targets;
- operator minutes to review the result.

Then repeat on: FFmpeg without one filter (check `ffmpeg -filters`), a release older than 5.1, a killed run leaving a partial `hi.txt`, and no hardware acceleration (the commands above use none). Real performance conclusions need separately authorised footage.

## What #70 should store per observation

- Asset identity, stream index, and `[start, end)` as source PTS plus timebase, never frame numbers (VFR).
- Raw key and value (`lavfi.blur`, `lavfi.signalstats.YAVG`), unit, or `null` with a reason: not run, filter missing, `nan`, partial.
- Analysed pixel format, bit depth, size and range, including the 8-bit conversion for blur and block.
- Tool version and binary hash from `core.toolchain()`, and the exact filter graph.
- Shape: per-frame series, interval (with `open` if it ran to the end), or pair comparison (both identities and any viewing transform, by hash).
- Coverage: windows examined and ranges not examined.
- Store values, not verdicts. Keep `scd.score`, `scd.mafd` and `YDIF`/`UDIF`/`VDIF` so thresholds can change without another decode.

## Unverified

- Every command, expected detection and time range above.
- `idet` first version; libvmaf version and CAMBI JSON key names in the CI build.
- `blurdetect` output on edgeless frames; `siti` 10-bit scale (both read from source).
- eko/qc Windows source build; its statement that FFmpeg `siti` costs about 40 times a decode.
- siti-tools on Python 3.15; headless QCTools on Windows.
