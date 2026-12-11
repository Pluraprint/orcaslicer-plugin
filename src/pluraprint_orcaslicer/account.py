"""User mode's sign-in: the Pluraprint address, the connection token and where they are kept.

A person's own OrcaSlicer signs in as that person. The plugin starts a sign-in with the SHA-256
of a random verifier it keeps in memory (PKCE, RFC 7636), the person approves it in their
browser, and the plugin redeems the verifier for a connection token. Whoever sees the approval
link can't redeem it without the verifier.

Two files in the plugin's storage folder hold what outlives a restart:

- ``ADDRESS_FILE``: the Pluraprint address the person entered. Not secret; it stays after
  signing out so the next sign-in needs no typing.
- ``CONNECTION_FILE``: the token, when it ends, the person and the address it belongs to.
  Written atomically with owner-only permissions (0600) and deleted on sign-out. The token is
  sent only to that address and never logged, shown or put in the panel's state.

Orca denies plugins any path with a ``config``, ``conf``, ``secret`` or ``cert`` component, so
the names avoid them.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import os
import platform
import re
import secrets
import socket
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final, cast
from urllib.parse import urlsplit

from pluraprint_orcaslicer.contracts import ConnectionToken, PersonIdentity

_log = logging.getLogger(__name__)

ADDRESS_FILE: Final = "pluraprint-address.json"
CONNECTION_FILE: Final = "pluraprint-connection.json"
#: The longest device name the server takes.
DEVICE_NAME_LENGTH: Final = 80
#: ``ppo_<16 letters or digits>_<43 URL-safe characters>``, as the server issues them.
_TOKEN: Final = re.compile(r"^ppo_[A-Za-z0-9]{16}_[A-Za-z0-9_-]{43}$")
_INVALID_ADDRESS: Final = (
    "Enter your Pluraprint address, like https://print.example.edu. Ask your administrator "
    "if you don't know it."
)


class AddressError(Exception):
    """The address the person entered can't be used. The message is for people."""


@dataclass(frozen=True, slots=True)
class Connection:
    """A signed-in connection: whose it is, on which server, and its token."""

    origin: str
    token: str
    expires_at: str
    person: PersonIdentity

    def __repr__(self) -> str:
        # The token is the person's sign-in; keep it out of logs and tracebacks.
        return f"Connection(origin={self.origin!r}, expires_at={self.expires_at!r})"

    def expired(self, now: float) -> bool:
        ends = timestamp(self.expires_at)
        return ends is None or ends <= now


@dataclass(frozen=True, slots=True)
class Verifier:
    """A sign-in's secret half, kept in memory; only its ``challenge`` leaves the plugin."""

    value: str

    @staticmethod
    def new() -> Verifier:
        # 48 random bytes are 64 URL-safe characters, within PKCE's 43 to 128.
        return Verifier(secrets.token_urlsafe(48))

    @property
    def challenge(self) -> str:
        digest = hashlib.sha256(self.value.encode("ascii")).digest()
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

    def __repr__(self) -> str:
        return "Verifier(…)"


def normalize_address(text: str) -> str:
    """The origin of the address the person typed: ``https://host[:port]``.

    A bare host name gets ``https://``; a path, query or fragment is dropped, so a link copied
    from the browser works. Plain HTTP and addresses with a user name are refused: the token
    must travel only over TLS, to the host named.
    """
    value = text.strip()
    if not value:
        raise AddressError(_INVALID_ADDRESS)
    if "://" not in value:
        value = f"https://{value}"
    try:
        parts = urlsplit(value)
        _ = parts.port  # Raises for a port out of range.
    except ValueError:
        raise AddressError(_INVALID_ADDRESS) from None
    if parts.scheme.lower() == "http":
        raise AddressError("Pluraprint's address must start with https://.")
    if parts.scheme.lower() != "https" or not parts.hostname or "@" in parts.netloc:
        raise AddressError(_INVALID_ADDRESS)
    if any(character.isspace() for character in parts.netloc):
        raise AddressError(_INVALID_ADDRESS)
    return f"https://{parts.netloc.lower()}"


def same_origin_link(url: str, origins: tuple[str | None, ...]) -> bool:
    """Whether ``url`` is an http(s) link, without a user name, on one of ``origins``.

    The plugin opens only such links from the server's answers, so a server answer can't make
    OrcaSlicer open an arbitrary page or scheme.
    """
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        return False
    if parts.scheme not in ("https", "http") or not parts.hostname or "@" in parts.netloc:
        return False
    origin = f"{parts.scheme}://{parts.netloc.lower()}"
    return any(origin == allowed.rstrip("/").lower() for allowed in origins if allowed)


