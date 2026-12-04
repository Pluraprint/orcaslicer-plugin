"""The Pluraprint panel page.

OrcaSlicer loads a plugin page from an HTML string, so the page's stylesheet and script are
inlined here. The page renders the view model from ``state.view`` and posts intents back;
it holds no logic of its own and never sees tokens or proofs of identity.
"""

from __future__ import annotations

from functools import cache
from importlib import resources


@cache
def panel_html() -> str:
    files = resources.files(__name__)
    html = (files / "panel.html").read_text(encoding="utf-8")
    css = (files / "panel.css").read_text(encoding="utf-8")
    script = (files / "panel.js").read_text(encoding="utf-8")
    return html.replace("/*! panel.css */", css).replace("/*! panel.js */", script)
