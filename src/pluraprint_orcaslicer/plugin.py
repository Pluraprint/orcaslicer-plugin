"""The plugin as OrcaSlicer loads it: one package class and four capabilities.

- **Pluraprint** (a Script capability) owns the app. Orca calls its ``on_load`` when the
  plugin loads, which opens the Pluraprint panel; running it from Orca's plugin menu brings
  a closed panel back.
- **Pluraprint** (a Pages capability) is the tab after Orca's own, showing Pluraprint's station
  pages once Desktop has signed it in.
- **Pluraprint slicing check** (a SlicingPipeline capability) runs inside every slice whose
  process preset names it, which every Pluraprint process preset does, and fails a slice
  Pluraprint would refuse.
- **Pluraprint** (a PrinterConnection capability, experimental) is a printer agent: with
  ``use_printer_agents`` on, Pluraprint machine presets select it, and Orca's **Print** and
  **Send** become **Send to Pluraprint**. Its logic is ``agent.PluraprintAgent``; this class
  only translates Orca's calls (``src/slic3r/plugin/pluginTypes/printerAgent``).
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, cast

import orca  # Exists only inside OrcaSlicer; see stubs/orca.

from pluraprint_orcaslicer import agent
from pluraprint_orcaslicer.__about__ import __version__
from pluraprint_orcaslicer.account import ADDRESS_FILE
from pluraprint_orcaslicer.app import App
from pluraprint_orcaslicer.check import failure_message
from pluraprint_orcaslicer.constants import (
    AGENT_CAPABILITY,
    AGENT_ID,
    CHECK_CAPABILITY,
    LAUNCH_FILE,
    LAUNCH_FILE_ENV,
    PANEL_CAPABILITY,
    TAB_CAPABILITY,
)
from pluraprint_orcaslicer.orca_host import OrcaHost
from pluraprint_orcaslicer.ui import tab_icon

_log = logging.getLogger(__name__)

_orca = OrcaHost(__file__)
#: One app per loaded plugin, shared by the capabilities.
_app: App | None = None


def _gateway() -> agent.Gateway | None:
    app = _app
    if app is None:
        return None
    return lambda handoff: app.hand_off(handoff, _agent.queue_on_main)


#: The printer agent's state. Orca creates the capability; the agent outlives its calls.
_agent = agent.PluraprintAgent(gateway=_gateway, address=_orca.printer_address)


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
            device = str(getattr(context, "device_id", "") or "")
            _app.on_lifecycle(
                str(getattr(event, "name", event)), pluraprint=bool(device) and _agent.owns(device)
            )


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


class PluraprintPrinterAgent(orca.printer_agent.PrinterAgentBase):
    """Orca's ``IPrinterAgent`` for Pluraprint (experimental).

    Orca answers a missing method or a raised exception with -1, and its vendor commands
    (AMS, camera, temperatures, axes) default to "not supported", so only what Orca calls for
    a LAN printer is here. Everything else a printer would do is refused as not supported.
    """

    def get_name(self) -> str:
        return AGENT_CAPABILITY

    def on_unload(self) -> None:
        _agent.disconnect()

    def get_agent_info(self) -> orca.printer_agent.AgentInfo:
        return orca.printer_agent.AgentInfo(
            id=AGENT_ID,
            name=AGENT_CAPABILITY,
            version=__version__,
            description="Sends OrcaSlicer's Print and Send to Pluraprint (experimental).",
        )

    # With OrcaSlicer#16709 (not in 2.5.3): skip Orca's print and send dialogs, which only
    # choose printer options Pluraprint ignores. Versions without it never call these.
    def print_dialog_mode(self) -> Any:
        return _takeover()

    def send_dialog_mode(self) -> Any:
        return _takeover()

    # -- The virtual printer --------------------------------------------------------------

    def start_discovery(self, start: bool, sending: bool) -> bool:
        return _agent.start_discovery(start)

    def connect_printer(self, params: orca.printer_agent.PrinterConnectionParams) -> int:
        return _agent.connect(params.dev_id)

    def disconnect_printer(self) -> int:
        return _agent.disconnect()

    def send_message_to_printer(self, dev_id: str, json_str: str, qos: int, flag: int) -> int:
        return _agent.send_to_printer(dev_id, json_str)

    def send_message(self, dev_id: str, json_str: str, qos: int, flag: int) -> int:
        return agent.NOT_SUPPORTED  # No cloud.

    def get_user_selected_machine(self) -> str:
        return _agent.selected_machine()

    def set_user_selected_machine(self, dev_id: str) -> int:
        return _agent.select_machine(dev_id)

    def check_cert(self) -> int:
        return agent.SUCCESS

    # -- Print and Send -------------------------------------------------------------------

    def start_local_print(
        self,
        params: orca.printer_agent.PrintParams,
        update_fn: agent.StatusCallback | None,
        cancel_fn: agent.CancelledCallback | None,
    ) -> int:
        return _agent.hand_over(params.project_name, update_fn, cancel_fn)

    def start_send_gcode_to_sdcard(
        self,
        params: orca.printer_agent.PrintParams,
        update_fn: agent.StatusCallback | None,
        cancel_fn: agent.CancelledCallback | None,
        wait_fn: Any,
    ) -> int:
        return _agent.hand_over(params.project_name, update_fn, cancel_fn)

    def start_print(self, params: Any, update_fn: Any, cancel_fn: Any, wait_fn: Any) -> int:
        return agent.NOT_SUPPORTED

    def start_local_print_with_record(
        self, params: Any, update_fn: Any, cancel_fn: Any, wait_fn: Any
    ) -> int:
        return agent.NOT_SUPPORTED

    def start_sdcard_print(self, params: Any, update_fn: Any, cancel_fn: Any) -> int:
        return agent.NOT_SUPPORTED

    # -- Binding: none, the printer is always this kiosk's Pluraprint ---------------------

    def bind_detect(self, dev_ip: str, sec_link: str, detect: Any) -> int:
        return agent.NOT_SUPPORTED

    def ping_bind(self, ping_code: str) -> int:
        return agent.NOT_SUPPORTED

    def bind(self, *_args: Any) -> int:
        """``bind(dev_ip, dev_id, dev_model, sec_link, timezone, improved, update_fn)``."""
        return agent.NOT_SUPPORTED

    def unbind(self, dev_id: str) -> int:
        return agent.NOT_SUPPORTED

    # -- Orca's callbacks -----------------------------------------------------------------

    def set_on_ssdp_msg_fn(self, fn: agent.DiscoveryCallback | None) -> int:
        _agent.on_discovery = fn
        return agent.SUCCESS

    def set_on_local_connect_fn(self, fn: agent.LocalConnectCallback | None) -> int:
        _agent.on_local_connect = fn
        return agent.SUCCESS

    def set_on_printer_connected_fn(self, fn: agent.ConnectedCallback | None) -> int:
        _agent.on_connected = fn
        return agent.SUCCESS

    def set_on_local_message_fn(self, fn: agent.MessageCallback | None) -> int:
        _agent.on_local_message = fn
        return agent.SUCCESS

    def set_queue_on_main_fn(self, fn: agent.QueueOnMain | None) -> int:
        _agent.queue_on_main = fn
        return agent.SUCCESS

    def set_on_message_fn(self, fn: Any) -> int:
        return agent.SUCCESS  # No cloud messages.

    def set_on_user_message_fn(self, fn: Any) -> int:
        return agent.SUCCESS

    def set_on_subscribe_failure_fn(self, fn: Any) -> int:
        return agent.SUCCESS

    def set_server_callback(self, fn: Any) -> int:
        return agent.SUCCESS


@orca.plugin
class Pluraprint(orca.base):
    def register_capabilities(self) -> None:
        orca.request_permissions(threading=True, network=_network_grants())
        orca.register_capability(PluraprintPanel)
        orca.register_capability(PluraprintTab)
        orca.register_capability(PluraprintSlicingCheck)
        orca.register_capability(PluraprintPrinterAgent)


def _ensure_app() -> App:
    """The shared app; whichever capability Orca loads first starts it."""
    global _app  # noqa: PLW0603 - Orca creates capabilities; they share the app.
    if _app is None:
        _app = App(_orca)
        _app.start()
    return _app


def _takeover() -> Any:
    """``DialogMode.Takeover`` where Orca has it (OrcaSlicer#16709), else nothing to return."""
    modes = getattr(orca.printer_agent, "DialogMode", None)
    return getattr(modes, "Takeover", None)


def _network_grants() -> list[str]:
    """The Pluraprint server and Desktop's local channel: the launch file's server, else the
    address the person entered in User mode.

    Managed kiosks get these grants from Desktop before Orca starts, so nobody is asked. A
    person's own OrcaSlicer asks for the address they entered; a new address is asked for at
    the next start.
    """
    grants = ["http://127.0.0.1"]
    path = os.environ.get(LAUNCH_FILE_ENV)
    folders: list[Path] = []
    module = Path(__file__).resolve()
    if "orca_plugins" in module.parts:
        root = Path(*module.parts[: module.parts.index("orca_plugins") + 1])
        folders.append(root / "plugin_data" / "pluraprint")
    candidates = [Path(path)] if path else []
    candidates += [folder / LAUNCH_FILE for folder in folders]
    candidates += [folder / ADDRESS_FILE for folder in folders]
    for candidate in candidates:
        origin = _origin_in(candidate)
        if origin is not None and origin not in grants:
            grants.append(origin)
    return grants


def _origin_in(path: Path) -> str | None:
    """``instance.origin`` of a launch file, or ``origin`` of the saved address."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(document, dict):
        return None
    data = cast("dict[str, Any]", document)
    instance = data.get("instance")
    holder = cast("dict[str, Any]", instance) if isinstance(instance, dict) else data
    origin = holder.get("origin")
    if isinstance(origin, str) and origin.startswith(("https://", "http://")):
        return origin
    return None
