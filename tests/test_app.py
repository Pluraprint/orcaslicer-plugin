from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

import pytest

from pluraprint_orcaslicer.agent import Handoff
from pluraprint_orcaslicer.api import BundleAnswer, Rendering, ServerClient
from pluraprint_orcaslicer.app import (
    BUSY_ATTEMPTS,
    BUSY_RETRY_SECONDS,
    BUSY_RETRYING,
    FOLLOW_SECONDS,
    MAX_BUSY_RETRY_SECONDS,
    App,
)
from pluraprint_orcaslicer.bundle import BundleStore, render
from pluraprint_orcaslicer.channel import ChannelClient
from pluraprint_orcaslicer.constants import BUNDLE_ID, LAUNCH_FILE
from pluraprint_orcaslicer.contracts import (
    Bundle,
    ChannelReport,
    ChannelSession,
    Matching,
    MatchingRequest,
    ProjectDeclaration,
    ProjectStatus,
    StationHome,
    StationJob,
    StationPage,
)
from pluraprint_orcaslicer.http import HttpError, NetworkError, ProgressCallback
from pluraprint_orcaslicer.launch import Launch, parse_launch
from pluraprint_orcaslicer.selection import PresetEdits, Selection
from pluraprint_orcaslicer.state import SendState
from pluraprint_orcaslicer.ui import panel_html
from tests.conftest import (
    READY_CONFIG,
    FakeHost,
    FakeHttp,
    FakePanel,
    ManualWorker,
    full,
    in_use,
    schema_errors,
    selection,
)

NOW = 1_800_000_000.0
PROJECT_ID = "6d2b9c1e-3a4f-4b5c-8d7e-9f0a1b2c3d4e"


def take[T](answers: list[T | Exception]) -> T:
    assert answers, "the app made a request the test did not expect"
    answer = answers.pop(0)
    if isinstance(answer, Exception):
        raise answer
    return answer


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


class FakeChannel(ChannelClient):
    """Desktop's channel: answers with ``current``, or from ``script`` while it lasts."""

    def __init__(self, launch: Launch, session: ChannelSession) -> None:
        super().__init__(launch, FakeHttp())
        self.current = session
        self.script: list[ChannelSession | Exception] = []
        self.on_script_end: Callable[[], None] | None = None
        self.asked: list[int | None] = []
        self.reports: list[ChannelReport] = []
        self.report_error: Exception | None = None
        self.cleared = 0
        self.requested = 0
        self.launch = launch
        self.station_targets: list[StationHome | StationJob] = []

    def session(self, after: int | None = None) -> ChannelSession:
        self.asked.append(after)
        if not self.script:
            return self.current
        answer = self.script.pop(0)
        if not self.script and self.on_script_end is not None:
            self.on_script_end()
        if isinstance(answer, Exception):
            raise answer
        return answer

    def report(self, report: ChannelReport) -> None:
        if self.report_error is not None:
            raise self.report_error
        self.reports.append(report)

    def clear_person(self) -> None:
        self.cleared += 1

    def request_person(self) -> None:
        self.requested += 1

    def station_page(self, target: StationHome | StationJob) -> StationPage:
        self.station_targets.append(target)
        return {
            "url": "https://print.example.edu/station/sign-in?ticket=once",
            "expiresAt": "2026-12-03T09:01:00Z",
        }


class FakeServer(ServerClient):
    """The Pluraprint server: answers each request from its own script."""

    def __init__(self, launch: Launch) -> None:
        super().__init__(launch.origin, lambda _refresh: "unused", FakeHttp())
        self.bundles: list[BundleAnswer | Exception] = []
        self.matchings: list[Matching | Exception] = []
        self.uploads: list[ProjectStatus | Exception] = []
        self.statuses: list[ProjectStatus | Exception] = []
        self.bundle_requests: list[tuple[str | None, str | None]] = []
        self.renderings: list[str | None] = []
        self.matching_requests: list[MatchingRequest] = []
        self.uploaded: list[tuple[bytes, ProjectDeclaration]] = []
        self.idempotency_keys: list[str] = []
        self.polled: list[str] = []

    def use_token(self, token: Callable[[bool], str]) -> None:
        self._token = token

    def token(self, refresh: bool = False) -> str:
        return self._token(refresh)

    def bundle(
        self,
        etag: str | None,
        orca_version: str | None = None,
        rendering: Rendering | None = None,
    ) -> BundleAnswer:
        self.bundle_requests.append((etag, orca_version))
        self.renderings.append(rendering)
        return take(self.bundles)

    def matching(self, request: MatchingRequest) -> Matching:
        self.matching_requests.append(request)
        return take(self.matchings)

    def upload(
        self,
        project: Path,
        declaration: ProjectDeclaration,
        progress: ProgressCallback | None = None,
        *,
        idempotency_key: str,
    ) -> ProjectStatus:
        self.uploaded.append((project.read_bytes(), declaration))
        self.idempotency_keys.append(idempotency_key)
        if progress is not None:
            for sent in (0, 100, 200):
                progress(sent, 200)
        return take(self.uploads)

    def project(self, project_id: str) -> ProjectStatus:
        self.polled.append(project_id)
        return take(self.statuses)


@dataclass
class Harness:
    host: FakeHost
    worker: ManualWorker
    channel: FakeChannel
    server: FakeServer
    clock: Clock
    bundle: Bundle
    app: App

    @property
    def panel(self) -> FakePanel:
        assert self.host.panel is not None
        return self.host.panel

    @property
    def outbox(self) -> list[Path]:
        folder = self.host.storage_dir() / "outbox"
        return sorted(folder.iterdir()) if folder.exists() else []

    def message(self, kind: str) -> None:
        """A message from the panel page, which Orca delivers on its UI thread."""
        self.panel.on_message({"type": kind})

    def connect(self) -> None:
        """Start, load the page, hear from Desktop, sync presets and match printers."""
        self.server.bundles.append(BundleAnswer(self.bundle, '"etag-1"'))
        self.server.matchings.append({"printers": 3, "message": None})
        self.app.start()
        self.message("ready")
        self.app.apply_session(self.channel.current)
        self.worker.settle()
        self.message("refresh")  # What the page does when the app asks it to.
        self.worker.settle()


def changed(session: ChannelSession, **changes: Any) -> ChannelSession:
    return cast("ChannelSession", {**session, **changes})


def status(state: str, **changes: Any) -> ProjectStatus:
    base: ProjectStatus = {
        "id": PROJECT_ID,
        "state": "received",
        "message": None,
        "result": None,
        "retryAfterSeconds": None,
    }
    return cast("ProjectStatus", {**base, "state": state, **changes})


def make_harness(
    host: FakeHost,
    launch: Launch,
    session: ChannelSession,
    bundle: Bundle,
    *,
    run_channel_thread: bool = False,
) -> Harness:
    worker, clock = ManualWorker(), Clock()
    channel = FakeChannel(launch, session)
    server = FakeServer(launch)

    def make_server(_launch: Launch, token: Callable[[bool], str]) -> ServerClient:
        server.use_token(token)
        return server

    app = App(
        host,
        worker=worker,
        channel=lambda _launch: channel,
        server=make_server,
        clock=clock,
        run_channel_thread=run_channel_thread,
        detached=lambda task: task(),
    )
    return Harness(host, worker, channel, server, clock, bundle, app)


