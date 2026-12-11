"""Pluraprint's station pages inside OrcaSlicer: the Pluraprint tab and the job window.

Orca gives a plugin tab or window an HTML string and a message bridge. The plugin's page is a
launcher: it asks Desktop for a one-time sign-in link and replaces itself with Pluraprint's
station pages. From then on the page is the server's own, which the plugin steers only with
``TabMessage`` broadcasts those pages handle. ``StationView`` is that logic for one tab or
window; each has its own view, so its own nonce, target and handle.

Orca injects the same bridge into every page a tab or window shows, including one a link leads
to, and does not say which page sent a message. So the launcher proves itself with a nonce
generated for each load, and only a request carrying the current nonce mints a sign-in link.
The link is posted with that nonce, used once, and expires within a minute.

A job window asks for that job's Prepare alone (``window``). That page posts
``pluraprint.station.done`` when the job leaves Prepare; it carries no nonce, since the station
page never had one, so it can do no more than close the window it names.
"""

from __future__ import annotations

import hmac
import logging
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast
from urllib.parse import urlsplit

from pluraprint_orcaslicer.channel import ChannelClient
from pluraprint_orcaslicer.contracts import StationHome, StationJob, StationPage
from pluraprint_orcaslicer.http import HttpError, NetworkError
from pluraprint_orcaslicer.ui import tab_html

_log = logging.getLogger(__name__)

StationTarget = StationHome | StationJob
TabStatus = Literal["waiting", "unavailable", "opening", "failed"]
DoneOutcome = Literal["queued", "closed"]
HOME: StationHome = {"kind": "home"}
DONE = "pluraprint.station.done"


class StationHandle(Protocol):
    def post(self, message: dict[str, Any]) -> None:
        """Send a message to whatever page the tab or window shows. Safe from any thread."""
        ...


@dataclass(frozen=True, slots=True)
class Connection:
    """How to sign a launcher in, or why it can't be."""

    channel: ChannelClient | None
    origin: str | None
    status: TabStatus = "waiting"
    message: str | None = None

    @property
    def ready(self) -> bool:
        return self.channel is not None and self.origin is not None


