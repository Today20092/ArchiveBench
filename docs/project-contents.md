# See what a finished project holds

[Back to the README](../README.md) · [Terminal workflow](terminal-workflow.md) · [Archive guide](archiving.md)

`archivebench contents` looks through a finished project folder. It shows what is there and what a smaller copy would really free. It writes nothing to the folder, starts no job and approves no deletion. The Web UI does not have this preview yet.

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

Every format starts as `unknown`. After you play a file on a device, record what you saw:

```powershell
archivebench contents PROJECT --device "Living-room TV" `
    --playback-check hevc/yuv420p10le/mov=fails --playback-evidence "Black screen, tried C0001.MOV"
```

Use the `CODEC/PIXEL_FORMAT/CONTAINER` names from the output, with `=plays` or `=fails`. The result covers only that device and format, and is not saved. A different resolution, frame rate or bitrate may behave differently.
