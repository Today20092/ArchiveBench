# /// script
# requires-python = ">=3.11"
# dependencies = ["fonttools", "brotli"]
# ///
"""Round 1 of the ArchiveBench logo exploration. Run: uv run 01-directions.py <font-cache-dir>"""

import re
import sys
import urllib.request
from pathlib import Path

from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.ttLib import TTFont

HERE = Path(__file__).parent
CACHE = Path(sys.argv[1])
CACHE.mkdir(parents=True, exist_ok=True)


def font(spec):
    """Google Fonts css2 family spec, such as Archivo:wdth,wght@125,700, as a static font."""
    f = CACHE / (re.sub(r"\W+", "-", spec) + ".ttf")
    if not f.exists():
        css = (
            urllib.request.urlopen(f"https://fonts.googleapis.com/css2?family={spec}")
            .read()
            .decode()
        )
        f.write_bytes(urllib.request.urlopen(re.search(r"url\((.*?)\)", css)[1]).read())
    return TTFont(f)


def outline(letters, track):
    """Outline (character, font spec) pairs at 100 units per em, baseline at y=0."""
    x, out, box = 0, [], []
    for ch, spec in letters:
        f = font(spec)
        gs, s = f.getGlyphSet(), 100 / f["head"].unitsPerEm
        glyph = gs[f.getBestCmap()[ord(ch)]]
        bounds, pen = BoundsPen(gs), SVGPathPen(gs, ntos=lambda v: f"{v:g}")
        glyph.draw(bounds)
        glyph.draw(pen)
        x0, y0, x1, y1 = (v * s for v in bounds.bounds)
        out.append(
            f'<path transform="translate({x:.2f} 0) scale({s:.5f} {-s:.5f})" d="{pen.getCommands()}"/>'
        )
        box.append((x + x0, -y1, x + x1, -y0))
        x += glyph.width * s + track
    left, top = min(b[0] for b in box), min(b[1] for b in box)
    return "".join(out), left, top, max(b[2] for b in box) - left, max(b[3] for b in box) - top


NAME = outline([(c, "Instrument+Sans:wght@600") for c in "ArchiveBench"], -2.5)
WIDTHS = [125, 125, 112.5, 112.5, 100, 100, 87.5, 87.5, 75, 75, 62.5, 62.5]
SQUEEZE = outline(
    [(c, f"Archivo:wdth,wght@{w},700") for c, w in zip("ArchiveBench", WIDTHS, strict=True)], -1
)
PAIR = outline([("A", "Archivo:wdth,wght@125,800"), ("A", "Archivo:wdth,wght@62.5,800")], 3)


def fit(o, size=80):
    body, left, top, w, h = o
    s = size / w
    return f'<g class="c1" transform="translate({48 - s * (left + w / 2):.2f} {48 - s * (top + h / 2):.2f}) scale({s:.4f})">{body}</g>'


