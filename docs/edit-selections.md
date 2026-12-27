# Mark footage and see what an edit uses

[Back to the README](../README.md) · [See what a project holds](project-contents.md) · [Archive guide](archiving.md)

`archivebench selections` shows what your marks, and one timeline from your editor, say about each file in a project folder. It writes nothing, starts no job and approves no deletion. The Web UI does not have it yet.

```powershell
archivebench selections PROJECT --edit film.otio
archivebench selections PROJECT --marks marks.json --edit film.otio
archivebench --json selections PROJECT --marks marks.json
```

## Your marks

Marks are in a small JSON file that you write, or that an agent writes for you:

```json
{
  "type": "archivebench-selections",
  "version": 1,
  "rules": { "reusable": "smaller" },
  "marks": [
    { "path": "Day 1/C0001.MP4", "mark": "protected_original", "source": "person" },
    { "path": "Day 1/C0002.MP4", "mark": "reusable", "source": "person" }
  ]
}
```

`path` is the path inside the project folder, with `/` between folders and the same upper and lower case. Each file has one mark:

| Mark | Use it for |
| --- | --- |
| `protected_original` | A file that must stay as it is |
| `select` | A shot you chose |
| `reusable` | Footage you may use again |
| `reference` | A file you only look at |
| `can_be_made_again` | A file you can render or generate again |

## When a mark changes a plan

- `protected_original` always gives `keep`.
- Any other mark changes nothing until you add a rule for it. A rule gives one of the [normal choices](project-contents.md#choose-what-changes): `keep`, `smaller` or `fewer-pixels`. There is no choice that deletes a file.
- Only marks with the source `person` follow your rules. Marks from an edit have the source `imported edit` and are suggestions. To use one, change its source to `person`.
- A file that an unclear clip could mean stays unchanged, even if your rule says something else. To use your rule, fix the clip in the editor and export again, or leave out `--edit`.

The command ends with an `archivebench contents` command that has a `--pick` for each file. Run it to see the result, then create a job as usual. A file without a pick still follows the options you add there, such as `--prefer`.

When the list is long, the command has `--picks SELECTIONS.json` instead, because Windows limits the length of a command. Save the result first, then run the command with the name of your file:

```powershell
archivebench --json selections PROJECT --marks marks.json > selections.json
archivebench contents PROJECT --picks selections.json
```

`archivebench job create` takes `--picks` too. A saved result works only for the folder it was made for.

To save the marks together with the suggestions, save the `--json` result and pass that file to `--marks` later. A mark for a file that is not there stays in the list, and the result names it.

## The edit

`--edit` reads one OpenTimelineIO file (`.otio`), up to 32 MiB. DaVinci Resolve and Adobe Premiere can export this format. ArchiveBench reads the timeline and nested edits inside it, and leaves the editor's project alone.

Each file is then one of these:

| Result | Meaning |
| --- | --- |
| Used in this edit | A clip surely uses this file. It is suggested as `select` |
| Possibly used; unresolved | A clip could mean this file, so it stays unchanged |
| Unused in this edit | No clip points to it |

**Unused in this edit never means low value.** An export can hold only a part of your work, and a shot can matter for the next film. ArchiveBench never suggests a mark for an unused file.

## Hand a project over

With `--edit`, the result also shows what the edit needs, so that you can check it before you give the project to another editor or archive it:

- **Used parts and handles.** For each used file, the frames that clips use, counted from the start of the file, and the spare frames before and after them. They are unknown when the export leaves out the length or start of the media, or gives them in another frame rate.
- **Clips outside their file.** A clip asks for frames that its media does not have. Relink it in the editor.
- **Files beside a clip.** Captions, looks, separate sound and camera metadata in the same folder with the clip's name. Keep them together with the clip.
- **Look files.** Each LUT that the export names, and whether a file with that name is in the project folder. Editors can leave LUTs out of an export, so an empty list does not prove that the edit has none.
- **Missing files.** Unresolved clips that are not in the project folder, such as music on another drive. In `--json`, `type` is `audio` for sound files.

`--json` holds the whole list in one file, with your marks. It contains file names and folder paths, so check it before you share it.

## How a clip finds its file

1. The full path in the edit is the same as a file in the project folder.
2. If not, exactly one file has the same name, and its timecode, frame rate and number of frames are all the same as in the edit.

Everything else is unresolved, with a reason:

- only the name matches, or two files have the name
- the clip has a speed change
- the clip is offline, or its file is not in the project folder, such as music on another drive
- the clip uses a proxy; the full-size clip with its name stays unchanged too
- a part of the scan failed, so another file could have the name

ArchiveBench compares paths in the edit as text. It never opens them, because an edit from someone else could point anywhere. So "not in this project folder" does not say whether the file still exists.

Drop-frame timecode is counted correctly at 29.97 and 59.94 frames per second. Sound files have no video timecode here, so they need the same path.

Limits: speed changes that the editor leaves out of the export cannot be seen. The reader is tested with generated timelines, not yet with a real export from Resolve or Premiere.

## Selections from Cutdown

Cutdown can export its selects as OpenTimelineIO. Use that file with `--edit`. ArchiveBench does not read Cutdown's CSV report: the report names each clip without its folder, and two cameras can use the same name.

## Why OpenTimelineIO

| Format | Path to the file | Safe to read with Python alone |
| --- | --- | --- |
| CMX3600 EDL | None in the standard format, only a short reel name and sometimes a clip name in a comment. The frame rate is missing too | Yes |
| FCPXML | Full file URL for each asset, with exact times | Needs care: XML entities must be blocked |
| OpenTimelineIO | Full path or URL for each clip, with the start, length and frame rate of the media | Yes, it is JSON |

FCPXML and OpenTimelineIO give equally good paths. OpenTimelineIO was chosen because editors on Windows can export it, it is plain JSON, and it marks speed changes and offline media by type.

Sources: [Cutdown exports](https://cutdown.app/help/exporting/), [OpenTimelineIO file format](https://github.com/AcademySoftwareFoundation/OpenTimelineIO/blob/main/docs/tutorials/otio-serialized-schema.md), [FCPXML asset](https://developer.apple.com/documentation/professional-video-applications/asset), [OTIO in Premiere](https://community.adobe.com/announcements-732/now-released-otio-import-and-export-311699), [OTIO export in Resolve 18.5 and later](https://github.com/AcademySoftwareFoundation/OpenTimelineIO/wiki/AWS-Picchu-Edit-OTIO-Conversion-Notes).
