<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="brand/svg/lockup-reverse.svg">
    <img alt="ArchiveBench" src="brand/svg/lockup-color.svg" width="380">
  </picture>
</h1>

<p align="center">Find the right video compression settings for your footage and your computer, then make verified smaller copies.</p>

<p align="center">
  <a href="https://github.com/Today20092/ArchiveBench/releases/tag/v0.2.0"><img alt="Version: 0.2.0" src="https://img.shields.io/badge/Version-0.2.0-74DBB9?style=for-the-badge&amp;labelColor=0A654B"></a>
  <a href="#install"><img alt="Platform: Windows" src="https://img.shields.io/badge/Platform-Windows-74DBB9?style=for-the-badge&amp;labelColor=0A654B"></a>
  <a href="docs/benchmark.md"><img alt="Reports: offline" src="https://img.shields.io/badge/Reports-Offline-74DBB9?style=for-the-badge&amp;labelColor=0A654B"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-74DBB9?style=for-the-badge&amp;labelColor=0A654B"></a>
</p>

<p align="center">
  <a href="#install"><b>Install</b></a> · <a href="#features">Features</a> · <a href="#quick-start">Quick start</a> · <a href="docs/web-ui.md">Web UI guide</a> · <a href="docs/roadmap.md">Roadmap</a> · <a href="docs/release-notes.md">Release notes</a> · <a href="https://github.com/Today20092/ArchiveBench/issues">Support</a> · <a href="#development">Build from source</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/web-ui-dark.png">
  <img alt="The ArchiveBench Web UI with four measured presets (quality priority, balanced everyday, smallest storage, fastest encode) above charts of file size against encode time and quality against file size." src="docs/images/web-ui-light.png" width="1392">
</picture>

## What it does

Camera footage is large. Compressing it again saves space, but the best setting depends on your camera and your computer. ArchiveBench measures it on your own clips, then makes smaller copies of finished projects and checks every one. No footage is uploaded, and no original is deleted until you accept the copies and approve the exact list.

Windows is the tested platform. macOS, Linux and their hardware encoders are experimental. Automated checks on x86_64 Linux cover the Python tests, reports, the Web UI in a headless browser, the installed package and archives moved between Windows and Linux, all with generated footage. Linux desktops, GPU encoders and real footage are untested there. HDR, interlaced and variable-frame-rate footage are not supported.

## Install

Windows PowerShell:

```powershell
irm https://raw.githubusercontent.com/Today20092/ArchiveBench/main/scripts/install.ps1 | iex
```

macOS and Linux:

```sh
curl -fsSL https://raw.githubusercontent.com/Today20092/ArchiveBench/main/scripts/install.sh | sh
```

