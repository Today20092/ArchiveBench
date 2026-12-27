# Development and checks

[Back to the README](../README.md) · [Repository instructions](../AGENTS.md)

Windows is the tested platform; macOS/Linux and their hardware encoders remain experimental. CI runs on Windows and x86_64 Linux; see [what it covers](#dependencies-and-licensing). The Python package includes bundled report assets, so users do not need Node to run benchmarks or view reports.

## Run checks

From the repository root:

```powershell
uv sync --locked --python 3.15
uv run pytest -q -n 8 --dist worksteal
uv run ruff format --check .
uv run ruff check .
uv run ty check
pnpm install --frozen-lockfile
pnpm run typecheck
pnpm run build
git diff --exit-code -- archivebench/assets/report.js archivebench/assets/app.js archivebench/assets/app.css
pnpm test
node --test report/playback.test.mjs
node web/ui-check.mjs
uv build
```

`-n 8` runs eight tests at a time; use about one per two CPU threads, with 1 GB of free memory each, and leave it out while another job is being timed.

The bundle diff check matches CI: a changed bundle must be included with its source changes. After building the wheel, run the isolated installed-wheel smoke procedure in [the CI workflow](../.github/workflows/check.yml) (the “Smoke-test the installed wheel” step). It checks the installed CLI, doctor, `archivebench ui --help`, and `archivebench-ui --help` entry points independently of the checkout.

The `linux-install` CI job runs [tests/linux_install_check.sh](../tests/linux_install_check.sh) in clean containers. It installs into the home folder, so do not run it on your own machine. The FFmpeg pin and hashes in `scripts/install.sh` follow the same expiry as the Linux pin in the setup action.

[`tests/moved_archives/`](../tests/moved_archives) holds one small generated archive made on Windows and one made on Linux. Each system's tests check both. To replace one, run `uv run tests/create_moved_archive.py NEW_FOLDER ARCHIVE.zip` on a GitHub runner, not on your own computer: an archive manifest records its hardware and folders.

`node web/ui-check.mjs` checks the whole Web UI in a browser with generated footage. It also runs `web/project-check.mjs` (the Choose step) and `web/steps-check.mjs` (worst moments, health, problems and the project list); do not run those two alone.

During iteration, run a focused test file, for example:

```powershell
uv run pytest -q tests/test_fixed.py
```

Focused tests supplement the full checks above; run the full checks before completing code changes.

For report changes, also generate a synthetic demo and check it in a browser:

```powershell
uv run tests/create_demo.py
node report/browser-check.mjs
node report/stills-check.mjs runs/demo/benchmark/report.html
```

For the default fixed-comparison flow, generate `uv run tests/create_fixed_demo.py`, then run `node report/fixed-check.mjs` and `node report/stills-check.mjs runs/fixed-demo/benchmark/report.html`. These checks cover measured starting-preset export, offline charts, native stills and narrow/wide layouts. Preserve prior demo outputs when code identities change and use a fresh output folder.

The demo writes under ignored `runs/`. If an existing demo run rejects a changed runner fingerprint, preserve that run and use its saved config with a fresh output folder:

```powershell
uv run archivebench benchmark runs/demo/config.json --output runs/demo/benchmark-new
node report/browser-check.mjs runs/demo/benchmark-new/report.html
```

The browser checks use Playwright's bundled Chromium; install it once with `pnpm exec playwright install chromium-headless-shell`. On Linux, add `--with-deps` to install the system packages it needs; this uses `sudo`. Set `ARCHIVEBENCH_BROWSER` to another Chromium executable when needed. `browser-check.mjs` checks chart rendering, duration/target controls, export, the image divider, responsive layout and zero network requests.

Synthetic examples contain no personal footage. Do not present their performance figures as real camera results. Keep generated media, local configs, logs and private paths out of Git.

## Web UI source

`pnpm run build` writes `report.js`, `app.js` and `app.css` in `archivebench/assets/`. Users need no Node, and the page makes no external request, so everything it uses must be in these files.

| Part | Source | Built with |
| --- | --- | --- |
| Project list, Look, worst moments, health, problems | `web/projects/`, `web/components/ui/` | React 19, shadcn/ui on UI SDK, Tailwind 4, TanStack Query, Router and Table |
| Find Presets, Preset Library, Choose, Archive, acceptance, deletion | `web/app.js`, `web/project.js`, `archivebench/assets/app.html` | Plain JavaScript and the styles in `app.html` |

- `web/projects/main.tsx` owns the address (after `#`) and decides which screen shows. `web/app.js` shows the matching archive screen below it.
- `[data-app]` in `app.html` holds the React pages. The older rules in `app.html` stop there with `@scope`. `web/app.css` styles the inside and takes its colours from the tokens in `app.html`, so change a colour there.
- `components.json` sets up the shadcn command line. The components use `@ui-sdk/react`. Read its guides in `node_modules/@ui-sdk/react/docs/` (start with `llms.txt`) instead of guessing from another library.
- `pnpm run typecheck` checks the `.ts` and `.tsx` files under `web/` with `tsrs`.
- The page needs a browser with `@scope` and `Promise.withResolvers`.

## Remeasure optimization

These optional experiments run from a source checkout. Keep the [earlier timing baseline](roadmap.md#windows-results-on-26-december-2026) separate from new measurements.

```powershell
uv run --python 3.15 tests/compare_search.py --full-grid
uv run --python 3.15 tests/compare_search.py --stress
uv run --python 3.15 tests/time_discovery.py --compare-search
uv run --python 3.15 tests/time_discovery.py --compare-search --goal fastest
uv run --python 3.15 tests/time_discovery.py --example-4k
uv run --python 3.15 tests/measure_tradeoffs.py
```

- [Search simulation](../tests/compare_search.py) needs no FFmpeg. Without flags it runs 27 selected cases. Choose either `--full-grid` or `--stress` for the [accuracy table](roadmap.md#compare-search-accuracy). Check exact choices, misses, missing answers, false passes, false Fastest completions, section calls, simulated cost and worst excess.
- [Discovery timing](../tests/time_discovery.py) and [tradeoff measurement](../tests/measure_tradeoffs.py) generate temporary footage and need FFmpeg with libx264 and libvmaf. Run one at a time on an otherwise idle machine. Record the revision, machine, tools, workload, errors and missing saves.
- Discovery defaults to the [pack versus single goal comparison](roadmap.md#repeat-the-synthetic-comparison). `--compare-search` runs the default and three Bayesian policies in eight balanced orders, first cold and then with the same runs cached. `--goal` accepts `smallest` (default) or `fastest`. Compare paired changes through validated save and reload, alongside the selected quality, sample bytes and encode seconds. A cached replay may have no new first pass.
- `--example-4k` compares all four searches once per phase on 60 seconds of generated 3840×2160 video. It uses three 10-second tuning sections. Four-hour projections exclude scoring, audio and verification. One order cannot establish a speedup.
- [Analysis tool comparison](../tests/measure_analysis_tools.py) checks FFmpeg's analysis filters against generated defects. Its modes, limits and results are in the [research note](research/2026-12-26-analysis-tool-reuse.md). It also needs libx265 and libvidstab. Run its `timing` mode alone.
- `measure_tradeoffs.py` takes no options. It measures seven fixed controls on six patterns with three timings each. Check 42 trials and 126 timings. The 30 read-and-analyze calls exclude HTTP and rendering. Check both curves and choices at tolerances 0, 0.5 and 1. Fixed results cannot validate a choice. Generated patterns cannot establish variation across cameras.

## Pull request documentation review

Before creating or merging a PR:

1. Add a documentation task to the GitHub issue or PR checklist. For substantial changes to commands, defaults, installation, workflows or safety behavior, assign a documentation subagent to review the final diff and update `README.md` and affected guides. If subagents are unavailable, perform and record this review directly.
2. Keep the README's overview, quick start and navigation aligned with the shipped behavior; put detailed instructions in linked guides. Verify command examples, relative links, job paths, supported formats and limitations. Distinguish features on `main` from published release contents.
3. Include documentation changes in the feature PR. If a separate documentation PR is necessary, link both PRs and merge the documentation before or with the feature. A separate PR is optional.
4. Record the reviewed documents and checks in the PR description. When no documentation changes are needed, record the reason. Repeat the review when the final scope changes; finish only when each user-facing change is covered by the README or an accurate linked guide.

## Dependencies and licensing

GitHub CI runs these checks on Windows and Linux (`ubuntu-latest`) with Python 3.15 and a checksum-verified full FFmpeg 8.1.2 build. Formatting, lint, types (Python and TypeScript) and the bundle diff run on Windows only: one system is enough, and there `ty` also reads the Windows-only code. The report, Web UI and wheel checks run in the `source` jobs on both systems: `report` creates a fresh synthetic benchmark and checks the offline report, and `app` checks the Web UI and installs the built wheel in isolation. The Python tests run side by side in each `tests` job, with the files shared between three jobs on Windows, which starts processes slowly, and one on Linux. Local hardware results still need their own probes; CI does not certify a GPU, a Linux desktop, real footage or an editor workflow.

The [setup action](../.github/actions/setup/action.yml) pins both FFmpeg builds. Linux uses a GPL 8.1.2 build from [BtbN/FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds), which deletes daily builds after 14 days but keeps the last build of each month for two years. Pin only a month-end build, take its hash from that release's `checksums.sha256`, and replace the current pin (`autobuild-2026-08-31-13-27`) before August 2028.

The [package manifest](../pyproject.toml) records the Python requirement and development tools. Encoder controls live in `archivebench/encoders.py`; changes affect restart fingerprints. Follow the [agent workflow](agent-workflow.md) when operating a benchmark.

ArchiveBench uses the [MIT license](../LICENSE) and does not redistribute FFmpeg. Anyone redistributing FFmpeg must comply with that build's licensing. See the [third-party notices](../THIRD_PARTY_NOTICES.md).
