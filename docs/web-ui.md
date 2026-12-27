# Local Web UI

[Back to the README](../README.md) · [Windows Send to](windows-send-to.md) · [Archive jobs](archiving.md) · [Editor acceptance](editor-acceptance.md)

`archivebench ui` (or `archivebench-ui`) opens the single local browser workspace that replaces the retired Textual terminal UI. It runs on Python's standard library HTTP/SSE server with zero extra Python runtime dependencies, strict Content Security Policy (`script-src 'self'`), per-session CSRF protection, and no external network requests.

## Launch

```powershell
archivebench ui
archivebench ui --preset-directory "D:\Archive Presets" "D:\Project\clip.mov"
archivebench-ui --preset-directory "D:\Archive Presets" --view archive "D:\Project"
archivebench-ui --preset-directory "D:\Archive Presets" --view cleanup "D:\Project\Archived Footage"
```

Options:

- `--host` (default `127.0.0.1`): to open the UI on your phone over Tailscale, pass this computer's Tailscale IP, for example `--host 100.64.0.1`. `0.0.0.0` also opens it to everyone on your local network, who can then start jobs and delete originals. The UI answers to an IP address, `localhost`, this computer's name and `.ts.net` names; other host names get an error, which stops websites from reaching it.
- `--port` (default `8765`, falls back to an available port if busy; `0` picks a free port).
- `--preset-directory`: folder holding your saved reusable `archive-preset` JSON files.
- `--view`: initial workspace (`bench`, `library`, `archive`, or `cleanup`).
- `--no-browser`: start the server without opening a browser tab.

Closing the UI with Ctrl+C stops a running job and waits for it to finish cleanly, so the next run can continue from there.

## Workspaces