@pytest.fixture
def harness(
    host: FakeHost,
    launch_doc: dict[str, Any],
    launch: Launch,
    session_doc: ChannelSession,
    bundle_doc: Bundle,
) -> Harness:
    storage = host.storage_dir()
    storage.mkdir(parents=True)
    (storage / LAUNCH_FILE).write_text(json.dumps(launch_doc), encoding="utf-8")
    host.selection = selection()
    return make_harness(host, launch, session_doc, bundle_doc)


@pytest.fixture
def connected(harness: Harness) -> Harness:
    harness.connect()
    return harness


# -- Starting ------------------------------------------------------------------------------


def test_start_creates_a_hidden_panel_and_ready_renders_a_state(harness: Harness) -> None:
    harness.app.start()

    assert harness.worker.started
    assert harness.panel.html == panel_html()
    assert harness.panel.visible is False  # Its page still runs the plugin's UI work.
    assert harness.panel.messages == []

    harness.message("ready")

    state = harness.panel.last_state
    assert state["header"]["instance"] == "Example Makerspace"
    assert state["notice"] == {"tone": "warning", "text": "Waiting for Pluraprint Desktop…"}
    assert harness.app.state.orca_version == "2.5.3"
    assert harness.app.state.selection.printer == full("Bambu Lab X1C 0.4")


def test_start_without_a_launch_file_explains(host: FakeHost, harness: Harness) -> None:
    (host.storage_dir() / LAUNCH_FILE).unlink()

    harness.app.start()
    harness.message("ready")

    assert harness.panel.last_state["notice"] == {
        "tone": "critical",
        "text": "This OrcaSlicer isn't connected to Pluraprint. Open it from Pluraprint Desktop.",
    }
    assert harness.worker.later == []  # Nothing to sync without an instance.


def test_session_identifies_the_station_and_person(harness: Harness) -> None:
    harness.app.start()
    harness.message("ready")

    harness.app.apply_session(harness.channel.current)
    harness.worker.run()

    state = harness.panel.last_state
    assert state["header"] == {
        "instance": "Example Makerspace",
        "station": "Kiosk 2",
        "site": "Main Library",
    }
    assert state["person"] == {"identified": True, "name": "Ada Lovelace", "required": False}
    assert state["notice"] == {"tone": "info", "text": "Loading your printers and materials…"}
    (report,) = harness.channel.reports
    assert schema_errors("ChannelReport", report) == []
    assert report["bundleRevision"] is None
    assert report["orca"] == {"version": "2.5.3", "qualified": True}


def test_connect_syncs_presets_and_finds_printers(connected: Harness) -> None:
    app, host, server = connected.app, connected.host, connected.server

    assert server.bundle_requests == [(None, "2.5.3")]
    assert host.reloads == [BUNDLE_ID]
    assert (host.bundle_dir(BUNDLE_ID) / "machine" / "Bambu Lab X1C 0.4.json").is_file()
    assert {"type": "refresh"} in connected.panel.messages
    assert app.state.manifest is not None
    assert app.state.sync.status == "synced"
    assert app.state.sync.checked_at == NOW

    (request,) = server.matching_requests
    assert schema_errors("MatchingRequest", request) == []
    state = connected.panel.last_state
    assert state["send"]["enabled"] is True
    assert state["blockers"] == []
    assert state["job"]["matching"] == {"tone": "ok", "text": "3 printers can take this job"}

    report = connected.channel.reports[-1]
    assert schema_errors("ChannelReport", report) == []
    assert report["bundleRevision"] == "rev-2026-12-01"
    assert report["problems"] == []


def test_unchanged_reports_are_sent_once(connected: Harness) -> None:
    sent = len(connected.channel.reports)

    connected.app.apply_session(connected.channel.current)
    connected.worker.run()

    assert len(connected.channel.reports) == sent


def test_a_failed_report_is_sent_again(connected: Harness) -> None:
    connected.channel.report_error = NetworkError("The connection was refused.")
    connected.host.selection = replace(connected.host.selection, project_dirty=True)
    connected.message("refresh")
    connected.worker.run()
    connected.channel.report_error = None

    connected.app.apply_session(connected.channel.current)
    connected.worker.run()

    assert connected.channel.reports[-1]["project"]["dirty"] is True


def test_a_cached_bundle_is_used_until_the_server_answers(
    harness: Harness, host: FakeHost, bundle_doc: Bundle
) -> None:
    store = BundleStore(host.bundle_dir(BUNDLE_ID), host.storage_dir() / "bundle")
    store.write(render(bundle_doc))
    harness.server.bundles.append(BundleAnswer(None, '"rev-2026-12-01"'))
    harness.server.matchings.append({"printers": 1, "message": None})

    harness.app.start()
    harness.message("ready")

    assert harness.app.state.manifest is not None
    harness.app.apply_session(harness.channel.current)
    harness.worker.settle()
    assert harness.server.bundle_requests == [('"rev-2026-12-01"', "2.5.3")]
    assert host.reloads == []
    assert harness.app.state.sync.status == "synced"


# -- Syncing -------------------------------------------------------------------------------


def test_a_failed_sync_is_shown_and_retried(harness: Harness) -> None:
    harness.server.bundles.append(
        HttpError(500, "http_error", "Pluraprint had a problem. Try again in a moment.")
    )
    harness.app.start()
    harness.message("ready")
    harness.app.apply_session(harness.channel.current)
    harness.worker.run_later()

    assert harness.panel.last_state["notice"] == {
        "tone": "critical",
        "text": "Pluraprint had a problem. Try again in a moment.",
    }
    assert harness.channel.reports[-1]["problems"] == ["bundle_sync_failed"]
    assert [delay for delay, _ in harness.worker.later] == [2.0]

    harness.server.bundles.append(BundleAnswer(harness.bundle, None))
    harness.worker.run_later()

    assert harness.app.state.sync.status == "synced"
    assert harness.app.state.manifest is not None


def test_a_managed_kiosk_takes_presets_as_the_server_renders_them(connected: Harness) -> None:
    assert connected.server.renderings == [None]


def test_a_connected_orca_asks_for_flattened_presets(
    host: FakeHost,
    launch_doc: dict[str, Any],
    session_doc: ChannelSession,
    bundle_doc: Bundle,
) -> None:
    launch_doc = {**launch_doc, "mode": "connected"}
    storage = host.storage_dir()
    storage.mkdir(parents=True)
    (storage / LAUNCH_FILE).write_text(json.dumps(launch_doc), encoding="utf-8")
    host.selection = selection()
    harness = make_harness(host, parse_launch(launch_doc), session_doc, bundle_doc)

    harness.connect()

    assert harness.server.renderings == ["flattened"]


