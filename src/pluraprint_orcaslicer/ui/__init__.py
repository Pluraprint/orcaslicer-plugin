"""The Pluraprint panel and tab pages.

OrcaSlicer loads a plugin page from an HTML string, so each page's stylesheet, script and
Pluraprint's brand marks (``brand/``) are inlined here. The panel renders the view model from
``state.view`` and posts intents back; the tab's launcher asks to be signed in and follows the
one-time link it gets. Neither holds logic of its own or sees a token or a proof of identity.
"""

from __future__ import annotations

import re
from functools import cache
from importlib import resources
from pathlib import Path

_NONCE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
#: ``<!--! brand:<file>.svg -->`` in a page is replaced by that file from ``brand/``.
_BRAND = re.compile(r"<!--! brand:([a-z0-9-]+\.svg) -->")
#: The icon of the Pluraprint tab: the coral app icon, which needs no recoloring in dark mode.
TAB_ICON = "icon-tiny-rounded.svg"


@cache
def panel_html() -> str:
    files = resources.files(__name__)
    html = (files / "panel.html").read_text(encoding="utf-8")
    css = (files / "panel.css").read_text(encoding="utf-8")
    script = (files / "panel.js").read_text(encoding="utf-8")
    return _inline_brand(html.replace("/*! panel.css */", css).replace("/*! panel.js */", script))


@cache
def _tab_template() -> str:
    files = resources.files(__name__)
    html = (files / "tab.html").read_text(encoding="utf-8")
    return _inline_brand(
        html.replace("/*! panel.css */", (files / "panel.css").read_text(encoding="utf-8"))
        .replace("/*! tab.css */", (files / "tab.css").read_text(encoding="utf-8"))
        .replace("/*! tab.js */", (files / "tab.js").read_text(encoding="utf-8"))
    )


def tab_html(nonce: str) -> str:
    """The tab's launcher page, holding ``nonce``: URL-safe characters only."""
    if not _NONCE.match(nonce):
        raise ValueError("the nonce must be 16 to 128 URL-safe characters")
    return _tab_template().replace("__PLURAPRINT_NONCE__", nonce)


def tab_icon() -> Path:
    """The tab's icon, as a file: Orca loads it by path."""
    return Path(__file__).with_name("brand") / TAB_ICON


def brand_svg(name: str) -> str:
    """A brand file as inline markup, hidden from assistive technology like any decoration."""
    text = (resources.files(__name__) / "brand" / name).read_text(encoding="utf-8").strip()
    if not text.startswith("<svg "):
        raise ValueError(f"brand/{name} is not an SVG document")
    return text.replace("<svg ", '<svg aria-hidden="true" focusable="false" ', 1)


def _inline_brand(html: str) -> str:
    return _BRAND.sub(lambda match: brand_svg(match.group(1)), html)
