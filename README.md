# ArchiveBench

Benchmark CPU/GPU video encoders on your footage, compare quality, size and speed in offline reports, then save presets for verified archival copies.

<p align="center">
  <a href="https://github.com/Today20092/ArchiveBench/releases/tag/v0.2.0"><img alt="Version: 0.2.0" src="https://img.shields.io/badge/Version-0.2.0-C4A7E7?style=for-the-badge&amp;labelColor=493267"></a>
  <a href="#install"><img alt="Platform: Windows" src="https://img.shields.io/badge/Platform-Windows-B5DFE8?style=for-the-badge&amp;labelColor=29626B"></a>
  <a href="docs/benchmark.md"><img alt="Reports: offline" src="https://img.shields.io/badge/Reports-Offline-A2FFB0?style=for-the-badge&amp;labelColor=246732"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-F4C98B?style=for-the-badge&amp;labelColor=75512B"></a>
</p>

<p align="center">
  <a href="#install"><b>Install</b></a> · <a href="#quick-start">Quick start</a> · <a href="docs/web-ui.md">Web UI</a> · <a href="docs/release-notes.md">Release notes</a> · <a href="https://github.com/Today20092/ArchiveBench/issues">Support</a> · <a href="#development">Build from source</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/report-dark.png">
  <img alt="An ArchiveBench report comparing H.265 and AV1 settings, with charts of file size against encoding time and quality against file size." src="docs/images/report-light.png" width="1280" height="1206">
</picture>

## What it does

Camera footage is large. Re-encoding it saves space, but each codec, encoder and quality setting gives a different mix of picture quality, file size and encoding time. ArchiveBench measures that mix on your own clips and your own computer, then uses the settings you choose to archive whole projects.

- **Tests your footage.** It encodes short sections of your clips with CPU and GPU encoders (H.264, H.265, AV1, VP9) within a time limit you set.
- **Measures the tradeoff.** Each setting gets a VMAF quality score, a file size and an encoding time.
- **Writes an offline report.** One HTML file has charts, side-by-side stills and playback. It needs no server or internet connection.
- **Saves reusable presets.** You export the settings you accept as JSON and use them on every later project. Built-in starter presets let you archive without a benchmark.
- **Makes verified copies.** Archive jobs encode a project folder, check every output (decode, streams, savings) and resume after an interruption.
- **Keeps originals.** Nothing is deleted until you accept the copies and approve the exact list of files to delete.

| Step | What you do | What you get |
| --- | --- | --- |
| **1. Find your presets** | Benchmark representative footage, compare the results and accept a quality tradeoff. | An offline report and one or more preset JSON files. |
| **2. Archive new projects** | Choose a saved preset and a footage folder. | Smaller verified copies, the actual savings and a job you can resume. No new benchmark. |

![Six steps: check the computer, choose footage, set the comparison, run the benchmark, review and save a preset, then archive future projects while keeping originals.](docs/diagrams/user-flow.svg)

Your hardware decides which encoders work and how fast they are. Your footage decides the quality and file size. ArchiveBench does not pick a preset from your GPU name alone. Windows is the tested platform; macOS and Linux and their hardware encoders are experimental.

## Install

**One-line install (Windows PowerShell)** — installs `uv`, full FFmpeg with `libvmaf`, ArchiveBench, and Windows `Send to` shortcuts automatically:

```powershell
irm https://raw.githubusercontent.com/Today20092/ArchiveBench/main/scripts/install.ps1 | iex
```

**One-line install (macOS & Linux, experimental hardware encoders):**

```sh
curl -fsSL https://raw.githubusercontent.com/Today20092/ArchiveBench/main/scripts/install.sh | sh
```

Add `-CheckOnly` / `--check-only` to inspect prerequisites without installing anything.

