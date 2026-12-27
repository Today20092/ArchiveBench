# See which camera mode a clip could be

[Back to the README](../README.md)

`archivebench scan CLIP --identify` compares one clip with recording modes printed in the camera's manual. It shows three things and keeps them apart: what the file reports, which documented modes could match, and what you say.

It covers a small set of modes from the Lumix DC-S5M2, DC-S5M2X and DC-GH7 (short names such as `S5M2X` work too). Six DC-S5M2X modes agree with original camera files. The others come from the manuals only. Each candidate says which in `status`.

```powershell
archivebench --json scan CLIP.MOV --identify
archivebench --json scan CLIP.MOV --identify --camera S5M2X
archivebench --json scan CLIP.MOV --identify --camera S5M2X --firmware 2.2 --gop-seconds 4
archivebench --json scan CLIP.MOV --identify --camera S5M2X --stated-mode "4K/60p/422/10-I(H)" --log-profile V-Log
```

The command only reads the clip. It saves nothing, and no benchmark, preset, archive job or cleanup uses its answer.

## Read the result

| Field | What it holds |
| --- | --- |
| `observed` | Facts from ffprobe. `null` means the file does not report it |
| `possible_modes` | The result, every candidate with its manual page, and entries of the same picture size that were ruled out, each with reasons |
| `log_profile` | The Log profile and where it comes from: `file tag`, `camera note`, `user` or `unknown` |
| `user_states` | What you typed, unchanged, and `disagreements` with the file |

`possible_modes.result` is one of four words:

| Result | Meaning |
| --- | --- |
| `match` | One catalog entry fits. A mode that the catalog leaves out could fit too |
| `ambiguous` | Two or more entries fit |
| `conflict` | The stream facts fit, but the measured GOP, your firmware, recorder or mode, or the file's model tag contradicts them |
| `unknown` | No entry fits, a needed fact is missing, or the camera is not known or not in the catalog |

## What decides

- **Camera's note.** A Lumix MOV can hold a note from the camera with its model, recording format, nominal bitrate and Log profile. `observed.camera_note` shows those fields. Other details in the note, such as dates or a place, are not read.
- **Camera.** It comes from the file's note or model tag, or you state it with `--camera`. The same numbers never prove a camera.
- **Rates** compare as fractions, so 24000/1001 and 24/1 are different modes.
- **Bitrate** as measured never decides, because it is an average. The nominal bitrate in the camera's note does: it is the menu setting.
- **GOP** says whether every frame stands alone (ALL-Intra) or not (Long GOP). It counts only with `--gop-seconds N`, which decodes the first 3 to 10 seconds. Without it, the result says that GOP was not measured. A read that takes over 60 seconds also counts as not measured.
- **Audio** can separate two candidates if it is the original audio. It never rules out the only candidate.
- **Recorder.** `--recorder card` or `external` says where the file was made. The catalog knows external files only by their HDMI RAW signal. The manual does not say which codec the recorder writes, so such a file is a candidate and never a match.
- **Log.** A `vlog` tag or the camera's note says V-Log. A missing or `bt709` tag proves nothing: original V-Log files carry `bt709`. Neither does the camera, the bitrate or a flat picture. A copy or conversion can keep the note, and the command cannot tell whether a look was baked in.

If you state a mode, it does not turn an `ambiguous` result into a match. Your word stays beside the evidence.

## The catalog

[`recording_modes.json`](../archivebench/recording_modes.json) holds the entries. Each names its camera and manual page. The manual's document number, revision and file hash are listed once for each camera. The values come from the [Lumix research note](research/2026-12-26-lumix-recording-modes.md), which explains what was left out and what a real file must confirm.

Each result copies the entries it used and names the catalog's `revision` and `sha256`. A later catalog change cannot alter a result you kept.

To change the catalog, change the note and the entry together, set a new `revision`, and update the pinned values in `tests/test_recording_modes.py`. Change an entry's `status` only after probing an original file from that camera, mode and firmware.
