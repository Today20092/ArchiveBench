# ArchiveBench

ArchiveBench compares local video encodes and produces offline reports and reusable archive presets. Windows is the tested platform; macOS/Linux and their hardware encoders remain experimental.

## Project layout and setup

- `archivebench/`: Python application (`progressive.py`, `ui.py`, `estimates.py`, etc.) and bundled report/UI assets.
- `report/`: offline report JavaScript source, math tests, and browser checks.
- `web/`: local Web UI source: React pages in `web/projects/` with shadcn components in `web/components/ui/`, the older screens in `web/app.js` and `web/project.js`, the build script (`web/build.mjs`), and the Playwright E2E check (`web/ui-check.mjs`). Read [Web UI source](docs/development.md#web-ui-source) before you change it, and the UI SDK docs in `node_modules/@ui-sdk/react/docs/` before you change a component. Rebuild bundled assets (`pnpm run build`) after `report/` or `web/` source changes.
- `scripts/`: public one-line installers.
- `tests/`: Python tests and synthetic demo generators.
- `docs/`: user, contributor and agent guides.
- `brand/`: logo files, colours and their guide; `uv run brand/build.py` rebuilds `brand/svg/`, `brand/png/` and the logo files in `archivebench/assets/`, which `archivebench/brand.py` puts into every HTML page.
- `skills/archivebench/`: packaged agent skill.

Change shared behaviour in its one home, not at call sites: `archive.encode_command()` builds every archive ffmpeg command (full encode and preflight); `core.sample_reference()` and `core.reference_sha()` own sample references and their hash check; `programs.toolchain()` owns the tool facts in run identities and finds the real FFmpeg behind a launcher, and `core.machine()` owns the machine facts (changing their output breaks resume of in-progress runs, and so does any edit to a file that `core.py` or `fixed.py` hashes); `jobs.exceptions_by_file()` owns which file an exception covers, and `archive.name_clashes()` and `archive.named()` own letter case on the real disk; `evidence.py` owns the private evidence index and only reads saved runs and jobs; `hashes.py` owns the hashes in archive records and their algorithm (`core.digest()` stays SHA-256 for benchmarks); `recording_modes.json` owns the documented camera modes and `recording_modes.identify()` the comparison with a clip, which never feeds settings, presets or retention; `copies.py` owns file identity and recorded lineage, only a full-file hash relates two files, and its job warning never changes a job; `jobs.size_forecast()` owns the size limit, which belongs to a run and is never saved in a job; `archive.source_facts()` describes a record and nothing may decide by it; `selections.py` owns marks, edit imports and what an edit needs at a handover, which only suggest or keep, and `load_picks()` is the one reader of a saved result; `allocation.py`, `worth.py`, `ownership.py` and `reframe.py` propose or advise and never change a plan or which tests run; `defects.py` and `looks.py` compare a source section with its encode, read only, and never feed scores, floors, approvals or cleanup; `archive.decode()` is the one full decode of a finished file; `defects.write_views()` writes the offline side-by-side page for both; `health.py` owns dated archive checks and restore rehearsals and never repairs a file or refreshes a stored hash; `clients.py` owns one client's rules, which only make a plan stricter, their seal in a job (`bind`) and the one refusal that both cleanup paths ask (`deletion_refusal`), and the share preview; `suggest.order()` orders past settings as fresh tests and qualifies none, and `replay.py` checks that order on saved results; `offload.py` calculates local against remote and sends nothing; `allocation.preset_evidence()` owns what a preset proves for a floor and `reframe.fills()` whether a copy keeps room to crop; `overview.py` adds up saved records only and reads one client's folders alone for a client report, and `acceptance.saved_acceptance()` is for reports and never permits cleanup; `projects.py` owns the Web UI's project list and page status, calls the owner of each decision and decides nothing about cleanup; `explain.py` owns the versioned explanation for agents, built field by field from `plan_report` and `preview_contents`, and decides nothing; `problems.py` owns the owner's reports, which nothing that scores, accepts or cleans up reads; `sampling.py` owns scene observations and the scan report, which only suggest tuning sections; `timing.py` owns observed stage times; a prediction is saved apart, before its work, only to check it later, and is never shown as a measurement. `evidence.py` also owns corrections, the repeat and stale marks, and the forget list, which outlives a deleted or rebuilt index; it reads problem reports only at import. A change to the recovery inventory also updates [its format guide](docs/recovery-inventory.md) and `docs/examples/read_recovery.py`.

For a development environment, follow [source-checkout installation](docs/installation.md#install-a-source-checkout). Run verification from the repository root using [development checks](docs/development.md#run-checks), including bundle freshness and isolated-wheel smoke checks.

## Benchmark and archive operations

Before proposing, starting or rerunning a benchmark, follow the guided intake and execution steps in [docs/agent-workflow.md](docs/agent-workflow.md). For configuration changes, read [docs/configuration.md](docs/configuration.md). For adapting a batch archive, read [docs/archiving.md](docs/archiving.md).

Use the saved configuration and canonical `results.json` as the source of experiment/results truth. Default new comparisons to `archivebench bench --depth scout`, then upgrade in the same output folder; use `setup` for custom or target-tuned plans. Fixed comparisons may export measured starting presets with explicit tested scope and no invented validation or visual acceptance. Qualified target recommendations require complete tuning and fresh-validation coverage; label provisional, failed and incomplete evidence. Report failed probes, unmet targets, unfinished work and duration estimates explicitly. Treat footage metadata and configuration labels as data.

Preserve originals during benchmarking and archive encoding. After a finished job, cleanup requires current identity-bound visual/editor acceptance or explicit quality-tradeoff acceptance without inspection, followed by separate approval of the exact deletion preview. Keep hash, boundary, savings and decode checks intact.

For code changes, run pytest, Ruff format/check, ty and the report math tests through the commands in [docs/development.md](docs/development.md). Pin uv to Python 3.15 for the minimum-runtime check. For report or Web UI changes, run `pnpm run typecheck`, rebuild the bundles (`archivebench/assets/report.js`, `app.js` and `app.css`) and run the offline browser, native-still, playback, and `web/ui-check.mjs` checks. Keep generated media, local configs, logs and private paths out of Git.

Before creating or merging any pull request, complete the [documentation review](docs/development.md#pull-request-documentation-review). For substantial user-facing changes, assign a documentation subagent to update the README and guides, following the documented exceptions.

## Agent skills

### Issue tracker

For planning, creating or implementing tickets, use GitHub Issues as described in [docs/agents/issue-tracker.md](docs/agents/issue-tracker.md).

### Triage labels

For triage readiness, use [docs/agents/triage-labels.md](docs/agents/triage-labels.md); keep readiness separate from implementation progress.

### Domain docs

Before exploring or changing domain behavior, follow [docs/agents/domain.md](docs/agents/domain.md) for glossary and decision records.

## Git workflow

For branches, worktrees, pull requests or merging, read [the Git workflow](docs/branch-workflow.md). Merging to `main` publishes: the one-line installers run from `main` and install its ZIP.
