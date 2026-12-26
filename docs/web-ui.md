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
   - Inspect clip metadata and click **Suggest scenes** for fast non-overlapping motion/quiet/representative intervals with thumbnail previews.
   - Review the **Hardware × Format Matrix**: `Match source` always preserves native chroma, bit depth, and resolution. When 4:2:2 footage is detected, **10-bit 4:2:0 original** is shown as an explicit opt-in lane so you can unlock GPU encoders and SVT-AV1 without silent conversion.
   - Choose a progressive depth (**Scout ~3 min**, **Quick ~10 min**, **Standard ~20 min**, or **Thorough ~45 min**) and wall-clock allowance. Completed encodes are cached in a shared content-addressed store and reused when you upgrade depth or refine a point.
   - Watch TanStack Charts update live over Server-Sent Events (SSE). The charts ring and label each preset in your pack and draw your quality floor as a dashed line; trials below it are faded. Dragging the floor slider moves the line as a preview (**Apply** re-picks the pack), and pointing at a preset card or a chart point highlights its counterpart.
   - Each preset card shows a frame from that encode (select it to compare with the original), the weakest VMAF against your floor, the size against the original as a picture, and the encode speed. Two goals that land on the same setting share one card.
   - **Choose with my eyes** plays a few seconds of your hardest scene. Start at the original and slide left until the picture bothers you, then go back one step. **Hold for original** compares, **Zoom in** shows real pixels, and the size per hour of video follows the slider. **I'm okay with this one** asks what the choice is for (footage to keep, footage to edit again, or client work), saves that exact setting to your Preset Library and moves your quality floor to match. Choosing the original changes nothing. The clips are 8-bit browser copies, so check grading and fine detail in your editor before you delete originals.
   - **All measured trials** is a TanStack Table: type in the filter box to narrow by encoder, lane, scene or effort, select a column heading to sort, and hold Shift to add a second sort.
   - Click a point to refine one more quality/effort setting, inspect native stills with a comparison wipe slider, and save the **4-slot Preset Pack** (`Quality priority`, `Balanced everyday`, `Smallest storage`, `Fastest encode`) directly to your Preset Library.
   - Open the standalone offline `report.html` generated beside the run for sharing.

2. **Preset Library**
   - Browse your saved presets alongside built-in unmeasured starter presets, showing each measured preset's weakest VMAF, video bitrate and encode speed, then encoder, hardware, effort, quality, pixel format, and honest measurement status (`validated`, `measured starting point`, or `unmeasured-starter`).
   - Hand any preset directly to **Archive & Cleanup** with **Use for Archive →**, import an existing preset JSON, or delete user presets (with confirmation dialog; starters cannot be deleted).

3. **Archive & Cleanup**
   - **Archive footage**: scan folders/clips, select files, choose a saved preset and per-job policies (`mov`/`mp4`/`mkv`, timecode, camera data, audio), run **Preflight job**, explicitly accept uncertain suitability when required, and execute a verified archive job with live logs and cooperative stop. A finished job shows how much smaller the archived clips are in total; that space is freed only when you delete the originals.
   - **Review originals for deletion** (separate sub-panel, also opened directly by `--view cleanup`): inspect identity-bound replacement acceptance (`visual`, `editor`, or `quality-tradeoff`), record decisions, preview eligible originals (nothing starts pre-selected), and confirm permanent deletion in a dedicated `<dialog>` (Cancel focused by default, requires typing `DELETE ORIGINALS`).

## Safety and recovery

- Originals remain untouched during benchmarking, preflight, and archiving.
- All `POST` API requests require the per-session `X-ArchiveBench-Token` header.
- Asset serving (`/api/run-asset`) allows only expected generated files inside registered benchmark run directories.
- Stop waits for the active operation to finish cleanly; completed benchmark trials and verified archive files are retained on disk and reused on restart.
- The standalone offline report (`report.html`) continues to work without the server running.
