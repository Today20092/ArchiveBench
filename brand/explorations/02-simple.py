# /// script
# requires-python = ">=3.11"
# dependencies = ["fonttools", "brotli"]
# ///
"""Round 2 of the ArchiveBench logo exploration: plain options only. Run: uv run 02-simple.py <font-cache-dir>"""

import runpy
from pathlib import Path

HERE = Path(__file__).parent
round1 = runpy.run_path(str(HERE / "01-directions.py"))
outline, svg = round1["outline"], round1["svg"]


def name(*parts):
    """Outline (text, class, weight) parts as one line. Returns (body, left, width)."""
    letters = [(ch, f"Geist:wght@{w}") for text, _, w in parts for ch in text]
    body, left, _, width, _ = outline(letters, -3)
    paths, out = body.split("<path ")[1:], ""
    for text, cls, _ in parts:
        out += f'<g class="{cls}">' + "".join("<path " + p for p in paths[: len(text)]) + "</g>"
        paths = paths[len(text) :]
    return out, left, width


def letters(size, *parts):
    """Letters as an icon, centred in the 96 unit square, `size` units wide."""
    body, left, top, w, h = outline([(ch, f"Geist:wght@{wt}") for ch, _, wt in parts], -4)
    s, paths = size / w, body.split("<path ")[1:]
    body = "".join(f'<path class="{p[1]}" {d}' for p, d in zip(parts, paths, strict=True))
    return f'<g transform="translate({48 - s * (left + w / 2):.2f} {48 - s * (top + h / 2):.2f}) scale({s:.4f})">{body}</g>'


PLAIN = name(("ArchiveBench", "c1", 600))
TILE = letters(50, ("A", "k", 700))
# key, name, idea, risk, lettering, icon, show icon beside the name
D = [
    ("J", "Plain", "Just the name. The icon is a white A on a solid square.", "Nothing unusual to remember.", PLAIN,
     '<mask id="mj"><rect width="96" height="96" fill="#fff"/>' + TILE + '</mask><rect class="c2" mask="url(#mj)" x="8" y="8" width="80" height="80" rx="20"/>', False),
    ("K", "Two Weights", "Archive in bold, Bench in regular. No symbol.", "A common style.",
     name(("Archive", "c1", 700), ("Bench", "c1", 400)), letters(84, ("A", "c1", 700), ("B", "c1", 400)), False),
    ("L", "Full Stop", "Lowercase name with one green dot.", "Many brands end in a dot.",
     name(("archivebench", "c1", 600), (".", "c2", 600)), letters(76, ("a", "c1", 700), (".", "c2", 700)), False),
    ("M", "A/B", "The initials are A and B, and the app compares A with B.", "The icon is tight at 16 px.",
     name(("Archive", "c1", 600), ("/", "c2", 600), ("Bench", "c1", 600)), letters(90, ("A", "c1", 700), ("/", "c2", 700), ("B", "c1", 700)), False),
    ("N", "Two Bars", "A long bar and a short bar: file size before and after.", "Close to a menu icon.", PLAIN,
     '<rect class="c1" x="10" y="22" width="76" height="22" rx="7"/><rect class="c2" x="10" y="52" width="40" height="22" rx="7"/>', True),
    ("P", "Two Squares", "A big square and a small one: original and copy.", "Very plain without the name.", PLAIN,
     '<rect class="c1" x="8" y="22" width="52" height="52" rx="12"/><rect class="c2" x="67" y="53" width="21" height="21" rx="6"/>', True),
    ("Q", "Dot", "One solid circle. Nothing else.", "Only the colour makes it yours.", PLAIN,
     '<circle class="c2" cx="48" cy="48" r="36"/>', True),
    ("R", "Play", "A soft play button, because it is for video.", "Many video apps use one.", PLAIN,
     '<path class="c2" d="M24 21Q24 8 35.5 14.5L79 39.5Q90 48 79 56.5L35.5 81.5Q24 88 24 75Z"/>', True),
]  # fmt: skip
LIGHT, DARK = ("#14202b", "#0a7a5a"), ("#eaf0f5", "#74dbb9")


def colours(c):
    return f'style="--c1:{c[0]};--c2:{c[1]}"'


def lockup(d):
    body, left, w = d[4]
    x0 = left - 2
    if d[6]:
        body, x0 = f'<g transform="translate(-92 -74) scale(.8)">{d[5]}</g>{body}', -88
    total = left + w + 2 - x0
    return svg(body, f"{x0:.1f} -84 {total:.1f} 98", total * 0.4, 98 * 0.4, "ArchiveBench", "lock")


grid, cards = "", ""
for d in D:
    key, title, idea, risk = d[:4]
    sizes = "".join(svg(d[5], "0 0 96 96", s, s) for s in (64, 32, 24, 16))
    head = (
        f'{lockup(d)}<p class="tag">Find the right video compression settings for your footage.</p>'
    )
    grid += f'<a href="#{key}" class="light" {colours(LIGHT)}><span><b>{key}</b> {title}</span>{lockup(d)}{svg(d[5], "0 0 96 96", 40, 40)}</a>'
    cards += f'''<section id="{key}"><h2><span>{key}</span>{title}</h2><p class="idea">{idea} <b>Risk:</b> {risk}</p>
<div class="pair"><div class="head light" {colours(LIGHT)}>{head}</div><div class="head dark" {colours(DARK)}>{head}</div>
<div class="cell light" {colours(LIGHT)}>{sizes}</div><div class="cell dark" {colours(DARK)}>{sizes}</div>
<div class="cell light" {colours(("#000", "#000"))}>{sizes}</div><div class="cell black" {colours(("#fff", "#fff"))}>{sizes}</div></div></section>'''

(HERE / "02-simple.html").write_text(
    f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ArchiveBench logo, round 2: simple</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;font-family:var(--font-sans,system-ui,sans-serif);color:var(--foreground,#1f2328);line-height:1.5}}
svg{{display:block;flex:none}}.c1{{fill:var(--c1)}}.c2{{fill:var(--c2)}}.k{{fill:#000}}.lock{{max-width:100%;height:auto}}
.light{{background:#fff;color:#59636e}}.dark{{background:#0d1117;color:#9198a1}}.black{{background:#000}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:1px;background:#d1d9e0;border:1px solid #d1d9e0;border-radius:12px;overflow:hidden}}
.grid a{{display:grid;grid-template-columns:1fr 40px;align-items:center;gap:14px 12px;padding:14px 18px 22px;text-decoration:none;font-size:14px;color:#1f2328}}.grid a>span{{grid-column:1/-1}}.grid a:focus-visible{{outline:3px solid #0a654b;outline-offset:-3px}}
section{{margin-top:40px;scroll-margin-top:16px}}h2{{margin:0;font-size:20px;line-height:1.2}}h2 span{{margin-right:10px;opacity:.6}}.idea{{margin:6px 0 14px;font-size:15px}}
.pair{{display:grid;grid-template-columns:1fr 1fr;border:1px solid #8b949e55;border-radius:12px;overflow:hidden}}
.head{{display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:32px 14px 20px;min-width:0}}.tag{{margin:12px 0 0;font-size:13.5px}}
.cell{{display:flex;align-items:center;justify-content:center;gap:20px;padding:14px 8px;min-width:0}}
@media(max-width:560px){{.grid{{grid-template-columns:1fr}}.cell{{gap:9px}}.cell svg:first-child{{width:48px;height:48px}}.head{{padding:24px 10px 16px}}}}
</style><body><nav class="grid" aria-label="All eight options">{grid}</nav>{cards}</body></html>""",
    encoding="utf-8",
)
