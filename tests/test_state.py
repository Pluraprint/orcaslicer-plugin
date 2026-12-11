from __future__ import annotations

from dataclasses import replace

import pytest

from pluraprint_orcaslicer.__about__ import __version__
from pluraprint_orcaslicer.contracts import ChannelSession, ProjectResult, ProjectStatus
from pluraprint_orcaslicer.launch import Launch
from pluraprint_orcaslicer.manifest import Manifest
from pluraprint_orcaslicer.selection import PresetEdits, Selection
from pluraprint_orcaslicer.state import (
    AccountState,
    SendPhase,
    SendState,
    SignInState,
    State,
    SyncState,
    blockers,
    display_name,
    view,
)
from tests.conftest import full, in_use, selection


@pytest.fixture
def ready(
    launch: Launch, session_doc: ChannelSession, manifest: Manifest, ready_selection: Selection
) -> State:
    return State(
        launch=launch,
        orca_version="2.5.3",
        session=session_doc,
        manifest=manifest,
        sync=SyncState("synced", None, 1_800_000_000.0),
        selection=ready_selection,
        matching={"printers": 3, "message": None},
    )


def codes(state: State) -> list[str]:
    return [blocker.code for blocker in blockers(state)]


def test_not_connected() -> None:
    state = State(launch_error="This OrcaSlicer isn't connected to Pluraprint.")

    shown = view(state)

    assert codes(state) == ["not_connected"]
    assert shown["notice"] == {
        "tone": "critical",
        "text": "This OrcaSlicer isn't connected to Pluraprint.",
    }
    assert shown["header"] == {"instance": None, "station": None, "site": None}
    assert shown["person"] is None
    assert shown["job"] is None
    assert shown["send"]["enabled"] is False
    assert shown["sync"] == {"tone": "neutral", "text": None}
    assert shown["editing"] is None
    assert shown["type"] == "state"
    assert shown["version"] == __version__


def test_not_connected_without_a_reason() -> None:
    assert blockers(State())[0].message == "Open OrcaSlicer from Pluraprint."


def test_unqualified_orca(ready: State) -> None:
    state = replace(ready, orca_version="2.4.0")

    assert codes(state) == ["orca_unsupported"]
    assert view(state)["notice"] == {
        "tone": "critical",
        "text": "This plugin hasn't been qualified on OrcaSlicer 2.4.0. Use OrcaSlicer 2.5.3.",
    }


def test_unknown_orca_version_is_not_refused(ready: State) -> None:
    assert blockers(replace(ready, orca_version=None)) == []


def test_waiting_for_desktop(launch: Launch) -> None:
    state = State(launch=launch, orca_version="2.5.3")

    shown = view(state)

    assert codes(state) == ["waiting_for_desktop"]
    assert shown["notice"] == {"tone": "warning", "text": "Waiting for Pluraprint Desktop…"}
    assert shown["header"]["instance"] == "Example Makerspace"


def test_no_presets_yet(ready: State) -> None:
    state = replace(ready, manifest=None, sync=SyncState("syncing"))

    shown = view(state)

    assert codes(state) == ["no_presets"]
    assert shown["notice"] == {"tone": "info", "text": "Loading your printers and materials…"}
    assert shown["job"] is None
    assert shown["sync"] == {"tone": "info", "text": "Updating presets…"}


def test_no_presets_after_a_failed_sync(ready: State) -> None:
    state = replace(ready, manifest=None, sync=SyncState("failed", "Pluraprint had a problem."))

    assert view(state)["notice"] == {"tone": "critical", "text": "Pluraprint had a problem."}


