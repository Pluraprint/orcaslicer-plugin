from __future__ import annotations

import re
from importlib import resources

import pytest

from pluraprint_orcaslicer.ui import brand_svg, panel_html, tab_html, tab_icon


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


def test_tab_inlines_its_assets_and_holds_the_nonce() -> None:
    html = tab_html("a-launcher-nonce-0001")

    for name in ("panel.css", "tab.css", "tab.js"):
        assert asset(name).strip() in html
    assert 'data-nonce="a-launcher-nonce-0001"' in html
    assert "/*!" not in html
    assert "__PLURAPRINT_NONCE__" not in html
    assert "default-src 'none'" in html


@pytest.mark.parametrize("nonce", ["", "short", 'quote"breaks-out-of-the-attribute', "x" * 129])
def test_tab_refuses_an_unsafe_nonce(nonce: str) -> None:
    with pytest.raises(ValueError, match="nonce"):
        tab_html(nonce)


def test_tab_icon_is_the_pluraprint_app_icon() -> None:
    icon = tab_icon()

    assert icon.is_file()
    assert icon.suffix == ".svg"
    assert icon.parent.name == "brand"
    # Orca recolors a few greys in dark mode; the coral icon uses none of them.
    assert 'fill="#E05C42"' in icon.read_text(encoding="utf-8")


def test_the_panel_shows_the_pluraprint_mark() -> None:
    html = panel_html()

    assert brand_svg("icon-tiny-rounded.svg") in html
    assert "<!--! brand:" not in html


def test_the_launcher_shows_the_logo_for_either_theme() -> None:
    html = tab_html("a-launcher-nonce-0001")

    assert brand_svg("logo-full-on-light.svg") in html
    assert brand_svg("logo-full-on-dark.svg") in html
    assert "<!--! brand:" not in html


def test_brand_marks_are_decorative() -> None:
    svg = brand_svg("icon-tiny-rounded.svg")

    assert svg.startswith('<svg aria-hidden="true" focusable="false" ')
