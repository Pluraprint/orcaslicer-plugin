"""Links into Pluraprint Desktop (its ``pluraprint-desktop`` scheme)."""

from __future__ import annotations

from typing import Final
from urllib.parse import urlencode

SCHEME: Final = "pluraprint-desktop"


def identify_link(origin: str, pid: int | None = None) -> str:
    """Ask the Desktop registered with ``origin`` to identify someone for this OrcaSlicer.

    Desktop shows its identification, then gives the screen back to process ``pid``. It ignores
    the link unless this plugin is connected to it.
    """
    query = {"server": origin}
    if pid is not None and pid > 0:
        query["pid"] = str(pid)
    return f"{SCHEME}://identify?{urlencode(query)}"
