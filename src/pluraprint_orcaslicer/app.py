"""The plugin at run time: state, threads, Desktop, the server and the panel.

Threads, and what may run on each:

- **UI thread** (panel messages): reading the selection and exporting the project. Orca only
  allows these there. Lifecycle events may arrive on any thread, so they ask the page to
  send a ``refresh`` message back, which arrives on the UI thread.
- **Channel thread**: long-polls Desktop for the session (tokens, person, sync hint).
- **Worker thread**: bundle sync, matching, uploads and reports, one at a time. It also opens
  the job window, which Orca files under the plugin running on the calling thread.
- **Slicing thread**: the slicing check, which only reads the current manifest.
- **Orca's job thread**: Orca's Print or Send through the Pluraprint printer agent waits there
  (``agent.PluraprintAgent.hand_over``) while the app exports on the UI thread and uploads on
  the worker, as **Send to Pluraprint** does.

State is immutable and replaced under a lock; every change re-renders the panel.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Final, cast

from pluraprint_orcaslicer import declaration as declarations
from pluraprint_orcaslicer import origins
from pluraprint_orcaslicer.__about__ import __version__
from pluraprint_orcaslicer.agent import IDENTIFY_SECONDS, NOT_IDENTIFIED, Handoff
from pluraprint_orcaslicer.api import ServerClient, describe
from pluraprint_orcaslicer.bundle import BundleStore, render
from pluraprint_orcaslicer.channel import ChannelClient
from pluraprint_orcaslicer.check import Problem, check
from pluraprint_orcaslicer.constants import BUNDLE_ID, PROTOCOL
from pluraprint_orcaslicer.contracts import (
    ChannelReport,
    ChannelSession,
    MatchingRequest,
    ProjectDeclaration,
    ProjectStatus,
)
from pluraprint_orcaslicer.desktop_link import identify_link
from pluraprint_orcaslicer.host import Host, Panel, Window
from pluraprint_orcaslicer.http import HttpClient, HttpError, NetworkError
from pluraprint_orcaslicer.launch import Launch, LaunchError, launch_path, read_launch
from pluraprint_orcaslicer.manifest import Manifest
from pluraprint_orcaslicer.selection import SELECTION_KEYS, Selection
from pluraprint_orcaslicer.state import Blocker, SendState, State, SyncState, blockers, view
from pluraprint_orcaslicer.tab import Connection, DoneOutcome, StationHandle, StationView
from pluraprint_orcaslicer.tls import create_ssl_context
from pluraprint_orcaslicer.ui import panel_html
from pluraprint_orcaslicer.worker import Worker

_log = logging.getLogger(__name__)

#: Refresh a server token this long before it expires.
TOKEN_MARGIN_SECONDS: Final = 30
#: Give up following a project after this long; the station shows it anyway.
FOLLOW_SECONDS: Final = 15 * 60
#: Wait this long after the last sync hint before fetching, so a burst becomes one fetch.
SYNC_QUIET_SECONDS: Final = 0.5
MATCHING_QUIET_SECONDS: Final = 0.4
MAX_BACKOFF_SECONDS: Final = 30.0
#: When the server is still preparing print settings and doesn't say how long to wait.
SETTINGS_RETRY_SECONDS: Final = 30.0
#: How many times one send is uploaded while the server answers ``busy``, and how long to wait
#: between attempts when it gives no ``Retry-After`` (and at most, when it does).
BUSY_ATTEMPTS: Final = 4
BUSY_RETRY_SECONDS: Final = 5.0
MAX_BUSY_RETRY_SECONDS: Final = 30.0
BUSY_RETRYING: Final = "Pluraprint is busy, retrying…"
#: Orca's own Print, Send and print-host upload. Pluraprint refuses them unless they go through
#: its printer agent.
_PRINT_EVENTS: Final = frozenset({"UploadStarted", "PrintJobStarted", "SendJobStarted"})
#: The link that shows the Pluraprint panel from a notification.
_SHOW_PANEL: Final = "Show Pluraprint"
#: The panel's visibility, in the plugin's storage folder.
_PANEL_FILE: Final = "panel.json"
_ALREADY_SENDING: Final = "Pluraprint is already sending a project. Try again when it's done."
_IDENTIFY: Final = "Identify yourself in Pluraprint Desktop to send this print."
_CLEARED: Final = "The kiosk was reset, so the project wasn't sent."


class App:
    def __init__(
        self,
        host: Host,
        *,
        worker: Worker | None = None,
        channel: Callable[[Launch], ChannelClient] = ChannelClient,
        server: Callable[[Launch, Callable[[bool], str]], ServerClient] | None = None,
        clock: Callable[[], float] = time.time,
        run_channel_thread: bool = True,
        detached: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self._host = host
        self._worker = worker or Worker()
        self._make_channel = channel
        self._make_server = server or _default_server
        self._clock = clock
        self._run_channel_thread = run_channel_thread
        self._detached = detached or _run_detached

        self._lock = threading.RLock()
        self._state = State()
        self._panel: Panel | None = None
        self._last_view: dict[str, Any] | None = None
        self._channel: ChannelClient | None = None
        self._server: ServerClient | None = None
        self._store: BundleStore | None = None
        self._storage: Path | None = None
        self._etag: str | None = None
        self._stopped = threading.Event()
        self._sync_pending = False
        self._sync_failures = 0
        self._matching_key: tuple[Any, ...] | None = None
        self._last_report: ChannelReport | None = None
        self._token_lock = threading.Lock()
        self._tab = StationView(self._worker.submit)
        #: The sent job's window and its station pages; one at a time.
        self._window: tuple[StationView, Window] | None = None
        #: Orca's Print or Send waiting for the UI thread to export the project.
        self._handoff: Handoff | None = None
        #: Orca's queue onto its UI thread, from the printer agent's last hand-off.
        self._run_on_ui: Callable[[Callable[[], None]], None] | None = None

    # -- Lifecycle ------------------------------------------------------------------------

    def start(self) -> None:
        """Called from ``on_load``: read the launch file, start threads, create the panel.

        The panel is created hidden unless the person showed it last time: its page also runs
        the plugin's work on Orca's UI thread, so it exists even when nobody looks at it.
        """
        self._storage = self._host.storage_dir()
        try:
            launch = read_launch(launch_path(self._storage))
        except LaunchError as error:
            self._update(launch_error=str(error))
        else:
            self._channel = self._make_channel(launch)
            self._server = self._make_server(launch, self._token)
            self._update(launch=launch)
        self._worker.start()
        if self._channel is not None and self._run_channel_thread:
            threading.Thread(
                target=self._channel_loop, name="pluraprint-channel", daemon=True
            ).start()
        self._create_panel(visible=self._panel_wanted())

    def stop(self) -> None:
        self._stopped.set()
        self._tab.detach()
        self._close_job_window()
        self._worker.stop()

    # -- Tab (UI thread, except attach and detach) ----------------------------------------

    def attach_tab(self, handle: StationHandle) -> None:
        """The Pluraprint tab's capability loaded; it shows station pages once connected."""
        self._tab.attach(handle)
        self._update(station_tab=True)

    def detach_tab(self) -> None:
        self._tab.detach()
        self._update(station_tab=False)

    def tab_html(self) -> str:
        return self._tab.html()

    def on_tab_message(self, message: Any) -> None:
        self._tab.on_message(message)

    def open_panel(self) -> None:
        """Show the panel, and keep showing it at the next start: Orca's plugin menu and the
        **Show Pluraprint** links. Any thread with the plugin's identity (``Host.open_panel``)."""
        self._remember_panel(visible=True)
        self._create_panel(visible=True)

    def _create_panel(self, *, visible: bool) -> None:
        with self._lock:
            panel = self._panel
        if panel is None or not panel.is_open():
            panel = self._host.open_panel(
                panel_html(), self.on_panel_message, self._on_panel_closed
            )
            with self._lock:
                self._panel = panel
                self._last_view = None
        if visible:
            panel.show()
        else:
            panel.hide()

    def _on_panel_closed(self) -> None:
        """The person closed the panel (Orca's UI thread): it stays out of sight from now on,
        and a hidden one takes its place to keep the plugin's work going."""
        with self._lock:
            self._panel = None
        if self._stopped.is_set():
            return
        self._remember_panel(visible=False)
        self._detached(lambda: self._create_panel(visible=False))

    def _panel_wanted(self) -> bool:
        """Whether the person last chose to see the panel; hidden by default."""
        if self._storage is None:
            return False
        try:
            saved = json.loads((self._storage / _PANEL_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(saved, dict) and cast("dict[str, object]", saved).get("visible") is True

    def _remember_panel(self, *, visible: bool) -> None:
        if self._storage is None:
            return
        try:
            self._storage.mkdir(parents=True, exist_ok=True)
            (self._storage / _PANEL_FILE).write_text(
                json.dumps({"visible": visible}), encoding="utf-8"
            )
        except OSError:
            _log.warning("panel.preference_unsaved", exc_info=True)

    def _show_panel_from_link(self) -> None:
        """Orca's UI thread, outside any plugin call: open the panel from the plugin's own
        thread so Orca files it under this plugin."""
        self._detached(self.open_panel)

    @property
    def state(self) -> State:
        return self._state

    # -- Panel (UI thread) ----------------------------------------------------------------

    def on_panel_message(self, message: Any) -> None:
        kind = cast("dict[str, object]", message).get("type") if isinstance(message, dict) else None
        match kind:
            case "ready":
                self._on_ui_ready()
                self._start_handoff()
            case "handoff":
                self._start_handoff()
            case "refresh":
                self.refresh_selection()
            case "send":
                self.send()
            case "clearPerson":
                self._worker.submit(self._clear_person)
            case "dismiss":
                self._cancel_waiting()
                self._update(send=SendState())
            case "retrySync":
                self._schedule_sync(0)
            case _:
                _log.debug("panel.unknown_message")

    def _on_ui_ready(self) -> None:
        """The page loaded. The UI thread is where Orca answers questions about itself."""
        with self._lock:
            self._last_view = None
        if self._state.orca_version is None:
            try:
                self._update(orca_version=self._host.orca_version())
            except Exception:  # noqa: BLE001 - a missing version only skips the check.
                _log.warning("orca.version_unavailable", exc_info=True)
        if self._store is None and self._storage is not None and self._state.launch is not None:
            try:
                store = BundleStore(self._host.bundle_dir(BUNDLE_ID), self._storage / "bundle")
            except Exception:  # noqa: BLE001 - reported in the panel instead.
                _log.exception("bundle.folder_unavailable")
                self._update(
                    sync=SyncState("failed", "OrcaSlicer's preset folder isn't available.")
                )
            else:
                self._store = store
                cached = store.load_manifest()
                if cached is not None and self._state.manifest is None:
                    self._etag = _etag(cached.revision)
                    self._update(manifest=cached)
                self._schedule_sync(0)
        self.refresh_selection()
        self._render(force=True)

    def refresh_selection(self) -> None:
        """Read what is selected in Orca. UI thread only."""
        keys: set[str] = set(SELECTION_KEYS)
        manifest = self._state.manifest
        if manifest is not None:
            keys.update(limit.key for preset in manifest.presets for limit in preset.limits)
        try:
            selection = self._host.read_selection(sorted(keys))
            if manifest is not None:
                # The Pluraprint presets in use are compared with, read in the same UI turn.
                wanted = origins.resolve(selection, manifest).baselines()
                selection = replace(selection, baselines=dict(self._host.read_presets(wanted)))
        except Exception:  # noqa: BLE001 - keep the last selection.
            _log.warning("selection.unavailable", exc_info=True)
            return
        if selection != self._state.selection:
            self._update(selection=selection)
            self._schedule_matching()
            self._report()

    def on_lifecycle(self, event: str, *, pluraprint: bool = False) -> None:
        """Any thread, inside Orca's call into the plugin. Ask the page to call back on the UI
        thread. ``pluraprint`` says the event is about the Pluraprint printer agent's printer,
        whose Print and Send become **Send to Pluraprint**.

        A print to a Pluraprint printer that didn't go through the agent never reaches
        Pluraprint, so say how to send it. Prints to the person's own printers are theirs.
        """
        self._post({"type": "refresh"})
        if event not in _PRINT_EVENTS or (pluraprint and event != "UploadStarted"):
            return
        manifest = self._state.manifest
        if manifest is None or manifest.find("machine", self._state.selection.printer) is None:
            return
        self._worker.submit(
            lambda: self._host.notify(
                "warning",
                "Pluraprint didn't get this print. Turn on Use printer agents instead of print "
                "hosts in OrcaSlicer's Preferences, or use Send to Pluraprint in the "
                "Pluraprint panel.",
                link=_SHOW_PANEL,
                on_link=self._show_panel_from_link,
            )
        )

    # -- Slicing check (slicing thread) ---------------------------------------------------

    def slicing_check(self, read: Callable[[str], str | None]) -> list[Problem]:
        manifest = self._state.manifest
        if manifest is None:
            return [
                Problem(
                    "printer_not_pluraprint",
                    "Pluraprint's presets aren't loaded yet. Wait a moment and slice again.",
                )
            ]
        return check(read, manifest)

    # -- Sending --------------------------------------------------------------------------

    def hand_off(
        self, handoff: Handoff, run_on_ui: Callable[[Callable[[], None]], None] | None
    ) -> None:
        """Orca's Print or Send through the Pluraprint printer agent: send the project as
        **Send to Pluraprint** would. Orca's job thread, inside its call into the plugin.

        The export needs the UI thread. ``run_on_ui`` is Orca's queue for it, given to the
        agent; without it the panel page, which Orca's UI thread serves even while the panel is
        hidden, is asked to call back. Orca's job shows the progress, so the panel stays as the
        person left it.
        """
        with self._lock:
            previous, self._handoff = self._handoff, handoff
            if run_on_ui is not None:
                self._run_on_ui = run_on_ui
        if previous is not None:
            previous.update("failed", message=_ALREADY_SENDING)
        self._on_ui(self._start_handoff)

    def _on_ui(self, work: Callable[[], None]) -> None:
        """Run ``work`` on Orca's UI thread: through Orca's queue, else the page's call back.

        Only hand-offs use this, and the page answers ``handoff`` with ``_start_handoff``.
        """
        with self._lock:
            run_on_ui = self._run_on_ui
        if run_on_ui is not None:
            try:
                run_on_ui(work)
            except Exception:  # noqa: BLE001 - fall back to the page.
                _log.warning("agent.queue_unavailable", exc_info=True)
            else:
                return
        self._post({"type": "handoff"})

    def _start_handoff(self) -> None:
        """UI thread. Start a hand-off that is waiting, or waiting for its person, once."""
        with self._lock:
            handoff = self._handoff
            if handoff is None or handoff.state.phase not in ("waiting", "identifying"):
                return
            self._handoff = None
        if self._state.send.phase == "identifying":
            self._update(send=SendState())  # The panel's waiting send goes ahead.
        self.send(handoff)

    def _cancel_waiting(self) -> None:
        """The panel's send waiting for someone to identify is dismissed."""
        if self._state.send.phase != "identifying":
            return
        with self._lock:
            handoff, self._handoff = self._handoff, None
        if handoff is not None:
            handoff.cancel()

    def send(self, handoff: Handoff | None = None) -> None:
        """Export the project and hand it to the worker. UI thread only."""
        self.refresh_selection()
        state = self._state
        found = blockers(state)
        if found or self._storage is None:
            self._render()
            if handoff is not None:
                self._refuse(handoff, _refusal(found))
            return
        session = cast("ChannelSession", state.session)
        person = session["person"]
        manifest = state.manifest
        if manifest is None or state.orca_version is None:
            if handoff is not None:
                self._refuse(handoff, _refusal([]))
            return
        if person is None and state.identify_to_send:
            # This station sends only for people who identify: ask before exporting.
            self._await_person(handoff)
            return
        if handoff is not None and not handoff.update("exporting"):
            return  # Orca cancelled it.
        self._update(send=SendState("exporting"))
        outbox = self._storage / "outbox"
        path = outbox / f"{uuid.uuid4().hex}.3mf"
        try:
            outbox.mkdir(parents=True, exist_ok=True)
            self._host.export_project(path)
        except Exception as error:  # noqa: BLE001 - Orca raises RuntimeError and others.
            _log.warning("send.export_failed", exc_info=True)
            message = f"Couldn't prepare the project: {error}"
            self._update(send=SendState("failed", message=message))
            if handoff is not None:
                handoff.update("failed", message=message)
            _remove(path)
            return
        opened = session.get("openedJob")
        selection, orca_version = state.selection, state.orca_version
        edited_from = opened["jobId"] if opened else None
        # One key per send: retries of this send reuse it, so the server makes one job.
        idempotency_key = secrets.token_urlsafe(24)
        self._worker.submit(
            lambda: self._upload(
                path,
                selection=selection,
                manifest=manifest,
                person=person,
                orca_version=orca_version,
                edited_from=edited_from,
                idempotency_key=idempotency_key,
                handoff=handoff,
            )
        )

    def _await_person(self, handoff: Handoff | None) -> None:
        """A send this station takes only from someone identified, with nobody identified: ask
        Desktop to identify someone, and send once the session names them (``apply_session``).

        ``handoff`` is Orca's Print or Send, which Orca's job shows and the agent ends if nobody
        identifies in time. A send from the panel waits the same way, shown in the panel.
        """
        panel = handoff is None
        waiting = handoff or Handoff()
        if not waiting.update("identifying"):
            return  # Orca cancelled it.
        with self._lock:
            previous, self._handoff = self._handoff, waiting
        if previous is not None and previous is not waiting:
            previous.update("failed", message=_ALREADY_SENDING)
        self._update(send=SendState("identifying") if panel else SendState())
        if panel:
            self._worker.submit_later(IDENTIFY_SECONDS, lambda: self._expire(waiting))
        self._worker.submit(self._ask_to_identify)

    def _ask_to_identify(self) -> None:
        """Bring Desktop's identification forward. Worker thread.

        Beside a person's own OrcaSlicer, Desktop can't come to the front by itself, so the
        plugin opens its ``identify`` link from OrcaSlicer, which is in front; Desktop gives
        OrcaSlicer the screen back afterwards. A kiosk's Desktop is asked over the channel.
        """
        self._host.notify("info", _IDENTIFY)
        launch = self._state.launch
        if launch is not None and launch.mode == "connected":
            if self._host.open_link(identify_link(launch.origin, os.getpid())):
                return
            _log.warning("desktop.identify_link_failed")
        channel = self._channel
        if channel is None:
            return
        try:
            channel.request_person()
        except (NetworkError, HttpError):
            _log.warning("channel.request_person_failed")

    def _expire(self, handoff: Handoff) -> None:
        """A panel send nobody identified for in time ends. Worker thread."""
        if handoff.state.phase != "identifying" or not handoff.update(
            "failed", message=NOT_IDENTIFIED
        ):
            return
        with self._lock:
            if self._handoff is handoff:
                self._handoff = None
        if self._state.send.phase == "identifying":
            self._update(send=SendState("failed", message=NOT_IDENTIFIED))

    def _refuse(self, handoff: Handoff, sentence: str) -> None:
        """Orca's Print or Send can't go ahead: end its job and say why."""
        if handoff.update("failed", message=sentence):
            self._worker.submit(
                lambda: self._host.notify(
                    "error", sentence, link=_SHOW_PANEL, on_link=self._show_panel_from_link
                )
            )

    def _upload(
        self,
        path: Path,
        *,
        selection: Selection,
        manifest: Manifest,
        person: Any,
        orca_version: str,
        edited_from: int | None,
        idempotency_key: str,
        handoff: Handoff | None = None,
    ) -> None:
        try:
            declaration = declarations.declaration(
                selection=selection,
                manifest=manifest,
                person=person,
                orca_version=orca_version,
                project_sha256=_sha256(path),
                edited_from_job_id=edited_from,
            )
        except declarations.DeclarationError as error:
            _remove(path)
            self._fail_send(str(error), handoff)
            return
        except BaseException:
            _remove(path)
            raise
        self._transmit(
            path,
            declaration,
            idempotency_key=idempotency_key,
            orca_version=orca_version,
            handoff=handoff,
            attempt=1,
        )

    def _transmit(
        self,
        path: Path,
        declaration: ProjectDeclaration,
        *,
        idempotency_key: str,
        orca_version: str,
        handoff: Handoff | None,
        attempt: int,
    ) -> None:
        """Upload one send, again after ``busy`` while attempts remain. Worker thread."""
        server = self._server
        assert server is not None
        failure: str | None = None
        retrying = False
        try:
            if handoff is not None and handoff.cancelled:
                raise _CancelledError
            if attempt > 1 and self._state.send != _BUSY_WAITING:
                # Desktop's idle reset cleared the send while it waited.
                if handoff is not None:
                    handoff.update("failed", message=_CLEARED)
                return
            self._update(send=SendState("uploading", progress=0.0))
            if handoff is not None:
                handoff.update("uploading", progress=0.0)
            status = server.upload(
                path,
                declaration,
                progress=self._upload_progress(handoff),
                idempotency_key=idempotency_key,
            )
        except _CancelledError:
            self._update(send=SendState())
            return
        except HttpError as error:
            if error.code == "identification_required" and "person" not in declaration:
                # The station sends only for people who identify. Remember it, ask, and send
                # again once someone has.
                self._update(identify_to_send=True)
                self._await_person(handoff)
                return
            if (error.code == "busy" or error.status == 429) and attempt < BUSY_ATTEMPTS:
                retrying = True
                self._update(send=_BUSY_WAITING)
                self._worker.submit_later(
                    _busy_delay(error.retry_after),
                    lambda: self._transmit(
                        path,
                        declaration,
                        idempotency_key=idempotency_key,
                        orca_version=orca_version,
                        handoff=handoff,
                        attempt=attempt + 1,
                    ),
                )
                return
            failure = describe(error, orca_version)
            return
        except NetworkError as error:
            failure = f"Couldn't reach Pluraprint. {error}"
            return
        finally:
            if not retrying:
                _remove(path)
            if failure is not None:
                self._fail_send(failure, handoff)
        # Orca's job ends here; the panel follows the slicing.
        if handoff is not None:
            handoff.update("sent")
        if "person" not in declaration and self._state.identify_to_send:
            self._update(identify_to_send=False)  # The station's template changed.
        self._follow(status, deadline=self._clock() + FOLLOW_SECONDS)

    def _fail_send(self, message: str, handoff: Handoff | None) -> None:
        self._update(send=SendState("failed", message=message))
        if handoff is not None:
            handoff.update("failed", message=message)

    def _upload_progress(self, handoff: Handoff | None) -> Callable[[int, int], None]:
        last = -1

        def progress(sent: int, total: int) -> None:
            nonlocal last
            if handoff is not None and handoff.cancelled:
                raise _CancelledError
            percent = int(sent * 100 / total) if total else 100
            if percent != last:
                last = percent
                self._update(send=SendState("uploading", progress=percent / 100))
                if handoff is not None:
                    handoff.update("uploading", progress=percent / 100)

        return progress

    def _follow(self, status: ProjectStatus, deadline: float) -> None:
        match status["state"]:
            case "ready":
                result = status.get("result")
                self._update(send=SendState("ready", message=status.get("message"), result=result))
                if result is not None:
                    job_id = result["jobId"]
                    self._tab.open({"kind": "job", "jobId": job_id})
                    if not self._open_job_window(job_id):
                        self._host.notify("info", f"Sent to Pluraprint as job #{job_id}.")
            case "failed":
                message = status.get("message") or "Pluraprint couldn't slice this project."
                self._update(send=SendState("failed", message=message))
            case _:
                self._update(send=SendState("slicing", message=status.get("message")))
                if self._clock() >= deadline:
                    self._update(
                        send=SendState(
                            "failed",
                            message="Pluraprint is still working on this project. "
                            "Check the station screen for its status.",
                        )
                    )
                    return
                delay = float(status.get("retryAfterSeconds") or 2)
                self._worker.submit_later(delay, lambda: self._poll(status["id"], deadline))

    def _poll(self, project_id: str, deadline: float) -> None:
        server = self._server
        if server is None:
            return
        try:
            status = server.project(project_id)
        except HttpError as error:
            self._update(send=SendState("failed", message=describe(error)))
            return
        except NetworkError:
            if self._clock() < deadline:
                self._worker.submit_later(5, lambda: self._poll(project_id, deadline))
            return
        self._follow(status, deadline)

    # -- The job window (worker, except its on_close) -------------------------------------

    def _open_job_window(self, job_id: int) -> bool:
        """Show a sent job's station page in its own window, in place of an earlier job's.

        Orca can't bring the Pluraprint tab to the front, but a new window opens in front. The
        worker calls this; it is a plugin thread, so Orca files the window under the plugin
        (see ``Host.open_window``). False when Orca couldn't open one.
        """
        view = StationView(
            self._worker.submit,
            on_done=lambda outcome: self._job_window_done(view, job_id, outcome),
        )
        view.set_connection(self._tab_connection(self._state))
        # The job's Prepare alone. No launcher yet: this only sets the target.
        view.open({"kind": "job", "jobId": job_id, "window": True})
        html = view.html()
        self._close_job_window()
        try:
            window = self._host.open_window(
                html,
                f"Pluraprint · Job #{job_id}",
                view.on_message,
                lambda: self._on_job_window_closed(view),
            )
        except Exception:  # noqa: BLE001 - the notification and the tab remain.
            _log.warning("window.open_failed", exc_info=True)
            return False
        view.attach(window)
        with self._lock:
            self._window = (view, window)
        self._update(job_window=True)
        return True

    def _job_window_done(self, view: StationView, job_id: int, outcome: DoneOutcome) -> None:
        """Orca's UI thread: the window's job left Prepare, so the window closes. The worker
        closes it, outside the window's own message handler."""

        def close() -> None:
            with self._lock:
                current = self._window
            if current is None or current[0] is not view:
                return
            self._close_job_window()
            if outcome == "queued":
                self._host.notify("info", f"Job #{job_id} is in the Pluraprint queue.")

        self._worker.submit(close)

    def _close_job_window(self) -> None:
        with self._lock:
            current, self._window = self._window, None
        if current is None:
            return
        view, window = current
        view.detach()
        try:
            window.close()
        except Exception:  # noqa: BLE001 - a window Orca already closed needs nothing.
            _log.debug("window.close_failed", exc_info=True)
        self._update(job_window=False)

    def _on_job_window_closed(self, view: StationView) -> None:
        """Orca's UI thread: the window closed. A replaced window's close changes nothing."""
        with self._lock:
            if self._window is None or self._window[0] is not view:
                return
            self._window = None
        view.detach()
        self._update(job_window=False)

    # -- Desktop --------------------------------------------------------------------------

    def _channel_loop(self) -> None:
        channel = self._channel
        assert channel is not None
        after: int | None = None
        backoff = 1.0
        while not self._stopped.is_set():
            try:
                session = channel.session(after)
            except (NetworkError, HttpError) as error:
                if isinstance(error, HttpError) and error.status in (401, 403):
                    message = (
                        "Pluraprint Desktop didn't accept this plugin. "
                        "Restart OrcaSlicer from Desktop."
                    )
                else:
                    message = "Can't reach Pluraprint Desktop. Is it running?"
                self._update(channel_error=message)
                after = None
                self._stopped.wait(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)
                continue
            except Exception:  # noqa: BLE001 - a malformed answer must not end the loop.
                _log.exception("channel.session_failed")
                self._stopped.wait(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)
                continue
            backoff = 1.0
            self.apply_session(session)
            after = session["revision"]

    def apply_session(self, session: ChannelSession) -> None:
        previous = self._state.session
        changes: dict[str, Any] = {"session": session, "channel_error": None}
        reset = previous is not None and session["resets"] != previous["resets"]
        if reset:
            changes.update(send=SendState(), matching=None)
            self._tab.reset()
            self._close_job_window()
        self._update(**changes)
        if session.get("person") is not None:
            with self._lock:
                handoff = self._handoff
            if handoff is not None and handoff.state.phase == "identifying":
                self._on_ui(self._start_handoff)
        if "matching" in changes:
            self._rematch()
        if previous is None or session["syncHint"] != previous["syncHint"]:
            self._schedule_sync(SYNC_QUIET_SECONDS)
        self._report()

    def _token(self, refresh: bool) -> str:
        with self._token_lock:
            session = self._state.session
            if refresh or session is None or self._expiring(session):
                channel = self._channel
                if channel is None:
                    raise NetworkError("Pluraprint Desktop isn't connected.")
                session = channel.session()
                self.apply_session(session)
            return session["server"]["token"]

    def _expiring(self, session: ChannelSession) -> bool:
        try:
            expires = datetime.fromisoformat(session["server"]["expiresAt"]).timestamp()
        except ValueError:
            return True
        return expires - self._clock() < TOKEN_MARGIN_SECONDS

    def _clear_person(self) -> None:
        if self._channel is None:
            return
        try:
            self._channel.clear_person()
        except (NetworkError, HttpError):
            _log.warning("channel.clear_person_failed")

    def _report(self) -> None:
        state = self._state
        if self._channel is None or state.session is None:
            return
        problems = [problem.code for problem in state.problems()][:20]
        if state.sync.status == "failed":
            problems.insert(0, "bundle_sync_failed")
        report: ChannelReport = {
            "plugin": {"version": __version__},
            "orca": {"version": state.orca_version or "unknown", "qualified": state.qualified},
            "bundleRevision": state.manifest.revision if state.manifest else None,
            "project": {
                "dirty": state.selection.project_dirty,
                "hasObjects": state.selection.has_objects,
            },
            "problems": problems[:20],
        }
        with self._lock:
            if report == self._last_report:
                return
            self._last_report = report
        channel = self._channel

        def send_report() -> None:
            try:
                channel.report(report)
            except (NetworkError, HttpError):
                with self._lock:
                    self._last_report = None

        self._worker.submit(send_report)

    # -- Presets --------------------------------------------------------------------------

    def _schedule_sync(self, delay: float) -> None:
        with self._lock:
            if self._sync_pending or self._store is None or self._server is None:
                return
            self._sync_pending = True
        self._worker.submit_later(delay, self._sync)

    def _sync(self) -> None:
        with self._lock:
            self._sync_pending = False
        store, server = self._store, self._server
        if store is None or server is None or self._state.session is None:
            return
        self._update(sync=replace(self._state.sync, status="syncing"))
        try:
            launch = self._state.launch
            # An Orca that Desktop didn't set up may not have the stock profiles presets inherit.
            rendering = "flattened" if launch is not None and launch.mode == "connected" else None
            answer = server.bundle(self._etag, self._state.orca_version, rendering)
            if answer.bundle is not None:
                bundle = answer.bundle
                if bundle.get("protocol") != PROTOCOL:
                    raise _SyncError(
                        "This Pluraprint server needs a newer Pluraprint plugin. "
                        "Update Pluraprint Desktop."
                    )
                previous = self._state.manifest
                try:
                    rendered = render(
                        bundle,
                        previous=previous,
                        previous_files=store.read_files(previous) if previous else None,
                        in_use=self._state.selection.names_in_use(),
                    )
                except (KeyError, TypeError, ValueError):
                    _log.exception("bundle.render_failed")
                    raise _SyncError(
                        "Pluraprint sent presets this plugin can't read. Update Pluraprint Desktop."
                    ) from None
                store.write(rendered)
                try:
                    self._host.reload_bundle(BUNDLE_ID)
                except RuntimeError as error:
                    raise _SyncError(f"OrcaSlicer didn't load the new presets: {error}") from None
                self._etag = answer.etag or _etag(bundle["revision"])
                self._update(manifest=rendered.manifest)
                self._post({"type": "refresh"})
                # Availability may have changed even when the selection didn't.
                self._rematch()
        except (_SyncError, HttpError, NetworkError) as error:
            self._sync_failures += 1
            retry = min(2.0**self._sync_failures, MAX_BACKOFF_SECONDS * 4)
            if isinstance(error, HttpError):
                message = describe(error, self._state.orca_version)
                if error.code == "print_settings_unavailable":
                    retry = min(max(error.retry_after or SETTINGS_RETRY_SECONDS, 1.0), 600.0)
                elif error.code == "orca_version_unsupported":
                    retry = MAX_BACKOFF_SECONDS * 4
            else:
                message = str(error)
            self._update(sync=SyncState("failed", message, self._state.sync.checked_at))
            self._schedule_sync(retry)
        except OSError as error:
            _log.exception("bundle.write_failed")
            self._update(
                sync=SyncState(
                    "failed",
                    f"Couldn't write presets ({error.strerror}).",
                    self._state.sync.checked_at,
                )
            )
        else:
            self._sync_failures = 0
            self._update(sync=SyncState("synced", None, self._clock()))
        self._report()

    # -- Matching -------------------------------------------------------------------------

    def _rematch(self) -> None:
        with self._lock:
            self._matching_key = None
        self._schedule_matching()

    def _schedule_matching(self) -> None:
        state = self._state
        if self._server is None or state.manifest is None or state.problems():
            with self._lock:
                self._matching_key = None
            if state.matching is not None:
                self._update(matching=None)
            return
        try:
            request = declarations.matching_request(state.selection, state.manifest)
        except declarations.DeclarationError:
            return
        key = _matching_key(request)
        with self._lock:
            if key == self._matching_key:
                return
            self._matching_key = key
        self._worker.submit_later(MATCHING_QUIET_SECONDS, lambda: self._match(request, key))

    def _match(self, request: MatchingRequest, key: tuple[Any, ...]) -> None:
        server = self._server
        if server is None or key != self._matching_key:
            return
        try:
            matching = server.matching(request)
        except (HttpError, NetworkError):
            _log.info("matching.unavailable")
            matching = None
        if key == self._matching_key:
            self._update(matching=matching)

    # -- Rendering ------------------------------------------------------------------------

    def _update(self, **changes: Any) -> None:
        with self._lock:
            self._state = replace(self._state, **changes)
            state = self._state
            window = self._window
        connection = self._tab_connection(state)
        self._tab.set_connection(connection)
        if window is not None:
            window[0].set_connection(connection)
        self._render()

    def _tab_connection(self, state: State) -> Connection:
        if state.launch is None:
            return Connection(
                None, None, "unavailable", state.launch_error or "Open OrcaSlicer from Pluraprint."
            )
        if not state.connected:
            return Connection(None, None, "waiting", state.channel_error)
        return Connection(self._channel, state.launch.origin)

    def _render(self, *, force: bool = False) -> None:
        rendered = view(self._state)
        with self._lock:
            if not force and rendered == self._last_view:
                return
            self._last_view = rendered
        self._post(rendered)

    def _post(self, message: dict[str, Any]) -> None:
        panel = self._panel
        if panel is None:
            return
        try:
            panel.post(message)
        except Exception:  # noqa: BLE001 - a closing panel must not break the caller.
            _log.debug("panel.post_failed", exc_info=True)


_BUSY_WAITING: Final = SendState("uploading", message=BUSY_RETRYING)


class _SyncError(Exception):
    pass


class _CancelledError(Exception):
    """Orca cancelled the Print or Send whose project is uploading."""


def _refusal(found: list[Blocker]) -> str:
    """Why Orca's Print or Send can't go ahead, in the panel's words."""
    for blocker in found:
        if blocker.code != "sending":
            return blocker.message
    if found:
        return _ALREADY_SENDING
    return "Pluraprint isn't ready to send yet."


def _busy_delay(retry_after: float | None) -> float:
    """How long to wait before uploading again after ``busy``: as asked, within bounds."""
    if retry_after is None:
        return BUSY_RETRY_SECONDS
    return min(max(retry_after, 1.0), MAX_BUSY_RETRY_SECONDS)


def _run_detached(task: Callable[[], None]) -> None:
    threading.Thread(target=task, name="pluraprint-panel", daemon=True).start()


def _default_server(launch: Launch, token: Callable[[bool], str]) -> ServerClient:
    return ServerClient(launch.origin, token, HttpClient(ssl_context=create_ssl_context()))


def _matching_key(request: MatchingRequest) -> tuple[Any, ...]:
    return (
        request["machine"],
        request["process"],
        tuple((slot["slot"], slot["ref"], slot["color"]) for slot in request["filaments"]),
    )


def _etag(revision: str) -> str:
    return f'"{revision}"'


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        _log.warning("outbox.remove_failed")