def test_ready_to_send(ready: State) -> None:
    shown = view(ready)

    assert blockers(ready) == []
    assert shown["notice"] is None
    assert shown["header"] == {
        "instance": "Example Makerspace",
        "station": "Kiosk 2",
        "site": "Main Library",
    }
    assert shown["person"] == {"identified": True, "name": "Ada Lovelace", "required": False}
    assert shown["send"] == {
        "enabled": True,
        "label": "Send to Pluraprint",
        "phase": "idle",
        "progress": None,
        "message": None,
        "result": None,
    }
    assert shown["sync"] == {"tone": "neutral", "text": "Presets up to date"}
    assert shown["job"] == {
        "printer": {
            "label": "Printer",
            "name": "Bambu Lab X1C 0.4",
            "detail": "3 printers at this site",
            "tone": "ok",
        },
        "process": {"label": "Process", "name": "0.20mm Standard", "detail": None, "tone": "ok"},
        "filaments": [
            {"slot": 1, "name": "PLA Red", "swatch": "#D32F2F", "tone": "ok"},
            {"slot": 2, "name": "PETG Any color", "swatch": "#00AE42", "tone": "ok"},
        ],
        "matching": {"tone": "ok", "text": "3 printers can take this job"},
    }


def test_blockers_are_ordered(ready: State, session_doc: ChannelSession) -> None:
    state = replace(
        ready,
        channel_error="Can't reach Pluraprint Desktop. Is it running?",
        session={**session_doc, "person": None},
        selection=replace(selection(layer_height="0.5"), has_objects=False),
        matching={"printers": 0, "message": None},
        send=SendState("uploading", progress=0.5),
    )

    assert codes(state) == [
        "desktop_unreachable",
        "empty_plate",
        "limit_exceeded",
        "no_printer",
        "sending",
    ]
    assert view(state)["notice"] == {
        "tone": "warning",
        "text": "Can't reach Pluraprint Desktop. Is it running?",
    }
    # Nobody identified doesn't stop a send: the station decides (``identify_to_send``).
    assert view(state)["person"] == {"identified": False, "name": None, "required": False}
    assert view(replace(state, identify_to_send=True))["person"]["required"] is True


def test_changes_the_server_refuses_block_the_send(ready: State) -> None:
    state = replace(
        ready,
        selection=in_use(
            replace(
                selection(),
                machine_edits=PresetEdits("m", (("nozzle_diameter", "0.6"),)),
                plates=(1, 2),
            ),
            process={"machine_end_gcode": "M84"},
        ),
    )

    assert codes(state) == ["printer_changed", "process_setting_refused", "plates_refused"]
    shown = view(state)
    assert shown["send"]["enabled"] is False
    assert shown["summary"] == {
        "tone": "warning",
        "text": "Pluraprint uses its own printer settings. Revert your printer changes to send.",
    }


def test_allowed_process_changes_do_not_block(ready: State) -> None:
    state = replace(
        ready,
        selection=in_use(process={"layer_height": "0.16"}),
    )

    assert codes(state) == []


def test_no_printer_is_left_out_while_presets_are_wrong(ready: State) -> None:
    state = replace(
        ready,
        selection=selection(printer_settings_id="Generic printer"),
        matching={"printers": 0, "message": "Nothing fits."},
    )

    assert codes(state) == ["printer_not_pluraprint"]


def test_no_printer_uses_the_server_message(ready: State) -> None:
    state = replace(ready, matching={"printers": 0, "message": "Every X1C is busy."})

    assert blockers(state)[0].message == "Every X1C is busy."
    assert view(state)["job"]["matching"] == {"tone": "critical", "text": "Every X1C is busy."}


def test_job_rows_mark_problems(ready: State) -> None:
    state = replace(
        ready,
        selection=selection(
            printer_settings_id="Generic printer",
            filament_settings_id=f'"{full("PLA Red")}";"Generic PETG"',
            filament_colour="",
        ),
    )

    job = view(state)["job"]

    assert job["printer"] == {
        "label": "Printer",
        "name": "Generic printer",
        "detail": None,
        "tone": "critical",
    }
    assert job["process"]["tone"] == "ok"
    assert job["filaments"] == [
        {"slot": 1, "name": "PLA Red", "swatch": "#D32F2F", "tone": "ok"},
        {"slot": 2, "name": "Generic PETG", "swatch": None, "tone": "critical"},
    ]
    assert job["matching"] is None


