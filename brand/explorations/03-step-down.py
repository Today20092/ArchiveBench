# /// script
# requires-python = ">=3.11"
# dependencies = ["fonttools", "brotli"]
# ///
"""Round 3 of the ArchiveBench logo exploration: variations of C, Step Down. Run: uv run 03-step-down.py <font-cache-dir>"""

import re
import runpy
from pathlib import Path

HERE = Path(__file__).parent
round1 = runpy.run_path(str(HERE / "01-directions.py"))
svg, colours, LIGHT, DARK = (round1[k] for k in ("svg", "colours", "LIGHT", "DARK"))
NAME, C0 = round1["NAME"], round1["MARKS"]["C"]


def band(w, h, tx, ty, r, e, x=12, y=84):
    """An L-shaped band: top and right side of a w by h box standing on (x, y). r is the big corner, e the ends."""
    top, right, inner = y - h, x + w, max(r - min(tx, ty), 1.5)
    return (
        f'<path class="c1" d="M{x + e} {top}H{right - r}A{r} {r} 0 0 1 {right} {top + r}V{y - e}A{e} {e} 0 0 1 {right - e} {y}'
        f"H{right - tx + e}A{e} {e} 0 0 1 {right - tx} {y - e}V{top + ty + inner}A{inner} {inner} 0 0 0 {right - tx - inner} {top + ty}"
        f'H{x + e}A{e} {e} 0 0 1 {x} {top + ty - e}V{top + e}A{e} {e} 0 0 1 {x + e} {top}Z"/>'
    )


def block(w, h, r, x=12, y=84):
    return f'<rect class="c2" x="{x}" y="{y - h}" width="{w}" height="{h}" rx="{r}"/>'


# key, name, what changed, risk, mark
D = [
    ("C0", "Original", "The one you picked.", "Close to a cast or RSS icon.", C0),
    ("C1", "Two Steps", "Two pieces, not three.", "Shows one step down, not a series.",
     band(72, 72, 25, 25, 20, 5) + block(37, 37, 7)),
    ("C2", "Softer", "Rounder corners and ends.", "The closest one to an RSS icon.",
     band(72, 72, 17, 17, 30, 7.5) + band(47, 47, 17, 17, 22, 7.5) + block(22, 22, 8.5)),
    ("C3", "Square", "Crisp corners.", "Colder and more technical.",
     band(72, 72, 17, 17, 2, 1.5) + band(47, 47, 17, 17, 2, 1.5) + block(22, 22, 1.5)),
    ("C4", "Widescreen", "Wide like a video frame.", "Thinner lines, so weaker at 16 px.",
     band(84, 60, 20, 13, 12, 4, 6, 78) + band(56, 40, 20, 13, 9, 4, 6, 78) + block(28, 20, 5, 6, 78)),
    ("C5", "Mirrored", "Steps down to the right.", "The name sits on its heavy side.",
     f'<g transform="matrix(-1 0 0 1 96 0)">{C0}</g>'),
    ("C6", "Halving", "Each step is about half the last, and thinner.", "The middle step gets thin at 16 px.",
     band(72, 72, 26, 26, 20, 5) + band(38, 38, 12, 12, 11, 4) + block(18, 18, 5)),
]  # fmt: skip


def lockup(mark):
    body, left, _, w, _ = NAME
    total = left + w + 110
    body = f'<g transform="translate(-116 -83)">{mark}</g><g class="ink">{body}</g>'
    return svg(body, f"-108 -80 {total:.1f} 90", total * 0.42, 90 * 0.42, "ArchiveBench", "lock")


grid, cards = "", ""
for key, title, change, risk, mark in D:
    sizes = "".join(svg(mark, "0 0 96 96", s, s) for s in (64, 32, 24, 16))
    head = f'{lockup(mark)}<p class="tag">Find the right video compression settings for your footage.</p>'
    grid += f'<a href="#{key}" class="light" {colours(LIGHT)}>{svg(mark, "0 0 96 96", 84, 84)}<span><b>{key}</b> {title}</span></a>'
    cards += f'''<section id="{key}"><h2><span>{key}</span>{title}</h2><p class="idea">{change} <b>Risk:</b> {risk}</p>
<div class="pair"><div class="head light" {colours(LIGHT)}>{head}</div><div class="head dark" {colours(DARK)}>{head}</div>
<div class="cell light" {colours(LIGHT)}>{sizes}</div><div class="cell dark" {colours(DARK)}>{sizes}</div>
<div class="cell light" {colours(("#000",) * 3)}>{sizes}</div><div class="cell black" {colours(("#fff",) * 3)}>{sizes}</div></div></section>'''

style = re.search(
    r"<style>.*?</style>", (HERE / "01-directions.html").read_text(encoding="utf-8"), re.S
)[0]
(HERE / "03-step-down.html").write_text(
    '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
    f"<title>ArchiveBench logo, round 3: Step Down</title>{style}<style>.grid a:first-child{{grid-column:span 2}}</style>"
    f'<body><nav class="grid" aria-label="The original and six variations">{grid}</nav>{cards}</body></html>',
    encoding="utf-8",
)
