"""Pluraprint as an OrcaSlicer printer agent (experimental).

With ``use_printer_agents`` on and a Pluraprint machine preset selected, Orca drives this agent
instead of a printer: it offers one virtual printer, and its **Print** and **Send** hand the
project to **Send to Pluraprint**. The agent never talks to a printer and never uploads the
sliced file Orca prepared; Pluraprint slices the editable project again on the server.

``plugin.PluraprintPrinterAgent`` binds this to Orca's ``orca.printer_agent.PrinterAgentBase``;
everything here is plain Python so it is tested without Orca. The numbers and message shapes
are OrcaSlicer 2.5.3's (``src/slic3r/Utils/bambu_networking.hpp``, ``IPrinterAgent.hpp`` and the
Moonraker agent in ``src/slic3r/Utils/MoonrakerPrinterAgent.cpp``, which this mirrors).

Threads:

- Orca calls ``start_discovery`` and ``connect_printer`` on its UI thread; the discovery
  callback must run there (``DeviceManager::on_machine_alive``).
- Orca's connection and message callbacks marshal themselves to its UI thread
  (``GUI_App::on_init_network``), so the agent calls them from any thread, including its
  heartbeat thread.
- Orca runs a print or send job on a job thread and blocks it in ``hand_over`` until the
  project is uploaded, refused or the job is cancelled. The export the hand-off needs runs on the
  UI thread, which stays free meanwhile.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, Literal, cast

from pluraprint_orcaslicer.__about__ import __version__
from pluraprint_orcaslicer.constants import DEVICE_ID, DEVICE_NAME

_log = logging.getLogger(__name__)

# Orca's result codes (bambu_networking.hpp).
SUCCESS: Final = 0
FAILED: Final = -1
CANCELED: Final = -18
NOT_SUPPORTED: Final = -7010

#: ``ConnectStatus::ConnectStatusOk``.
CONNECT_OK: Final = 0
# ``SendingPrintJobStage``: what a job's progress callback reports.
STAGE_CREATE: Final = 0
STAGE_UPLOAD: Final = 1
STAGE_WAITING: Final = 2
#: ``DevStorage::HAS_SDCARD_NORMAL``: Orca's LAN print checks it before handing over the job.
STORAGE_NORMAL: Final = 1

#: The project name of the empty job Orca 2.5.3 sends first to check a LAN connection.
VERIFY_JOB: Final = "verify_job"
#: Orca marks a printer offline after 30 seconds without a message (``DISCONNECT_TIMEOUT``);
#: Moonraker's agent repeats its status after 10.
HEARTBEAT_SECONDS: Final = 10.0
#: How long the app may take to start exporting before a hand-off fails.
START_SECONDS: Final = 60.0
#: How long a hand-off waits for someone to identify in Pluraprint Desktop.
IDENTIFY_SECONDS: Final = 180.0
#: Why a hand-off ended when nobody identified in time.
NOT_IDENTIFIED: Final = (
    "Nobody identified in Pluraprint Desktop. Identify yourself, then print again."
)
#: How often a waiting hand-off checks whether Orca cancelled the job.
POLL_SECONDS: Final = 0.25

HandoffPhase = Literal[
    "waiting", "identifying", "exporting", "uploading", "sent", "failed", "cancelled"
]
_FINAL: Final = frozenset({"sent", "failed", "cancelled"})

#: Orca's callbacks, as the binding receives them.
StatusCallback = Callable[[int, int, str], None]
CancelledCallback = Callable[[], bool]
DiscoveryCallback = Callable[[str], None]
LocalConnectCallback = Callable[[int, str, str], None]
ConnectedCallback = Callable[[str], None]
MessageCallback = Callable[[str, str], None]
QueueOnMain = Callable[[Callable[[], None]], None]


@dataclass(frozen=True, slots=True)
class HandoffState:
    phase: HandoffPhase = "waiting"
    #: Upload progress from 0 to 1.
    progress: float | None = None
    #: Why a hand-off failed, in a sentence for the person.
    message: str | None = None

    @property
    def final(self) -> bool:
        return self.phase in _FINAL


class Handoff:
    """One Print or Send from Orca, shared by Orca's job thread and the app.

    The app moves it through exporting and uploading to sent or failed; Orca's job may cancel
    it at any point. Once final it never changes again.
    """

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._state = HandoffState()

    @property
    def state(self) -> HandoffState:
        with self._changed:
            return self._state

    @property
    def cancelled(self) -> bool:
        return self.state.phase == "cancelled"

    def update(
        self, phase: HandoffPhase, *, progress: float | None = None, message: str | None = None
    ) -> bool:
        """Move to ``phase``. False when the hand-off had already ended."""
        with self._changed:
            if self._state.final:
                return False
            self._state = HandoffState(phase, progress, message)
            self._changed.notify_all()
            return True

    def cancel(self) -> None:
        self.update("cancelled")

    def wait(self, seen: HandoffState, timeout: float) -> HandoffState:
        """The state once it differs from ``seen``, or after ``timeout`` seconds."""
        with self._changed:
            self._changed.wait_for(lambda: self._state != seen, timeout)
            return self._state


#: Starts a hand-off in the app. Returns at once; the app reports through the hand-off.
Gateway = Callable[[Handoff], None]


def device_id(print_host: str | None, port: str | None) -> str:
    """The device id Orca gives the printer of a machine preset with ``print_host``.

    Mirrors ``MachineObject::dev_id_from_address`` (``src/slic3r/GUI/DeviceManager.cpp``):
    scheme and path removed, and ``printhost_port`` replacing any port in the host.
    """
    result = (print_host or "").strip()
    if not result:
        return DEVICE_ID
    for scheme in ("http://", "https://"):
        if result.startswith(scheme):
            result = result[len(scheme) :]
            break
    result = result.split("/", 1)[0]
    if port:
        result = result.split(":", 1)[0] + ":" + port
    return result


def discovery_message(dev_id: str, dev_type: str) -> str:
    """What the discovery callback announces (``DeviceManager::on_machine_alive``)."""
    return json.dumps(
        {
            "dev_name": DEVICE_NAME,
            "dev_id": dev_id,
            "dev_ip": dev_id,
            "dev_type": dev_type or DEVICE_NAME,
            "dev_signal": "0",
            "connect_type": "lan",
            "bind_state": "free",
            "sec_link": "secure",
            "ssdp_version": "v1",
        },
        separators=(",", ":"),
    )


def status_message(now_ms: int) -> str:
    """An idle printer with working storage, in the status push Orca parses."""
    return json.dumps(
        {
            "print": {
                "command": "push_status",
                "msg": 0,
                "support_mqtt_alive": True,
                "gcode_state": "IDLE",
                "mc_print_stage": 0,
                "mc_print_error_code": 0,
                "print_error": 0,
                # Orca reads the storage state from both, and its LAN print needs it normal.
                "sdcard": True,
                "home_flag": STORAGE_NORMAL << 8,
                "support_send_to_sd": True,
            },
            "t_utc": now_ms,
        },
        separators=(",", ":"),
    )


def version_message() -> str:
    """The answer to Orca's ``get_version``, which it waits for before a printer is ready."""
    return json.dumps(
        {
            "info": {
                "command": "get_version",
                "result": "success",
                "module": [{"name": "ota", "sw_ver": __version__, "product_name": DEVICE_NAME}],
            }
        },
        separators=(",", ":"),
    )