def test_print_settings_not_ready_waits_as_asked(harness: Harness) -> None:
    harness.server.bundles.append(
        HttpError(503, "print_settings_unavailable", "Not ready.", retry_after=45)
    )
    harness.app.start()
    harness.message("ready")
    harness.app.apply_session(harness.channel.current)
    harness.worker.run_later()

    assert harness.panel.last_state["notice"] == {
        "tone": "critical",
        "text": "Pluraprint is still preparing its print settings. Trying again shortly.",
    }
    assert [delay for delay, _ in harness.worker.later] == [45]


def test_an_unsupported_orca_version_is_explained_and_retried_slowly(harness: Harness) -> None:
    harness.server.bundles.append(HttpError(400, "orca_version_unsupported", "No."))
    harness.app.start()
    harness.message("ready")
    harness.app.apply_session(harness.channel.current)
    harness.worker.run_later()

    assert harness.app.state.sync.message == (
        "This Pluraprint server can't prepare presets for OrcaSlicer 2.5.3. "
        "Ask your administrator to update Pluraprint."
    )
    assert [delay for delay, _ in harness.worker.later] == [120]


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        ("protocol", "This Pluraprint server needs a newer Pluraprint plugin."),
        ("reload", "OrcaSlicer didn't load the new presets: Orca is busy"),
        ("network", "The network is unavailable."),
        ("malformed", "Pluraprint sent presets this plugin can't read."),
    ],
)
def test_sync_failures(harness: Harness, setup: str, message: str) -> None:
    bundle = copy.deepcopy(harness.bundle)
    if setup == "protocol":
        cast("dict[str, Any]", bundle)["protocol"] = 2
    if setup == "malformed":
        del cast("dict[str, Any]", bundle)["presets"]
    if setup == "reload":
        harness.host.reload_error = RuntimeError("Orca is busy")
    harness.server.bundles.append(
        NetworkError(message) if setup == "network" else BundleAnswer(bundle, None)
    )
    harness.app.start()
    harness.message("ready")
    harness.app.apply_session(harness.channel.current)
    harness.worker.run_later()

    assert harness.app.state.sync.status == "failed"
    assert harness.app.state.sync.message is not None
    assert harness.app.state.sync.message.startswith(message)


def test_a_preset_folder_that_cannot_be_written_is_reported(harness: Harness) -> None:
    harness.host.storage_dir().joinpath("bundle").write_text("in the way", encoding="utf-8")
    harness.server.bundles.append(BundleAnswer(harness.bundle, None))
    harness.app.start()
    harness.message("ready")
    harness.app.apply_session(harness.channel.current)
    harness.worker.run_later()

    assert harness.app.state.sync.status == "failed"
    assert harness.app.state.sync.message == "Couldn't write presets (File exists)."
    assert harness.worker.later == []


def test_a_missing_preset_folder_is_reported(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(_bundle_id: str) -> Path:
        raise RuntimeError("not installed in orca_plugins")

    monkeypatch.setattr(harness.host, "bundle_dir", unavailable)
    harness.app.start()
    harness.message("ready")

    assert harness.app.state.sync.message == "OrcaSlicer's preset folder isn't available."


def test_a_new_sync_hint_fetches_presets_again(connected: Harness) -> None:
    connected.channel.current = changed(connected.channel.current, revision=5, syncHint="hint-2")
    connected.server.bundles.append(BundleAnswer(None, '"etag-1"'))

    connected.app.apply_session(connected.channel.current)
    connected.worker.settle()

    assert connected.server.bundle_requests[-1] == ('"etag-1"', "2.5.3")


def test_new_presets_rematch_printers(connected: Harness) -> None:
    requests = len(connected.server.matching_requests)
    connected.server.matchings.append({"printers": 2, "message": None})
    bundle = copy.deepcopy(connected.bundle)
    cast("dict[str, Any]", bundle)["revision"] = "rev-2026-12-02"
    connected.server.bundles.append(BundleAnswer(bundle, None))
    connected.channel.current = changed(connected.channel.current, revision=5, syncHint="hint-2")

    connected.app.apply_session(connected.channel.current)
    connected.worker.settle()

    assert len(connected.server.matching_requests) == requests + 1


def test_retry_sync_from_the_panel(connected: Harness) -> None:
    connected.server.bundles.append(BundleAnswer(None, '"etag-1"'))

    connected.message("retrySync")

    assert [delay for delay, _ in connected.worker.later] == [0]
    connected.worker.settle()
    assert len(connected.server.bundle_requests) == 2


# -- Sending -------------------------------------------------------------------------------


def test_send_exports_uploads_and_follows_to_ready(
    connected: Harness, ready_status: ProjectStatus
) -> None:
    server = connected.server
    server.uploads.append(status("received", retryAfterSeconds=3))
    server.statuses.append(ready_status)

    connected.message("send")

    assert connected.app.state.send.phase == "exporting"
    (exported,) = connected.host.exported
    assert connected.outbox == [exported]

    connected.worker.run()

    (uploaded, declaration) = server.uploaded[0]
    assert schema_errors("ProjectDeclaration", declaration) == []
    assert declaration["projectSha256"] == hashlib.sha256(uploaded).hexdigest()
    # Named whenever someone identified; left out only when nobody has.
    person = declaration.get("person")
    assert person is not None
    assert person["userId"] == "3f1c2a8e-5b7d-4e2f-9a61-0c8d4b2e7f19"
    assert declaration["editedFromJobId"] is None
    assert connected.outbox == []
    progress = [m["send"]["progress"] for m in connected.panel.messages if m["type"] == "state"]
    assert [p for p in progress if p is not None] == [0.0, 0.5, 1.0]
    assert connected.app.state.send.phase == "slicing"

    assert connected.worker.run_later() == [3.0]

    assert server.polled == [PROJECT_ID]
    assert connected.app.state.send.phase == "ready"
    (window,) = connected.host.windows
    assert window.title == "Pluraprint · Job #1042"
    assert connected.host.notifications == []
    result = connected.panel.last_state["send"]["result"]
    assert result["facts"][0] == {"label": "Job", "value": "#1042"}

    connected.message("dismiss")

    assert connected.app.state.send == SendState()


def test_send_declares_the_job_being_edited(connected: Harness) -> None:
    opened = changed(connected.channel.current, openedJob={"jobId": 12, "label": "Job #12"})
    connected.app.apply_session(opened)
    connected.server.uploads.append(status("failed", message="Slicing failed."))

    connected.message("send")
    connected.worker.run()

    assert connected.server.uploaded[0][1]["editedFromJobId"] == 12
    assert connected.panel.last_state["editing"] == {"text": "Editing a copy of Job #12"}


def test_send_is_refused_while_blocked(connected: Harness) -> None:
    connected.host.selection = replace(connected.host.selection, has_objects=False)

    connected.message("send")

    assert connected.host.exported == []
    assert connected.app.state.send.phase == "idle"
    assert [b["code"] for b in connected.panel.last_state["blockers"]] == ["empty_plate"]


def test_send_with_nobody_identified_leaves_the_person_out(connected: Harness) -> None:
    connected.app.apply_session(changed(connected.channel.current, person=None))
    connected.server.uploads.append(status("received"))

    connected.message("send")
    connected.worker.run()

    assert len(connected.server.uploaded) == 1
    assert "person" not in connected.server.uploaded[0][1]
    assert connected.channel.requested == 0
    assert connected.host.opened_links == []


def identification_required() -> HttpError:
    return HttpError(
        403,
        "identification_required",
        "This station sends only for people who identify. Identify, then send again.",
    )


def test_a_station_that_wants_people_identified_asks_then_sends(connected: Harness) -> None:
    person = connected.channel.current["person"]
    connected.app.apply_session(changed(connected.channel.current, person=None))
    connected.server.uploads.append(identification_required())

    connected.message("send")
    connected.worker.run()

    assert connected.app.state.identify_to_send
    assert connected.app.state.send.phase == "identifying"
    assert connected.panel.last_state["person"]["required"] is True
    assert connected.channel.requested == 1  # A kiosk's Desktop is asked over the channel.
    assert connected.outbox == []

    # Desktop identifies someone: the panel's page brings the send back to the UI thread.
    connected.server.uploads.append(status("received"))
    connected.app.apply_session(changed(connected.channel.current, person=person))
    assert connected.panel.messages[-1] == {"type": "handoff"}
    connected.message("handoff")
    connected.worker.run()

    assert len(connected.host.exported) == 2
    assert person is not None
    sent = connected.server.uploaded[-1][1].get("person")
    assert sent is not None
    assert sent["userId"] == person["userId"]


def test_once_asked_the_next_send_identifies_first(connected: Harness) -> None:
    connected.app.apply_session(changed(connected.channel.current, person=None))
    connected.server.uploads.append(identification_required())
    connected.message("send")
    connected.worker.run()
    connected.message("dismiss")

    assert connected.app.state.send == SendState()

    connected.message("send")
    connected.worker.run()

    assert connected.app.state.send.phase == "identifying"
    assert len(connected.host.exported) == 1  # Only the first send was exported.


def test_a_panel_send_nobody_identifies_for_ends(connected: Harness) -> None:
    connected.app.apply_session(changed(connected.channel.current, person=None))
    connected.server.uploads.append(identification_required())
    connected.message("send")
    connected.worker.run()

    connected.worker.run_later()

    assert connected.app.state.send.phase == "failed"
    assert connected.app.state.send.message == (
        "Nobody identified in Pluraprint Desktop. Identify yourself, then print again."
    )


def test_a_failed_export_is_shown(connected: Harness) -> None:
    connected.host.export_error = RuntimeError("disk full")

    connected.message("send")

    assert connected.app.state.send == SendState(
        "failed", message="Couldn't prepare the project: disk full"
    )
    assert connected.outbox == []
    assert connected.worker.tasks == []


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (
            HttpError(413, "too_large", "The project is too large to send."),
            "The project is too large to send.",
        ),
        (
            NetworkError("The connection timed out."),
            "Couldn't reach Pluraprint. The connection timed out.",
        ),
        (status("failed"), "Pluraprint couldn't slice this project."),
        (status("failed", message="Supports are required."), "Supports are required."),
    ],
)
def test_upload_failures_are_shown(
    connected: Harness, answer: ProjectStatus | Exception, message: str
) -> None:
    connected.server.uploads.append(answer)

    connected.message("send")
    connected.worker.run()

    assert connected.app.state.send == SendState("failed", message=message)
    assert connected.panel.last_state["send"]["enabled"] is True
    assert connected.outbox == []


