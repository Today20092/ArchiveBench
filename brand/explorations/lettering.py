# /// script
# requires-python = ">=3.11"
# dependencies = ["fonttools", "brotli"]
# ///
"""Save the brand lettering as path data in ../paths.json. Run: uv run lettering.py <font-cache-dir>"""

import json
import runpy
from pathlib import Path

from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen

HERE = Path(__file__).parent
font = runpy.run_path(str(HERE / "01-directions.py"))["font"]


def lettering(text, weight, track):
    """One path for the text at 100 units per em, baseline at y=0, with its box (left, top, right, bottom)."""
    f = font(f"Instrument+Sans:wght@{weight}")
    glyphs, cmap, s = f.getGlyphSet(), f.getBestCmap(), 100 / f["head"].unitsPerEm
    path, bounds, x = (
        SVGPathPen(glyphs, ntos=lambda v: f"{v:.2f}".rstrip("0").rstrip(".")),
        BoundsPen(glyphs),
        0,
    )
    for ch in text:
        glyph = glyphs[cmap[ord(ch)]]
        for pen in (path, bounds):
            glyph.draw(TransformPen(pen, (s, 0, 0, -s, x, 0)))
        x += glyph.width * s + track
    return {"d": path.getCommands(), "box": [round(v, 2) for v in bounds.bounds]}


paths = {
    "name": lettering("ArchiveBench", 600, -2.5),
    "tagline": lettering("Find the right video compression settings", 500, -1),
}
(HERE.parent / "paths.json").write_text(
    json.dumps(paths, indent=1) + "\n", encoding="utf-8", newline="\n"
)
