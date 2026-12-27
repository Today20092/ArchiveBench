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
- **Lineage unknown:** no record says what the file was made from. It may still be a copy of something.
- **Saved too little:** an earlier run tried this content and the saving was below its minimum.
- **Size on disk:** file sizes with hard links counted once. Every path stays listed, so you can relink.

A link to another copy is not a reason to remove a file. Different folders can have different rules for their copies.

## Limits

- Near-duplicates are not detected: re-encodes without a record, extracts, resized or rotated proxies and similar takes.
- Storage that a file system shares between separate files (block cloning, deduplication) is not measured.
- Hashes are not saved between runs, so large folders take as long each time.
- Linked folders and online-only files are not read. The result is then marked `incomplete`.
- `archive` and `job create` do not show this warning. Run `copies` first.