Prefer manual wheel install? Install [uv](https://docs.astral.sh/uv/) and a full FFmpeg build with `libvmaf`, then run:

```powershell
uv tool install --python 3.15 https://github.com/Today20092/ArchiveBench/releases/download/v0.2.0/archivebench-0.2.0-py3-none-any.whl
uv tool update-shell
archivebench doctor
```

`doctor` finds your hardware, scoring backends, eye-calibration profile, telemetry, and active advisories (DaVinci Resolve 10-bit decode, HDR/Log, VFR, timecode/data streams, HDD scratch, and battery/laptop heat soak). See [hardware checks and their limits](docs/hardware.md) and [installation](docs/installation.md).

Want a human- and agent-readable **ICM archive folder** for your cameras, presets, benchmarks, and shoots? Run:

```powershell
archivebench workspace init "$HOME\Documents\ArchiveBench Workspace"
```

Want to see a report first? Download the [synthetic demo](https://github.com/Today20092/ArchiveBench/releases/download/v0.2.0/archivebench-synthetic-demo.zip), extract the whole ZIP and open `report.html`. Its numbers come from generated test video, so they cannot choose settings for your footage.

## Quick start

```powershell
# 1. Choose clips, encoders, output format and a time limit (30 minutes by default)
archivebench setup --config local-config.json
archivebench plan local-config.json

# 2. Run the comparison, then open runs/first-test/report.html
archivebench benchmark local-config.json --output runs/first-test

# 3. Archive a new project with a preset you exported from the report
archivebench job create "D:\New Project\archive-job.json" `
  --source "D:\New Project\Originals" `
  --output "D:\New Project\Archived" `
  --preset "D:\Archive Presets\camera-smaller.json"
archivebench job inspect "D:\New Project\archive-job.json"
archivebench job run "D:\New Project\archive-job.json" --execute
```

The default **fixed comparison** tests two saved settings per encoder on five-second footage sections. The time limit covers preparation, encoding, scoring and the report; the report lists any work that did not finish. Choose clips with motion, fine detail and dark or noisy scenes. Results apply to the footage you tested. HDR, interlaced and variable-frame-rate footage are not supported.

Follow the [terminal workflow](docs/terminal-workflow.md) for the full walkthrough, or [quick comparison](docs/quick-comparison.md) for queue order and timing. The [configuration reference](docs/configuration.md) lists every option. Run the same `benchmark` command again to reuse finished measurements; see [restart and budgets](docs/benchmark.md#restart-and-budgets). To search for settings that meet a VMAF target instead, see [target tuning](docs/benchmark.md#screening-and-tuning).

## Read the report

1. Compare quality, video size and encoding time in the charts. The shaded area shows the preferred direction, not an accepted result.
2. Check which footage sections were measured. Failed and missing tests limit the conclusion.
3. Pick two settings to compare on the same footage, and open the measurements table for detail.
4. Inspect the picture. [Prepare review assets](docs/quick-comparison.md) for a result, or open its exact files in the native viewer.
5. Use **Export reusable preset** to save the settings as JSON in a permanent folder, for example `camera-higher-quality.json` and `camera-smaller.json`.

VMAF is a model score, not a percentage of original quality. It covers video only and does not capture all chroma loss or prove editing quality. Read the [method and limits](docs/benchmark.md) before you choose settings. Keep `review/` beside `report.html` for stills and playback.

## Archive projects

Start from a preset you exported, or from a built-in starter: run `archivebench preset list`, then `archivebench preset export STARTER_PATH --output starter.json`. Starter labels describe intent, not measured quality. See the [starter catalog](docs/archiving.md#built-in-starter-presets).

**Web UI.** `archivebench ui --preset-directory "D:\Archive Presets" "D:\Project"` (or `archivebench-ui`) opens the local browser workspace for progressive benchmarks, the Hardware × Format Matrix, 4-slot Preset Packs, your Preset Library, archiving, and the separate cleanup gate — with zero extra Python runtime dependencies. See the [Web UI guide](docs/web-ui.md).

**Progressive CLI.** Find presets quickly from the terminal or an agent with `--json`:

```powershell
archivebench --json matrix "D:\Project\clip.mov"
archivebench --json bench "D:\Project\clip.mov" --output runs/scout --depth scout
archivebench --json pack runs/scout/results.json --save "D:\Archive Presets"
```

Upgrade `runs/scout` to `--depth quick`, `standard`, or `thorough` in the same folder to reuse cached encodes, unlock `fast`/`compact` effort profiles on winning encoders, and run fresh holdout validation.

**Archive jobs.** `job inspect` shows how many files (and GB) it will encode or keep, and the flag that fixes each kept file. It runs short scratch probes. `job run --execute` encodes, verifies each output and records the actual savings. Run the same command again to resume: verified files are skipped and an interrupted file starts again. Files that cannot be preserved, or would not save space, keep their originals. See the [archive guide](docs/archiving.md#reusable-project-jobs) for container, timecode, camera-data and audio options.

**Windows Send to.** `archivebench-send-to --install --preset-directory "D:\Archive Presets"` adds **Send to > Archive footage** and **Review originals for deletion** to Explorer, launching the local Web UI directly. See [Windows Send to](docs/windows-send-to.md).

> [!WARNING]
> **Cleanup permanently deletes originals.** It runs only after a finished job, when you have accepted the replacements and separately approved the exact deletion preview, with hash, decode, stream and savings checks. Benchmarking never authorizes cleanup. See [editor acceptance](docs/editor-acceptance.md).

## Use with Codex or Claude

An optional agent skill helps you choose presets and read results. The CLI and Web UI work without it.

```powershell
npx skills add Today20092/ArchiveBench --skill archivebench
```

Then use `$archivebench` in Codex or `/archivebench` in Claude Code. For one-off use without installing, run `npx skills use Today20092/ArchiveBench@archivebench` and paste the prompt into your agent. Node/npm, the agent, ArchiveBench and FFmpeg must be installed separately. See [skill installation](docs/installation.md#install-the-optional-agent-skill).

## Why I made it

I wanted to archive my own footage and free up storage. ArchiveBench gives videographers and editors a starting point to measure the tradeoffs on their own computer, choose settings, and use or adapt an archive script for finished projects.

This project was built with AI coding agents. You can ask your agent to install it, explain your results, or modify it for your workflow. Keep the saved experiment and verification checks intact when adapting it.

## Sharing results

Check the HTML report's labels and preview images for private content before you share it, and include its `review/` folder. The report hides source paths, but labels and images are not changed. Raw `results.json` contains local paths.

## Development

See [development and checks](docs/development.md) for the source checkout, report builds, tests and synthetic examples. [AGENTS.md](AGENTS.md) has the maintenance rules for agents. No personal footage is included. ArchiveBench does not redistribute FFmpeg; see the [third-party notices](THIRD_PARTY_NOTICES.md).

Report reproducible bugs through [GitHub Issues](https://github.com/Today20092/ArchiveBench/issues). Review diagnostic data before you post it; raw results and configs can contain private paths.
