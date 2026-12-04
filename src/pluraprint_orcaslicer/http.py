"""A small HTTP client on the standard library.

OrcaSlicer's embedded Python has no third-party packages, so this wraps ``urllib``:

- redirects are refused, so a bearer token is never replayed to another address;
- request bodies stream from disk with a known length and report progress;
- errors carry the server's stable ``code`` and its sentence for people (``Error`` in the
  protocol schema).
"""

from __future__ import annotations

import http.client
import json
import ssl
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from email.message import Message
from pathlib import Path
from typing import IO, Any, Final, cast

from pluraprint_orcaslicer.__about__ import __version__

USER_AGENT: Final = f"PluraprintOrcaSlicerPlugin/{__version__}"
_CHUNK: Final = 256 * 1024
_MAX_ERROR_BODY: Final = 64 * 1024

ProgressCallback = Callable[[int, int], None]


class NetworkError(Exception):
    """The request did not get an answer: offline, refused, timed out or a TLS failure."""


@dataclass(slots=True)
class HttpError(Exception):
    """The server answered with a status that is not a success."""

    status: int
    code: str
    message: str
    #: Seconds the server asked the plugin to wait before trying again (``Retry-After``).
    retry_after: float | None = None

    def __str__(self) -> str:
        return f"HTTP {self.status} {self.code}: {self.message}"


@dataclass(frozen=True, slots=True)
class Response:
    status: int
    headers: Mapping[str, str]
    body: bytes

    def json(self) -> Any:
        try:
            return json.loads(self.body.decode("utf-8"))
        except ValueError:
            raise NetworkError("The answer couldn't be read.") from None


@dataclass(slots=True)
class Multipart:
    """A ``multipart/form-data`` body of JSON fields and one file, streamed from disk."""

    fields: dict[str, Any]
    file_field: str
    file_path: Path
    file_name: str
    file_type: str
    boundary: str = field(default_factory=lambda: f"pluraprint-{uuid.uuid4().hex}")

    @property
    def content_type(self) -> str:
        return f"multipart/form-data; boundary={self.boundary}"

    def _head(self) -> bytes:
        parts: list[bytes] = []
        for name, value in self.fields.items():
            parts.append(
                f"--{self.boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n'
                "Content-Type: application/json\r\n\r\n".encode()
            )
            parts.append(json.dumps(value, separators=(",", ":")).encode())
            parts.append(b"\r\n")
        parts.append(
            f"--{self.boundary}\r\n"
            f'Content-Disposition: form-data; name="{self.file_field}"; '
            f'filename="{_quote(self.file_name)}"\r\n'
            f"Content-Type: {self.file_type}\r\n\r\n".encode()
        )
        return b"".join(parts)

    def _tail(self) -> bytes:
        return f"\r\n--{self.boundary}--\r\n".encode()

    def length(self) -> int:
        return len(self._head()) + self.file_path.stat().st_size + len(self._tail())

    def chunks(self, progress: ProgressCallback | None = None) -> Iterator[bytes]:
        total = self.length()
        sent = 0

        def report(chunk: bytes) -> bytes:
            nonlocal sent
            sent += len(chunk)
            if progress is not None:
                progress(sent, total)
            return chunk

        yield report(self._head())
        with self.file_path.open("rb") as stream:
            while chunk := stream.read(_CHUNK):
                yield report(chunk)
        yield report(self._tail())


def _quote(name: str) -> str:
    return name.replace("\\", "_").replace('"', "_").replace("\r", "_").replace("\n", "_")


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


class HttpClient:
    """Sends requests to one kind of peer: the Pluraprint server or the local channel."""

    def __init__(
        self,
        *,
        ssl_context: ssl.SSLContext | None = None,
        use_proxies: bool = True,
        timeout: float = 30.0,
    ) -> None:
        handlers: list[urllib.request.BaseHandler] = [
            _NoRedirects(),
            urllib.request.HTTPSHandler(context=ssl_context),
        ]
        if not use_proxies:
            handlers.append(urllib.request.ProxyHandler({}))
        self._opener = urllib.request.build_opener(*handlers)
        self._timeout = timeout

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        json_body: Any = None,
        multipart: Multipart | None = None,
        progress: ProgressCallback | None = None,
        timeout: float | None = None,
    ) -> Response:
        request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        request_headers.update(headers or {})
        data: bytes | Iterator[bytes] | None = None
        if json_body is not None:
            data = json.dumps(json_body, separators=(",", ":")).encode()
            request_headers["Content-Type"] = "application/json"
        elif multipart is not None:
            request_headers["Content-Type"] = multipart.content_type
            request_headers["Content-Length"] = str(multipart.length())
            data = multipart.chunks(progress)
        # The scheme is http or https: every origin comes from the validated launch file.
        request = urllib.request.Request(url, data=data, method=method, headers=request_headers)  # noqa: S310
        try:
            with self._opener.open(request, timeout=timeout or self._timeout) as answer:
                response = cast("IO[bytes]", answer)
                return Response(
                    status=cast("int", answer.status),
                    headers=_headers(cast("Message", answer.headers)),
                    body=response.read(),
                )
        except urllib.error.HTTPError as error:
            if error.code == 304:
                return Response(status=304, headers=_headers(error.headers), body=b"")
            raise _http_error(error) from None
        except (
            urllib.error.URLError,
            http.client.HTTPException,
            TimeoutError,
            ConnectionError,
            ssl.SSLError,
        ) as error:
            raise NetworkError(_describe(error)) from None


def _headers(message: Message) -> dict[str, str]:
    return {key.lower(): value for key, value in message.items()}


def _http_error(error: urllib.error.HTTPError) -> HttpError:
    code = "http_error"
    message = _status_sentence(error.code)
    try:
        body = json.loads(error.read(_MAX_ERROR_BODY).decode("utf-8"))
    except (ValueError, OSError):
        body = None
    if isinstance(body, dict):
        payload = cast("dict[str, object]", body)
        if isinstance(payload.get("code"), str):
            code = cast("str", payload["code"])
        if isinstance(payload.get("error"), str) and payload["error"]:
            message = cast("str", payload["error"])
    if 300 <= error.code < 400:
        code = "redirected"
        message = (
            "The Pluraprint server sent the plugin elsewhere. "
            "Ask your administrator to check the server address."
        )
    return HttpError(
        status=error.code,
        code=code,
        message=message,
        retry_after=_retry_after(error.headers.get("Retry-After") if error.headers else None),
    )


def _retry_after(value: str | None) -> float | None:
    """``Retry-After`` in seconds; the HTTP-date form is ignored."""
    if not value:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


def _status_sentence(status: int) -> str:
    if status in (401, 403):
        return "Pluraprint didn't accept this kiosk. Restart Pluraprint Desktop."
    if status == 404:
        return "This Pluraprint server doesn't support the OrcaSlicer plugin yet."
    if status == 413:
        return "The project is too large to send."
    if status == 429:
        return "Pluraprint is busy. Try again in a moment."
    if status >= 500:
        return "Pluraprint had a problem. Try again in a moment."
    return "Pluraprint refused the request."


def _describe(error: BaseException) -> str:
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    if isinstance(reason, ssl.SSLCertVerificationError):
        return "The Pluraprint server's certificate isn't trusted by this computer."
    if isinstance(reason, TimeoutError):
        return "The connection timed out."
    if isinstance(reason, ConnectionRefusedError):
        return "The connection was refused."
    if isinstance(reason, http.client.HTTPException):
        return "The connection was interrupted."
    return "The network is unavailable."