ROUND = 'fill="none" stroke-linecap="round" stroke-linejoin="round"'
MARKS = {
    "A": f'<path class="s1" {ROUND} stroke-width="14" d="M20 78V43A28 28 0 0 1 76 43V78"/>'
    '<path class="c2" d="M36.5 66A11.5 11.5 0 0 1 59.5 66V80Q59.5 85 54.5 85H41.5Q36.5 85 36.5 80Z"/>',
    "B": '<mask id="mb" maskUnits="userSpaceOnUse" x="0" y="0" width="96" height="96"><path fill="#fff" d="M0 0H96V96H0Z"/><path d="M0 60H96" stroke="#000" stroke-width="26"/></mask>'
    f'<path class="s1" mask="url(#mb)" {ROUND} stroke-width="14" d="M22 82L48 17L74 82"/>'
    f'<path class="s2" {ROUND} stroke-width="14" d="M14 60H82"/>',
    "C": '<path class="c1" d="M16 12H64Q84 12 84 32V80Q84 84 80 84H71Q67 84 67 80V37Q67 29 59 29H16Q12 29 12 25V16Q12 12 16 12Z"/>'
    '<path class="c1" d="M16 37H45Q59 37 59 51V80Q59 84 55 84H46Q42 84 42 80V58Q42 54 38 54H16Q12 54 12 50V41Q12 37 16 37Z"/>'
    '<path class="c2" d="M16 62H27Q34 62 34 69V80Q34 84 30 84H16Q12 84 12 80V66Q12 62 16 62Z"/>',
    "D": '<path class="c1" d="M49 15V81Q49 85 45 85A37 37 0 0 1 45 11Q49 11 49 15Z"/>'
    '<path class="c2" d="M58 31V65Q58 69 62 69A21 21 0 0 0 62 27Q58 27 58 31Z"/>',
    "E": f'<path class="s1" {ROUND} stroke-width="14" d="M19 18V35A42 42 0 0 0 61 77H78"/>'
    '<circle class="c2" cx="60" cy="36" r="17"/>',
    "F": '<path class="c1" fill-rule="evenodd" d="M40 12H56A28 28 0 0 1 84 40V78Q84 84 78 84H67Q61 84 61 78V72A6 6 0 0 0 55 66H41A6 6 0 0 0 35 72V78Q35 84 29 84H18Q12 84 12 78V40A28 28 0 0 1 40 12Z'
    'M38 31A5 5 0 0 0 33 36V45A5 5 0 0 0 38 50H58A5 5 0 0 0 63 45V36A5 5 0 0 0 58 31Z"/>',
    "G": '<path class="c1" fill-rule="evenodd" d="M40 12H56A28 28 0 0 1 84 40V56A28 28 0 0 1 56 84H40A28 28 0 0 1 12 56V40A28 28 0 0 1 40 12Z'
    'M34 36A9 9 0 0 0 34 54A9 9 0 0 0 34 36ZM53 42A12 12 0 0 0 77 42A3.5 3.5 0 0 0 70 42A5 5 0 0 1 60 42A3.5 3.5 0 0 0 53 42Z"/>',
    "H": fit(PAIR),
}

# key, name, idea, strength, risk
D = [
    ("A", "Arch", "Archive starts with arch. A big arch, and the same arch again, smaller.",
     "Says the name and the job with two shapes.", "Can look like a doorway."),
    ("B", "Trestle", "A letter A that is also a workbench trestle.",
     "The only one that shows the bench. A clear initial.", "Four pieces, so the busiest one here."),
    ("C", "Step Down", "The same corner three times, smaller each time.",
     "Smaller, step by step, with no letters needed.", "Close to a cast or RSS icon."),
    ("D", "Half Size", "Two halves of one circle side by side. One takes less room.",
     "The simplest shape. Shows compare and shrink together.", "Abstract. Can look like a speaker."),
    ("E", "Sweet Spot", "The curve from the report, with your best setting held in its bend.",
     "Comes straight from what the app measures.", "Could belong to any chart tool."),
    ("F", "Screen A", "A solid A. The hole in the letter is a video screen.",
     "Heavy and clear as an app icon.", "Letter icons are common. Hints at a floppy disk."),
    ("G", "Squint", "One eye open, one shut: the blind test, where your eyes decide.",
     "Friendly and easy to remember.", "Says nothing about video or storage."),
    ("H", "Squeeze", "No symbol. Letters get narrower but keep their height: less space, same picture.",
     "The name itself shows compression.", "Needs width. Its two-letter icon is weak when small."),
]  # fmt: skip
LIGHT, DARK = ("#0a654b", "#3fb48f", "#14202b"), ("#74dbb9", "#c4f2e2", "#eaf0f5")


def svg(body, box, w, h, label=None, cls=""):
    a = f'role="img" aria-label="{label}"' if label else 'aria-hidden="true"'
    return f'<svg class="{cls}" {a} viewBox="{box}" width="{w:g}" height="{h:g}">{body}</svg>'


def mark(key, size):
    return svg(MARKS[key], "0 0 96 96", size, size)


