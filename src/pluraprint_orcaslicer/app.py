"""The plugin at run time: state, threads, Desktop, the server and the panel.

Two modes, chosen by the launch file at start:

- **Kiosk mode** (Desktop's ``managed`` launch file): Desktop's session gives the station, its
  token and the identified person; sent jobs open in the Pluraprint tab and the job window.
- **User mode** (anything else): a person's own OrcaSlicer. The person signs in to Pluraprint
  from the panel (``account.py``), sends as themselves, and follows the job in the panel. No
  channel, tab, job window or identification.

Threads, and what may run on each:

- **UI thread** (panel messages): reading the selection and exporting the project. Orca only
  allows these there. Lifecycle events may arrive on any thread, so they ask the page to
  send a ``refresh`` message back, which arrives on the UI thread.
- **Channel thread** (kiosk): long-polls Desktop for the session (tokens, person, sync hint).
- **Worker thread**: bundle sync, matching, uploads and reports, one at a time; in User mode
  also sign-in, sign-out and following the sent job. It also opens the job window, which Orca
  files under the plugin running on the calling thread.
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
import secrets
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Final, cast

from pluraprint_orcaslicer import declaration as declarations
from pluraprint_orcaslicer import origins
from pluraprint_orcaslicer.__about__ import __version__
from pluraprint_orcaslicer.account import (
    AccountStore,
    AddressError,
    Verifier,
    connection_from,
    device_name,
    normalize_address,
    same_origin_link,
    timestamp,
    web_link,
)
from pluraprint_orcaslicer.account import (
    Connection as AccountConnection,
)
from pluraprint_orcaslicer.agent import IDENTIFY_SECONDS, NOT_IDENTIFIED, Handoff
from pluraprint_orcaslicer.api import SIGNED_OUT_CODES, ServerClient, describe
from pluraprint_orcaslicer.bundle import BundleStore, render
from pluraprint_orcaslicer.channel import ChannelClient
from pluraprint_orcaslicer.check import Problem, check
from pluraprint_orcaslicer.constants import BUNDLE_ID, PROTOCOL
from pluraprint_orcaslicer.contracts import (
    ChannelReport,
    ChannelSession,
    ConnectionToken,
    Job,
    MatchingRequest,
    ProjectDeclaration,
    ProjectStatus,
    SignInStart,
)
from pluraprint_orcaslicer.host import Host, Panel, Window
from pluraprint_orcaslicer.http import HttpClient, HttpError, NetworkError
from pluraprint_orcaslicer.launch import Launch, LaunchError, launch_path, read_launch
from pluraprint_orcaslicer.manifest import Manifest
from pluraprint_orcaslicer.selection import SELECTION_KEYS, Selection
from pluraprint_orcaslicer.state import (
    ENDED_STATUSES,
    AccountState,
    Blocker,
    JobState,
    SendState,
    SignInState,
    State,
    SyncState,
    blockers,
    view,
)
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
#: User mode: how often to ask who is signed in and what they may do.
ME_REFRESH_SECONDS: Final = 10 * 60
#: User mode: how often to read the sent job while it isn't done, with the panel shown or not.
JOB_POLL_SECONDS: Final = 10.0
JOB_POLL_HIDDEN_SECONDS: Final = 60.0
#: How long a sign-in lasts when the server's answer doesn't say.
SIGN_IN_SECONDS: Final = 10 * 60
#: Job statuses worth a notification when a followed job reaches them.
_NOTIFY_STATUSES: Final = frozenset({"queued", "awaiting_approval"}) | ENDED_STATUSES
_TAB_IN_USER_MODE: Final = (
    "Pluraprint's station pages open only on Pluraprint kiosks. Use the Pluraprint panel to "
    "send projects and follow your jobs."
)

#: Makes the Pluraprint server's client: its origin, the bearer token, and whether a refused
#: token is worth asking for again (a kiosk's) or not (a person's).
ServerFactory = Callable[[str, Callable[[bool], str], bool], ServerClient]


class App:
    def __init__(
        self,
        host: Host,
        *,
        worker: Worker | None = None,
        channel: Callable[[Launch], ChannelClient] = ChannelClient,
        server: ServerFactory | None = None,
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
        #: Whether the person can see the panel; the sent job is read more often then.
        self._panel_visible = False
        # User mode. The token lives here and in the connection file, never in ``State``.
        self._accounts: AccountStore | None = None
        self._connection: AccountConnection | None = None
        self._sign_in: _PendingSignIn | None = None
        self._me_pending = False
        #: Bumped to stop following a job: only the latest generation's reads continue.
        self._job_generation = 0

    # -- Lifecycle ------------------------------------------------------------------------

    def start(self) -> None:
        """Called from ``on_load``: read the launch file, start threads, create the panel.

        The panel is created hidden unless the person showed it last time: its page also runs
        the plugin's work on Orca's UI thread, so it exists even when nobody looks at it.
        """
        self._storage = self._host.storage_dir()
        launch: Launch | None = None
        try:
            launch = read_launch(launch_path(self._storage))
        except LaunchError as error:
            _log.info("launch.user_mode", extra={"reason": str(error)})
        if launch is not None and launch.mode == "managed":
            self._channel = self._make_channel(launch)
            self._server = self._make_server(launch.origin, self._token, True)
            self._update(launch=launch)
        else:
            self._start_user_mode(launch)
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
        self._panel_visible = visible
        if visible:
            panel.show()
        else:
            panel.hide()

    def _on_panel_closed(self) -> None:
        """The person closed the panel (Orca's UI thread): it stays out of sight from now on,
        and a hidden one takes its place to keep the plugin's work going."""
        with self._lock:
            self._panel = None
        self._panel_visible = False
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
                self._stop_following_job()
                self._update(send=SendState())
            case "retrySync":
                self._schedule_sync(0)
            case "signIn":
                address = cast("dict[str, object]", message).get("address")
                self.sign_in(address if isinstance(address, str) else None)
            case "cancelSignIn":
                self._cancel_sign_in()
            case "openApproval":
                self._worker.submit(self._open_approval)
            case "signOut":
                self._worker.submit(self._sign_out)
            case "sendToPrint":
                self._worker.submit(self._send_job_to_print)
            case "openJob":
                self._worker.submit(self._open_job)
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
        if self._store is None and self._storage is not None and self._has_server_mode():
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
        manifest = state.manifest
        if manifest is None or state.orca_version is None:
            if handoff is not None:
                self._refuse(handoff, _refusal([]))
            return
        person: Any = None
        edited_from: int | None = None
        if state.account is None:
            session = cast("ChannelSession", state.session)
            person = session["person"]
            if person is None and state.identify_to_send:
                # This station sends only for people who identify: ask before exporting.
                self._await_person(handoff)
                return
            opened = session.get("openedJob")
            edited_from = opened["jobId"] if opened else None
        # In User mode the token says who sends: no person, and never an edited job.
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
        selection, orca_version = state.selection, state.orca_version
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
        """Bring the kiosk's identification forward: Desktop is asked over the channel.
        Worker thread."""
        self._host.notify("info", _IDENTIFY)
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
        if self._state.account is not None:
            refusal = self._may_send()
            if refusal is not None:
                _remove(path)
                self._fail_send(refusal, handoff)
                return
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
            if self._signed_out_by(error):
                failure = describe(error, orca_version, kiosk=False)
                return
            if (
                error.code == "identification_required"
                and "person" not in declaration
                and self._state.account is None
            ):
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
            failure = describe(error, orca_version, kiosk=self._state.account is None)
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
                if result is not None and self._state.account is not None:
                    self._follow_job(result["jobId"])
                elif result is not None:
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
                    where = (
                        "Check your jobs in Pluraprint."
                        if self._state.account is not None
                        else "Check the station screen for its status."
                    )
                    self._update(
                        send=SendState(
                            "failed",
                            message=f"Pluraprint is still working on this project. {where}",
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
            kiosk = self._state.account is None
            self._signed_out_by(error)
            self._update(send=SendState("failed", message=describe(error, kiosk=kiosk)))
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

    # -- User mode: signing in (UI thread for messages, worker for the network) -----------

    def _start_user_mode(self, launch: Launch | None) -> None:
        """A person's own OrcaSlicer: the address they entered, else the one Desktop's
        ``connected`` launch file names, and the connection saved for it."""
        assert self._storage is not None
        accounts = AccountStore(self._storage)
        self._accounts = accounts
        origin = accounts.load_address()
        instance_name: str | None = None
        if launch is not None:
            try:
                launched = normalize_address(launch.origin)
            except AddressError:
                launched = None  # Plain HTTP: the person enters an https address instead.
            if origin is None:
                origin = launched
            if origin is not None and origin == launched:
                instance_name = launch.instance_name
        connection = accounts.load_connection(origin) if origin is not None else None
        message: str | None = None
        if connection is not None and connection.expired(self._clock()):
            accounts.delete_connection()
            connection = None
            message = "Your Pluraprint sign-in has ended. Sign in again to send."
        with self._lock:
            self._connection = connection
        if origin is not None:
            self._use_origin(origin)
        self._update(
            account=AccountState(
                origin=origin,
                instance_name=instance_name,
                person=connection.person if connection is not None else None,
                message=message,
            )
        )
        if connection is not None:
            self._worker.submit(self._refresh_me)

    def _has_server_mode(self) -> bool:
        """Whether this OrcaSlicer talks to a server at all: a kiosk, or User mode."""
        return self._state.launch is not None or self._state.account is not None

    def _can_sync(self) -> bool:
        account = self._state.account
        if account is not None:
            return account.signed_in
        return self._state.session is not None

    @property
    def _update_hint(self) -> str:
        if self._state.account is not None:
            return "Update the Pluraprint plugin."
        return "Update Pluraprint Desktop."

    def _use_origin(self, origin: str) -> None:
        self._server = self._make_server(origin, self._user_token, False)

    def _user_token(self, _refresh: bool) -> str:
        """The person's connection token; nothing renews it (``refreshable`` is off)."""
        with self._lock:
            connection = self._connection
        if connection is None:
            raise HttpError(401, "token_missing", "Sign in to Pluraprint.")
        return connection.token

    def _update_account(self, **changes: Any) -> None:
        """Change User mode's account in one step, so threads don't undo each other's changes."""
        with self._lock:
            account = self._state.account
            if account is None:
                return
            self._state = replace(self._state, account=replace(account, **changes))
        self._update()

    def sign_in(self, address: str | None) -> None:
        """**Sign in** from the panel, with the address typed there or the remembered one.
        UI thread."""
        account = self._state.account
        if account is None or account.signed_in or account.starting:
            return
        origin = account.origin
        if address is not None and address.strip():
            try:
                origin = normalize_address(address)
            except AddressError as error:
                self._update_account(message=str(error))
                return
        if origin is None:
            self._update_account(message="Enter your Pluraprint address to sign in.")
            return
        with self._lock:
            self._sign_in = None
        self._update_account(starting=True, sign_in=None, message=None)
        self._worker.submit(lambda: self._start_sign_in(origin))

    def _start_sign_in(self, origin: str) -> None:
        """Start a sign-in and open its approval page in the browser. Worker thread."""
        account = self._state.account
        if account is None or not account.starting:
            return  # Cancelled before it started.
        if origin != account.origin:
            self._change_origin(origin)
        server = self._server
        assert server is not None
        verifier = Verifier.new()
        request: SignInStart = {
            "challenge": verifier.challenge,
            "deviceName": device_name(),
            "pluginVersion": __version__[:40],
            "orcaVersion": (self._state.orca_version or "unknown")[:40],
        }
        try:
            answer = server.start_sign_in(request)
        except HttpError as error:
            self._update_account(starting=False, message=describe(error, kiosk=False))
            return
        except NetworkError as error:
            self._update_account(
                starting=False, message=f"Couldn't reach {_host_of(origin)}. {error}"
            )
            return
        approve_url = answer["approveUrl"]
        if not web_link(approve_url, origin):
            _log.warning("sign_in.link_refused")
            self._update_account(
                starting=False,
                message="Pluraprint sent a sign-in link the plugin won't open. "
                "Ask your administrator to check Pluraprint's address.",
            )
            return
        now = self._clock()
        pending = _PendingSignIn(
            id=answer["id"],
            verifier=verifier,
            origin=origin,
            poll_seconds=float(min(max(answer["pollSeconds"], 1), 30)),
            expires_at=timestamp(answer["expiresAt"]) or now + SIGN_IN_SECONDS,
        )
        with self._lock:
            if not (self._state.account and self._state.account.starting):
                return  # Cancelled meanwhile.
            self._sign_in = pending
        self._update_account(
            starting=False, sign_in=SignInState(answer["userCode"], approve_url), message=None
        )
        if not self._host.open_link(approve_url):
            _log.warning("sign_in.browser_unavailable")
        self._worker.submit_later(pending.poll_seconds, lambda: self._poll_sign_in(pending))

    def _change_origin(self, origin: str) -> None:
        """The person entered another address: remember it, and forget the old server's
        presets and printers."""
        if self._accounts is not None:
            try:
                self._accounts.save_address(origin)
            except OSError:
                _log.warning("account.address_unsaved", exc_info=True)
        self._use_origin(origin)
        self._etag = None
        self._update(manifest=None, matching=None, sync=SyncState())
        self._update_account(origin=origin, instance_name=None, app_url=None)

    def _poll_sign_in(self, pending: _PendingSignIn) -> None:
        """Ask whether the person approved, until they do, decline or it expires. Worker."""
        with self._lock:
            if self._sign_in is not pending:
                return  # Cancelled or replaced.
        server = self._server
        if server is None or server.origin != pending.origin:
            return
        if self._clock() >= pending.expires_at:
            self._end_sign_in(pending, "The sign-in wasn't approved in time. Sign in again.")
            return
        try:
            answer = server.redeem(pending.id, pending.verifier.value)
        except HttpError as error:
            if error.code == "sign_in_pending" or error.status == 429:
                delay = min(max(error.retry_after or 0.0, pending.poll_seconds), 30.0)
                self._worker.submit_later(delay, lambda: self._poll_sign_in(pending))
                return
            self._end_sign_in(pending, describe(error, kiosk=False))
            return
        except NetworkError:
            self._worker.submit_later(pending.poll_seconds * 2, lambda: self._poll_sign_in(pending))
            return
        with self._lock:
            if self._sign_in is not pending:
                return
            self._sign_in = None
        try:
            connection = self._save_connection(pending.origin, answer)
        except ValueError:
            self._end_sign_in(
                pending,
                "Pluraprint sent a sign-in this plugin can't use. Update the Pluraprint plugin.",
            )
            return
        with self._lock:
            self._connection = connection
        person = answer["person"]
        self._update_account(person=person, can=None, sign_in=None, message=None)
        self._host.notify("info", f"Signed in to Pluraprint as {person['name']}.")
        self._refresh_me()
        self._schedule_sync(0)
        self._rematch()

    def _save_connection(self, origin: str, answer: ConnectionToken) -> AccountConnection:
        """Keep the connection on disk; in memory only when the disk refuses."""
        assert self._accounts is not None
        try:
            return self._accounts.save_connection(origin, answer)
        except OSError:
            _log.warning("account.connection_unsaved", exc_info=True)
            return connection_from(origin, answer)

    def _end_sign_in(self, pending: _PendingSignIn, message: str) -> None:
        with self._lock:
            if self._sign_in is pending:
                self._sign_in = None
        self._update_account(starting=False, sign_in=None, message=message)

    def _cancel_sign_in(self) -> None:
        with self._lock:
            self._sign_in = None
        self._update_account(starting=False, sign_in=None, message=None)

    def _open_approval(self) -> None:
        """Open the sign-in's approval page again. Worker thread."""
        account = self._state.account
        if account is None or account.sign_in is None or account.origin is None:
            return
        url = account.sign_in.approve_url
        if web_link(url, account.origin):
            self._host.open_link(url)

    # -- User mode: who is signed in (worker) ---------------------------------------------

    def _refresh_me(self) -> None:
        """Ask who is signed in and what they may do, now and every few minutes."""
        server = self._server
        with self._lock:
            connection = self._connection
        if server is None or connection is None:
            return
        try:
            me = server.me()
        except HttpError as error:
            if not self._signed_out_by(error):
                _log.info("account.me_unavailable", extra={"code": error.code})
                self._schedule_me()
            return
        except NetworkError:
            self._schedule_me()
            return
        with self._lock:
            if self._connection is not connection:
                return  # Signed out meanwhile.
            updated = replace(connection, person=me["person"], expires_at=me["expiresAt"])
            self._connection = updated
        if updated != connection and self._accounts is not None:
            try:
                self._accounts.update_connection(updated)
            except OSError:
                _log.warning("account.connection_unsaved", exc_info=True)
        app_url = me["appUrl"] if web_link(me["appUrl"], connection.origin) else None
        self._update_account(person=me["person"], can=me["can"], app_url=app_url)
        self._schedule_me()

    def _schedule_me(self) -> None:
        with self._lock:
            if self._me_pending:
                return
            self._me_pending = True

        def refresh() -> None:
            with self._lock:
                self._me_pending = False
            self._refresh_me()

        self._worker.submit_later(ME_REFRESH_SECONDS, refresh)

    def _may_send(self) -> str | None:
        """Before a User mode send: why the person may not send now, or None. Worker."""
        server = self._server
        if server is None:
            return "Sign in to Pluraprint to send."
        try:
            me = server.me()
        except HttpError as error:
            if self._signed_out_by(error):
                return describe(error, kiosk=False)
            return None  # The server decides when the project arrives.
        except NetworkError:
            return None
        self._update_account(person=me["person"], can=me["can"])
        if not me["can"]["send"]:
            return "Your Pluraprint account can't send from OrcaSlicer. Ask your administrator."
        return None

    def _signed_out_by(self, error: HttpError) -> bool:
        """In User mode, a refusal that ends the connection signs out here too."""
        if self._state.account is None:
            return False
        if error.code not in SIGNED_OUT_CODES and not (
            error.status == 401 and error.code == "http_error"
        ):
            return False
        with self._lock:
            signed_in = self._connection is not None
        if signed_in:
            self._signed_out(describe(error, kiosk=False))
        return True

    def _signed_out(self, message: str | None) -> None:
        """Forget the connection here: the file, the token, the person and their job."""
        with self._lock:
            had = self._connection is not None
            self._connection = None
            self._sign_in = None
            self._job_generation += 1
        if self._accounts is not None:
            self._accounts.delete_connection()
        self._update(matching=None)
        self._update_account(
            person=None,
            can=None,
            app_url=None,
            starting=False,
            sign_in=None,
            job=None,
            message=message,
        )
        if had and message:
            self._host.notify(
                "warning", message, link=_SHOW_PANEL, on_link=self._show_panel_from_link
            )

    def _sign_out(self) -> None:
        """**Sign out**: end the connection on the server, then forget it here. Worker."""
        server = self._server
        with self._lock:
            signed_in = self._connection is not None
        if server is not None and signed_in:
            try:
                server.sign_out()
            except (HttpError, NetworkError):
                # Forgotten here either way; the person can disconnect it in Pluraprint.
                _log.info("account.sign_out_unconfirmed")
        self._signed_out(None)

    # -- User mode: the sent job (worker) -------------------------------------------------

    def _follow_job(self, job_id: int) -> None:
        with self._lock:
            self._job_generation += 1
            generation = self._job_generation
        self._read_job(job_id, generation, first=True)

    def _stop_following_job(self) -> None:
        with self._lock:
            self._job_generation += 1
        self._update_account(job=None)

    def _read_job(self, job_id: int, generation: int, *, first: bool = False) -> None:
        with self._lock:
            if generation != self._job_generation:
                return
        server = self._server
        if server is None:
            return
        try:
            job = server.job(job_id)
        except HttpError as error:
            if self._signed_out_by(error):
                return
            if error.code == "job_not_found":
                self._stop_following_job()
                return
            self._read_job_later(job_id, generation, first=first)
            return
        except NetworkError:
            self._read_job_later(job_id, generation, first=first)
            return
        shown, previous = self._show_job(job, generation)
        if not shown:
            return
        self._announce(previous, job)
        if job["next"] != "done":
            self._read_job_later(job_id, generation)

    def _read_job_later(self, job_id: int, generation: int, *, first: bool = False) -> None:
        delay = JOB_POLL_SECONDS if self._panel_visible else JOB_POLL_HIDDEN_SECONDS
        self._worker.submit_later(delay, lambda: self._read_job(job_id, generation, first=first))

    def _show_job(self, job: Job, generation: int | None = None) -> tuple[bool, Job | None]:
        """Show ``job``: whether it is still followed, and the job it replaces."""
        with self._lock:
            account = self._state.account
            if account is None or (generation is not None and generation != self._job_generation):
                return False, None
            current = account.job
            same = current is not None and current.job["jobId"] == job["jobId"]
            previous = current.job if same and current is not None else None
            followed = replace(current, job=job) if same and current is not None else JobState(job)
            self._state = replace(self._state, account=replace(account, job=followed))
        self._update()
        return True, previous

    def _announce(self, previous: Job | None, job: Job) -> None:
        """Notify when the job reaches something the person cares about."""
        number = f"#{job['jobId']}"
        if previous is None:
            text = f"Sent to Pluraprint as job {number}. {job['headline']}"
            level: Any = "info"
        elif job["next"] == previous["next"] and (
            job["status"] == previous["status"] or job["status"] not in _NOTIFY_STATUSES
        ):
            return
        else:
            text = f"Job {number}: {job['headline']}"
            level = "warning" if job["status"] in ENDED_STATUSES else "info"
        self._host.notify(level, text, link=_SHOW_PANEL, on_link=self._show_panel_from_link)

    def _send_job_to_print(self) -> None:
        """**Send to print** on the job card."""
        account = self._state.account
        server = self._server
        followed = account.job if account is not None else None
        if server is None or followed is None or followed.sending:
            return
        job = followed.job
        if job["next"] != "send":
            return
        self._set_job_action(job["jobId"], sending=True, message=None)
        try:
            sent = server.send_job(job["jobId"])
        except HttpError as error:
            if self._signed_out_by(error):
                return
            message = describe(error, kiosk=False)
            if error.code == "job_changed":
                try:
                    self._show_job(server.job(job["jobId"]))
                except (HttpError, NetworkError):
                    _log.info("job.reread_failed")
            self._set_job_action(job["jobId"], sending=False, message=message)
            return
        except NetworkError as error:
            self._set_job_action(
                job["jobId"], sending=False, message=f"Couldn't reach Pluraprint. {error}"
            )
            return
        self._set_job_action(job["jobId"], sending=False, message=None)
        shown, previous = self._show_job(sent)
        if shown:
            self._announce(previous, sent)

    def _set_job_action(self, job_id: int, *, sending: bool, message: str | None) -> None:
        with self._lock:
            account = self._state.account
            current = account.job if account is not None else None
            if account is None or current is None or current.job["jobId"] != job_id:
                return
            followed = replace(current, sending=sending, message=message)
            self._state = replace(self._state, account=replace(account, job=followed))
        self._update()

    def _open_job(self) -> None:
        """**Open in Pluraprint**: the job's page, in the browser."""
        account = self._state.account
        if account is None or account.job is None or account.origin is None:
            return
        url = account.job.job["url"]
        if same_origin_link(url, (account.origin, account.app_url)):
            self._host.open_link(url)
        else:
            _log.warning("job.link_refused")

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
        if store is None or server is None or not self._can_sync():
            return
        self._update(sync=replace(self._state.sync, status="syncing"))
        try:
            # An Orca that Desktop didn't set up may not have the stock profiles presets inherit.
            rendering = "flattened" if self._state.account is not None else None
            answer = server.bundle(self._etag, self._state.orca_version, rendering)
            if answer.bundle is not None:
                bundle = answer.bundle
                if bundle.get("protocol") != PROTOCOL:
                    raise _SyncError(
                        "This Pluraprint server needs a newer Pluraprint plugin. "
                        + self._update_hint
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
                        f"Pluraprint sent presets this plugin can't read. {self._update_hint}"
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
            if isinstance(error, HttpError) and self._signed_out_by(error):
                self._update(sync=replace(self._state.sync, status="waiting"))
                return
            if isinstance(error, HttpError):
                message = describe(
                    error, self._state.orca_version, kiosk=self._state.account is None
                )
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
        signed_out = state.account is not None and not state.account.signed_in
        if self._server is None or state.manifest is None or signed_out or state.problems():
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
        except HttpError as error:
            self._signed_out_by(error)
            _log.info("matching.unavailable")
            matching = None
        except NetworkError:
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
        if state.account is not None:
            return Connection(None, None, "unavailable", _TAB_IN_USER_MODE)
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


@dataclass(frozen=True, slots=True, eq=False)
class _PendingSignIn:
    """A sign-in being approved: the verifier stays here, in memory only."""

    id: str
    verifier: Verifier
    origin: str
    poll_seconds: float
    expires_at: float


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


def _host_of(origin: str) -> str:
    return origin.split("://", 1)[-1]


def _busy_delay(retry_after: float | None) -> float:
    """How long to wait before uploading again after ``busy``: as asked, within bounds."""
    if retry_after is None:
        return BUSY_RETRY_SECONDS
    return min(max(retry_after, 1.0), MAX_BUSY_RETRY_SECONDS)


def _run_detached(task: Callable[[], None]) -> None:
    threading.Thread(target=task, name="pluraprint-panel", daemon=True).start()


def _default_server(origin: str, token: Callable[[bool], str], refreshable: bool) -> ServerClient:
    return ServerClient(
        origin, token, HttpClient(ssl_context=create_ssl_context()), refreshable=refreshable
    )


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
