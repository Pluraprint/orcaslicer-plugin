from __future__ import annotations

import json
import threading
from collections.abc import Callable
from typing import Any

import pytest

from pluraprint_orcaslicer import agent
from pluraprint_orcaslicer.agent import (
    CANCELED,
    FAILED,
    IDENTIFY_SECONDS,
    NOT_IDENTIFIED,
    NOT_SUPPORTED,
    START_SECONDS,
    SUCCESS,
    Gateway,
    Handoff,
    PluraprintAgent,
    PrinterAddress,
    device_id,
)
from pluraprint_orcaslicer.constants import DEVICE_ID


class Recorder:
    """Orca's callbacks, as the agent sees them."""

    def __init__(self) -> None:
        self.discovered: list[dict[str, Any]] = []
        self.local_connects: list[tuple[int, str, str]] = []
        self.connected: list[str] = []
        self.messages: list[tuple[str, dict[str, Any]]] = []
        self.spawned: list[Callable[[], None]] = []

    def attach(self, target: PluraprintAgent) -> None:
        target.on_discovery = lambda payload: self.discovered.append(json.loads(payload))
        target.on_local_connect = lambda status, dev, msg: self.local_connects.append(
            (status, dev, msg)
        )
        target.on_connected = self.connected.append
        target.on_local_message = lambda dev, payload: self.messages.append(
            (dev, json.loads(payload))
        )


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def make_agent(
    recorder: Recorder,
    *,
    address: PrinterAddress | None = None,
    gateway: Gateway | None = None,
    clock: Callable[[], float] | None = None,
) -> PluraprintAgent:
    created = PluraprintAgent(
        gateway=lambda: gateway,
        address=lambda: address or PrinterAddress(),
        spawn=recorder.spawned.append,
        clock=clock or Clock(),
        wall_clock=lambda: 1_800_000_000.0,
        poll_seconds=0.001,
    )
    recorder.attach(created)
    return created


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


# -- Device ids ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "port", "expected"),
    [
        ("https://print.example.edu/api/orca/upload", "", "print.example.edu"),
        ("https://print.example.edu/api/slicing/v1/orca/print-host", "", "print.example.edu"),
        (
            "https://print.example.edu:8443/api/slicing/v1/orca/print-host",
            "",
            "print.example.edu:8443",
        ),
        ("http://10.0.0.5:7125", "", "10.0.0.5:7125"),
        ("https://print.example.edu:8443/upload", "443", "print.example.edu:443"),
        ("print.example.edu", "", "print.example.edu"),
        ("", "", DEVICE_ID),
        ("   ", "80", DEVICE_ID),
    ],
)
def test_device_id_matches_orca(host: str, port: str, expected: str) -> None:
    assert device_id(host, port) == expected


# -- Discovery and connection --------------------------------------------------------------


def test_discovery_announces_the_virtual_printer_without_a_print_host(
    recorder: Recorder,
) -> None:
    target = make_agent(recorder, address=PrinterAddress(model="Bambu Lab X1 Carbon"))

    assert target.start_discovery(start=True) is True

    (announced,) = recorder.discovered
    assert announced == {
        "dev_name": "Pluraprint",
        "dev_id": DEVICE_ID,
        "dev_ip": DEVICE_ID,
        "dev_type": "Bambu Lab X1 Carbon",
        "dev_signal": "0",
        "connect_type": "lan",
        "bind_state": "free",
        "sec_link": "secure",
        "ssdp_version": "v1",
    }
    assert target.owns(DEVICE_ID)


def test_discovery_leaves_a_print_host_printer_to_orca(recorder: Recorder) -> None:
    # What every Pluraprint machine preset names: the server's OctoPrint-shaped print host.
    address = PrinterAddress("https://print.example.edu/api/slicing/v1/orca/print-host", "", "X1C")
    target = make_agent(recorder, address=address)

    target.start_discovery(start=True)
    target.start_discovery(start=False)

    assert recorder.discovered == []
    assert target.owns("print.example.edu")
    assert not target.owns("10.0.0.5")

    # Orca then connects the printer it keyed by that host, and the agent serves it.
    assert target.connect("print.example.edu") == SUCCESS
    assert recorder.connected == ["print.example.edu"]


