# Find existing copies

`copies` shows which files in a folder are identical and which ones an archive record shows are already compressed copies. It only reads.

```console
archivebench copies D:/Projects/Finished
archivebench --json copies D:/Projects/Finished --records E:/Archive --records D:/Recovery/day1
```

An `archive-manifest.json` inside the folder is read automatically. Use `--records` for an archive output folder or a [recovery folder](archiving.md) that is somewhere else.

## What the result means

- **Identical:** equal full-file hashes. Only files of equal size are compared this way. A name, size, date, bitrate or picture never makes two files identical.
- **Already a compressed copy:** the file has the content that an archive record names as an output. It may have been renamed or moved. The warning names the oldest recorded source that still exists, if there is one.
- **Not proven:** two records use different hash algorithms (SHA-256 before BLAKE3), so their hashes cannot be compared. `copies` reads the file between them, when it still exists, with both algorithms and then joins the records. When that file is gone or changed, the warning names the other record under `unproven` and says that the link is not proven. An equal size only shows where to look.
- **Lineage unknown:** no record says what the file was made from. It may still be a copy of something.
- **Saved too little:** an earlier run tried this content and the saving was below its minimum.
- **Size on disk:** file sizes with hard links counted once. Every path stays listed, so you can relink.

A link to another copy is not a reason to remove a file. Different folders can have different rules for their copies.

## The warning in a job

`job create` and `job inspect` warn when a selected file is already a compressed copy, and when the same content is selected twice. The warning names the record and the first original it knows. It is only a warning: nothing is skipped or changed, and the job file is the same as without it. `job run --execute` does not repeat it.

```console
archivebench job create project-job.json --source D:/Projects/New --output E:/New --preset preset.json --records E:/Archive
archivebench job inspect project-job.json --records E:/Archive
```

- Records inside the project and in the job's destination are read automatically. Name others with `--records`; without that, a copy taken from an archive elsewhere stays unknown.
- A file is read whole only when its size equals a recorded copy, or when its size and three short samples equal another selected file. A hash that a record already holds for the same path, size and samples is used again. Until then, `create` and `inspect` each read such a file.
- `--json` returns the result under `summary.copies` of `job inspect`, and as text in `warnings` of `job create`. `unchecked` lists what could not be compared, such as a damaged record or one without file sizes. Use `copies` for those.
- The job does not check that the original still exists or read other files to join records. `copies` does.

## Limits

- Near-duplicates are not detected: re-encodes without a record, extracts, resized or rotated proxies and similar takes. A part, rotated or rewrapped copy has another hash than its source, so nothing is proven about it, even when the source has a record.
- Storage that a file system shares between separate files (block cloning, deduplication) is not measured.
- Hashes are not saved between runs, so large folders take as long each time.
- Linked folders and online-only files are not read. The result is then marked `incomplete`.
- Records without file sizes, such as recovery inventories, join records of another algorithm only when the file between them still exists; they never cause a "not proven" note.
- The older `archive` command does not show this warning. Run `copies` first.
