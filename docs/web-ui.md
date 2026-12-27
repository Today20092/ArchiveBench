# Local Web UI

[Back to the README](../README.md) · [Windows Send to](windows-send-to.md) · [Archive jobs](archiving.md) · [Editor acceptance](editor-acceptance.md)

`archivebench ui` (or `archivebench-ui`) opens the single local browser workspace that replaces the retired Textual terminal UI. It runs on Python's standard library HTTP/SSE server without a web framework, strict Content Security Policy (`script-src 'self'`), per-session CSRF protection, and no external network requests.

## Launch

```powershell
archivebench ui
archivebench ui --run runs/scout
archivebench ui --preset-directory "D:\Archive Presets" "D:\Project\clip.mov"
archivebench-ui --preset-directory "D:\Archive Presets" --view archive "D:\Project"
archivebench-ui --preset-directory "D:\Archive Presets" --view cleanup "D:\Project\Archived Footage"
```

Options:

- `--host` (default `127.0.0.1`): to open the UI on your phone over Tailscale, pass this computer's Tailscale IP, for example `--host 100.64.0.1`. `0.0.0.0` also opens it to everyone on your local network, who can then start jobs and delete originals. The UI answers to an IP address, `localhost`, this computer's name and `.ts.net` names; other host names get an error, which stops websites from reaching it.
- `--port` (default `8765`, falls back to an available port if busy; `0` picks a free port).
- `--preset-directory`: folder holding your saved reusable `archive-preset` JSON files.
- `--run`: reopen an existing run directory. Use this to change priorities or save a personal choice after a terminal run.
- `--view`: initial workspace (`bench`, `library`, `archive`, or `cleanup`).
- `--no-browser`: start the server without opening a browser tab.

Closing the UI with Ctrl+C stops a running job and waits for it to finish cleanly, so the next run can continue from there.

## Workspaces