def web_link(url: str, origin: str) -> bool:
    """A page from the server the plugin may open in the browser: on Pluraprint's address,
    or any https page without a user name, since the web app may live at another address."""
    if same_origin_link(url, (origin,)):
        return True
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and same_origin_link(url, (f"https://{parts.netloc}",))


def device_name() -> str:
    """What the approval page and the person's connections call this computer."""
    name = ""
    with contextlib.suppress(OSError):
        name = socket.gethostname()
    name = (name or platform.node() or "").strip()
    name = name.removesuffix(".local")
    name = "".join(character for character in name if character.isprintable())
    return (name or "OrcaSlicer")[:DEVICE_NAME_LENGTH]


def timestamp(value: str) -> float | None:
    """An ISO 8601 date and time as ``time.time()`` seconds, or None when unreadable."""
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        return None
    return moment.timestamp()


class AccountStore:
    """The address and the connection, in the plugin's storage folder."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    # -- Address --------------------------------------------------------------------------

    def load_address(self) -> str | None:
        data = self._read(ADDRESS_FILE)
        address = data.get("origin") if data else None
        if not isinstance(address, str):
            return None
        try:
            return normalize_address(address)
        except AddressError:
            return None

    def save_address(self, origin: str) -> None:
        self._write(ADDRESS_FILE, {"origin": origin}, private=False)

    # -- Connection -----------------------------------------------------------------------

    def load_connection(self, origin: str) -> Connection | None:
        """The saved connection to ``origin``; None when there is none or it is for another
        server, so a token is never sent anywhere but where it came from."""
        data = self._read(CONNECTION_FILE)
        if data is None:
            return None
        token, expires_at, person = data.get("token"), data.get("expiresAt"), data.get("person")
        if (
            data.get("origin") != origin
            or not isinstance(token, str)
            or not _TOKEN.match(token)
            or not isinstance(expires_at, str)
            or not _is_person(person)
        ):
            return None
        return Connection(origin, token, expires_at, cast("PersonIdentity", person))

    def save_connection(self, origin: str, answer: ConnectionToken) -> Connection:
        """Save a redeemed sign-in. ``ValueError`` for a token of an unknown form; ``OSError``
        when it couldn't be written."""
        connection = connection_from(origin, answer)
        self._write(CONNECTION_FILE, _connection_document(connection), private=True)
        return connection

    def update_connection(self, connection: Connection) -> None:
        """Save a connection whose person or end changed (``GET me``)."""
        self._write(CONNECTION_FILE, _connection_document(connection), private=True)

    def delete_connection(self) -> None:
        try:
            (self._folder / CONNECTION_FILE).unlink(missing_ok=True)
        except OSError:
            _log.warning("account.connection_not_deleted", exc_info=True)

    # -- Files ----------------------------------------------------------------------------

    def _read(self, name: str) -> dict[str, object] | None:
        try:
            document = json.loads((self._folder / name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            _log.warning("account.file_unreadable", extra={"file": name})
            return None
        return cast("dict[str, object]", document) if isinstance(document, dict) else None

    def _write(self, name: str, document: object, *, private: bool) -> None:
        """Replace ``name`` in one step, so a crash never leaves half a file. A private file
        is created owner-only, never readable by others even for a moment."""
        self._folder.mkdir(parents=True, exist_ok=True)
        target = self._folder / name
        temporary = self._folder / f".{name}.{secrets.token_hex(6)}.tmp"
        data = json.dumps(document, separators=(",", ":")).encode("utf-8")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        descriptor = os.open(temporary, flags, 0o600 if private else 0o644)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if private:
                temporary.chmod(0o600)  # In case the umask or platform ignored the mode.
            temporary.replace(target)
        except BaseException:
            with contextlib.suppress(OSError):
                temporary.unlink()
            raise


def connection_from(origin: str, answer: ConnectionToken) -> Connection:
    token = answer["token"]
    if not _TOKEN.match(token):
        raise ValueError("the server sent a connection token of an unknown form")
    return Connection(origin, token, answer["expiresAt"], answer["person"])


def _connection_document(connection: Connection) -> dict[str, object]:
    return {
        "origin": connection.origin,
        "token": connection.token,
        "expiresAt": connection.expires_at,
        "person": dict(connection.person),
    }


def _is_person(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    person = cast("dict[str, object]", value)
    return (
        isinstance(person.get("userId"), str)
        and isinstance(person.get("name"), str)
        and (person.get("email") is None or isinstance(person.get("email"), str))
    )