def test_discovery_survives_an_unreadable_preset(recorder: Recorder) -> None:
    def unreadable() -> PrinterAddress:
        raise RuntimeError("preset_bundle() must be called from the UI thread")

    target = PluraprintAgent(gateway=lambda: None, address=unreadable)
    recorder.attach(target)

    assert target.start_discovery(start=True) is True
    assert [m["dev_id"] for m in recorder.discovered] == [DEVICE_ID]


def test_connect_reports_an_idle_printer_with_storage(recorder: Recorder) -> None:
    target = make_agent(recorder)

    assert target.connect("print.example.edu") == SUCCESS

    assert recorder.local_connects == [(0, "print.example.edu", "0")]
    assert recorder.connected == ["print.example.edu"]
    ((dev, status),) = recorder.messages
    assert dev == "print.example.edu"
    assert status["print"]["command"] == "push_status"
    assert status["print"]["gcode_state"] == "IDLE"
    assert status["print"]["sdcard"] is True
    assert status["print"]["home_flag"] == 1 << 8
    assert status["t_utc"] == 1_800_000_000_000
    assert target.owns("print.example.edu")
    assert len(recorder.spawned) == 1


def test_connect_needs_a_device(recorder: Recorder) -> None:
    assert make_agent(recorder).connect("") == FAILED


def test_heartbeat_repeats_the_status_until_disconnected(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent, "HEARTBEAT_SECONDS", 0.001)
    target = make_agent(recorder)
    target.connect("pluraprint")
    (beat,) = recorder.spawned
    recorder.messages.clear()

    thread = threading.Thread(target=beat)
    thread.start()
    while len(recorder.messages) < 2:
        threading.Event().wait(0.001)
    assert target.disconnect() == SUCCESS
    thread.join(timeout=1)

    assert not thread.is_alive()
    assert {dev for dev, _ in recorder.messages} == {"pluraprint"}


def test_reconnecting_stops_the_previous_heartbeat(recorder: Recorder) -> None:
    target = make_agent(recorder)
    target.connect("a")
    target.connect("b")
    first, second = recorder.spawned

    first()  # Returns at once: its connection was replaced.

    target.disconnect()
    second()


def test_printer_commands(recorder: Recorder) -> None:
    target = make_agent(recorder)

    pushall = json.dumps({"pushing": {"command": "pushall", "sequence_id": "1"}})
    assert target.send_to_printer("pluraprint", pushall) == SUCCESS
    assert recorder.messages[-1][1]["print"]["command"] == "push_status"

    version = json.dumps({"info": {"command": "get_version", "sequence_id": "2"}})
    assert target.send_to_printer("pluraprint", version) == SUCCESS
    info = recorder.messages[-1][1]["info"]
    assert info["command"] == "get_version"
    assert info["module"][0]["product_name"] == "Pluraprint"

    for command in ("start", "stop"):
        payload = json.dumps({"pushing": {"command": command}})
        assert target.send_to_printer("pluraprint", payload) == SUCCESS

    gcode = json.dumps({"print": {"command": "gcode_line", "param": "G28"}})
    assert target.send_to_printer("pluraprint", gcode) == NOT_SUPPORTED
    assert target.send_to_printer("pluraprint", "not json") == FAILED
    assert target.send_to_printer("pluraprint", "[]") == FAILED


def test_selected_machine_is_remembered(recorder: Recorder) -> None:
    target = make_agent(recorder)

    assert target.selected_machine() == ""
    assert target.select_machine("pluraprint") == SUCCESS
    assert target.selected_machine() == "pluraprint"


def test_broken_callbacks_do_not_break_the_agent(recorder: Recorder) -> None:
    target = make_agent(recorder)

    def broken(*_args: object) -> None:
        raise RuntimeError("UI is closing")

    target.on_local_connect = broken
    target.on_connected = broken
    target.on_local_message = broken

    assert target.connect("pluraprint") == SUCCESS


# -- Print and Send ------------------------------------------------------------------------


class App:
    """Plays the app's side of a hand-off on another thread, as the worker does."""

    def __init__(self, script: Callable[[Handoff], object]) -> None:
        self.handoffs: list[Handoff] = []
        self.threads: list[threading.Thread] = []
        self._script = script

    def __call__(self, handoff: Handoff) -> None:
        self.handoffs.append(handoff)
        thread = threading.Thread(target=self._script, args=(handoff,))
        self.threads.append(thread)
        thread.start()

    def join(self) -> None:
        for thread in self.threads:
            thread.join(timeout=2)


