# Room to reframe later

[Back to the README](../README.md)

Before you make a clip smaller, check whether a future crop still fits. `reframe` reads each clip and changes no file.

```powershell
archivebench reframe D:/Footage --delivery 1080x1920 --compare 1440p 1080p
```

| Option | Meaning |
|--------|---------|
| `--delivery WxH` | The picture size you want to deliver later. |
| `--position X Y` | Where the crop is centred, as shares of the picture as played. `0.5 0.5` is the middle. |
| `--compare SIZE...` | Smaller sizes to set beside the source: `2160p`, `1440p`, `1080p`, `720p`. Without it you see the source size only. |
| `--keep FILE` | A protected original, as its path inside the folder. It is carried unchanged. Repeat for more files. |
| `--preset PRESET.json` | A measured preset, for a forecast of bytes. One per picture size; repeatable. |
| `--preview FOLDER` | Write stills of one clip (not a folder) into this folder. |
| `--at SECONDS` | Where the stills are taken. Default: the start. |

The output is JSON. For a 3840×2160 clip and a 1080×1920 delivery:

| Size | Fills without enlarging | Zoom | Room to move (x, y) |
|------|-------------------------|------|---------------------|
| source | yes | 1.125 | 2760, 240 pixels |
| 1440p | no, enlarged 1.33× | 0.75 | none |
| 1080p | no, enlarged 1.78× | 0.5625 | none |

- `zoom`: how far a crop of the delivery's shape can tighten before it is enlarged. Below 1, the delivery needs enlarging.
- `crop`: the largest such crop, in pixels of that size. With `--position` it includes its top left corner.
- `move`: how far a crop of exactly the delivery size can travel. `null` when none fits.
- `lost`: what the size gives up against the source, as shares of pixels and zoom, and pixels of travel.

Sizes are as played: after the container crop box, the pixel shape and rotation. A smaller size is the one a preset with that resolution would give.

A clip is **carried**, with no smaller size, when it is protected, already smaller than the delivery needs, or a portrait file for a portrait delivery. A clip is **unresolved** when its geometry cannot be read, such as a file with two video streams.

## Bytes saved

Each size has an `estimate`. A preset counts for the size it was measured at: one with original size for `source`, one limited to `1080p` for `1080p`.

```powershell
archivebench reframe D:/Footage --delivery 1080x1920 --compare 1080p --preset SAME-SIZE.json --preset SMALL.json
```

`output_bytes` and `saved_bytes` are forecasts from the preset's own measurements. Without such a preset they are `null`, with `unknown_because`. `measured_footage: false` means the preset measured another kind of footage. `kept_because` names a rule that would keep the original anyway.

## Preview the crop

```powershell
archivebench reframe D:/Footage/C0001.MP4 --delivery 1080x1920 --compare 1080p --preview D:/Stills --at 12
```

It writes one PNG per size: the largest crop of the delivery's shape at your position, scaled to the delivery size. Compare `source` with the smaller size to see the softness that enlarging adds. A smaller size is only scaled, not encoded, so compression damage does not show. HDR and log pictures are not converted and can look flat. It never replaces a file; if one of the names exists, it writes nothing. Look at text, faces, fine detail and dark gradients yourself.

## Limits

- It does not judge quality, text, faces or detail. A still shows one moment, not motion or playback.
- A size shown here can still be refused by the archive job's own checks, such as for HDR footage.
- A folder lists the same clips as `scan`: proxy and archive folders are left out.