class StationView:
    """The station pages in one tab or window, from its launcher to steering them."""

    def __init__(
        self,
        submit: Callable[[Callable[[], None]], None],
        *,
        make_nonce: Callable[[], str] = lambda: secrets.token_urlsafe(24),
        on_done: Callable[[DoneOutcome], None] | None = None,
    ) -> None:
        self._submit = submit
        self._make_nonce = make_nonce
        #: A job window's: its job left Prepare. Called once.
        self._on_done = on_done
        self._lock = threading.Lock()
        self._handle: StationHandle | None = None
        self._connection = Connection(None, None)
        #: The current launcher's nonce; None once it has been sent away.
        self._nonce: str | None = None
        #: The launcher asked to be signed in.
        self._wanted = False
        self._signing = False
        self._target: StationTarget = HOME
        self._status: tuple[TabStatus, str | None] = ("waiting", None)

    @property
    def attached(self) -> bool:
        return self._handle is not None

    def attach(self, handle: StationHandle) -> None:
        with self._lock:
            self._handle = handle

    def detach(self) -> None:
        with self._lock:
            self._handle = None
            self._nonce = None
            self._wanted = False

    # -- Orca's UI thread ---------------------------------------------------------------

    def html(self) -> str:
        """A new launcher page, with a new nonce. Orca asks for the tab's whenever the tab loads
        the plugin's page; a window gets one when it opens."""
        nonce = self._make_nonce()
        with self._lock:
            self._nonce = nonce
            self._wanted = False
        return tab_html(nonce)

    def on_message(self, message: Any) -> None:
        if not isinstance(message, dict):
            return
        data = cast("dict[str, object]", message)
        if data.get("type") == DONE:
            self._done(data)
            return
        nonce = data.get("nonce")
        with self._lock:
            current = self._nonce
            if (
                not isinstance(nonce, str)
                or current is None
                or not hmac.compare_digest(nonce, current)
            ):
                _log.debug("station.message_ignored")
                return
            if data.get("type") not in ("ready", "retry"):
                return
            self._wanted = True
        self._post_status()
        self._try_sign_in()

    def _done(self, data: dict[str, object]) -> None:
        outcome = data.get("outcome")
        with self._lock:
            target, on_done = self._target, self._on_done
            if (
                on_done is None
                or target["kind"] != "job"
                or data.get("jobId") != target["jobId"]
                or outcome not in ("queued", "closed")
            ):
                _log.debug("station.done_ignored")
                return
            self._on_done = None
        on_done(outcome)

    # -- Any thread -----------------------------------------------------------------------

    def set_connection(self, connection: Connection) -> None:
        with self._lock:
            if connection == self._connection:
                return
            self._connection = connection
        self._post_status()
        self._try_sign_in()

    def open(self, target: StationTarget) -> None:
        """Show ``target``: the launcher signs in to it, and station pages go to it."""
        with self._lock:
            self._target = target
            launcher = self._nonce is not None
            if launcher:
                self._wanted = True
        self._post({"type": "pluraprint.station.open", "target": target})
        if launcher:
            self._try_sign_in()

    def reset(self) -> None:
        """Desktop's idle reset: station pages forget the person and go home."""
        with self._lock:
            self._target = HOME
        self._post({"type": "pluraprint.station.reset"})

    # -- Signing in -----------------------------------------------------------------------

    def _try_sign_in(self) -> None:
        with self._lock:
            connection = self._connection
            if not self._wanted or self._nonce is None or self._signing or not connection.ready:
                return
            self._signing = True
            nonce, target = self._nonce, self._target
            self._status = ("opening", None)
        self._post_status()
        self._submit(lambda: self._sign_in(connection, nonce, target))

    def _sign_in(self, connection: Connection, nonce: str, target: StationTarget) -> None:
        channel, origin = connection.channel, connection.origin
        assert channel is not None
        assert origin is not None
        url: str | None = None
        failure: str | None = None
        try:
            url = _station_page(channel, target)["url"]
        except HttpError as error:
            failure = error.message
        except NetworkError:
            failure = "Can't reach Pluraprint Desktop. Is it running?"
        except (KeyError, TypeError):
            failure = "Pluraprint Desktop sent an answer this plugin can't read."
        if url is not None and not _same_origin(url, origin):
            _log.warning("station.foreign_link")
            url, failure = None, "Pluraprint Desktop sent a link to another server."

        with self._lock:
            self._signing = False
            stale = nonce != self._nonce
            if not stale:
                self._wanted = False
                if url is not None:
                    self._nonce = None
                self._status = ("failed", failure) if failure else ("opening", None)
        if stale:
            # The launcher reloaded while this was in flight; serve the new one.
            self._try_sign_in()
            return
        if url is not None:
            self._post({"type": "navigate", "nonce": nonce, "url": url})
        else:
            self._post_status()

    # -- Posting --------------------------------------------------------------------------

    def _post_status(self) -> None:
        with self._lock:
            connection = self._connection
            if self._signing:
                status, message = "opening", None
            elif not connection.ready:
                status, message = connection.status, connection.message
                self._status = (status, message)
            else:
                status, message = self._status
                if status != "failed":
                    status, message = "opening", None
        self._post({"type": "status", "status": status, "message": message})

    def _post(self, message: dict[str, Any]) -> None:
        handle = self._handle
        if handle is None:
            return
        try:
            handle.post(message)
        except Exception:  # noqa: BLE001 - a closing tab or window must not break the caller.
            _log.debug("station.post_failed", exc_info=True)


def _station_page(channel: ChannelClient, target: StationTarget) -> StationPage:
    """Desktop's link to ``target``. A Desktop from before job windows refuses ``window``; its
    link to the job over the station pages still serves the window."""
    try:
        return channel.station_page(target)
    except HttpError as error:
        if error.code != "invalid_request" or target["kind"] != "job" or not target.get("window"):
            raise
        return channel.station_page({"kind": "job", "jobId": target["jobId"]})


def _same_origin(url: str, origin: str) -> bool:
    try:
        parts, expected = urlsplit(url), urlsplit(origin)
        return (
            parts.scheme in ("https", "http")
            and parts.scheme == expected.scheme
            and parts.hostname == expected.hostname
            and parts.port == expected.port
            and "@" not in parts.netloc
        )
    except ValueError:
        return False
