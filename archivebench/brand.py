"""Logo and tab icon for the HTML pages. `brand/build.py` generates both files."""

from pathlib import Path
from urllib.parse import quote

ASSETS = Path(__file__).with_name("assets")


def logo() -> str:
    """Inline SVG that takes its colours from the page."""
    return (ASSETS / "logo.svg").read_text(encoding="utf-8").strip()


def icon() -> str:
    """Tab icon as a data URI, so reports stay one offline file."""
    return "data:image/svg+xml," + quote(
        (ASSETS / "favicon.svg").read_text(encoding="utf-8").strip()
    )


def add(template: str) -> str:
    return template.replace("__LOGO__", logo()).replace("__ICON__", icon())