def test_a_selection_that_cannot_be_declared_fails_the_send(connected: Harness) -> None:
    connected.host.selection = selection(filament_settings_id="")

    connected.message("send")
    connected.worker.run()

    assert connected.app.state.send == SendState("failed", message="Choose a Pluraprint filament.")
    assert connected.server.uploaded == []
    assert connected.outbox == []


def busy(retry_after: float | None = 5) -> HttpError:
    return HttpError(429, "busy", "Too many projects.", retry_after=retry_after)


def test_each_send_has_its_own_idempotency_key(connected: Harness) -> None:
    connected.server.uploads.extend([status("failed"), status("failed")])

    for _ in range(2):
        connected.message("send")
        connected.worker.run()

    first, second = connected.server.idempotency_keys
    assert first != second
    assert all(len(key) >= 32 and key.isascii() and key.isprintable() for key in (first, second))


def test_a_busy_server_is_retried_with_the_same_key(
    connected: Harness, ready_status: ProjectStatus
) -> None:
    connected.server.uploads.extend([busy(7), busy(None), ready_status])

    connected.message("send")
    connected.worker.run()

    assert connected.app.state.send == SendState("uploading", message=BUSY_RETRYING)
    assert connected.panel.last_state["summary"] == {"tone": "info", "text": BUSY_RETRYING}
    assert connected.panel.last_state["send"]["enabled"] is False
    assert len(connected.outbox) == 1

    assert connected.worker.run_later() == [7]
    assert connected.worker.run_later() == [BUSY_RETRY_SECONDS]

    assert connected.app.state.send.phase == "ready"
    first, *retries = connected.server.idempotency_keys
    assert retries == [first, first]
    assert [declaration for _, declaration in connected.server.uploaded[1:]] == [
        connected.server.uploaded[0][1]
    ] * 2
    assert connected.outbox == []


@pytest.mark.parametrize(
    ("retry_after", "delay"), [(0, 1.0), (3600, MAX_BUSY_RETRY_SECONDS), (2.5, 2.5)]
)
def test_busy_waits_within_bounds(connected: Harness, retry_after: float, delay: float) -> None:
    connected.server.uploads.extend([busy(retry_after), status("failed")])

    connected.message("send")
    connected.worker.run()

    assert connected.worker.run_later() == [delay]


def test_a_busy_server_is_retried_a_bounded_number_of_times(connected: Harness) -> None:
    connected.server.uploads.extend([busy() for _ in range(BUSY_ATTEMPTS)])

    connected.message("send")
    connected.worker.settle()

    assert len(connected.server.uploaded) == BUSY_ATTEMPTS
    assert connected.app.state.send == SendState(
        "failed", message="Pluraprint is busy. Try again in a moment."
    )
    assert connected.outbox == []


def test_a_reset_while_busy_drops_the_send(connected: Harness) -> None:
    connected.server.uploads.append(busy())
    connected.message("send")
    connected.worker.run()

    connected.app.apply_session(changed(connected.channel.current, resets=1))
    connected.server.matchings.append({"printers": 3, "message": None})
    connected.worker.settle()

    assert len(connected.server.uploaded) == 1
    assert connected.app.state.send == SendState()
    assert connected.outbox == []


def test_orca_print_waits_out_a_busy_server(
    connected: Harness, ready_status: ProjectStatus
) -> None:
    connected.server.uploads.extend([busy(), ready_status])
    handoff = Handoff()

    connected.app.hand_off(handoff, lambda task: task())
    connected.worker.run()

    assert handoff.state.phase == "uploading"

    connected.worker.run_later()

    assert handoff.state.phase == "sent"


