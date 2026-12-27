# Git workflow

`main` is the only long-lived branch. Each task gets its own branch and pull request into `main`; there is no integration branch and no stacked PRs.

## Work on a task

1. Work in a worktree the host manages, based on current `origin/main`. A T3 Code thread on the main checkout moves itself with `t3_worktree_handoff` before editing; the project's worktree script runs `uv sync` and `pnpm install --frozen-lockfile`. Without host worktree tools, use `git worktree add` and run both.
2. Commit work in progress instead of using `git stash`: stashes are shared by every worktree.
3. Make the change and run the checks in [development](development.md) and complete the [documentation review](development.md#pull-request-documentation-review).
4. End every code task with a commit and a pull request to `main`, without being asked. Opening a PR is safe; only a merge changes `main`, and a merge publishes to everyone who runs the [one-line installers](installation.md#one-line-installer-recommended).
5. The `source` checks run on the PR. Watch them and fix failures until they pass. To merge without waiting, queue it with `gh pr merge --auto --merge`; GitHub merges once the required checks pass.
6. Merge only when the user asks, with a merge commit.

Fetch before choosing a base. Use `git pull --ff-only` to advance a local `main`; inspect divergent histories and merge deliberately. Never force-push `main`.

## What runs where

| Event | Effect |
| --- | --- |
| Pull request, push to `main` | [Check](../.github/workflows/check.yml) runs formatting, lint, types and the bundle diff on Windows, and tests, report, Web UI and package checks on Windows and Linux |
| Monthly | [Dependabot](../.github/dependabot.yml) opens one grouped minor-and-patch PR per ecosystem; majors one PR each. [Auto-merge](../.github/workflows/dependabot-auto-merge.yml) queues minor and patch PRs; majors wait for a person |

Releases are separate; see [release notes](release-notes.md).

## Repository controls

`main` requires a pull request, the `ci-ok` check (it passes when the four `source` jobs (`report` and `app` checks on Windows and on Linux) and the four `tests` jobs (three on Windows, one on Linux) pass, or are skipped because a PR touched only docs) and resolved conversations; rules apply to administrators, and force pushes and deletion are blocked. It does not require branches to be up to date, because the push to `main` runs every check again. Merge `main` into the branch first when both changed the same area, and always for changes to archiving, cleanup or approvals: the one-line installers install `main`. Auto-merge is allowed and merged branches are deleted automatically.

`ci-ok` also waits for the `linux-install` jobs, which run the one-line installer in clean Linux containers. On a pull request they run only when the installer, the dependencies or the workflows change; every push to `main` runs them.

## Cleanup

GitHub deletes a merged PR's branch. Remove the task's worktree through the host (or `git worktree remove`) once it has no uncommitted or unmerged work.
