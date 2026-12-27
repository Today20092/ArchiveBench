# Check past-result ordering on saved results

[Back to the README](../README.md)

`archivebench replay` asks whether [`suggest`](suggestions.md) would have ordered one client's earlier work well. It reads the [evidence index](evidence-index.md), encodes nothing and changes nothing.

```powershell
archivebench replay --scope "Client A" --goal smallest
archivebench replay --scope "Client A" --goal fastest --floor 93
```

It takes the projects in time order. For each one it hides that project and everything later, asks for the order, and counts the tests needed to reach the best setting measured in that project. It does this three times with the same goal, floor and settings:

| Order | History |
| --- | --- |
| `none` | No history: the settings in random order |
| `one` | The latest earlier project |
| `all` | Every earlier project |

The result is JSON. `tests` is the expected number, because settings without a suggestion are taken in random order. `none` is not what `bench` does without history.

## What counts

- A project is every benchmark record that shares a source file, a run or one encode. Archive jobs are not projects.
- A project whose sections do not all record their source file cannot be kept apart from others, so it is neither replayed nor used as history. Fixed and target-tuned runs are like this.
- The candidate settings are those the project measured: on every tuning section, or with a score below the floor. Others are counted in `partly_measured`.
- A project that cannot be replayed stays in `counts.cannot_replay` with its reason. `failed_or_unfinished` counts its failed and unfinished trials.
- With fewer than 10 projects that received suggestions, `verdict` is `cannot decide`.

## Limits

- "Best measured there" is not the true best. A setting that the project never tested may be better.
- `unmeasured_suggestions_skipped` counts suggestions passed over because the project never measured them. A real test of them would cost time, so `tests` can flatter the history.
- Time order is import order. The index does not record when a run was measured, and records imported in the same second are no history for each other. Import projects one at a time, oldest first.
- A trimmed or re-encoded copy of footage is not recognised as the same footage.
- The result shows no speed-up. It only describes saved results.
