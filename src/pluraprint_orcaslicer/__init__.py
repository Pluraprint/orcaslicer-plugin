"""Pluraprint plugin for OrcaSlicer.

OrcaSlicer imports this package to load the plugin. Outside OrcaSlicer (tests, tools) there
is no ``orca`` module, and importing the package only exposes its pure modules.
"""

from __future__ import annotations

import importlib.util

from pluraprint_orcaslicer.__about__ import __version__

__all__ = ["__version__"]

if importlib.util.find_spec("orca") is not None:  # pragma: no cover - runs inside OrcaSlicer.
    # Importing the module registers the plugin with Orca.
    import pluraprint_orcaslicer.plugin  # noqa: F401  # pyright: ignore[reportUnusedImport]
