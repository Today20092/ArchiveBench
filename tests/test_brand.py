from pathlib import Path

import pytest

from archivebench import brand


@pytest.mark.parametrize("page", ["app.html", "report.html"])
def test_page_gets_the_logo_and_an_offline_tab_icon(page):
    html = brand.add((Path(brand.__file__).parent / "assets" / page).read_text(encoding="utf-8"))
    assert 'aria-label="ArchiveBench"' in html
    assert 'rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg' in html
    assert "__LOGO__" not in html and "__ICON__" not in html
