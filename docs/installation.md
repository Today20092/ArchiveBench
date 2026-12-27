# Install ArchiveBench

[Back to the README](../README.md) · [Benchmark guide](benchmark.md) · [Agent workflow](agent-workflow.md)

## Requirements

- Windows is the tested platform. macOS/Linux and their hardware encoders remain experimental; see [what was tested on Linux](#ffmpeg-on-linux).
- Install [uv](https://docs.astral.sh/uv/getting-started/installation/). ArchiveBench needs Python 3.15 or newer; uv can install the requested interpreter.
- Install FFmpeg and ffprobe on PATH; the [Linux installer](#ffmpeg-on-linux) can add its own copy. Choose a full build with `libvmaf` and the software encoders you want to test. The [FFmpeg download page](https://ffmpeg.org/download.html) links to platform builds. Windows full builds are available from [Gyan](https://www.gyan.dev/ffmpeg/builds/).
- Allow scratch space for lossless sample references, candidate clips and optional review assets. The source files remain in place.

ArchiveBench has one Python dependency, [`blake3`](https://pypi.org/project/blake3/), which hashes archive files. Every install command below adds it by itself, as a ready-made wheel for Windows, macOS and Linux. The local Web UI uses the standard library's HTTP/SSE server. Node is not needed to run ArchiveBench, open the Web UI, or view reports. Git is needed only for the source-checkout route below. FFmpeg is not bundled with ArchiveBench; you install it, or the installer downloads it from its publisher.

## One-line installer (recommended)

Windows PowerShell (installs `uv`, `Gyan.FFmpeg` with `libvmaf` via `winget`/`scoop`, ArchiveBench with Python 3.15, and refreshes Send to shortcuts):

```powershell
irm https://raw.githubusercontent.com/Today20092/ArchiveBench/main/scripts/install.ps1 | iex
```

macOS and Linux (experimental hardware encoders):

```sh
curl -fsSL https://raw.githubusercontent.com/Today20092/ArchiveBench/main/scripts/install.sh | sh
```

The installers download the current `main` branch as a ZIP, so Git is not needed. To pass options, run the script this way:

```powershell
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/Today20092/ArchiveBench/main/scripts/install.ps1))) -CheckOnly
```

```sh
curl -fsSL https://raw.githubusercontent.com/Today20092/ArchiveBench/main/scripts/install.sh | sh -s -- --check-only
```

| PowerShell | POSIX | Effect |
| --- | --- | --- |
| `-CheckOnly` | `--check-only` | Report missing prerequisites and change nothing. |
| `-Workspace <folder>` | `--workspace <folder>` | Also create an ArchiveBench workspace folder. |
| `-WithSkill` | `--with-skill` | Also install the bundled agent skill. |
| `-NoSendTo` | not applicable | Skip the Explorer **Send to** shortcuts. |

### FFmpeg on Linux

ArchiveBench needs FFmpeg with `libvmaf`, and most starter presets need `libx264` or `libx265`. The FFmpeg packages of Ubuntu 24.04, Ubuntu 26.04 and Debian 13 have no `libvmaf`. Fedora's `ffmpeg-free` has it, but not `libx264` or `libx265`.

If the FFmpeg on your PATH has all three, the installer keeps using it. Otherwise it downloads one, without root:

1. It prints the address, the folder and the licence, then downloads about 120 MB from [BtbN/FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds). This is a GPL build of FFmpeg 8.1.2, for x86_64 or ARM64, and needs glibc 2.28 or newer.
2. It checks the SHA-256 hash and that the build runs, then puts it in `~/.local/share/archivebench/ffmpeg`.

Only ArchiveBench uses that folder. Your own `ffmpeg` command does not change. ArchiveBench prefers this copy while the folder exists. To use another FFmpeg with `libvmaf`, put it on PATH and delete the folder. The installer downloads the copy again if you run it while your FFmpeg lacks one of the three. The folder also stays after `uv tool uninstall archivebench`, so delete it yourself.

If the download fails, does not match its hash or does not run, or your processor is not supported, the installer says so and stops before it installs ArchiveBench. Put an FFmpeg with all three on PATH and run it again. BtbN keeps this build until about August 2028; the installer needs a newer build before then.

**What was tested:** GitHub CI runs the installer as a user without root in new Ubuntu 24.04 (x86_64 and ARM64), Debian stable (x86_64) and Fedora (x86_64) containers. It then runs `doctor`, a small CPU benchmark of generated footage and an archive job, and checks the archive. Separate checks on Ubuntu x86_64, also with generated footage, run the Python tests, open the reports and use the Web UI in a headless browser, and start the installed package. Other distributions, a Linux desktop, GPU encoders and real footage are untested.

## Install the command

Install uv and FFmpeg yourself (see [Requirements](#requirements)), then install the current `main` branch:

```powershell
uv tool install --python 3.15 https://github.com/Today20092/ArchiveBench/archive/refs/heads/main.zip
uv tool update-shell
```

For a fixed version, install the older [v0.2.0 wheel](https://github.com/Today20092/ArchiveBench/releases/download/v0.2.0/archivebench-0.2.0-py3-none-any.whl) instead. It has the retired terminal UI, fixed comparisons and archive jobs. It does not have the Web UI, `bench`, `matrix`, `calibrate` or `workspace`.

Open a new terminal so the executable directory is on PATH, then run:

```powershell
archivebench doctor
archivebench setup --config local-config.json
archivebench plan local-config.json
archivebench benchmark local-config.json --output runs/first-test
```

Review the saved configuration before benchmarking. The default fixed comparison uses saved settings; advanced target tuning also reserves fresh validation sections. Open `runs/first-test/report.html` when the command finishes. Keep its companion folder beside it for optional review media.

To replace an older installation, finish any running jobs, then run the install command with `--force`. Keep presets and job files. Refresh [Windows Send to shortcuts](windows-send-to.md) separately after upgrading. Release assets include SHA-256 checksums for the wheel, source distribution and synthetic demo.

Without installing a persistent command, use `uv tool run --from` with the same URL and `archivebench` followed by a subcommand. This project is distributed through GitHub Releases; these commands do not assume a PyPI release.

## Install a source checkout

This is the recommended route for agents and people modifying the tool. It includes the local instructions, documentation and tests:

```powershell
git clone https://github.com/Today20092/ArchiveBench.git
cd ArchiveBench
uv sync --locked --python 3.15
uv run archivebench doctor
uv run archivebench setup --config local-config.json
uv run archivebench benchmark local-config.json --output runs/first-test
```

Follow [AGENTS.md](../AGENTS.md) and the [agent workflow](agent-workflow.md) when adapting or operating the checkout. Developers rebuilding the report also need Node; see [development checks](development.md).

If you already have presets, open the interactive archive workflow directly:

```powershell
uv run archivebench-ui --preset-directory "D:\Archive Presets" "D:\Project"
```

Omit the source path to start with an empty selection. See [the Web UI guide](web-ui.md). To install persistent commands from this checkout, finish any running jobs, then run `uv tool install --python 3.15 --force .` and `uv tool update-shell`. Follow [Windows Send to](windows-send-to.md) to add or refresh the Explorer shortcuts.

## Check the environment

For restricted terminal/agent sessions, provide owned writable scratch. Python preflight uses temporary files; a denied system-temp directory is a capability failure rather than evidence of unsupported video. In a dedicated PowerShell session, create `job-scratch` under your authorized workspace, then set `$env:TMP` and `$env:TEMP` to its absolute path before commands. These assignments affect this process and its children, not global settings. Keep job output and scratch separate from originals. The local Codex workspace-write smoke still denied preflight temporary-directory creation there; relocating scratch alone did not establish working archive execution. Stop dependent operations and report the permission gap rather than treating it as a codec failure or bypassing the sandbox.

### Optional native visual review

Install [video-compare](https://github.com/pixop/video-compare) independently and put its executable on PATH. ArchiveBench does not bundle this GPL-2.0 program. Missing viewer support leaves the existing browser report, stills and converted playback available.

```powershell
archivebench review inspect --results runs/first-test/results.json --trial TRIAL_ID
archivebench review launch --results runs/first-test/results.json --trial TRIAL_ID
archivebench review record --results runs/first-test/results.json --trial TRIAL_ID --decision reject --reviewer "Editor" --method native --objections "0.5,1.2" --note "Artifacts around hair"
archivebench review inspect --results runs/first-test/results.json
```

Choose the exact trial ID from `results.json`. Launch checks hashes and decoded frame timestamps/counts, frame rate and dimensions of the source interval reference and measured encode. Both paths must remain inside the benchmark folder. It uses argument arrays rather than shell commands. Saved `visual-reviews.json` decisions remain separate from metrics and appear in regenerated reports; changed media or interval identities invalidate them. Objection timestamps are relative to the reviewed sample, not the full source. Recording is your attestation that you reviewed the footage; launching does not record acceptance.

The viewer receives exact files with automatic options/filter insertion and tone mapping disabled. YUV/RGB conversion and display scaling still occur. Inspect color tags and use an independently verified viewing transform for Log/HDR material; no grading-fidelity guarantee is provided. Default display is 8-bit. `--display-bits 10` requests the viewer's 10-bit path, but does not certify monitor/driver fidelity. The viewer is silent: retained audio needs a separate listening check. Browser previews convert to 8-bit 4:2:0 and cannot establish original 10-bit or chroma fidelity.

The tested Windows synthetic smoke used a 3-second 24 fps, 640×360 10-bit 4:2:0 FFV1 reference and HEVC candidate with moving markers/frame numbers. Both decoded 72 aligned frames. An actual native window showed matching positions and timestamps; requested 10-bit rendering reported an ARGB2101010 video surface. This is display-path smoke evidence, not camera-footage quality acceptance or a physical 10-bit/HDR monitor certification.

`doctor` lists the FFmpeg version, `libvmaf` presence and configured encoders. A listed GPU encoder still needs a successful compatibility probe during the benchmark. Drivers, devices and the selected pixel format can make an encoder unusable.

If `doctor` cannot find FFmpeg/ffprobe, fix PATH and open a new terminal. If `libvmaf` is absent, select a build containing it before running quality tests. An unavailable GPU encoder is a reported failed probe; it does not justify silently changing Match source to a lower-chroma format.

For the benchmark, saved `ffmpeg` and `ffprobe` fields can select explicit executable paths. They remain local configuration data. Launchers from Chocolatey, Scoop and winget work too; see [which FFmpeg a run used](benchmark.md#which-ffmpeg-a-run-used). Agent-operated archive and cleanup jobs also need the chosen tools available on PATH.

## Install the optional agent skill

For preset-based archiving through Explorer, see the optional [Windows Send to installer](windows-send-to.md). It uses the same installed CLI and keeps originals.

The skill is optional. Use it to get help choosing presets, reviewing measurements or planning an archive job. Once you have presets, use the CLI or Web UI directly for similar projects. A global skill installation is not required.

### Use once without installing

With Node/npm installed, run:

```powershell
npx skills use Today20092/ArchiveBench@archivebench
```

This downloads the skill and its references to a temporary directory and prints a prompt. Paste the prompt into your local agent session, then describe the footage and what you want to do. It does not install the skill in your project or user skill directory.

To start a new interactive Codex session with that prompt instead:

```powershell
npx skills use Today20092/ArchiveBench@archivebench --agent codex
```

For Claude Code, replace `codex` with `claude-code`. The selected agent must already be installed and on PATH. The [Skills CLI documentation](https://github.com/vercel-labs/skills#use-a-skill-without-installing) describes prompt generation and agent launch.

### Keep it in one project or across projects

Run this from the project where you want the skill available:

```powershell
npx skills add Today20092/ArchiveBench --skill archivebench
```

Choose your agent when prompted. Project installation is the default. To make it available across projects, add `--global`:

```powershell
npx skills add Today20092/ArchiveBench --skill archivebench --global
```

This revision configures explicit invocation for Codex and Claude Code. In Codex, start your request with `$archivebench`. In Claude Code, use `/archivebench`. For example, ask it to compare archive settings for your footage, locate the CLI and run `archivebench doctor` before planning an encode.

Codex uses `policy.allow_implicit_invocation: false` in `agents/openai.yaml`. Claude Code uses `disable-model-invocation: true` in `SKILL.md`. See the [Codex skill policy](https://developers.openai.com/codex/skills/) and [Claude Code invocation controls](https://code.claude.com/docs/en/skills#control-who-invokes-a-skill). The Claude field is a client extension that strict Agent Skills validators currently reject. Other clients can handle these settings differently. Existing installed copies retain their previous settings until replaced or updated.

To remove a project installation, run this from the same project:

```powershell
npx skills remove archivebench
```

For a global installation, use `npx skills remove archivebench --global`. Select the relevant agents when prompted. These commands remove the skill, not ArchiveBench, presets or archive outputs.

### Install the skill bundled with ArchiveBench

The v0.2.0 wheel includes the portable `archivebench` skill and all its references. The skill invokes the same command used in the terminal; it has no separate encoding engine or API-key requirement. Install it into your client's chosen skill directory:

```powershell
archivebench-skill --destination PATH_TO_CLIENT_SKILLS
```

For a source checkout, use `uv run archivebench-skill --destination PATH_TO_CLIENT_SKILLS`. The installer creates an `archivebench` subfolder and refuses to overwrite an existing skill. Review an existing installation before replacing it. Keep the installed skill and tool from the same release.

Choose the discovery directory using your client's documentation; clients use their own locations and may require a reload or enable step. No client configuration is modified by this installer. See the [Agent Skills client list](https://agentskills.io/clients) for links to client instructions. Format compatibility does not establish execution support: the agent needs local filesystem and terminal access plus the installed ArchiveBench and FFmpeg tools. A web-only agent without these capabilities cannot process local footage through the skill.

Verify discovery by explicitly invoking the skill with an archive comparison or preset-reuse request. In Codex and Claude Code, related requests without explicit invocation should not load this skill automatically. See the [skill smoke walkthrough](skill-smoke.md) for suggested checks. Client discovery and execution permissions still need local verification.

Historical named-client check: Codex CLI 0.154.0 discovered the shipped skill in an unrelated project's `.agents/skills/` through `skills/list`. The client's advertised default then performed bounded synthetic tasks with implicit activation, before this revision changed the skill to explicit invocation. That historical run does not verify the new policy. Other clients remain unverified. See [delivery evidence](delivery-evaluation.md).

The [packaged skill](../skills/archivebench/SKILL.md) contains the shared decision workflow. Client-specific installation details live here. Terminal users can continue directly with the command and do not need the skill.
