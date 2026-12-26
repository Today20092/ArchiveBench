# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow>=11", "resvg-py>=0.2"]
# ///
"""Build every ArchiveBench brand file from the locked artwork. Run: uv run brand/build.py"""

import io
import json
from pathlib import Path

import resvg_py
from PIL import Image

HERE = Path(__file__).parent
PATHS = json.loads((HERE / "paths.json").read_text(encoding="utf-8"))
GREEN, LEAF, INK = "#0a654b", "#3fb48f", "#14202b"
GREEN_DARK, LEAF_DARK, PAPER = "#74dbb9", "#c4f2e2", "#eaf0f5"
# One green that shows on both light and dark browser tabs, because an .ico cannot follow the theme.
TAB = "#1c9a75"

# Two steps and the last block, on a 96 unit square.
SYMBOL = (
    "M17 12H64A20 20 0 0 1 84 32V79A5 5 0 0 1 79 84H63A5 5 0 0 1 58 79V39.5"
    "A1.5 1.5 0 0 0 56.5 38H17A5 5 0 0 1 12 33V17A5 5 0 0 1 17 12Z"
    "M16 46H39A11 11 0 0 1 50 57V80A4 4 0 0 1 46 84H42A4 4 0 0 1 38 80V59.5"
    "A1.5 1.5 0 0 0 36.5 58H16A4 4 0 0 1 12 54V50A4 4 0 0 1 16 46Z",
    '<rect x="12" y="66" width="18" height="18" rx="5"',
)
# For 24 px and below: every edge lands on a whole pixel at 16 px, and the middle step is thicker.
SMALL = (
    "M10 6H68A22 22 0 0 1 90 28V86A4 4 0 0 1 86 90H70A4 4 0 0 1 66 86V31.5"
    "A1.5 1.5 0 0 0 64.5 30H10A4 4 0 0 1 6 26V10A4 4 0 0 1 10 6Z"
    "M9 42H41A13 13 0 0 1 54 55V87A3 3 0 0 1 51 90H39A3 3 0 0 1 36 87V61.5"
    "A1.5 1.5 0 0 0 34.5 60H9A3 3 0 0 1 6 57V45A3 3 0 0 1 9 42Z",
    '<rect x="6" y="72" width="18" height="18" rx="4"',
)
SQUARE = (0, 0, 96, 96)


def symbol(steps, block, art=SYMBOL):
    return f'<path fill="{steps}" d="{art[0]}"/>{art[1]} fill="{block}"/>'


def name(ink):
    return f'<path fill="{ink}" d="{PATHS["name"]["d"]}"/>'


def lockup(steps, block, ink):
    """The symbol stands on the baseline and is as tall as the capitals."""
    return f'<g transform="translate(-116 -84)">{symbol(steps, block)}</g>{name(ink)}'


def svg(body, box, title="ArchiveBench"):
    x, y, w, h = box
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x:g} {y:g} {w:g} {h:g}" '
        f'width="{w:g}" height="{h:g}" role="img"><title>{title}</title>{body}</svg>\n'
    )


def png(text, width):
    data = resvg_py.svg_to_bytes(svg_string=text, width=width)
    return Image.open(io.BytesIO(bytes(data))).convert("RGBA")


def save(file, text):
    path = HERE / "svg" / file
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


left, top, right, bottom = PATHS["name"]["box"]
WORD = (left, top, round(right - left, 2), round(bottom - top, 2))
LOCKUP = (-104, top, round(right + 104, 2), round(bottom - top, 2))

for kind, (steps, block, ink) in {
    "color": (GREEN, LEAF, INK),
    "reverse": (GREEN_DARK, LEAF_DARK, PAPER),
    "black": ("#000",) * 3,
    "white": ("#fff",) * 3,
}.items():
    save(f"symbol-{kind}.svg", svg(symbol(steps, block), SQUARE))
    save(f"symbol-small-{kind}.svg", svg(symbol(steps, block, SMALL), SQUARE))
    save(f"wordmark-{kind}.svg", svg(name(ink), WORD))
    save(f"lockup-{kind}.svg", svg(lockup(steps, block, ink), LOCKUP))

# The app and its reports inline this one, so it follows the page's theme.
APP = HERE.parent / "archivebench" / "assets"
x, y, w, h = LOCKUP
(APP / "logo.svg").write_text(
    f'<svg viewBox="{x:g} {y:g} {w:g} {h:g}" width="{w:g}" height="{h:g}" role="img" '
    f'aria-label="ArchiveBench">'
    f"{lockup(f'var(--accent,{GREEN})', f'var(--logo-block,{LEAF})', 'currentColor')}</svg>\n",
    encoding="utf-8",
    newline="\n",
)

avatar = svg(
    f'<path fill="{GREEN}" d="M0 0H160V160H0Z"/>'
    f'<g transform="translate(32 32)">{symbol("#fff", GREEN_DARK)}</g>',
    (0, 0, 160, 160),
)
save("avatar.svg", avatar)
favicon = svg(symbol(TAB, TAB, SMALL), SQUARE)
save("favicon.svg", favicon)
(APP / "favicon.svg").write_text(favicon, encoding="utf-8", newline="\n")

# GitHub social preview: 1280 x 640, lockup and one line.
x, y, w, h = LOCKUP
scale = 880 / w
a, _, c, _ = PATHS["tagline"]["box"]
line = 0.44
social = svg(
    f'<path fill="{GREEN}" d="M0 0H1280V640H0Z"/>'
    f'<g transform="translate({640 - (x + w / 2) * scale:.2f} {280 - (y + h / 2) * scale:.2f}) '
    f'scale({scale:.4f})">{lockup("#fff", GREEN_DARK, "#fff")}</g>'
    f'<path fill="#fff" transform="translate({640 - (a + c) / 2 * line:.2f} 446) scale({line})" '
    f'd="{PATHS["tagline"]["d"]}"/>',
    (0, 0, 1280, 640),
    "ArchiveBench: find the right video compression settings",
)
save("social.svg", social)

out = HERE / "png"
out.mkdir(exist_ok=True)
png(avatar, 1024).convert("RGB").save(out / "avatar.png", optimize=True)
png(social, 1280).convert("RGB").save(out / "social.png", optimize=True)
png(svg(symbol(GREEN, LEAF), SQUARE), 1024).save(out / "symbol.png", optimize=True)
png(svg(lockup(GREEN, LEAF, INK), LOCKUP), 1600).save(out / "lockup.png", optimize=True)
icons = [png(favicon, size) for size in (48, 32, 16)]
icons[0].save(out / "favicon.ico", sizes=[i.size for i in icons], append_images=icons[1:])

assert Image.open(out / "social.png").size == (1280, 640)
assert Image.open(out / "favicon.ico").info["sizes"] == {(16, 16), (32, 32), (48, 48)}