1. **Find Presets**
   - Pick clips or a folder with the built-in browser dialog (or optional native system picker on desktop).
   - Review the suggested thumbnails and reasons. Tick typical scenes and difficult ones. Check [which files and recording modes are missing](benchmark.md#check-scene-coverage). **Suggest up to** lets you request one to six scenes. From two scenes up, the darkest part can add one more. The line above the scenes says why it is missing. **Suggest scenes again** replaces the current list and ticks only the first suggestion. For a [paired interval](optimization.md#how-much-variation-is-there), include six independent clips.
   - Under **What do you need?**, keep **Preset pack for four goals** for the charts and slider below. For one goal, follow [Check one goal](#check-one-goal).
   - Review the **Hardware × Format Matrix**: `Match source` always preserves native chroma, bit depth, and resolution. When 4:2:2 footage is detected, **10-bit 4:2:0 original** is shown as an explicit opt-in lane so you can unlock GPU encoders and SVT-AV1 without silent conversion.
   - For a pack, choose Scout, Quick, Standard or Thorough. Upgrades keep the saved scenes, active formats and encoders. Each gets a new allowance. A custom budget carries over. Otherwise the new depth supplies its default. The runner can reuse finished encodes and score them again at higher precision.
   - If a progressive benchmark stopped or ran out of time, check the new allowance beside **Resume benchmark** in step 4. This button continues in the same folder at the saved depth, with the saved settings and time budget. It works for single goals too. Once a choice is frozen, Resume only verifies it. Start a new run to try other settings.
   - Watch TanStack Charts update live over Server-Sent Events (SSE). The charts ring and label each preset in your pack and draw your quality floor as a dashed line; trials below it are faded. Dragging the floor slider moves the line as a preview (**Apply** re-picks the pack), and pointing at a preset card or a chart point highlights its counterpart.
   - Each preset card shows a frame from that encode (select it to compare with the original), the weakest VMAF against your floor, the size against the original as a picture, and the encode speed. Two goals that land on the same setting share one card.
   - **Choose with my eyes** plays a few seconds of your hardest scene. Start at the original and slide left until the picture bothers you, then go back one step. **Hold for original** compares, **Zoom in** shows real pixels, and the size per hour of video follows the slider. **I'm okay with this one** asks what the choice is for (footage to keep, footage to edit again, or client work), saves that exact setting to your Preset Library and moves your quality floor to match. Choosing the original changes nothing. The clips are 8-bit browser copies, so check grading and fine detail in your editor before you delete originals.
   - **All measured trials** is a TanStack Table: type in the filter box to narrow by encoder, lane, scene or effort, select a column heading to sort, and hold Shift to add a second sort.
   - Click a point to refine one more quality/effort setting, inspect native stills with a comparison wipe slider, and save the **4-slot Preset Pack** (`Quality priority`, `Balanced everyday`, `Smallest storage`, `Fastest encode`) directly to your Preset Library.
   - Once the run stops, [find your balance](#find-your-balance) or open the [offline report](terminal-workflow.md#compare-existing-measurements).

2. **Preset Library**
   - Choose **Check on footage** to start a new test with that preset. Its old measurements stay with the original preset.
   - Browse your saved presets alongside built-in unmeasured starter presets, showing each measured preset's weakest VMAF, video bitrate and encode speed, then encoder, hardware, effort, quality, pixel format, and honest measurement status (`validated`, `measured starting point`, or `unmeasured-starter`).
   - Hand any preset directly to **Archive & Cleanup** with **Use for Archive →**, import an existing preset JSON, or delete user presets (with confirmation dialog; starters cannot be deleted).

3. **Archive & Cleanup**
   - **Archive footage** for a project folder: [choose what becomes smaller](#choose-what-becomes-smaller) in four steps.
   - **Archive footage** for single clips, or a folder after **Pick clips from a list instead**: select files, choose a saved preset and per-job policies (`mov`/`mp4`/`mkv`, timecode, camera data, audio), run **Preflight job**, explicitly accept uncertain suitability when required, and execute a verified archive job with live logs and cooperative stop. A finished job shows how much smaller the archived clips are in total; that space is freed only when you delete the originals.
   - **Review originals for deletion** (separate sub-panel, also opened directly by `--view cleanup`): inspect identity-bound replacement acceptance (`visual`, `editor`, or `quality-tradeoff`), record decisions, preview eligible originals (nothing starts pre-selected), and confirm permanent deletion in a dedicated `<dialog>` (Cancel focused by default, requires typing `DELETE ORIGINALS`).

Open **Project storage** after preflight for [project totals and unknown costs](archiving.md#plan-project-space). Check **Est. output** for each clip. **Low savings** flags a prediction below the minimum saving. The job still checks the actual file.

## Choose what becomes smaller

In **Archive & Cleanup**, enter one project folder and select **Scan clips**. ArchiveBench reads each video once, which takes a few minutes for 500 videos. Changing a choice later does not read them again.

1. **Where will you use the copies?** Say what they are for and name the device that must play them. You can leave both at **I don’t know yet**.
2. **Choose for the whole project.** Compare **Keep unchanged**, **Smaller file, same size in pixels** and **Smaller file, fewer pixels**. Each card shows the size, what you lose and what you keep. The size is **Unknown** when nobody measured it. **Fewer pixels means** sets the largest picture, or uses one of your presets with fewer pixels.
3. **Make exceptions.** **Add a group or a file…** gives a group or one video its own choice. **See why** explains each file that stays unchanged, and which setting would change that.
4. **Create the job.** Check the size now and later, and the output folder. **Create archive job** saves the job and tests one frame of each file in a temporary folder. It makes no copy and deletes no originals.

Then check the job below and select **Run verified archive**. Until it runs, you can change a choice and create the job again; the new job replaces the unused one. ArchiveBench replaces only a job file that this page wrote and nobody changed. If another window changed the job, **Run verified archive** refuses it, and you create the job again. After it has run, use another output folder for other choices.

Name a device to get **How to check…** on a card. Play a file yourself and record the result. It covers only that device, format and picture size. Files whose format does not play stay unchanged, unless the copies are only for storage.

Your choices are not saved until you create the job. The numbers are those of [`archivebench contents`](project-contents.md), which also explains the groups and the limits of the sizes.

## Check one goal

1. In **Find Presets**, choose **Check a saved preset**, **Smallest file at my quality floor** or **Fastest encode at my quality floor**. Check requires a starting preset. For size or speed, leave it blank to choose one format and the encoders yourself.
2. Check the selected scenes, **Minimum VMAF**, optional **Max video GiB/hour** and time budget. Each [single goal](benchmark.md#check-a-preset-or-search-for-one-goal) uses Thorough. Leave **Purpose** at **No saved preference** to start without camera history.
3. For Smallest or Fastest, optionally tick **Use Bayesian search**. [Minimum expected gain](optimization.md#choose-the-next-test) starts at 0. This leaves the percentage stop off. Starting from a prior run requires the terminal.
4. Run the comparison. Expand **Encoder options** and **Predictions and measurements** when available. Check the weakest scene, tuning coverage, fresh scores and untested settings. The nearest alternative shows a byte difference only for comparable coverage.
5. Save the selected setting only after it passes fresh checks. If the search changed the preset, keep the new choice separate. The original library entry stays unchanged. Use a job exception for a [stronger per-file setting](archiving.md#reusable-project-jobs).

The search freezes one choice before fresh checks. You can tighten the limits to check that choice. To try another, start a new search. Depth upgrades, the pack floor slider and point refinement belong to the four-goal path.

After a Fastest run with all new measurements, look for **Find your balance → Does extra testing save time?** Change the [example project length](optimization.md#did-the-extra-testing-pay-off) to see whether the projected encoding time saved covers the extra testing. The app keeps this length when you change limits in the same run.

## Find your balance

1. In Step 4, open **Find your balance → Priorities and limits**. Choose **Time** to ask “How fast can I encode within half a point of the best score?” Choose **Storage** to ask the same question about file size. Adjust the [limits and tolerance](optimization.md#set-your-limits). The app recalculates without encoding. Moving the separate pack floor slider also previews that floor here.
2. For multiple formats, choose **Output format**. Compare **Personal choice** with **Change with alternative**. Open **Fastest, smallest and quality curves** to see the cost of each step. For uncertain results, open **Limits, sample rates and uncertainty**.
3. Check the evidence label. **Explore tuning measurements separately** can show choices without fresh validation. **Save to preset library** saves the displayed choice, including its evidence. For a starting point, use **Preset Library → Check on footage** to test it. A single goal permits only the validated choice.
4. To reuse the limits, choose **Keep**, **Edit** or **Client** under **Local preferences**, then **Save preferences**. Use **Load preferences** to restore them. Changing the purpose alone does not load settings. These limits are separate from the camera preference below.

Use Tab or Shift+Tab to move between controls, arrow keys to select options and Space or Enter to open details or activate buttons. If the calculation fails, check the fields and choose **Recalculate**.

## Compare two encodes blind

In Step 4, open **Find your balance → Priorities and limits**. Choose Keep, Edit or Client, then **Blind A/B test → Start round**. Use **Play** if paused. Switch between **Show A** and **Show B** at the same moment, pause or zoom. After both play, answer **Which picture do you prefer?** with **Prefer A**, **Prefer B** or **Can’t tell**. Tab to a button and press Space to use it. Escape closes the dialog. The order is random. Voting reveals both settings and the VMAF gap for that tuning scene.

The app automatically selects a difficult tuning scene and one format, preferring Match source. It needs two distinct, intact encodes with matching timing. If none qualify, try a deeper pack. The temporary 8-bit 4:2:0 BT.709 previews show at most the first six seconds. Scaling, color conversion and compression can hide differences. The scores cover the whole scene and may use sampled frames. Check the exact files in your editor for color, grading and fine detail. A vote never validates a setting or approves replacement or deletion.

**Next round** lets you repeat the test. A tentative tolerance needs two different pairs with positive gaps and at least two **Can’t tell** votes apiece. That requires at least three distinct encodes and four votes. ArchiveBench uses the smallest qualifying gap. Preferring the lower score, choosing between equal scores or preferring a picture at or below a gap you tied rules out an estimate.

**Use tolerance** fills in **Tolerance below best VMAF** and recalculates your choice across the run's formats. It leaves the floor, preset pack, slider profile and saved preferences alone. A change of purpose or measurements restores the earlier tolerance unless you edited it or loaded preferences. If an upgrade or refinement changes the evidence, reopen the test.

The slider and blind test compare settings with matching frame intervals and scorers. The app stores local vote counts for this run, scene, set of measured encodes and purpose. Reports omit them. **Reset these results → Confirm reset** clears just those counts. Edit an applied tolerance separately.

## Manage local preferences

Only a choice on the **Choose with my eyes** moving-picture slider can teach ArchiveBench a starting setting. Choose a purpose after accepting the clip. A complete tuning result with enough recording details can save a separate preference for Keep (`keep`), Edit (`edit`) or Client (`client`). A numeric floor or a benchmark win alone cannot teach that preference.

In a later size or speed search, matching the purpose, recording modes and output format lets ArchiveBench try that encoder, effort and quality first if available. Camera model helps when present. Similar cameras can share a mode. A starting preset takes precedence. The new footage still needs its own measurements.

**Reset** beside the pack floor restores that run's default targets. To inspect the local profile use `archivebench calibrate profile`. To forget slider preferences and the personal floor use `archivebench calibrate profile --clear`. Saved presets, run files, optimization preferences and blind test counts remain.

## Safety and recovery

- Originals remain untouched during benchmarking, preflight, and archiving.
- All `POST` API requests require the per-session `X-ArchiveBench-Token` header.
- Asset serving (`/api/run-asset`) allows only expected generated files inside registered benchmark run directories.
- Stop waits for the active operation to finish cleanly; completed benchmark trials and verified archive files are retained on disk and reused on restart.
- The standalone offline report (`report.html`) continues to work without the server running.