@dataclass(frozen=True, slots=True)
class PrinterAddress:
    """What the selected machine preset says about its printer, read on Orca's UI thread."""

    print_host: str = ""
    port: str = ""
    model: str = ""


class PluraprintAgent:
    def __init__(
        self,
        *,
        gateway: Callable[[], Gateway | None],
        address: Callable[[], PrinterAddress],
        spawn: Callable[[Callable[[], None]], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        poll_seconds: float = POLL_SECONDS,
    ) -> None:
        self._gateway = gateway
        self._address = address
        self._spawn = spawn or _spawn_daemon
        self._clock = clock
        self._wall_clock = wall_clock
        self._poll_seconds = poll_seconds

        self._lock = threading.Lock()
        self._selected = ""
        self._connected: str | None = None
        self._heartbeat: threading.Event | None = None
        self._devices: set[str] = {DEVICE_ID}

        self.on_discovery: DiscoveryCallback | None = None
        self.on_local_connect: LocalConnectCallback | None = None
        self.on_connected: ConnectedCallback | None = None
        self.on_local_message: MessageCallback | None = None
        self.queue_on_main: QueueOnMain | None = None

    # -- Devices --------------------------------------------------------------------------

    def owns(self, dev_id: str) -> bool:
        """Whether Orca's device ``dev_id`` is this agent's virtual printer."""
        with self._lock:
            return dev_id in self._devices

    def start_discovery(self, start: bool) -> bool:
        """UI thread. Announce the virtual printer, unless the preset's print host names it.

        With a print host, ``GUI_App::select_machine`` already adds the printer under the
        host's device id, with the model the print dialog expects, and connects it; announcing
        it again could only replace that model.
        """
        if not start:
            return True
        try:
            address = self._address()
        except Exception:  # noqa: BLE001 - Orca may refuse outside its UI thread.
            _log.debug("agent.address_unavailable", exc_info=True)
            address = PrinterAddress()
        if address.print_host:
            with self._lock:
                self._devices.add(device_id(address.print_host, address.port))
            return True
        announce = self.on_discovery
        if announce is not None:
            _call(announce, discovery_message(DEVICE_ID, address.model))
        return True

    def connect(self, dev_id: str) -> int:
        """Orca connects the selected printer. There is nothing to reach, so it is connected."""
        if not dev_id:
            return FAILED
        stop = threading.Event()
        with self._lock:
            self._devices.add(dev_id)
            self._connected = dev_id
            previous, self._heartbeat = self._heartbeat, stop
        if previous is not None:
            previous.set()
        if self.on_local_connect is not None:
            _call(self.on_local_connect, CONNECT_OK, dev_id, "0")
        if self.on_connected is not None:
            _call(self.on_connected, dev_id)
        self.push_status(dev_id)
        self._spawn(lambda: self._beat(dev_id, stop))
        return SUCCESS

    def disconnect(self) -> int:
        with self._lock:
            stop, self._heartbeat, self._connected = self._heartbeat, None, None
        if stop is not None:
            stop.set()
        return SUCCESS

    def push_status(self, dev_id: str) -> None:
        if self.on_local_message is not None:
            _call(self.on_local_message, dev_id, status_message(int(self._wall_clock() * 1000)))

    def _beat(self, dev_id: str, stop: threading.Event) -> None:
        while not stop.wait(HEARTBEAT_SECONDS):
            self.push_status(dev_id)

    def selected_machine(self) -> str:
        with self._lock:
            return self._selected

    def select_machine(self, dev_id: str) -> int:
        with self._lock:
            self._selected = dev_id
        return SUCCESS

    def send_to_printer(self, dev_id: str, payload: str) -> int:
        """A command for the printer. Answers status and version requests; nothing else
        reaches a printer through Pluraprint."""
        try:
            message = json.loads(payload)
        except ValueError:
            return FAILED
        if not isinstance(message, dict):
            return FAILED
        message = cast("dict[str, Any]", message)
        if _command(message, "pushing") in ("pushall", "start", "stop"):
            if _command(message, "pushing") == "pushall":
                self.push_status(dev_id)
            return SUCCESS
        if _command(message, "info") == "get_version":
            if self.on_local_message is not None:
                _call(self.on_local_message, dev_id, version_message())
            return SUCCESS
        return NOT_SUPPORTED

    # -- Print and Send -------------------------------------------------------------------

    def hand_over(
        self,
        project_name: str,
        update: StatusCallback | None,
        cancelled: CancelledCallback | None,
    ) -> int:
        """Orca's Print or Send. Blocks Orca's job thread until the project is uploaded."""
        if project_name == VERIFY_JOB:
            return SUCCESS
        gateway = self._gateway()
        if gateway is None:
            return FAILED
        handoff = Handoff()
        try:
            gateway(handoff)
        except Exception:  # noqa: BLE001 - Orca's job must end, not raise.
            _log.exception("agent.handoff_failed")
            return FAILED
        progress = _Progress(update)
        progress(STAGE_CREATE, 0)
        deadline = self._clock() + START_SECONDS
        identify_by: float | None = None
        state = handoff.state
        while True:
            state = handoff.wait(state, self._poll_seconds)
            if state.phase != "identifying":
                identify_by = None
            elif identify_by is None:
                identify_by = self._clock() + IDENTIFY_SECONDS
            match state.phase:
                case "sent":
                    progress(STAGE_WAITING, 0)
                    return SUCCESS
                case "failed":
                    return FAILED
                case "cancelled":
                    return CANCELED
                case "uploading":
                    progress(STAGE_UPLOAD, round((state.progress or 0) * 100))
                case "waiting" if self._clock() >= deadline:
                    handoff.update(
                        "failed", message="Pluraprint couldn't prepare the project in time."
                    )
                case "identifying" if identify_by is not None and self._clock() >= identify_by:
                    handoff.update("failed", message=NOT_IDENTIFIED)
                case _:
                    pass
            if cancelled is not None and _cancelled(cancelled):
                handoff.cancel()


class _Progress:
    """Reports each stage and percentage once."""

    def __init__(self, update: StatusCallback | None) -> None:
        self._update = update
        self._last: tuple[int, int] | None = None

    def __call__(self, stage: int, percent: int) -> None:
        if self._update is None or (stage, percent) == self._last:
            return
        self._last = (stage, percent)
        # Orca shows an upload's text only with a percentage in it.
        _call(self._update, stage, percent, f"{percent}%" if stage == STAGE_UPLOAD else "")


def _command(message: dict[str, Any], section: str) -> str | None:
    body = message.get(section)
    if not isinstance(body, dict):
        return None
    command = cast("dict[str, Any]", body).get("command")
    return command if isinstance(command, str) else None


def _cancelled(cancelled: CancelledCallback) -> bool:
    try:
        return bool(cancelled())
    except Exception:  # noqa: BLE001 - a broken callback must not end the hand-off.
        _log.debug("agent.cancel_check_failed", exc_info=True)
        return False


def _call(callback: Callable[..., object], *args: object) -> None:
    try:
        callback(*args)
    except Exception:  # noqa: BLE001 - Orca's callbacks must not break the agent.
        _log.warning("agent.callback_failed", exc_info=True)


def _spawn_daemon(task: Callable[[], None]) -> None:
    threading.Thread(target=task, name="pluraprint-agent", daemon=True).start()