def test_a_reset_while_busy_ends_orca_print(connected: Harness) -> None:
    connected.server.uploads.append(busy())
    handoff = Handoff()
    connected.app.hand_off(handoff, lambda task: task())
    connected.worker.run()

    connected.app.apply_session(changed(connected.channel.current, resets=1))
    connected.server.matchings.append({"printers": 3, "message": None})
    connected.worker.settle()

    assert handoff.state.phase == "failed"
    assert len(connected.server.uploaded) == 1
    assert connected.outbox == []


def test_orca_cancels_while_the_server_is_busy(connected: Harness) -> None:
    connected.server.uploads.append(busy())
    handoff = Handoff()
    connected.app.hand_off(handoff, lambda task: task())
    connected.worker.run()

    handoff.cancel()
    connected.worker.run_later()

    assert len(connected.server.uploaded) == 1
    assert connected.app.state.send == SendState()
    assert connected.outbox == []


@pytest.mark.parametrize(
    ("edits", "code"),
    [
        ({"machine_edits": PresetEdits("m", (("nozzle_diameter", "0.6"),))}, "printer_changed"),
        ({"process": {"filename_format": "{input_filename}"}}, "process_setting_refused"),
        ({"plates": (1, 3)}, "plates_refused"),
    ],
)
def test_send_is_refused_for_changes_the_server_refuses(
    connected: Harness, edits: dict[str, Any], code: str
) -> None:
    process = edits.pop("process", None)
    connected.host.selection = in_use(replace(selection(), **edits), process=process)

    connected.message("send")

    assert connected.host.exported == []
    assert [b["code"] for b in connected.panel.last_state["blockers"]] == [code]


def test_following_gives_up_at_the_deadline(connected: Harness) -> None:
    connected.server.uploads.append(status("slicing", message="In the queue."))
    connected.server.statuses.append(status("slicing"))
    connected.message("send")
    connected.worker.run()

    assert connected.app.state.send == SendState("slicing", message="In the queue.")

    connected.clock.now += FOLLOW_SECONDS
    assert connected.worker.run_later() == [2.0]

    assert connected.app.state.send.phase == "failed"
    assert connected.app.state.send.message is not None
    assert "still working on this project" in connected.app.state.send.message
    assert connected.worker.later == []


def test_following_survives_a_network_error(
    connected: Harness, ready_status: ProjectStatus
) -> None:
    connected.server.uploads.append(status("received"))
    connected.server.statuses.extend([NetworkError("refused"), ready_status])
    connected.message("send")
    connected.worker.run()

    assert connected.worker.run_later() == [2.0]
    assert connected.worker.run_later() == [5]

    assert connected.app.state.send.phase == "ready"


def test_following_stops_on_a_server_error(connected: Harness) -> None:
    connected.server.uploads.append(status("received"))
    connected.server.statuses.append(HttpError(404, "not_found", "That project is gone."))
    connected.message("send")
    connected.worker.run()
    connected.worker.run_later()

    assert connected.app.state.send == SendState("failed", message="That project is gone.")


def test_a_desktop_reset_clears_the_send(connected: Harness) -> None:
    connected.server.uploads.append(status("failed"))
    connected.message("send")
    connected.worker.run()

    connected.app.apply_session(changed(connected.channel.current, resets=1))

    assert connected.app.state.send == SendState()
    assert connected.app.state.matching is None

    requests = len(connected.server.matching_requests)
    connected.server.matchings.append({"printers": 2, "message": None})
    connected.worker.settle()
    assert len(connected.server.matching_requests) == requests + 1


# -- Tokens --------------------------------------------------------------------------------


def test_token_comes_from_the_session(connected: Harness) -> None:
    asked = len(connected.channel.asked)

    assert connected.server.token() == "server-token-for-tests-0001"
    assert len(connected.channel.asked) == asked


# NOW is 2027-01-15T08:00:00Z.
@pytest.mark.parametrize("expires_at", ["2027-01-15T08:00:10Z", "not a date"])
def test_an_expiring_token_is_renewed(connected: Harness, expires_at: str) -> None:
    session = connected.channel.current
    expiring = changed(session, server={"token": "old-token", "expiresAt": expires_at})
    connected.app.apply_session(expiring)

    assert connected.server.token() == "server-token-for-tests-0001"
    assert connected.channel.asked[-1] is None


def test_a_refresh_always_asks_desktop(connected: Harness) -> None:
    connected.channel.current = changed(
        connected.channel.current,
        server={"token": "fresh-token-0000000000", "expiresAt": "2099-01-01T00:00:00Z"},
    )

    assert connected.server.token(refresh=True) == "fresh-token-0000000000"
    assert connected.app.state.session == connected.channel.current


