from __future__ import annotations

import json
import socket
import ssl
import threading
from collections.abc import Iterator
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

import pytest

from pluraprint_orcaslicer.http import (
    USER_AGENT,
    HttpClient,
    HttpError,
    Multipart,
    NetworkError,
)
from pluraprint_orcaslicer.tls import create_ssl_context

ETAG = '"rev-1"'


class Handler(BaseHTTPRequestHandler):
    """Answers by path: ``/echo``, ``/etag``, ``/status/<code>``, ``/redirect``, ``/slow``."""

    release = threading.Event()

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        if self.path == "/echo":
            self._json(200, {"method": "GET", "headers": dict(self.headers.items())})
        elif self.path == "/etag":
            if self.headers.get("If-None-Match") == ETAG:
                self.send_response(304)
                self.send_header("ETag", ETAG)
                self.end_headers()
            else:
                self._json(200, {"fresh": True}, {"ETag": ETAG})
        elif self.path.startswith("/status/"):
            status, _, kind = self.path.removeprefix("/status/").partition("/")
            if kind == "json":
                body = {"code": "token_expired", "error": "Your session expired."}
                self._json(int(status), body)
            elif kind == "empty-error":
                self._json(int(status), {"code": "nope", "error": ""})
            elif kind.startswith("retry-"):
                body = {"code": "print_settings_unavailable", "error": "Not ready."}
                self._json(int(status), body, {"Retry-After": unquote(kind.removeprefix("retry-"))})
            else:
                self._send(int(status), b"<html>no</html>", "text/html")
        elif self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/echo")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/garbage":
            self._send(200, b"<html>not json</html>", "text/html")
        elif self.path == "/truncated":
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b'{"cut": ')
            self.wfile.flush()
            self.close_connection = True
        elif self.path == "/slow":
            self.release.wait(5)
            self._json(200, {})
        else:
            self._json(404, {"code": "not_found", "error": "Nothing here."})

    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        body = self.rfile.read(length)
        if self.path == "/raw":
            self._send(200, body, self.headers["Content-Type"])
        else:
            self._json(200, {"json": json.loads(body), "type": self.headers["Content-Type"]})

    def _json(self, status: int, body: object, headers: dict[str, str] | None = None) -> None:
        self._send(status, json.dumps(body).encode(), "application/json", headers)

    def _send(
        self, status: int, body: bytes, content_type: str, headers: dict[str, str] | None = None
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def server() -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=lambda: httpd.serve_forever(0.05), daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    Handler.release.set()
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def client() -> HttpClient:
    return HttpClient(use_proxies=False, timeout=5)


def test_get_sends_identity_and_returns_json(server: str, client: HttpClient) -> None:
    response = client.request("GET", f"{server}/echo", headers={"Authorization": "Bearer t"})

    assert response.status == 200
    assert response.headers["content-type"] == "application/json"
    headers = response.json()["headers"]
    assert headers["User-Agent"] == USER_AGENT
    assert headers["Accept"] == "application/json"
    assert headers["Authorization"] == "Bearer t"


def test_json_body_round_trip(server: str, client: HttpClient) -> None:
    body = {"machine": "machine:BAMBU_LAB_X1C:0.4", "filaments": [{"slot": 1, "color": None}]}

    answer = client.request("POST", f"{server}/echo", json_body=body).json()

    assert answer == {"json": body, "type": "application/json"}


def test_not_modified_is_a_response(server: str, client: HttpClient) -> None:
    fresh = client.request("GET", f"{server}/etag")
    cached = client.request("GET", f"{server}/etag", headers={"If-None-Match": ETAG})

    assert fresh.status == 200
    assert fresh.headers["etag"] == ETAG
    assert cached.status == 304
    assert cached.body == b""
    assert cached.headers["etag"] == ETAG


def test_error_body_supplies_code_and_message(server: str, client: HttpClient) -> None:
    with pytest.raises(HttpError) as raised:
        client.request("GET", f"{server}/status/401/json")

    assert raised.value.status == 401
    assert raised.value.code == "token_expired"
    assert raised.value.message == "Your session expired."
    assert str(raised.value) == "HTTP 401 token_expired: Your session expired."


@pytest.mark.parametrize(
    ("header", "seconds"),
    [("12", 12.0), ("0.5", 0.5), ("Wed, 21 Oct 2026 07:28:00 GMT", None), ("-3", None)],
)
def test_retry_after_is_read_in_seconds(
    server: str, client: HttpClient, header: str, seconds: float | None
) -> None:
    with pytest.raises(HttpError) as raised:
        client.request("GET", f"{server}/status/503/retry-{quote(header)}")

    assert raised.value.code == "print_settings_unavailable"
    assert raised.value.retry_after == seconds


def test_empty_error_message_keeps_the_status_sentence(server: str, client: HttpClient) -> None:
    with pytest.raises(HttpError) as raised:
        client.request("GET", f"{server}/status/429/empty-error")

    assert raised.value.code == "nope"
    assert raised.value.message == "Pluraprint is busy. Try again in a moment."


@pytest.mark.parametrize(
    ("status", "sentence"),
    [
        (401, "didn't accept this kiosk"),
        (403, "didn't accept this kiosk"),
        (404, "doesn't support the OrcaSlicer plugin yet"),
        (413, "too large to send"),
        (429, "Pluraprint is busy"),
        (500, "Pluraprint had a problem"),
        (503, "Pluraprint had a problem"),
        (418, "Pluraprint refused the request"),
    ],
)
def test_status_sentences(server: str, client: HttpClient, status: int, sentence: str) -> None:
    with pytest.raises(HttpError) as raised:
        client.request("GET", f"{server}/status/{status}")

    assert raised.value.status == status
    assert raised.value.code == "http_error"
    assert sentence in raised.value.message


def test_redirects_are_refused(server: str, client: HttpClient) -> None:
    with pytest.raises(HttpError) as raised:
        client.request("GET", f"{server}/redirect", headers={"Authorization": "Bearer t"})

    assert raised.value.status == 302
    assert raised.value.code == "redirected"
    assert "sent the plugin elsewhere" in raised.value.message


def test_multipart_upload_is_well_formed(server: str, client: HttpClient, tmp_path: Path) -> None:
    project = tmp_path / "project.3mf"
    content = bytes(range(256)) * 3000  # Several chunks.
    project.write_bytes(content)
    body = Multipart(
        fields={"declaration": {"machine": "machine:BAMBU_LAB_X1C:0.4", "note": "naïve"}},
        file_field="project",
        file_path=project,
        file_name='my "best"\r\nproject.3mf',
        file_type="model/3mf",
    )
    progress: list[tuple[int, int]] = []

    response = client.request(
        "POST", f"{server}/raw", multipart=body, progress=lambda s, t: progress.append((s, t))
    )

    raw = b"Content-Type: " + response.headers["content-type"].encode() + b"\r\n\r\n"
    message = BytesParser(policy=HTTP).parsebytes(raw + response.body)
    declaration, upload = list(message.iter_parts())
    assert declaration.get_param("name", header="content-disposition") == "declaration"
    assert declaration.get_content_type() == "application/json"
    assert json.loads(declaration.get_content()) == {
        "machine": "machine:BAMBU_LAB_X1C:0.4",
        "note": "naïve",
    }
    assert upload.get_param("name", header="content-disposition") == "project"
    assert upload.get_filename() == "my _best___project.3mf"
    assert upload.get_content_type() == "model/3mf"
    assert upload.get_payload(decode=True) == content

    total = body.length()
    assert len(response.body) == total
    assert progress[-1] == (total, total)
    assert all(t == total for _, t in progress)
    assert [s for s, _ in progress] == sorted(s for s, _ in progress)
    assert len(progress) > 3


def test_an_unreadable_answer_is_a_network_error(server: str, client: HttpClient) -> None:
    response = client.request("GET", f"{server}/garbage")

    with pytest.raises(NetworkError, match="couldn't be read"):
        response.json()


def test_a_truncated_answer_is_a_network_error(server: str, client: HttpClient) -> None:
    with pytest.raises(NetworkError, match="interrupted"):
        client.request("GET", f"{server}/truncated")


def test_refused_connection_is_a_network_error(client: HttpClient) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    with pytest.raises(NetworkError, match="refused"):
        client.request("GET", f"http://127.0.0.1:{port}/")


def test_timeout_is_a_network_error(server: str, client: HttpClient) -> None:
    with pytest.raises(NetworkError, match="timed out"):
        client.request("GET", f"{server}/slow", timeout=0.2)


def test_tls_failure_is_a_network_error(server: str) -> None:
    client = HttpClient(ssl_context=create_ssl_context(), use_proxies=False, timeout=5)

    with pytest.raises(NetworkError, match="network is unavailable"):
        client.request("GET", server.replace("http://", "https://") + "/echo")


def test_ssl_context_requires_tls_1_2() -> None:
    context = create_ssl_context()

    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname


def test_ssl_context_falls_back_to_python_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    from pluraprint_orcaslicer._vendor import truststore

    def unavailable(*_args: object) -> ssl.SSLContext:
        raise OSError("no system trust store")

    monkeypatch.setattr(truststore, "SSLContext", unavailable)

    context = create_ssl_context()

    assert type(context) is ssl.SSLContext
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