@pytest.mark.parametrize(
    ("count", "detail", "matching"),
    [
        (0, "No printer at this site right now", "No printer at this site can take this job now."),
        (1, "1 printer at this site", "1 printer can take this job"),
    ],
)
def test_printer_counts(
    ready: State, manifest: Manifest, count: int, detail: str, matching: str
) -> None:
    presets = tuple(
        replace(p, printers=count) if p.kind == "machine" else p for p in manifest.presets
    )
    state = replace(
        ready,
        manifest=replace(manifest, presets=presets),
        matching={"printers": count, "message": None},
    )

    job = view(state)["job"]

    assert job["printer"]["detail"] == detail
    assert job["matching"]["text"] == matching


@pytest.mark.parametrize(
    ("phase", "label"),
    [("exporting", "Preparing project…"), ("uploading", "Uploading…"), ("slicing", "Slicing…")],
)
def test_sending(ready: State, phase: SendPhase, label: str) -> None:
    state = replace(ready, send=SendState(phase, progress=0.25, message="Queued."))

    shown = view(state)

    assert codes(state) == ["sending"]
    assert shown["send"]["enabled"] is False
    assert shown["send"]["label"] == label
    assert shown["send"]["progress"] == 0.25
    assert shown["send"]["message"] == "Queued."
    assert shown["notice"] is None


def test_failed_send_can_be_retried(ready: State) -> None:
    state = replace(ready, send=SendState("failed", message="The project is too large to send."))

    send = view(state)["send"]

    assert send["enabled"] is True
    assert send["message"] == "The project is too large to send."
    assert send["result"] is None


def test_result_card(ready: State, ready_status: ProjectStatus) -> None:
    state = replace(ready, send=SendState("ready", result=ready_status["result"]))

    assert view(state)["send"]["result"] == {
        "title": "Sent to Pluraprint",
        "facts": [
            {"label": "Job", "value": "#1042"},
            {"label": "Print time", "value": "1 h 30 min"},
            {"label": "Material", "value": "23 g"},
            {"label": "Cost", "value": "1.17 USD"},
            {"label": "Prints on", "value": "Bambu Lab X1 Carbon, Original Prusa MK4"},
        ],
        "hint": None,
        "line": "Sent · Job #1042",
    }
    assert view(state)["summary"] is None


def test_result_card_points_to_the_tab(ready: State, ready_status: ProjectStatus) -> None:
    state = replace(ready, station_tab=True, send=SendState("ready", result=ready_status["result"]))

    result = view(state)["send"]["result"]
    assert result["hint"] == "Finish it in the Pluraprint tab: owner, colors and approval."
    assert result["line"] == "Sent · Job #1042 · Finish in the Pluraprint tab"


def test_result_card_leaves_out_unknown_facts(ready: State) -> None:
    result: ProjectResult = {
        "jobId": 7,
        "models": ["Bambu Lab X1 Carbon"],
        "durationSeconds": None,
        "materialGrams": None,
        "cost": None,
    }
    state = replace(ready, send=SendState("ready", result=result))

    assert view(state)["send"]["result"]["facts"] == [{"label": "Job", "value": "#7"}]


def test_result_card_without_a_cost(ready: State, ready_status: ProjectStatus) -> None:
    """The server doesn't price jobs from OrcaSlicer yet, so ``cost`` is null."""
    result = ready_status["result"]
    assert result is not None
    state = replace(ready, send=SendState("ready", result={**result, "cost": None}))

    labels = [fact["label"] for fact in view(state)["send"]["result"]["facts"]]
    assert "Cost" not in labels
    assert labels[:3] == ["Job", "Print time", "Material"]


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(20, "1 min"), (89, "1 min"), (600, "10 min"), (3600, "1 h"), (5400, "1 h 30 min")],
)
def test_duration_formatting(
    ready: State, ready_status: ProjectStatus, seconds: float, text: str
) -> None:
    result = ready_status["result"]
    assert result is not None
    state = replace(ready, send=SendState("ready", result={**result, "durationSeconds": seconds}))

    facts = view(state)["send"]["result"]["facts"]

    assert facts[1] == {"label": "Print time", "value": text}


