# Keep each client's rules and results apart

[Back to the README](../README.md)

Use this when you archive for several clients. You write down what one client requires, check a plan against it, and see exactly what would leave your computer before you share anything.

Everything is local: no account, server or network.

## Write the rules

One JSON file per client. Keep it private, because it names the client.

```json
{
  "type": "client-rules",
  "version": 1,
  "client": "Client A",
  "rules": [
    {"rule": "keep_originals", "value": true},
    {"rule": "no_fewer_pixels", "value": true},
    {"rule": "minimum_vmaf", "value": 95},
    {"rule": "no_sharing", "value": true}
  ]
}
```

| Rule | What it refuses |
| --- | --- |
| `keep_originals` | A cleanup preview that would delete any original |
| `no_fewer_pixels` | A preset, or an exception for one file, that limits the picture size |
| `minimum_vmaf` | A preset whose weakest measured VMAF is lower (0 to 100) |
| `no_sharing` | `client share`, also with an approved preview |

- **A rule only makes a plan stricter.** It never allows something ArchiveBench refuses. `false`, or leaving a rule out, adds no limit.
- **Two rules that disagree** are listed under `conflicts`, and the stricter one applies.
- **An unknown rule, a wrong value or an unreadable file stops the command** and says why. Nothing is checked or shared.

`client` is the scope name in the [evidence index](evidence-index.md).

## Check a plan

```powershell
archivebench --json client check project-job.json --rules client-a.json
archivebench --json cleanup --output "E:\Archive\Launch" > cleanup.json
archivebench --json client check cleanup.json --rules client-a.json
```

| `verdict` | Meaning |
| --- | --- |
| `fits` | No rule is broken and none is unknown |
| `refused` | At least one rule is broken; `findings` names it, and the file for an exception |
| `unknown` | The plan does not prove a rule. Do not treat it as a yes |

The command ends with exit code 1 unless the verdict is `fits`.

- `minimum_vmaf` needs a preset with a finished validation. A starter preset, or a picture size that nobody measured, gives `unknown`. A pass covers the preset's test footage only, not this client's clips.
- A cleanup preview does not hold the encoder settings, so with `minimum_vmaf` or `no_fewer_pixels` it gives `unknown`. Check the job of that archive for these.

**This is a check, not a lock.** `job run`, `cleanup` and the Web UI do not read the rules. Run the check before you approve either one.

## Share reviewed observations

First [import](evidence-index.md#import-and-look) the client's runs. Then:

```powershell
archivebench --json client share --rules client-a.json --output shared.json
archivebench --json client share --rules client-a.json --output shared.json --execute --preview-id ID_FROM_THE_PREVIEW
```

The first command is a preview and writes nothing. `file` is the exact content, `fields` lists every field, and `left_out` lists what stays private. The second command writes that content to a new file. If the client's evidence changed since, the id no longer fits and you must preview again. ArchiveBench sends the file nowhere.

Only encodes from benchmark runs that someone accepted or rejected in a visual review are included. `not_reviewed` counts the others.

| Shared | Left out |
| --- | --- |
| Encoder, effort, quality, pixel format, picture size | Client name, file and folder names |
| VMAF and VMAF p5, rounded down to one decimal | Frames, media, notes, reviewer names |
| Scoring backend and how many frames were scored | Hashes, document ids, exact sizes and times |
| Accept and reject decisions, and which fields a person corrected | Footage sections, computer, tool builds, archive jobs |

- A corrected fact is shared as corrected and named in `corrected`. A withdrawn correction does not count.
- Rounding makes it hard to match a file to its footage, not impossible. Someone who has the same clip and repeats the encode can find the same rounded scores.
- The settings in the file are a starting point for another project, not proof for it.
- **You cannot take a shared file back.** After you [forget a client](evidence-index.md#delete-one-client), nothing more can be shared about them, but files you already gave away remain.

## What stays apart, and what does not

Another client's evidence never changes a list, export, share preview, forget preview or plan check of this client, also when both have the same footage and file names.

These are not separated by client:

- `evidence list` without a scope, and `export --all-scopes`, show every client. Do not send their output to one of them.
- If you forget a client and import the same footage for another one, the import is refused and says that this evidence was forgotten with another scope.
- Correction ids are numbered across the whole index, so a gap shows that other corrections exist.
- [Learned timing](timing.md) and your eye profile belong to the computer and to you. They learn from every client's work.
- Anyone who can open your user folder can read every client's evidence. There are no accounts or team roles.
