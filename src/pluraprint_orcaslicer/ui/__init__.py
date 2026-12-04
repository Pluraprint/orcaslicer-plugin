"""The Pluraprint panel and tab pages.

OrcaSlicer loads a plugin page from an HTML string, so each page's stylesheet and script are
inlined here. The panel renders the view model from ``state.view`` and posts intents back; the
tab's launcher asks to be signed in and follows the one-time link it gets. Neither holds logic
of its own or sees a token or a proof of identity.
"""

from __future__ import annotations

import re
from functools import cache
from importlib import resources
from pathlib import Path

_NONCE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")


@cache
def panel_html() -> str:
    files = resources.files(__name__)
    html = (files / "panel.html").read_text(encoding="utf-8")
    css = (files / "panel.css").read_text(encoding="utf-8")
    script = (files / "panel.js").read_text(encoding="utf-8")
    return html.replace("/*! panel.css */", css).replace("/*! panel.js */", script)


@cache
def _tab_template() -> str:
    files = resources.files(__name__)
    html = (files / "tab.html").read_text(encoding="utf-8")
    return (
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
    return Path(__file__).with_name("tab-icon.svg")