def lockup(key):
    body, left, _, w, _ = SQUEEZE if key == "H" else NAME
    body, x0 = f'<g class="ink">{body}</g>', left - 2
    if key != "H":
        body, x0 = f'<g transform="translate(-116 -83)">{MARKS[key]}</g>{body}', -108
    total = left + w + 2 - x0
    return svg(
        body, f"{x0:.1f} -80 {total:.1f} 90", total * 0.42, 90 * 0.42, "ArchiveBench", "lock"
    )


def colours(c):
    return f'style="--c1:{c[0]};--c2:{c[1]};--ink:{c[2]}"'


cards = []
for key, name, idea, good, risk in D:
    head = f'{lockup(key)}<p class="tag">Find the right video compression settings for your footage.</p><p class="links"><b>Install</b> · Quick start · Web UI guide</p>'
    sizes = "".join(mark(key, s) for s in (64, 32, 24, 16))
    cards.append(f'''<section id="{key}"><h2><span>{key}</span>{name}</h2><p class="idea">{idea}</p>
<div class="pair"><div class="head light" {colours(LIGHT)}>{head}</div><div class="head dark" {colours(DARK)}>{head}</div>
<div class="cell light" {colours(LIGHT)}>{sizes}</div><div class="cell dark" {colours(DARK)}>{sizes}</div>
<div class="cell light" {colours(("#000",) * 3)}>{sizes}</div><div class="cell black" {colours(("#fff",) * 3)}>{sizes}</div></div>
<p class="note"><b>Good:</b> {good}</p><p class="note"><b>Risk:</b> {risk}</p></section>''')

grid = "".join(
    f'<a href="#{d[0]}" class="light" {colours(LIGHT)}>{mark(d[0], 84)}<span><b>{d[0]}</b> {d[1]}</span></a>'
    for d in D
)

(HERE / "01-directions.html").write_text(
    f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ArchiveBench logo directions, round 1</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;font-family:var(--font-sans,system-ui,sans-serif);color:var(--foreground,#1f2328);line-height:1.5}}
svg{{display:block;flex:none}}.c1{{fill:var(--c1)}}.c2{{fill:var(--c2)}}.s1{{stroke:var(--c1)}}.s2{{stroke:var(--c2)}}.ink{{fill:var(--ink)}}
.light{{background:#fff;color:#59636e}}.dark{{background:#0d1117;color:#9198a1}}.black{{background:#000}}
.grid{{display:grid;grid-template-columns:repeat(4,1fr);gap:1px;background:#d1d9e0;border:1px solid #d1d9e0;border-radius:12px;overflow:hidden}}
.grid a{{display:grid;justify-items:center;gap:14px;padding:26px 8px 16px;text-decoration:none;font-size:14px;color:#1f2328}}.grid a:focus-visible{{outline:3px solid #0a654b;outline-offset:-3px}}
section{{margin-top:48px;scroll-margin-top:16px}}h2{{margin:0;font-size:22px;line-height:1.2}}h2 span{{margin-right:10px;opacity:.6}}.idea{{margin:6px 0 16px}}
.pair{{display:grid;grid-template-columns:1fr 1fr;border:1px solid #8b949e55;border-radius:12px;overflow:hidden;margin-bottom:12px}}
.head{{display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:32px 14px 20px;min-width:0}}.lock{{max-width:100%;height:auto}}
.tag{{margin:14px 0 0;font-size:13.5px}}.links{{margin:6px 0 0;font-size:12px}}
.cell{{display:flex;align-items:center;justify-content:center;gap:20px;padding:16px 8px;min-width:0}}.note{{margin:2px 0;font-size:14px}}
@media(max-width:560px){{.grid{{grid-template-columns:1fr 1fr}}.cell{{gap:9px}}.cell svg:first-child{{width:48px;height:48px}}.head{{padding:24px 10px 16px}}}}
</style><body><nav class="grid" aria-label="All eight directions">{grid}</nav>{"".join(cards)}</body></html>""",
    encoding="utf-8",
)