class Updates:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int, str]] = []

    def __call__(self, stage: int, code: int, info: str) -> None:
        self.calls.append((stage, code, info))


def test_verify_job_succeeds_without_sending(recorder: Recorder) -> None:
    app = App(lambda handoff: None)
    target = make_agent(recorder, gateway=app)

    assert target.hand_over("verify_job", None, None) == SUCCESS
    assert app.handoffs == []


def test_hand_over_reports_progress_until_sent(recorder: Recorder) -> None:
    def upload(handoff: Handoff) -> None:
        handoff.update("exporting")
        for fraction in (0.0, 0.5, 0.5, 1.0):
            handoff.update("uploading", progress=fraction)
        handoff.update("sent")

    app = App(upload)
    updates = Updates()
    target = make_agent(recorder, gateway=app)

    assert target.hand_over("Benchy", updates, lambda: False) == SUCCESS
    app.join()

    assert updates.calls[0] == (agent.STAGE_CREATE, 0, "")
    assert updates.calls[-1] == (agent.STAGE_WAITING, 0, "")
    uploads = [call for call in updates.calls if call[0] == agent.STAGE_UPLOAD]
    assert uploads == sorted(set(uploads))  # Each percentage once, in order.
    assert all(info == f"{code}%" for _, code, info in uploads)


def test_hand_over_fails_when_the_app_refuses(recorder: Recorder) -> None:
    app = App(lambda handoff: handoff.update("failed", message="Add a model to the plate."))
    target = make_agent(recorder, gateway=app)

    assert target.hand_over("Benchy", Updates(), None) == FAILED
    app.join()


def test_hand_over_fails_without_the_app(recorder: Recorder) -> None:
    assert make_agent(recorder).hand_over("Benchy", Updates(), None) == FAILED


def test_hand_over_fails_when_the_app_raises(recorder: Recorder) -> None:
    def broken(_handoff: Handoff) -> None:
        raise RuntimeError("closing")

    assert make_agent(recorder, gateway=broken).hand_over("Benchy", None, None) == FAILED


def test_orca_cancels_a_hand_over(recorder: Recorder) -> None:
    seen = threading.Event()

    def slow(handoff: Handoff) -> None:
        handoff.update("uploading", progress=0.1)
        seen.set()

    app = App(slow)
    target = make_agent(recorder, gateway=app)

    assert target.hand_over("Benchy", Updates(), seen.is_set) == CANCELED
    app.join()
    assert app.handoffs[0].cancelled


def test_a_hand_over_that_never_starts_times_out(recorder: Recorder) -> None:
    clock = Clock()

    def ticking() -> float:
        clock.now += START_SECONDS / 2  # The UI thread never gets to the export.
        return clock.now

    app = App(lambda handoff: None)
    target = make_agent(recorder, gateway=app, clock=ticking)

    assert target.hand_over("Benchy", None, None) == FAILED
    app.join()
    state = app.handoffs[0].state
    assert state.phase == "failed"
    assert state.message == "Pluraprint couldn't prepare the project in time."


def test_a_broken_cancel_check_is_ignored(recorder: Recorder) -> None:
    def cancelled() -> bool:
        raise RuntimeError("gone")

    def finish(handoff: Handoff) -> None:
        handoff.update("sent")

    app = App(finish)
    assert make_agent(recorder, gateway=app).hand_over("Benchy", None, cancelled) == SUCCESS
    app.join()


def test_a_final_handoff_never_changes() -> None:
    handoff = Handoff()

    assert handoff.update("exporting")
    assert handoff.update("sent")
    assert not handoff.update("failed", message="late")
    handoff.cancel()

    assert handoff.state.phase == "sent"
    assert not handoff.cancelled


def test_a_hand_over_waits_longer_for_someone_to_identify(recorder: Recorder) -> None:
    clock = Clock()

    def ticking() -> float:
        clock.now += START_SECONDS / 2
        return clock.now

    app = App(lambda handoff: handoff.update("identifying"))
    target = make_agent(recorder, gateway=app, clock=ticking)

    assert target.hand_over("Benchy", None, None) == FAILED
    app.join()
    state = app.handoffs[0].state
    assert state.message == NOT_IDENTIFIED
    # Identifying has its own, longer deadline than starting the export.
    assert clock.now >= IDENTIFY_SECONDS
