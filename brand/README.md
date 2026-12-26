# ArchiveBench brand

<p align="center"><img src="png/social.png" width="640" height="320" alt="The ArchiveBench symbol and name in white on green, above the words Find the right video compression settings."></p>

The brand is one symbol, one name and two greens. The symbol is the same corner three times, about half the size each time: the same video, taking less space.

Write the name as ArchiveBench. The command is `archivebench`.

## Choose a file

| Use | File |
| --- | --- |
| README, website or document on a light background | [lockup-color.svg](svg/lockup-color.svg) or [PNG](png/lockup.png) |
| The same on a dark background | [lockup-reverse.svg](svg/lockup-reverse.svg) |
| One colour only | [lockup-black.svg](svg/lockup-black.svg), [lockup-white.svg](svg/lockup-white.svg) |
| Name without the symbol | [color](svg/wordmark-color.svg), [reverse](svg/wordmark-reverse.svg), [black](svg/wordmark-black.svg), [white](svg/wordmark-white.svg) |
| Symbol, 32 px and larger | [color](svg/symbol-color.svg), [reverse](svg/symbol-reverse.svg), [black](svg/symbol-black.svg), [white](svg/symbol-white.svg) or [PNG](png/symbol.png) |
| Symbol, 24 px and smaller | [color](svg/symbol-small-color.svg), [reverse](svg/symbol-small-reverse.svg), [black](svg/symbol-small-black.svg), [white](svg/symbol-small-white.svg) |
| Avatar | [avatar.png](png/avatar.png), 1024 × 1024, safe to crop to a circle |
| Browser tab | [favicon.svg](svg/favicon.svg) and [favicon.ico](png/favicon.ico) |
| GitHub social preview | [social.png](png/social.png), 1280 × 640 |

The small symbol has a thicker middle step and wider gaps, so the three pieces stay separate.

## Colour

| Role | Light background | Dark background |
| --- | --- | --- |
| Green: the two steps | `#0a654b` | `#74dbb9` |
| Leaf: the last block | `#3fb48f` | `#c4f2e2` |
| Lettering | `#14202b` | `#eaf0f5` |

The two main greens are the accent colours of the Web UI. On light backgrounds, leaf is for shapes only, because it is too light for text. The browser tab icon uses `#1c9a75`, which shows on light and dark tabs.

## Type

The name is Instrument Sans SemiBold with letters set slightly tighter. The line on the social preview is Instrument Sans Medium. The typeface uses the SIL Open Font License. All lettering here is saved as shapes, so nobody needs to install a font.

## Placement

- Leave clear space of at least half the symbol's height on every side.
- Keep the lockup at least 120 px wide and the symbol at least 16 px high.
- Keep the shapes, colours and spacing as they are in the files.

## Change it

Edit the colours or symbol in [build.py](build.py), then run this from the repository root. It rewrites every file in `svg/` and `png/`, and the `logo.svg` and `favicon.svg` that the app and its reports use from `archivebench/assets/`.

```sh
uv run brand/build.py
```

The lettering is stored in [paths.json](paths.json), which [lettering.py](explorations/lettering.py) writes. The options we looked at first are in [explorations](explorations/).