# -- Desktop channel -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (
            HttpError(401, "unauthorized", "No."),
            "Pluraprint Desktop didn't accept this plugin. Restart OrcaSlicer from Desktop.",
        ),
        (NetworkError("refused"), "Can't reach Pluraprint Desktop. Is it running?"),
    ],
)
def test_channel_loop_follows_the_session_and_reports_errors(
    harness: Harness,
    launch: Launch,
    error: Exception,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[threading.Thread] = []

    class RecordedThread(threading.Thread):
        def start(self) -> None:
            started.append(self)
            super().start()

    monkeypatch.setattr(threading, "Thread", RecordedThread)
    looping = make_harness(
        harness.host, launch, harness.channel.current, harness.bundle, run_channel_thread=True
    )
    looping.channel.script = [looping.channel.current, error]
    looping.channel.on_script_end = looping.app.stop

    looping.app.start()
    (thread,) = started
    thread.join(5)

    assert not thread.is_alive()
    assert looping.channel.asked == [None, 4]
    assert looping.app.state.session == looping.channel.current
    assert looping.app.state.channel_error == message
    assert not looping.app.state.connected
    assert looping.worker.stopped


# -- Panel and Orca events -----------------------------------------------------------------


def test_slicing_check_before_presets_load(harness: Harness) -> None:
    (problem,) = harness.app.slicing_check(selection().read)

    assert problem.code == "printer_not_pluraprint"
    assert "presets aren't loaded yet" in problem.message


def test_slicing_check_returns_problems(connected: Harness) -> None:
    assert connected.app.slicing_check(selection().read) == []
    problems = connected.app.slicing_check(selection(layer_height="0.5").read)
    assert [p.code for p in problems] == ["limit_exceeded"]


def test_selection_changes_rematch_printers(connected: Harness) -> None:
    connected.server.matchings.append({"printers": 0, "message": "Every X1C is busy."})
    connected.host.selection = selection(filament_colour="#D32F2F;#FFFFFF")

    connected.message("refresh")
    connected.worker.settle()

    assert connected.server.matching_requests[-1]["filaments"][1]["color"] == "#FFFFFF"
    assert connected.panel.last_state["blockers"] == [
        {"code": "no_printer", "message": "Every X1C is busy."}
    ]


def test_matching_is_optional(connected: Harness) -> None:
    connected.server.matchings.append(NetworkError("The connection timed out."))
    connected.host.selection = selection(filament_colour="#D32F2F;#FFFFFF")

    connected.message("refresh")
    connected.worker.settle()

    assert connected.app.state.matching is None
    assert connected.panel.last_state["send"]["enabled"] is True


def test_a_selection_with_problems_is_not_matched(connected: Harness) -> None:
    connected.host.selection = selection(printer_settings_id="Generic printer")

    connected.message("refresh")
    connected.worker.settle()

    assert len(connected.server.matching_requests) == 1
    assert connected.app.state.matching is None


def test_an_unreadable_selection_keeps_the_last_one(
    connected: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = connected.app.state.selection

    def unavailable(_keys: object) -> Selection:
        raise RuntimeError("no preset bundle")

    monkeypatch.setattr(connected.host, "read_selection", unavailable)
    connected.message("refresh")

    assert connected.app.state.selection is before


def test_orca_print_events_to_a_pluraprint_printer_warn(connected: Harness) -> None:
    connected.panel.messages.clear()

    connected.app.on_lifecycle("PrintJobStarted")
    connected.app.on_lifecycle("ObjectAdded")
    connected.worker.run()

    assert connected.panel.messages == [{"type": "refresh"}, {"type": "refresh"}]
    (notification,) = connected.host.notifications
    assert notification[0] == "warning"
    assert "Send to Pluraprint" in notification[1]
    link, show = connected.host.links[notification[1]]
    assert link == "Show Pluraprint"
    show()
    assert connected.panel.visible is True


def test_prints_to_the_persons_own_printers_are_theirs(connected: Harness) -> None:
    connected.host.selection = replace(
        connected.host.selection, config={**READY_CONFIG, "printer_settings_id": "My Prusa"}
    )
    connected.message("refresh")

    connected.app.on_lifecycle("PrintJobStarted")
    connected.worker.run()

    assert connected.host.notifications == []


def test_pluraprint_agent_jobs_do_not_warn(connected: Harness) -> None:
    connected.app.on_lifecycle("PrintJobStarted", pluraprint=True)
    connected.app.on_lifecycle("SendJobStarted", pluraprint=True)
    connected.worker.run()
    assert connected.host.notifications == []

    # A print-host upload never comes from the agent.
    connected.app.on_lifecycle("UploadStarted", pluraprint=True)
    connected.worker.run()
    assert [level for level, _ in connected.host.notifications] == ["warning"]


# -- Orca's Print and Send through the printer agent ---------------------------------------


def test_orca_print_sends_the_project(connected: Harness, ready_status: ProjectStatus) -> None:
    connected.server.uploads.append(status("received", retryAfterSeconds=3))
    connected.server.statuses.append(ready_status)
    handoff, queued = Handoff(), list[Callable[[], None]]()

    connected.app.hand_off(handoff, queued.append)  # Orca's job thread.

    assert connected.panel.visible is False  # Orca's job shows the progress.
    assert handoff.state.phase == "waiting"
    (export,) = queued
    export()  # Orca's UI thread.

    assert handoff.state.phase == "exporting"
    assert len(connected.host.exported) == 1

    connected.worker.run()

    assert handoff.state.phase == "sent"
    assert connected.app.state.send.phase == "slicing"
    assert connected.outbox == []
    assert connected.worker.run_later() == [3.0]
    assert connected.app.state.send.phase == "ready"


def test_orca_print_asks_the_page_without_orca_queue(connected: Harness) -> None:
    connected.server.uploads.append(status("received"))
    handoff = Handoff()

    connected.app.hand_off(handoff, None)

    assert connected.panel.messages[-1] == {"type": "handoff"}
    connected.message("handoff")
    connected.message("ready")  # A page that just loaded asks too; one export only.

    assert len(connected.host.exported) == 1
    assert handoff.state.phase == "exporting"


def test_orca_print_is_refused_with_the_reason(connected: Harness) -> None:
    connected.host.selection = replace(connected.host.selection, has_objects=False)
    handoff = Handoff()

    connected.app.hand_off(handoff, lambda task: task())
    connected.worker.run()

    reason = "Add a model to the plate."
    assert handoff.state.phase == "failed"
    assert handoff.state.message == reason
    assert connected.host.exported == []
    assert connected.host.notifications == [("error", reason)]
    assert connected.host.links[reason][0] == "Show Pluraprint"


def test_orca_print_with_nobody_identified_sends(connected: Harness) -> None:
    connected.app.apply_session(changed(connected.channel.current, person=None))
    connected.server.uploads.append(status("received"))
    handoff = Handoff()

    connected.app.hand_off(handoff, lambda task: task())
    connected.worker.run()

    assert handoff.state.phase == "sent"
    assert "person" not in connected.server.uploaded[0][1]


def test_orca_print_asks_desktop_when_the_station_wants_people_identified(
    connected: Harness,
) -> None:
    person = connected.channel.current["person"]
    connected.app.apply_session(changed(connected.channel.current, person=None))
    connected.server.uploads.append(identification_required())
    handoff, queued = Handoff(), list[Callable[[], None]]()

    connected.app.hand_off(handoff, queued.append)
    queued.pop()()  # Orca's UI thread.
    connected.worker.run()

    assert handoff.state.phase == "identifying"
    assert connected.app.state.send == SendState()  # Orca's job shows it, not the panel.
    assert connected.channel.requested == 1
    assert connected.host.notifications == [
        ("info", "Identify yourself in Pluraprint Desktop to send this print.")
    ]

    # Desktop identifies someone: the print goes ahead on Orca's UI thread.
    connected.server.uploads.append(status("received"))
    connected.app.apply_session(changed(connected.channel.current, person=person))
    queued.pop()()

    assert handoff.state.phase == "exporting"
    assert len(connected.host.exported) == 2


def test_beside_a_persons_own_orca_the_identify_link_brings_desktop_forward(
    host: FakeHost,
    launch_doc: dict[str, Any],
    session_doc: ChannelSession,
    bundle_doc: Bundle,
) -> None:
    launch_doc = {**launch_doc, "mode": "connected"}
    storage = host.storage_dir()
    storage.mkdir(parents=True)
    (storage / LAUNCH_FILE).write_text(json.dumps(launch_doc), encoding="utf-8")
    host.selection = selection()
    harness = make_harness(host, parse_launch(launch_doc), session_doc, bundle_doc)
    harness.connect()
    harness.app.apply_session(changed(harness.channel.current, person=None))
    harness.server.uploads.append(identification_required())

    harness.message("send")
    harness.worker.run()

    assert harness.host.opened_links == [
        f"pluraprint-desktop://identify?server=https%3A%2F%2Fprint.example.edu&pid={os.getpid()}"
    ]
    assert harness.channel.requested == 0

    # Without a way to open it, Desktop is asked over the channel instead.
    harness.host.links_open = False
    harness.message("dismiss")
    harness.message("send")
    harness.worker.run()
    assert harness.channel.requested == 1


def test_orca_print_is_refused_while_sending(connected: Harness) -> None:
    connected.server.uploads.append(status("received"))
    connected.message("send")
    handoff = Handoff()

    connected.app.hand_off(handoff, lambda task: task())

    assert handoff.state.message == (
        "Pluraprint is already sending a project. Try again when it's done."
    )


def test_orca_cancels_the_upload(connected: Harness) -> None:
    handoff = Handoff()
    connected.app.hand_off(handoff, lambda task: task())

    handoff.cancel()
    connected.worker.run()

    assert connected.app.state.send == SendState()
    assert connected.outbox == []


def test_orca_cancels_before_the_export(connected: Harness) -> None:
    handoff, queued = Handoff(), list[Callable[[], None]]()
    connected.app.hand_off(handoff, queued.append)

    handoff.cancel()
    queued[0]()

    assert connected.host.exported == []
    assert connected.app.state.send == SendState()


@pytest.mark.parametrize(
    "export_error", [None, RuntimeError("disk full")], ids=["upload", "export"]
)
def test_orca_print_failures_end_the_job(
    connected: Harness, export_error: Exception | None
) -> None:
    connected.host.export_error = export_error
    connected.server.uploads.append(HttpError(413, "too_large", "The project is too large."))
    handoff = Handoff()

    connected.app.hand_off(handoff, lambda task: task())
    connected.worker.run()

    assert handoff.state.phase == "failed"
    assert handoff.state.message == connected.app.state.send.message


def test_a_second_orca_print_replaces_a_waiting_one(connected: Harness) -> None:
    first, second = Handoff(), Handoff()
    queued = list[Callable[[], None]]()

    connected.app.hand_off(first, queued.append)
    connected.app.hand_off(second, queued.append)

    assert first.state.phase == "failed"
    for task in queued:
        task()
    assert second.state.phase == "exporting"
    assert len(connected.host.exported) == 1


def test_a_closing_panel_does_not_break_the_app(
    connected: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    def closed(_message: dict[str, Any]) -> None:
        raise RuntimeError("panel destroyed")

    monkeypatch.setattr(connected.panel, "post", closed)

    connected.message("dismiss")
    connected.app.on_lifecycle("ObjectAdded")

    assert connected.app.state.send == SendState()


def test_clear_person_asks_desktop(connected: Harness) -> None:
    connected.message("clearPerson")
    connected.worker.run()

    assert connected.channel.cleared == 1


def test_unknown_messages_are_ignored(connected: Harness) -> None:
    before = len(connected.panel.messages)

    connected.panel.on_message({"type": "launchMissiles"})
    connected.panel.on_message("ready")

    assert len(connected.panel.messages) == before


def test_open_panel_shows_an_open_panel_or_opens_a_new_one(connected: Harness) -> None:
    first = connected.panel

    connected.app.open_panel()
    assert first.shown == 1
    assert connected.panel is first

    first.open = False
    first.on_close()
    connected.app.open_panel()
    connected.message("ready")

    assert connected.panel is not first
    assert connected.panel.last_state["send"]["enabled"] is True


def close_panel(harness: Harness) -> FakePanel:
    """The person closes the panel; Orca calls ``on_close`` on its UI thread."""
    panel = harness.panel
    panel.open = False
    panel.on_close()
    return panel


def test_closing_the_panel_hides_it_from_then_on(connected: Harness) -> None:
    closed = close_panel(connected)
    connected.worker.run()

    # A hidden panel takes its place, and nobody is told: the plugin menu shows it again.
    assert connected.panel is not closed
    assert connected.panel.visible is False
    assert connected.host.notifications == []


def test_a_hidden_panel_keeps_the_plugin_working(connected: Harness) -> None:
    close_panel(connected)
    connected.message("ready")

    connected.app.apply_session(connected.channel.current)
    connected.worker.settle()

    assert connected.panel.last_state["send"]["enabled"] is True


def test_the_panel_is_shown_again_after_the_person_showed_it(harness: Harness) -> None:
    harness.app.start()
    harness.app.open_panel()  # Orca's plugin menu.
    assert harness.panel.visible is True
    harness.app.stop()

    restarted = make_harness(
        harness.host, harness.channel.launch, harness.channel.current, harness.bundle
    )
    restarted.app.start()

    assert restarted.panel.visible is True


def test_no_notice_when_the_plugin_stops(connected: Harness) -> None:
    connected.app.stop()
    close_panel(connected)

    assert connected.host.links == {}


def test_stop_stops_the_worker(connected: Harness) -> None:
    connected.app.stop()

    assert connected.worker.stopped


# -- The Pluraprint tab --------------------------------------------------------------------


class TabRecorder:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def post(self, message: dict[str, Any]) -> None:
        self.messages.append(message)


def nonce_of(html: str) -> str:
    return html.split('data-nonce="', 1)[1].split('"', 1)[0]


def test_the_tab_signs_in_once_desktop_answers(harness: Harness) -> None:
    tab = TabRecorder()
    harness.app.start()
    harness.app.attach_tab(tab)
    nonce = nonce_of(harness.app.tab_html())

    harness.app.on_tab_message({"type": "ready", "nonce": nonce})
    harness.worker.run()
    assert tab.messages[-1]["status"] == "waiting"

    harness.app.apply_session(harness.channel.current)
    harness.worker.run()

    assert harness.channel.station_targets == [{"kind": "home"}]
    assert tab.messages[-1] == {
        "type": "navigate",
        "nonce": nonce,
        "url": "https://print.example.edu/station/sign-in?ticket=once",
    }


def test_a_sent_job_opens_in_the_tab(connected: Harness, ready_status: ProjectStatus) -> None:
    tab = TabRecorder()
    connected.app.attach_tab(tab)
    connected.server.uploads.append(ready_status)

    connected.message("send")
    connected.worker.settle()

    assert {"type": "pluraprint.station.open", "target": {"kind": "job", "jobId": 1042}} in (
        tab.messages
    )
    connected.host.open_windows[0].close()
    hint = connected.panel.last_state["send"]["result"]["hint"]
    assert hint == "Finish it in the Pluraprint tab: owner, colors and approval."


def test_a_desktop_reset_sends_the_tab_home(connected: Harness) -> None:
    tab = TabRecorder()
    connected.app.attach_tab(tab)
    connected.server.matchings.append({"printers": 3, "message": None})

    connected.app.apply_session(changed(connected.channel.current, resets=1))

    assert {"type": "pluraprint.station.reset"} in tab.messages


def test_a_detached_tab_hears_nothing(connected: Harness) -> None:
    tab = TabRecorder()
    connected.app.attach_tab(tab)
    connected.app.detach_tab()
    connected.app.stop()

    assert not connected.app.state.station_tab
    assert all(m["type"] == "status" for m in tab.messages)


def test_an_unconnected_orca_tab_explains(host: FakeHost, harness: Harness) -> None:
    (host.storage_dir() / LAUNCH_FILE).unlink()
    tab = TabRecorder()
    harness.app.attach_tab(tab)
    harness.app.start()

    assert tab.messages[-1]["status"] == "unavailable"


# -- The job window ------------------------------------------------------------------------

SIGN_IN = "https://print.example.edu/station/sign-in?ticket=once"


def sent(harness: Harness, status: ProjectStatus) -> None:
    harness.server.uploads.append(status)
    harness.message("send")
    harness.worker.settle()


def with_job(status: ProjectStatus, job_id: int) -> ProjectStatus:
    result = status["result"]
    assert result is not None
    return cast("ProjectStatus", {**status, "result": {**result, "jobId": job_id}})


def test_a_sent_job_opens_its_window_signed_in_to_the_job(
    connected: Harness, ready_status: ProjectStatus
) -> None:
    sent(connected, ready_status)

    (window,) = connected.host.open_windows
    assert window.title == "Pluraprint · Job #1042"
    # Orca can drop a post made before the page loads, so nothing happens until it asks.
    assert connected.channel.station_targets == []

    window.on_message({"type": "ready", "nonce": window.nonce})
    connected.worker.run()

    assert connected.channel.station_targets == [{"kind": "job", "jobId": 1042, "window": True}]
    assert window.messages[-1] == {"type": "navigate", "nonce": window.nonce, "url": SIGN_IN}
    result = connected.panel.last_state["send"]["result"]
    assert result["hint"] == "Finish it in its window: owner, colors and approval."
    assert result["line"] == "Sent · Job #1042 · Finish in its window"


def test_the_window_keeps_the_launcher_safeguards(
    connected: Harness, ready_status: ProjectStatus
) -> None:
    sent(connected, ready_status)
    (window,) = connected.host.windows
    tab = TabRecorder()
    connected.app.attach_tab(tab)
    tab_nonce = nonce_of(connected.app.tab_html())

    # The tab's nonce, or none, gets the window nothing.
    window.on_message({"type": "ready", "nonce": tab_nonce})
    window.on_message({"type": "ready"})
    connected.worker.run()
    assert connected.channel.station_targets == []

    window.on_message({"type": "ready", "nonce": window.nonce})
    connected.worker.run()
    # Once spent, whatever page the window shows can't ask again.
    window.on_message({"type": "ready", "nonce": window.nonce})
    connected.worker.run()

    assert connected.channel.station_targets == [{"kind": "job", "jobId": 1042, "window": True}]
    assert window.nonce != tab_nonce
    assert [m["type"] for m in tab.messages if m["type"] == "navigate"] == []


def test_a_foreign_link_is_not_followed_in_the_window(
    connected: Harness, ready_status: ProjectStatus, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent(connected, ready_status)
    (window,) = connected.host.windows

    def foreign(_target: StationHome | StationJob) -> StationPage:
        return {"url": "https://elsewhere.example.com/", "expiresAt": "2026-12-03T09:01:00Z"}

    monkeypatch.setattr(connected.channel, "station_page", foreign)

    window.on_message({"type": "ready", "nonce": window.nonce})
    connected.worker.run()

    assert all(m["type"] != "navigate" for m in window.messages)
    assert window.messages[-1]["status"] == "failed"


def test_a_second_send_replaces_the_window(connected: Harness, ready_status: ProjectStatus) -> None:
    sent(connected, ready_status)
    first = connected.host.windows[0]
    connected.message("dismiss")
    sent(connected, with_job(ready_status, 1043))

    second = connected.host.windows[-1]
    assert connected.host.open_windows == [second]
    assert second.title == "Pluraprint · Job #1043"
    assert second.nonce != first.nonce

    # The replaced window's launcher is gone with it.
    first.on_message({"type": "ready", "nonce": first.nonce})
    second.on_message({"type": "ready", "nonce": second.nonce})
    connected.worker.run()

    assert connected.channel.station_targets == [{"kind": "job", "jobId": 1043, "window": True}]
    assert connected.app.state.job_window


def test_the_window_closes_when_its_job_is_queued(
    connected: Harness, ready_status: ProjectStatus
) -> None:
    sent(connected, ready_status)
    (window,) = connected.host.windows

    window.on_message({"type": "pluraprint.station.done", "jobId": 1042, "outcome": "queued"})
    connected.worker.run()

    assert connected.host.open_windows == []
    assert not connected.app.state.job_window
    assert ("info", "Job #1042 is in the Pluraprint queue.") in connected.host.notifications


def test_a_rejected_job_closes_its_window_quietly(
    connected: Harness, ready_status: ProjectStatus
) -> None:
    sent(connected, ready_status)
    (window,) = connected.host.windows

    window.on_message({"type": "pluraprint.station.done", "jobId": 1042, "outcome": "closed"})
    connected.worker.run()

    assert connected.host.open_windows == []
    assert connected.host.notifications == []


@pytest.mark.parametrize(
    "message",
    [
        {"type": "pluraprint.station.done", "jobId": 7, "outcome": "queued"},
        {"type": "pluraprint.station.done", "jobId": 1042, "outcome": "printed"},
        {"type": "pluraprint.station.done", "jobId": "1042", "outcome": "queued"},
        {"type": "pluraprint.station.done"},
    ],
)
def test_the_window_stays_for_another_jobs_done(
    connected: Harness, ready_status: ProjectStatus, message: dict[str, object]
) -> None:
    sent(connected, ready_status)
    (window,) = connected.host.windows

    window.on_message(message)
    connected.worker.run()

    assert connected.host.open_windows == [window]


def test_a_replaced_windows_done_leaves_the_new_window(
    connected: Harness, ready_status: ProjectStatus
) -> None:
    sent(connected, ready_status)
    first = connected.host.windows[0]
    connected.message("dismiss")
    sent(connected, with_job(ready_status, 1043))
    second = connected.host.windows[-1]

    first.on_message({"type": "pluraprint.station.done", "jobId": 1042, "outcome": "queued"})
    connected.worker.run()

    assert connected.host.open_windows == [second]


def test_closing_the_window_forgets_it(connected: Harness, ready_status: ProjectStatus) -> None:
    sent(connected, ready_status)
    (window,) = connected.host.windows

    window.close()  # The person closed it.
    connected.app.apply_session(changed(connected.channel.current, resets=1))

    assert not connected.app.state.job_window
    assert window.messages == []


def test_a_desktop_reset_closes_the_window_and_sends_the_tab_home(
    connected: Harness, ready_status: ProjectStatus
) -> None:
    tab = TabRecorder()
    connected.app.attach_tab(tab)
    sent(connected, ready_status)
    connected.server.matchings.append({"printers": 3, "message": None})

    connected.app.apply_session(changed(connected.channel.current, resets=1))

    assert connected.host.open_windows == []
    assert not connected.app.state.job_window
    assert {"type": "pluraprint.station.reset"} in tab.messages


def test_without_a_window_the_notification_and_tab_remain(
    connected: Harness, ready_status: ProjectStatus
) -> None:
    connected.host.window_error = RuntimeError("OrcaSlicer is closing")
    tab = TabRecorder()
    connected.app.attach_tab(tab)

    sent(connected, ready_status)

    assert connected.host.notifications == [("info", "Sent to Pluraprint as job #1042.")]
    assert {"type": "pluraprint.station.open", "target": {"kind": "job", "jobId": 1042}} in (
        tab.messages
    )
    assert not connected.app.state.job_window


def test_stop_closes_the_window(connected: Harness, ready_status: ProjectStatus) -> None:
    sent(connected, ready_status)

    connected.app.stop()

    assert connected.host.open_windows == []