The Windows installer adds [uv](https://docs.astral.sh/uv/) and a full FFmpeg build when they are missing, then ArchiveBench and its **Send to** shortcuts. On macOS it can install FFmpeg through Homebrew. On Linux it downloads an FFmpeg build for ArchiveBench only, when yours lacks `libvmaf`, `libx264` or `libx265`; [see the details](docs/installation.md#ffmpeg-on-linux). Then check your setup:

```powershell
archivebench doctor
```

The installer uses the current `main` branch. The [v0.2.0 release](https://github.com/Today20092/ArchiveBench/releases/tag/v0.2.0) is older and does not have the Web UI or the `bench` command shown below. See [installation](docs/installation.md) for manual steps and a check-only mode.

To see a report first, download the [synthetic demo](https://github.com/Today20092/ArchiveBench/releases/download/v0.2.0/archivebench-synthetic-demo.zip), extract the whole ZIP and open `report.html`.

## Features

### Find your setting

- **Tests your hardware.** It finds which CPU and GPU encoders (H.264, H.265, AV1, VP9) can handle your clip's color format and bit depth.
- **Picks the test scenes.** It looks for typical, busy, dark and grainy moments, so you don't have to choose them.
- **Compares up to four presets.** Compare quality, everyday use, size and speed. Or [check a saved preset or search for one goal](docs/benchmark.md#check-a-preset-or-search-for-one-goal).
- **Lets your eyes decide.** Slide between moving clips of your own footage, from the original down to the smallest file, or take a [blind A/B test](docs/web-ui.md#compare-two-encodes-blind). Save the setting you like as a preset.
- **Warns you early.** It flags 10-bit files that free DaVinci Resolve may not open, slow hard disks, low disk space, timecode, extra audio tracks and laptop heat.

### Archive finished projects

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/projects-dark.webp">
  <img alt="The ArchiveBench project list. Garden Wedding went down to about a third of its size and is ready to check, Travel Film is ready to run, and City Interview is not started." src="docs/images/projects-light.webp" width="1280">
</picture>

- **One next step.** Each project shows where it stands and one button to continue.
- **Look first.** See [what a folder holds](docs/project-contents.md) and what a smaller copy would free. This changes nothing.
- **Your choice for each file.** [Choose for the whole project](docs/web-ui.md#choose-what-becomes-smaller), a group or a single file. A file that would not get smaller keeps its original.
- **Verified copies.** ArchiveBench checks every output. If a job stops, run it again and it skips the files that are done.

### Compare before you accept

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/check-dark.webp">
  <img alt="The Check step for a project, showing the same moment of a clip with a switch between the original and the smaller copy." src="docs/images/check-light.webp" width="1280">
</picture>

- **Worst moments.** See [the places where a copy differs most](docs/web-ui.md#check-the-copies), and switch between the original and the copy.
- **Safe cleanup.** Deleting originals is a separate step. It needs your acceptance and your approval of each file.

### Keep the archive safe

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/health-dark.webp">
  <img alt="The Archive health page, saying that all three files were unchanged, with the date of the next check and a list of files to use in a practice restore." src="docs/images/health-light.webp" width="1280">
</picture>

- **Health checks.** [Check every copy](docs/web-ui.md#archive-health) for damage or missing files, on the drive where it is now.
- **Practice restores.** Copy a few files to a new folder and check them there, before you need them.
- **Problem reports.** [Write down a bad result](docs/problem-reports.md) when you find one, even years later.

The pictures on this page use generated test footage. Your footage gives different results.

### More from the command line

Most of these commands only read your files. Each guide says what its command saves.

<details>
<summary>Before you archive</summary>

| Question | Command |
| --- | --- |
| Do I already have copies of these files? | [`archivebench copies`](docs/existing-copies.md) |
| Which files does my edit use? | [`archivebench selections`](docs/edit-selections.md) |
| Will a smaller picture leave room to crop? | [`archivebench reframe`](docs/reframe.md) |
| What fits in the space I have? | [`archivebench contents --fit-reserve-bytes`](docs/project-contents.md) |
| Is it cheaper to keep originals or replace them? | [`archivebench ownership`](docs/ownership-costs.md) |
| Which defects did the encode add? | [`archivebench defects`](docs/added-defects.md), with `--views` for side-by-side pictures |
| How much does the encode differ under my LUT? | [`archivebench look`](docs/look-check.md) |
| Which recording mode does this clip use? | [`archivebench scan CLIP --identify`](docs/recording-modes.md), for Panasonic Lumix cameras |

</details>

<details>
<summary>After you archive, and for clients</summary>

| Question | Command |
| --- | --- |
| Is my archive still intact? | [`archivebench recovery health`](docs/archive-health.md) |
| Can I really restore from it? | [`archivebench recovery rehearse`](docs/archive-health.md#rehearse-a-restore) |
| How much space did I gain, and what needs attention? | [`archivebench overview`](docs/overview.md) |
| Does this plan fit my client's rules? | [`archivebench client check`](docs/client-rules.md), or make them binding with `job create --client-rules` |
| Which setting should I test first for this client? | [`archivebench suggest`](docs/suggestions.md) |
| Would that order have worked on my earlier projects? | [`archivebench replay`](docs/replay.md) |
| How good were the time estimates so far? | [`archivebench timing`](docs/timing.md) |
| Would another computer finish sooner? | [`archivebench offload`](docs/offload.md) |
| What can I give my client as a report? | [`archivebench overview --redact`](docs/overview.md#a-report-for-a-client) |

</details>

## Quick start

```powershell
archivebench ui
```

This opens a page in your browser that runs on your own computer. No footage is uploaded. It starts at your projects. Open **Find Presets** first to measure a setting.

1. **Choose footage.** Pick a clip you would normally archive. Motion, fine detail and dark scenes make the best test.
2. **Run a Scout.** Start with a three-minute allowance for two settings per encoder on a five-second section. If you already have a preset, choose **Check on footage** in the Preset Library instead.
3. **Choose a setting.** Open [Find your balance](docs/web-ui.md#find-your-balance) to see what another 30 seconds buys you. Try the slider or a [blind A/B test](docs/web-ui.md#compare-two-encodes-blind), then save your choice.
4. **Archive a project.** Under **Projects**, open the folder of a finished project. Five steps take you from [looking inside to freeing up space](docs/web-ui.md#the-five-steps). No original is deleted unless you accept the copies and approve the exact list.

Scout gives you starting settings. For a validated choice, check that the same setting passed your target on every tuning and fresh section. Check new recording modes separately. See the [Web UI guide](docs/web-ui.md).

### From the command line

Add [`--json`](docs/terminal-workflow.md#read-command-results) before or after the command for scripts and agents. The [terminal workflow](docs/terminal-workflow.md) covers review and export. Blind voting needs the Web UI.

```powershell
# Compare measured settings, then save the pack
archivebench bench "D:\Project\clip.mov" --output runs/scout --depth scout
archivebench optimize runs/scout --priority time --tolerance 0.5
archivebench --json pack runs/scout/results.json --save "D:\Archive Presets"

# Check warnings and use the chosen preset's path from saved
archivebench job create "D:\Project\archive-job.json" `
  --source "D:\Project\Originals" `
  --output "D:\Project\Archived" `
  --preset "D:\Archive Presets\balanced-hevc-nvenc-q27.json"
archivebench job inspect "D:\Project\archive-job.json"
archivebench job run "D:\Project\archive-job.json" --execute
```

For a saved test plan with your own list of settings, use `setup`, `plan` and `benchmark` in the [terminal workflow](docs/terminal-workflow.md). The [configuration reference](docs/configuration.md) lists every option.

To keep facts from past runs and jobs together for each client, import them into the optional [private evidence index](docs/evidence-index.md). It stays on your computer and records nothing by itself. It keeps them until you delete them, and you can correct a wrong fact or forget one client.

## How it finds settings quickly

Testing every setting would take hours. ArchiveBench starts small and adds tests only where they help.

| Depth | Time | What it adds |
| --- | --- | --- |
| **Scout** | about 3 min | Two settings for each encoder on one scene. |
| **Quick** | about 10 min | A curve fitted to the Scout results, used to pick settings close to each quality goal. |
| **Standard** | about 20 min | Faster and more compact encoder modes, on up to three scenes. |
| **Thorough** | about 45 min | Full scoring, plus a check on footage the earlier tests did not use. |

Upgrade in the same folder to reuse finished encodes. These times are default allowances per run. The CLI starts with one scene for a pack. Use `--scenes 3` to request more; the darkest and the grainiest section can each add one.

For a single size or speed goal, [Bayesian search](docs/optimization.md#choose-the-next-test) can estimate which setting is worth testing next. It can take more tests. Compare [measured wait times](docs/roadmap.md#time-to-a-saved-preset-on-windows) and [simulated search accuracy](docs/roadmap.md#compare-search-accuracy) before setting an early stop. After a Fastest run, check [how much footage would repay the extra testing](docs/optimization.md#did-the-extra-testing-pay-off).

Quality is measured with [VMAF](https://github.com/Netflix/vmaf), a model that predicts how viewers rate a picture. It is not a percentage of the original quality, and it does not show whether footage will grade well. Read the [method and limits](docs/benchmark.md) before you rely on a score.

## Read the report

Every run also writes `report.html`, one file you can open without a server or an internet connection.

1. Compare quality, video size and encoding time in the charts. The shaded area shows the better direction, not an accepted result.
2. Check which footage sections were measured. Failed and missing tests limit the conclusion.
3. Look at the picture, not only the score. You can [prepare stills and playback](docs/quick-comparison.md) for any result.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/report-dark.png">
  <img alt="An ArchiveBench report comparing H.265 and AV1 settings, with charts of file size against encoding time and quality against file size." src="docs/images/report-light.png" width="1280">
</picture>

Keep the `review/` folder beside the report for stills and playback. Before you share a report, check its labels and preview images for private content. Raw `results.json` files contain paths from your computer.

## Archive projects

Start from a preset you measured, or from a built-in starter (`archivebench preset list`). Starter labels describe intent, not measured quality.

- **Preflight.** `job inspect` [estimates project space](docs/archiving.md#plan-project-space) including retained streams and files you keep.
- **Recovery.** [Export an inventory](docs/archiving.md#check-a-moved-archive), check a moved archive without the source drive, also between Windows and Linux, and relink a copy of the editing project.
- **Resume.** Run the same `job run` command again. Verified files are skipped, and an interrupted file starts again.
- **Files that don't fit.** A file that cannot be preserved, or would not get smaller, keeps its original.
- **Send to.** In Windows Explorer, right-click footage and choose **Send to > Archive footage**. See [Windows Send to](docs/windows-send-to.md).
- **Workspace folder.** `archivebench workspace init "D:\ArchiveBench Workspace"` creates one folder for your cameras, presets, benchmarks and projects. It holds plain Markdown notes that you or an agent can read.

After archiving, record what you saw in a clip with [`archivebench problem`](docs/problem-reports.md). Archive jobs also [learn how long each step takes](docs/timing.md) on your computer.

The [archive guide](docs/archiving.md#reusable-project-jobs) covers container, timecode, camera data and audio options.

> [!WARNING]
> **Cleanup permanently deletes originals.** It runs only after a finished job, when you have accepted the copies and separately approved the exact deletion list. Open an archived clip in your editor first. See [editor acceptance](docs/editor-acceptance.md).

## Use with Codex or Claude

ArchiveBench works without an agent. An optional skill teaches an agent to run the tests, explain the results and reuse your presets:

```powershell
npx skills add Today20092/ArchiveBench --skill archivebench
```

Any other agent can read [`archivebench explain`](docs/agent-explanation.md): one JSON explanation of a saved job, a folder preview or a finished folder, without paths or file names unless you ask for them.

Then use `$archivebench` in Codex or `/archivebench` in Claude Code. The skill needs Node.js to install. See [skill installation](docs/installation.md#install-the-optional-agent-skill) for one-time use.

## Why I made it

I wanted to archive my own footage and free up storage. ArchiveBench gives videographers and editors a starting point to measure the tradeoffs on their own computer, choose settings, and use or adapt an archive script for finished projects.

This project was built with AI coding agents. You can ask your agent to install it, explain your results, or modify it for your workflow. Keep the saved experiment and verification checks intact when adapting it.

## Development

See [development and checks](docs/development.md) for the source checkout, builds, tests and synthetic examples. [AGENTS.md](AGENTS.md) has the maintenance rules for agents. The [brand guide](brand/README.md) has the logo files and colours. ArchiveBench does not redistribute FFmpeg. See the [third-party notices](THIRD_PARTY_NOTICES.md).

Report bugs through [GitHub Issues](https://github.com/Today20092/ArchiveBench/issues). Review diagnostic data before you post it, because raw results and configs can contain private paths.

If ArchiveBench saves you storage, you can [sponsor its development](https://github.com/sponsors/Today20092).