def test_editing_note(ready: State, session_doc: ChannelSession) -> None:
    state = replace(ready, session={**session_doc, "openedJob": {"jobId": 12, "label": "Job #12"}})

    assert view(state)["editing"] == {"text": "Editing a copy of Job #12"}


def test_failed_sync_with_presets_is_a_warning(ready: State) -> None:
    state = replace(ready, sync=SyncState("failed", None))

    assert view(state)["sync"] == {"tone": "warning", "text": "Couldn't update presets."}
    assert blockers(state) == []


def test_display_name() -> None:
    assert display_name(full("PLA Red")) == "PLA Red"
    assert display_name("Generic PLA") == "Generic PLA"
    assert display_name(None) is None


# -- The compact bar's one line ----------------------------------------------------------


def test_summary_when_ready_is_the_matching_line(ready: State) -> None:
    assert view(ready)["summary"] == {"tone": "ok", "text": "3 printers can take this job"}


def test_summary_without_matching_is_empty(ready: State) -> None:
    assert view(replace(ready, matching=None))["summary"] is None


def test_summary_shows_the_most_important_blocker(ready: State) -> None:
    state = replace(ready, selection=replace(ready.selection, has_objects=False))

    assert view(state)["summary"] == {"tone": "warning", "text": "Add a model to the plate."}


def test_summary_takes_the_notice_tone(launch: Launch) -> None:
    assert view(State(launch=launch))["summary"] == {
        "tone": "warning",
        "text": "Waiting for Pluraprint Desktop…",
    }


@pytest.mark.parametrize(
    ("send", "text"),
    [
        (SendState("exporting"), "Preparing the project…"),
        (SendState("uploading"), "Uploading…"),
        (SendState("uploading", progress=0.426), "Uploading 43%"),
        (SendState("slicing"), "Pluraprint is slicing the project…"),
        (SendState("slicing", message="Queued behind 2 projects."), "Queued behind 2 projects."),
    ],
)
def test_summary_while_sending(ready: State, send: SendState, text: str) -> None:
    assert view(replace(ready, send=send))["summary"] == {"tone": "info", "text": text}


def test_summary_after_a_failed_send(ready: State) -> None:
    state = replace(ready, send=SendState("failed", message="The project is too large to send."))

    assert view(state)["summary"] == {
        "tone": "critical",
        "text": "The project is too large to send.",
    }


# -- User mode ------------------------------------------------------------------------------


def person_state(ready: State, **account: object) -> State:
    signed_in = AccountState(
        origin="https://print.example.edu",
        person={"userId": "u", "name": "Ada Lovelace", "email": "ada@example.edu"},
        can={"send": True, "sendToPrint": True},
    )
    return replace(ready, launch=None, session=None, account=replace(signed_in, **account))


def test_user_mode_needs_an_address_then_a_sign_in(ready: State) -> None:
    assert codes(person_state(ready, origin=None, person=None)) == ["address_needed"]
    assert codes(person_state(ready, person=None)) == ["not_signed_in"]
    approving = person_state(ready, person=None, sign_in=SignInState("KDPT-7WQM", "https://x"))
    assert codes(approving) == ["signing_in"]
    assert view(approving)["account"]["code"] == "KDPT-7WQM"
    assert codes(person_state(ready)) == []


def test_user_mode_shows_the_server_not_a_station(ready: State) -> None:
    state = view(person_state(ready, instance_name=None))

    assert state["mode"] == "user"
    assert state["header"] == {"instance": "print.example.edu", "station": None, "site": None}
    assert state["person"] is None
    assert state["editing"] is None
    assert state["account"]["status"] == "signedIn"
    assert state["account"]["person"]["initial"] == "A"


def test_user_mode_keeps_the_preset_checks(ready: State) -> None:
    state = person_state(ready, can={"send": True, "sendToPrint": False})
    state = replace(state, selection=replace(state.selection, has_objects=False))

    assert codes(state) == ["empty_plate"]


def test_a_person_who_may_not_send(ready: State) -> None:
    state = person_state(ready, can={"send": False, "sendToPrint": False})

    assert codes(state) == ["send_not_allowed"]
    assert view(state)["notice"]["tone"] == "critical"