1. **Find Presets**
   - Pick clips or a folder with the built-in browser dialog (or optional native system picker on desktop).
   - Review the suggested thumbnails and reasons. Tick typical scenes and difficult ones. Check [which files and recording modes are missing](benchmark.md#check-scene-coverage).
   - Under **What do you need?**, keep **Preset pack for four goals** for the charts and slider below. For one goal, follow [Check one goal](#check-one-goal).
   - Review the **Hardware × Format Matrix**: `Match source` always preserves native chroma, bit depth, and resolution. When 4:2:2 footage is detected, **10-bit 4:2:0 original** is shown as an explicit opt-in lane so you can unlock GPU encoders and SVT-AV1 without silent conversion.
   - For a pack, choose Scout, Quick, Standard or Thorough. Check the minutes before you upgrade. A custom budget carries over. Otherwise the new depth supplies its default. The runner can reuse finished encodes and score them again at higher precision.
   - Watch TanStack Charts update live over Server-Sent Events (SSE). The charts ring and label each preset in your pack and draw your quality floor as a dashed line; trials below it are faded. Dragging the floor slider moves the line as a preview (**Apply** re-picks the pack), and pointing at a preset card or a chart point highlights its counterpart.
   - Each preset card shows a frame from that encode (select it to compare with the original), the weakest VMAF against your floor, the size against the original as a picture, and the encode speed. Two goals that land on the same setting share one card.
   - **Choose with my eyes** plays a few seconds of your hardest scene. Start at the original and slide left until the picture bothers you, then go back one step. **Hold for original** compares, **Zoom in** shows real pixels, and the size per hour of video follows the slider. **I'm okay with this one** asks what the choice is for (footage to keep, footage to edit again, or client work), saves that exact setting to your Preset Library and moves your quality floor to match. Choosing the original changes nothing. The clips are 8-bit browser copies, so check grading and fine detail in your editor before you delete originals.
   - **All measured trials** is a TanStack Table: type in the filter box to narrow by encoder, lane, scene or effort, select a column heading to sort, and hold Shift to add a second sort.
   - Click a point to refine one more quality/effort setting, inspect native stills with a comparison wipe slider, and save the **4-slot Preset Pack** (`Quality priority`, `Balanced everyday`, `Smallest storage`, `Fastest encode`) directly to your Preset Library.
   - Open the standalone offline `report.html` generated beside the run for sharing.

2. **Preset Library**
   - Choose **Check on footage** to start a new test with that preset. Its old measurements stay with the original preset.
   - Browse your saved presets alongside built-in unmeasured starter presets, showing each measured preset's weakest VMAF, video bitrate and encode speed, then encoder, hardware, effort, quality, pixel format, and honest measurement status (`validated`, `measured starting point`, or `unmeasured-starter`).
   - Hand any preset directly to **Archive & Cleanup** with **Use for Archive →**, import an existing preset JSON, or delete user presets (with confirmation dialog; starters cannot be deleted).

3. **Archive & Cleanup**
   - **Archive footage**: scan folders/clips, select files, choose a saved preset and per-job policies (`mov`/`mp4`/`mkv`, timecode, camera data, audio), run **Preflight job**, explicitly accept uncertain suitability when required, and execute a verified archive job with live logs and cooperative stop. A finished job shows how much smaller the archived clips are in total; that space is freed only when you delete the originals.
   - **Review originals for deletion** (separate sub-panel, also opened directly by `--view cleanup`): inspect identity-bound replacement acceptance (`visual`, `editor`, or `quality-tradeoff`), record decisions, preview eligible originals (nothing starts pre-selected), and confirm permanent deletion in a dedicated `<dialog>` (Cancel focused by default, requires typing `DELETE ORIGINALS`).

Open **Project storage** after preflight for [project totals and unknown costs](archiving.md#plan-project-space). Check **Est. output** for each clip. **Low savings** flags a prediction below the minimum saving. The job still checks the actual file.

## Check one goal

1. In **Find Presets**, choose **Check a saved preset**, **Smallest file at my quality floor** or **Fastest encode at my quality floor**. Check requires a starting preset. For size or speed, leave it blank to choose one format and the encoders yourself.
2. Check the selected scenes, **Minimum VMAF**, optional **Max video GiB/hour** and time budget. Each [single goal](benchmark.md#check-a-preset-or-search-for-one-goal) uses Thorough. Leave **Purpose** at **No saved preference** to start without camera history.
3. Compare the saved setting with each attempt. Read the weakest scene, scenes below the floor, tuning coverage and fresh checks. Expand **Encoder options** when available. The nearest alternative shows a byte difference only for comparable coverage. A partial measurement cannot tell you the full size difference.
4. Check that the selected setting is validated at your floor. Save a tested alternative separately. The original library entry stays unchanged. Use a separate job exception for any [stronger per-file setting](archiving.md#reusable-project-jobs).

## Compare two encodes blind

In Step 4, open **Find your balance → Priorities and limits**. Choose Keep, Edit or Client, then **Blind A/B test → Start round**. Play both A and B. Switch between them at the same moment, pause or zoom, then choose the picture you prefer or **Can’t tell**. The order is random. Voting reveals both settings and the VMAF gap for that tuning scene.

The test uses matching, verified encodes in one format. Converted 8-bit previews show the first six seconds at most. Scores cover the whole scene and may use sampled frames. Check grading and detail in your editor. A vote never validates a setting or approves replacement or deletion.

**Next round** lets you repeat the test. A tentative tolerance needs two different pairs with positive gaps and at least two **Can’t tell** votes apiece. Replaying a single pair cannot establish whether your judgment holds for other settings. ArchiveBench uses the smallest qualifying gap. Preferring the lower score, choosing between equal scores or preferring a picture at or below a gap you tied rules out an estimate.

**Use tolerance** fills in **Tolerance below best VMAF** and recalculates your choice across the run's formats. It leaves the floor, preset pack, slider profile and saved preferences alone. Only counts for this run, scene, set of measured encodes and purpose stay on this computer. Reports omit them. **Reset these results** clears just those counts.

## Manage local preferences

Only a choice on the **Choose with my eyes** moving-picture slider can teach ArchiveBench a starting setting. Choose a purpose after accepting the clip. A complete tuning result with enough recording details can save a separate preference for Keep, Edit or Client. A numeric floor or a benchmark win alone cannot teach that preference.

In a later size or speed search, matching the purpose, recording modes and output format lets ArchiveBench try that encoder, effort and quality first if available. Camera model helps when present. Similar cameras can share a mode. A starting preset takes precedence. The new footage still needs its own measurements.

**Reset** beside the pack floor restores that run's default targets. To inspect the local profile use `archivebench calibrate profile`. To forget slider preferences and the personal floor use `archivebench calibrate profile --clear`. Saved presets, run files, optimization preferences and blind test counts remain.

## Safety and recovery

- Originals remain untouched during benchmarking, preflight, and archiving.
- All `POST` API requests require the per-session `X-ArchiveBench-Token` header.
- Asset serving (`/api/run-asset`) allows only expected generated files inside registered benchmark run directories.
- Stop waits for the active operation to finish cleanly; completed benchmark trials and verified archive files are retained on disk and reused on restart.
- The standalone offline report (`report.html`) continues to work without the server running.
