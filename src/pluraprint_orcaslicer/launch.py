"""The launch file Pluraprint Desktop writes before it starts OrcaSlicer.

It names the Pluraprint instance and, for a kiosk (``managed``), the local channel to Desktop
(``Launch`` in ``schemas/protocol-1.json``). For a person's own OrcaSlicer (``connected``, User
mode) Desktop writes no channel: the plugin never talks to Desktop there, and the instance only
suggests the address to sign in to. Desktop rewrites the file on every launch; the plugin only
reads it.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast
from urllib.parse import urlsplit

from pluraprint_orcaslicer.constants import LAUNCH_FILE, LAUNCH_FILE_ENV, PROTOCOL

_KEY = re.compile(r"^[A-Za-z0-9_-]{43,128}$")


class LaunchError(Exception):
    """The launch file is missing or cannot be used. The message is for people."""


@dataclass(frozen=True, slots=True)
class Launch:
    mode: Literal["managed", "connected"]
    origin: str
    instance_name: str | None
    #: Desktop's local channel: a kiosk's only; None in ``connected`` mode.
    channel_url: str | None
    channel_key: str | None

    def __repr__(self) -> str:
        # The channel key authorizes the local channel; keep it out of logs and tracebacks.
        return (
            f"Launch(mode={self.mode!r}, origin={self.origin!r}, channel_url={self.channel_url!r})"
        )


def launch_path(storage_dir: Path) -> Path:
    override = os.environ.get(LAUNCH_FILE_ENV)
    return Path(override) if override else storage_dir / LAUNCH_FILE


def read_launch(path: Path) -> Launch:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise LaunchError(
            "This OrcaSlicer isn't connected to Pluraprint. Open it from Pluraprint Desktop."
        ) from None
    except OSError as error:
        raise LaunchError(f"Pluraprint's launch file can't be read ({error.strerror}).") from None
    try:
        document = json.loads(raw)
    except ValueError:
        raise LaunchError(
            "Pluraprint's launch file is damaged. Restart Pluraprint Desktop."
        ) from None
    return parse_launch(document)


def parse_launch(document: object) -> Launch:
    if not isinstance(document, dict):
        raise LaunchError("Pluraprint's launch file is damaged. Restart Pluraprint Desktop.")
    data = cast("dict[str, object]", document)
    if data.get("protocol") != PROTOCOL:
        raise LaunchError(
            "This version of the Pluraprint plugin doesn't match Pluraprint Desktop. "
            "Update Pluraprint Desktop."
        )
    mode = data.get("mode")
    if mode not in ("managed", "connected"):
        raise LaunchError("Pluraprint's launch file is damaged. Restart Pluraprint Desktop.")
    instance = _object(data.get("instance"))
    origin = _origin(instance.get("origin"))
    name = instance.get("name")
    instance_name = name if isinstance(name, str) and name else None
    if mode == "connected":
        # User mode never uses Desktop's channel, so whatever is there is ignored.
        return Launch(mode, origin, instance_name, channel_url=None, channel_key=None)
    channel = _object(data.get("channel"))
    url = channel.get("url")
    key = channel.get("key")
    if not _is_loopback_http(url):
        raise LaunchError("Pluraprint's launch file is damaged. Restart Pluraprint Desktop.")
    if not isinstance(key, str) or not _KEY.match(key):
        raise LaunchError("Pluraprint's launch file is damaged. Restart Pluraprint Desktop.")
    return Launch(
        mode=mode,
        origin=origin,
        instance_name=instance_name,
        channel_url=cast("str", url).rstrip("/"),
        channel_key=key,
    )


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise LaunchError("Pluraprint's launch file is damaged. Restart Pluraprint Desktop.")
    return cast("dict[str, object]", value)


def _origin(value: object) -> str:
    if not isinstance(value, str):
        raise LaunchError("Pluraprint's launch file is damaged. Restart Pluraprint Desktop.")
    invalid = LaunchError("Pluraprint's launch file names an invalid server address.")
    try:
        parts = urlsplit(value)
        _ = parts.port  # Raises for a port out of range.
    except ValueError:
        raise invalid from None
    # Refuse any userinfo, including an empty user name with a password (``https://:pw@host``).
    if parts.scheme not in ("https", "http") or not parts.hostname or "@" in parts.netloc:
        raise invalid
    return f"{parts.scheme}://{parts.netloc}"


def _is_loopback_http(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:  # A malformed address or a port out of range.
        return False
    return parts.scheme == "http" and parts.hostname == "127.0.0.1" and port is not None
