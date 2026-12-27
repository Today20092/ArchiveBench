# See what a finished project holds

[Back to the README](../README.md) · [Terminal workflow](terminal-workflow.md) · [Archive guide](archiving.md)

`archivebench contents` looks through a finished project folder. It shows what is there and what a smaller copy would really free. It writes nothing to the folder, saves no choice, starts no job and approves no deletion.

The [Web UI](web-ui.md#choose-what-becomes-smaller) shows the same preview: open a project folder and follow its Look and Choose steps. This page describes the command and the rules behind both.

```powershell
archivebench contents PROJECT
archivebench contents PROJECT --copy-gb 150 --destination E:/Archive
archivebench --json contents PROJECT --copy-gb 150 --files
```

The command runs ffprobe on each video it can open, so a large project takes a while.

## Groups are suggestions

Files are sorted into camera clips, finished exports, proxies, audio, subtitles, project files, LUTs and unknown. Add `--files` to list every file with its size, group and reason.

- A video gets a group when the file records its camera or editing program, or when two name or folder signs agree. One weak sign, or signs that disagree, puts it in **Review these yourself**.
- A file in a `Proxy` folder counts as a proxy only when ffprobe can read a clip with the same name outside it. Otherwise it may be your only copy.
- Files inside an earlier ArchiveBench run or archive folder are counted, but stay unknown.
- A group, or the lack of one, never means that a file is unused or unwanted.

## Storage choices

ArchiveBench does not guess the size of the copy. Give it with `--copy-gb` (1 GB is 1,000,000,000 bytes), or the results say `unknown`. The copy covers camera clips; use `--copy-of finished_exports` for finished films, or repeat the option for both. Camera raw formats such as BRAW and R3D stay untouched, because ArchiveBench cannot encode them.

For 500 GB of camera clips, a 10 GB film and a 150 GB copy:

| Choice | Space used at the end | Most space used on the way | Space freed |
| --- | --- | --- | --- |
| Keep everything and add the copy | 660 GB | 660 GB | 0 |
| Replace the originals later | 160 GB | 660 GB | 350 GB possible, 0 until cleanup |

The preview uses the default 10% minimum saving for the whole group. A 450 GB copy of 500 GB meets that limit exactly. A larger copy falls short. The [archive runner](archiving.md) checks each file against the job's minimum, so the actual saving can differ. If no file can be copied, `--copy-gb` changes nothing.

Replacing originals needs verified copies, [replacement acceptance](editor-acceptance.md) and a separate approval of the exact deletion list.

Free space is shown for the project's drive and the drive that holds `--destination`. That folder must exist. If the drive is offline, its free space is `unknown`. Sizes are file sizes, not disk allocation.

## Choose what changes

There are three options for each file:

| Option | Name in commands | Result |
| --- | --- | --- |
| Keep unchanged | `keep` | The file stays as it is |
| Smaller file, same size in pixels | `smaller` | Uses the preset from `--preset` |
| Smaller file, fewer pixels | `fewer-pixels` | Uses the preset from `--fewer-pixels`, or limits `--preset` to a size such as `1080p` |

Look at both kinds of smaller file first:

```powershell
archivebench contents PROJECT --preset PRESET.json --fewer-pixels 1080p
```

The output shows each option separately: which files would change, how many would lose pixels, the size, and why some files would stay unchanged. A size comes only from the preset's own measurements. If the preset has none, the size is `unknown`. A size such as `1080p` makes a new, unmeasured setting, so its size is always `unknown`. A preset you measured at fewer pixels can show one.

With a preset, ArchiveBench also checks the format and frame timing of each video. This adds a few minutes for 500 videos.

Then choose for the whole project, and add exceptions:

```powershell
archivebench contents PROJECT --preset PRESET.json --fewer-pixels 1080p `
    --prefer smaller --group finished_exports=keep --pick "Day 2/C0007.MP4=fewer-pixels"
```

- `--prefer` covers camera clips and finished exports. Without it, they stay unchanged.
- `--group` changes one group, and `--pick` changes one file. A file choice wins over a group choice.
- `--picks` reads many file choices from a saved [`selections` result](edit-selections.md#when-a-mark-changes-a-plan).
- Unknown files stay unchanged until you pick the file, or the `unknown` group.
- Each kind of smaller file needs its preset: `--preset` for `smaller`, `--fewer-pixels` for `fewer-pixels`.
- If a file name starts with a dash, write the option with `=`: `"--pick=-take.mov=smaller"`.
- Proxies, audio, captions, project files, LUTs and camera raw files always stay unchanged.

A chosen file still stays unchanged when the copy would break a rule. For example, a clip with timecode stays unchanged unless you add `--timecode preserve` or `--timecode drop`. The output gives the reason and the option that fixes it.

Each option also lists what the copy keeps: audio, captions, color, orientation, timing, timecode, camera data and file details. For a preset with settings of version 1, file details such as the camera name are copied but not checked. Change these with `--container`, `--timecode`, `--data`, `--audio` and `--drop-audio-track`, as for [archive jobs](archiving.md).

## Fit the project on a drive

`--fit-reserve-bytes` asks which option per group lets the whole project fit on the `--destination` drive. It only proposes; it saves and changes nothing.

```powershell
archivebench contents PROJECT --preset PRESET.json --fewer-pixels SMALL-PRESET.json `
    --destination E:/Archive --fit-reserve-bytes 10000000000
```

It takes the drive's free bytes and subtracts, without rounding:

- every file it carries unchanged, including unknown files, proxies and project files
- your margin, which must also cover container overhead
- working space: the largest file that could be encoded

Camera clips and finished exports share the rest. Among the plans that fit, it takes the fewest steps down (keep, then smaller, then fewer pixels) and then the fewest bytes. It also says how many more bytes the next better plan needs and which group would gain.

Three more options limit what it may propose:

| Option | Meaning |
|--------|---------|
| `--fit-floor VMAF` | Propose a smaller option only if every section its preset measured reaches this score, never an average. The preset must have measured the same kind of footage (size, pixel format, frame rate and color). |
| `--fit-delivery WxH` | Propose fewer pixels only if each file would still fill this delivery size without enlarging. A file whose picture cannot be measured counts as too small. |
| `--fit-position X Y` | Centre of that crop, as for [`reframe`](reframe.md). Without it the middle is used. |

A preset has no evidence for a floor when a check did not finish, a fresh section has no score, or its size was set by name (`--fewer-pixels 1080p`). A preset exported from the offline report records one section only, so it counts only up to a target it passed. Keeping a file is always allowed. If the floor or the delivery leaves no plan that fits, the shortfall is shown; neither limit is ever relaxed.

Beside each proposed option, it says whether the preset was checked on fresh sections. Those sections come from the preset's own run, not from this project.

An option of unknown size never proves a fit, so use presets with their own measurements. If nothing fits, it shows the shortfall, the smallest option per group and why other options were not eligible. It never leaves a file out.

The plan assumes the destination receives every file. An archive job writes only the smaller copies, so copy the other files yourself. Sizes are forecasts from the presets, and a floor is checked against their sections, not against your files. It does not pause a job that grows past the forecast.

## Create the job

Your choices are not saved while you look. To save them, copy the `job create` command that the preview prints, and replace `JOB.json` and `ARCHIVE`. On Windows it is written for PowerShell. It has the same options and a preview ID:

```powershell
archivebench job create PROJECT.json --source PROJECT --output E:/Archive `
    --preset PRESET.json --fewer-pixels 1080p --prefer smaller --group finished_exports=keep --preview-id 0123456789abcdef
archivebench job inspect PROJECT.json
```

If the chosen files or their settings changed since the preview, `--preview-id` stops the command. Examples are a new clip in a chosen group, an edited preset file or another `--audio` option. Look at the preview again and use its new command.

The job stores the choices, the exact files and each preset it uses. It encodes nothing and approves no deletion. `job inspect` then tests one frame of each file, so it can keep more files unchanged than the preview.

The job also stores a short fingerprint of each file: its size and the first, middle and last 1 MiB. If a file no longer matches, the job stops before encoding it. The fingerprint cannot detect a change elsewhere in a file larger than 3 MiB when the size stays the same. Jobs from older versions have no fingerprints and work as before.

File names must match exactly, including upper and lower case. If you rename `Take.mov` to `take.mov`, the job stops and names the file.

A new job with chosen files does not reuse an output folder whose saved job has other choices or no fixed file list. Resume that job file, or use a new output folder.

Until the job runs, you can create another job file with other choices. After it has run, its output folder keeps the first choices; use a new output folder for different ones.

A job that uses both kinds of smaller file needs this version or a newer one. An older ArchiveBench stops with `Unknown exception action` and changes nothing.

## Incomplete results

The total becomes `unknown`, and the output shows only what was "seen during the scan", when the preview:

- cannot read a file or folder
- finds a symbolic link or junction, which it does not follow
- finds a file that is stored online only, which it does not download
- sees a file change during the scan
- is stopped with Ctrl+C; it prints what it saw and exits with code 130

A video that ffprobe cannot read still counts in the total, but it goes to the review list and is never part of the copy. ffprobe reads only the details of a video, so a damaged file can still look readable here.

Hard links count once toward size. If a clip in the proposed copy has another hard link, replacement savings stay unknown because deleting one name may free nothing.

If you set FFmpeg's own `FFREPORT` variable, ffprobe writes the log file you asked for.

## Playback

Say once what the copies are for and where they must play, with `--use watch`, `edit`, `store` or `unknown`, and `--device`. You can leave both out.

Every format starts as `unknown`. The output suggests a short check for each format a copy would have. Play the file yourself, then record what you saw:

```powershell
archivebench contents PROJECT --device "Living-room TV" `
    --playback-check hevc/yuv420p10le/mov/3840x2160=fails --playback-evidence "Black screen, tried C0001.MOV"
```

Use the `CODEC/PIXEL_FORMAT/CONTAINER/WIDTHxHEIGHT` names from the output, with `=plays` or `=fails`. The result covers only that device, format and size. For the same format at another size, the output says what you saw and that this size is not checked. A job you create with choices stores it as your report, not as a test by ArchiveBench.

If you report that a format fails, files that would get this format stay unchanged, and the output says why. With `--use store` they can still be archived.

On Windows, do not use a double quote (`"`) in the device name or the note. Windows PowerShell 5.1 drops it from the printed command, so `contents` refuses it.

With `--use edit` or `unknown`, the output also shows known limits of video editors.

A result does not cover other settings: a different frame rate or bitrate may behave differently.
