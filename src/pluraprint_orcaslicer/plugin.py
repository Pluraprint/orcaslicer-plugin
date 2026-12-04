"""The plugin as OrcaSlicer loads it: one package class and three capabilities.

- **Pluraprint** (a Script capability) owns the app. Orca calls its ``on_load`` when the
  plugin loads, which opens the Pluraprint panel; running it from Orca's plugin menu brings
  a closed panel back.
- **Pluraprint** (a Pages capability) is the tab after Orca's own, showing Pluraprint's station
  pages once Desktop has signed it in.
- **Pluraprint slicing check** (a SlicingPipeline capability) runs inside every slice whose
  process preset names it, which every Pluraprint process preset does, and fails a slice
  Pluraprint would refuse.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

import orca  # Exists only inside OrcaSlicer; see stubs/orca.

from pluraprint_orcaslicer.app import App
from pluraprint_orcaslicer.check import failure_message
from pluraprint_orcaslicer.constants import (
    CHECK_CAPABILITY,
    LAUNCH_FILE,
    LAUNCH_FILE_ENV,
    PANEL_CAPABILITY,
    TAB_CAPABILITY,
)
from pluraprint_orcaslicer.orca_host import OrcaHost
from pluraprint_orcaslicer.ui import tab_icon

_log = logging.getLogger(__name__)

#: One app per loaded plugin, shared by both capabilities.
_app: App | None = None


class PluraprintPanel(orca.script.ScriptPluginCapabilityBase):
    def get_name(self) -> str:
        return PANEL_CAPABILITY

    def on_load(self) -> None:
        _ensure_app()

    def on_unload(self) -> None:
        global _app  # noqa: PLW0603
        if _app is not None:
            _app.stop()
            _app = None

    def execute(self) -> Any:
        if _app is None:
            return orca.ExecutionResult.failure(
                orca.PluginResult.RecoverableError, "The Pluraprint plugin isn't loaded."
            )
        _app.open_panel()
        return orca.ExecutionResult.success("Pluraprint panel opened.")

    def on_lifecycle_event(self, event: Any, context: Any) -> None:
        if _app is not None:
            _app.on_lifecycle(str(getattr(event, "name", event)))


class _TabHandle:
    def __init__(self, capability: orca.pages.PagesPluginCapabilityBase) -> None:
        self._capability = capability

    def post(self, message: dict[str, Any]) -> None:
        self._capability.post_message(message)


class PluraprintTab(orca.pages.PagesPluginCapabilityBase):
    def get_name(self) -> str:
        return TAB_CAPABILITY

    def get_icon(self) -> str:
        return str(tab_icon())

    def on_load(self) -> None:
        _ensure_app().attach_tab(_TabHandle(self))

    def on_unload(self) -> None:
        if _app is not None:
            _app.detach_tab()

    def get_ui(self) -> str:
        return _ensure_app().tab_html()

    def on_message(self, message: Any) -> None:
        if _app is not None:
            _app.on_tab_message(message)


class PluraprintSlicingCheck(orca.slicing.SlicingPipelineCapabilityBase):
    def get_name(self) -> str:
        return CHECK_CAPABILITY

    def execute(self, ctx: Any) -> Any:
        # Every step calls the check; the settings do not change during a slice, so only the
        # first step of each object checks them.
        if ctx.step != orca.slicing.Step.posSlice:
            return orca.ExecutionResult.success()
        if _app is None:
            return orca.ExecutionResult.failure(
                orca.PluginResult.FatalError,
                "The Pluraprint plugin isn't running. Restart OrcaSlicer from Pluraprint Desktop.",
            )
        problems = _app.slicing_check(ctx.config_value)
        if problems:
            return orca.ExecutionResult.failure(
                orca.PluginResult.FatalError, failure_message(problems)
            )
        return orca.ExecutionResult.success()


@orca.plugin
class Pluraprint(orca.base):
    def register_capabilities(self) -> None:
        orca.request_permissions(threading=True, network=_network_grants())
        orca.register_capability(PluraprintPanel)
        orca.register_capability(PluraprintTab)
        orca.register_capability(PluraprintSlicingCheck)


def _ensure_app() -> App:
    """The shared app; whichever capability Orca loads first starts it."""
    global _app  # noqa: PLW0603 - Orca creates capabilities; they share the app.
    if _app is None:
        _app = App(OrcaHost(__file__))
        _app.start()
    return _app


def _network_grants() -> list[str]:
    """The Pluraprint server and Desktop's local channel, from the launch file if present.

    Managed kiosks get these grants from Desktop before Orca starts, so nobody is asked.
    """
    grants = ["http://127.0.0.1"]
    path = os.environ.get(LAUNCH_FILE_ENV)
    candidates = [Path(path)] if path else []
    module = Path(__file__).resolve()
    if "orca_plugins" in module.parts:
        root = Path(*module.parts[: module.parts.index("orca_plugins") + 1])
        candidates.append(root / "plugin_data" / "pluraprint" / LAUNCH_FILE)
    for candidate in candidates:
        try:
            origin = json.loads(candidate.read_text(encoding="utf-8"))["instance"]["origin"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if isinstance(origin, str) and origin.startswith(("https://", "http://")):
            grants.append(origin)
            break
    return grants
