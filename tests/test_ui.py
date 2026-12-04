from __future__ import annotations

import re
from importlib import resources

from pluraprint_orcaslicer.ui import panel_html


def asset(name: str) -> str:
    return (resources.files("pluraprint_orcaslicer.ui") / name).read_text(encoding="utf-8")


def test_panel_inlines_its_stylesheet_and_script() -> None:
    html = panel_html()

    assert asset("panel.css").strip() in html
    assert asset("panel.js").strip() in html
    assert "/*! panel.css */" not in html
    assert "/*! panel.js */" not in html


def test_panel_loads_nothing_from_elsewhere() -> None:
    html = panel_html()

    policy = re.search(r'http-equiv="Content-Security-Policy"\s+content="([^"]+)"', html)
    assert policy is not None
    assert "default-src 'none'" in policy.group(1)
    assert not re.search(r"<(script|link|img)[^>]+(src|href)=", html)


def test_panel_html_is_cached() -> None:
    assert panel_html() is panel_html()
