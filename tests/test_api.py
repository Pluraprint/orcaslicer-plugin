from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from pluraprint_orcaslicer.api import (
    BUNDLE_PATH,
    CONNECTIONS_PATH,
    IDEMPOTENCY_HEADER,
    JOBS_PATH,
    MATCHING_PATH,
    ME_PATH,
    PROJECTS_PATH,
    BundleAnswer,
    ServerClient,
    describe,
)
from pluraprint_orcaslicer.contracts import (
    Bundle,
    MatchingRequest,
    ProjectDeclaration,
    ProjectStatus,
    SignInStart,
)
from pluraprint_orcaslicer.http import HttpError, Response
from tests.conftest import FakeHttp, json_response, load_fixture

ORIGIN = "https://print.example.edu"


class Tokens:
    """Hands out ``token-1``, ``token-2``… and records whether a refresh was asked for."""

    def __init__(self) -> None:
        self.asked: list[bool] = []
        self._issued = 1

    def __call__(self, refresh: bool) -> str:
        self.asked.append(refresh)
        if refresh:
            self._issued += 1
        return f"token-{self._issued}"


@pytest.fixture
def tokens() -> Tokens:
    return Tokens()


def client(tokens: Tokens, *answers: Response | Exception) -> tuple[ServerClient, FakeHttp]:
    http = FakeHttp(*answers)
    return ServerClient(ORIGIN, tokens, http), http


def test_bundle_fetches_with_bearer_token_and_version(tokens: Tokens, bundle_doc: Bundle) -> None:
    server, http = client(tokens, json_response(bundle_doc, headers={"etag": '"rev-2"'}))

    answer = server.bundle(None, "2.5.3-beta+1")

    assert answer == BundleAnswer(bundle=bundle_doc, etag='"rev-2"')
    (call,) = http.calls
    assert call.method == "GET"
    assert call.url == f"{ORIGIN}{BUNDLE_PATH}?orcaVersion=2.5.3-beta%2B1"
    assert call.headers == {"Authorization": "Bearer token-1"}


def test_bundle_asks_for_flattened_presets(tokens: Tokens, bundle_doc: Bundle) -> None:
    server, http = client(tokens, json_response(bundle_doc))

    server.bundle(None, "2.5.3", "flattened")

    assert http.calls[0].url == f"{ORIGIN}{BUNDLE_PATH}?orcaVersion=2.5.3&rendering=flattened"


def test_bundle_not_modified_keeps_the_etag(tokens: Tokens) -> None:
    server, http = client(tokens, Response(status=304, headers={}, body=b""))

    answer = server.bundle('"rev-1"')

    assert answer == BundleAnswer(bundle=None, etag='"rev-1"')
    assert http.calls[0].url == f"{ORIGIN}{BUNDLE_PATH}"
    assert http.calls[0].headers["If-None-Match"] == '"rev-1"'


def test_matching_posts_the_request(tokens: Tokens) -> None:
    server, http = client(tokens, json_response({"printers": 2, "message": None}))
    request: MatchingRequest = {
        "machine": "machine:BAMBU_LAB_X1C:0.4",
        "process": "quality:5:BAMBU_LAB_X1C:0.4",
        "filaments": [{"slot": 1, "ref": "material:7:color:13:BAMBU_LAB_X1C:0.4", "color": None}],
    }

    matching = server.matching(request)

    assert matching == {"printers": 2, "message": None}
    assert http.calls[0].method == "POST"
    assert http.calls[0].url == f"{ORIGIN}{MATCHING_PATH}"
    assert http.calls[0].json_body == request


def test_upload_sends_the_project_and_declaration(
    tokens: Tokens, tmp_path: Path, ready_status: ProjectStatus
) -> None:
    project = tmp_path / "f00d.3mf"
    project.write_bytes(b"3mf")
    declaration = cast("ProjectDeclaration", {"machine": "machine:BAMBU_LAB_X1C:0.4"})
    server, http = client(tokens, json_response(ready_status))

    def progress(sent: int, total: int) -> None:
        pass

    status = server.upload(project, declaration, progress=progress, idempotency_key="send-1")

    assert status == ready_status
    (call,) = http.calls
    assert (call.method, call.url, call.timeout) == ("POST", f"{ORIGIN}{PROJECTS_PATH}", 600)
    assert call.headers == {"Authorization": "Bearer token-1", IDEMPOTENCY_HEADER: "send-1"}
    assert call.progress is progress
    assert call.multipart is not None
    assert call.multipart.fields == {"declaration": declaration}
    assert call.multipart.file_field == "project"
    assert call.multipart.file_path == project
    assert call.multipart.file_name == "project.3mf"
    assert call.multipart.file_type == "model/3mf"


def test_upload_puts_the_declaration_before_the_project(tokens: Tokens, tmp_path: Path) -> None:
    """The server reads the declaration first and refuses a project that comes before it."""
    project = tmp_path / "f00d.3mf"
    project.write_bytes(b"PK3mf")
    declaration = cast("ProjectDeclaration", {"machine": "machine:BAMBU_LAB_X1C:0.4"})
    server, http = client(tokens, json_response({"id": "p"}))

    server.upload(project, declaration, idempotency_key="send-1")

    multipart = http.calls[0].multipart
    assert multipart is not None
    body = b"".join(multipart.chunks()).decode()
    boundary = f"--{multipart.boundary}"
    parts = body.split(boundary)
    assert parts[0] == ""
    assert parts[-1] == "--\r\n"
    declaration_part, project_part = parts[1:-1]
    assert declaration_part == (
        '\r\nContent-Disposition: form-data; name="declaration"\r\n'
        "Content-Type: application/json\r\n\r\n"
        '{"machine":"machine:BAMBU_LAB_X1C:0.4"}\r\n'
    )
    assert project_part == (
        '\r\nContent-Disposition: form-data; name="project"; filename="project.3mf"\r\n'
        "Content-Type: model/3mf\r\n\r\nPK3mf\r\n"
    )


def test_upload_retries_a_token_with_the_same_idempotency_key(
    tokens: Tokens, tmp_path: Path, ready_status: ProjectStatus
) -> None:
    project = tmp_path / "f00d.3mf"
    project.write_bytes(b"3mf")
    declaration = cast("ProjectDeclaration", {})
    server, http = client(
        tokens, HttpError(401, "token_invalid", "Expired."), json_response(ready_status)
    )

    server.upload(project, declaration, idempotency_key="send-1")

    assert [call.headers[IDEMPOTENCY_HEADER] for call in http.calls] == ["send-1", "send-1"]


def test_project_quotes_the_id(tokens: Tokens, ready_status: ProjectStatus) -> None:
    server, http = client(tokens, json_response(ready_status))

    assert server.project("a/b c") == ready_status
    assert http.calls[0].url == f"{ORIGIN}{PROJECTS_PATH}/a%2Fb%20c"


@pytest.mark.parametrize("code", ["token_expired", "token_missing", "token_invalid"])
def test_expired_token_is_refreshed_once(tokens: Tokens, code: str) -> None:
    server, http = client(
        tokens,
        HttpError(401, code, "Expired."),
        json_response({"printers": 1, "message": None}),
    )

    server.project("p")

    assert tokens.asked == [False, True]
    assert [call.headers["Authorization"] for call in http.calls] == [
        "Bearer token-1",
        "Bearer token-2",
    ]


def test_a_second_expired_token_is_raised(tokens: Tokens) -> None:
    server, http = client(
        tokens,
        HttpError(401, "token_expired", "Expired."),
        HttpError(401, "token_expired", "Again."),
    )

    with pytest.raises(HttpError, match="Again"):
        server.project("p")
    assert len(http.calls) == 2


@pytest.mark.parametrize(
    "error",
    [HttpError(401, "station_revoked", "Revoked."), HttpError(403, "token_expired", "Forbidden.")],
)
def test_other_errors_are_not_retried(tokens: Tokens, error: HttpError) -> None:
    server, http = client(tokens, error)

    with pytest.raises(HttpError):
        server.project("p")
    assert len(http.calls) == 1
    assert tokens.asked == [False]


@pytest.mark.parametrize(
    ("code", "sentence"),
    [
        (
            "orca_version_unsupported",
            "This Pluraprint server can't prepare presets for OrcaSlicer 2.6.0. "
            "Ask your administrator to update Pluraprint.",
        ),
        (
            "print_settings_unavailable",
            "Pluraprint is still preparing its print settings. Trying again shortly.",
        ),
        (
            "station_forbidden",
            "This kiosk isn't allowed to send from OrcaSlicer. Ask your administrator.",
        ),
        (
            "invalid_request",
            "Pluraprint couldn't read the plugin's request. Update Pluraprint Desktop.",
        ),
        ("token_missing", "Pluraprint didn't accept this kiosk. Restart Pluraprint Desktop."),
        ("token_invalid", "Pluraprint didn't accept this kiosk. Restart Pluraprint Desktop."),
        ("project_refused", "The server's own sentence."),
        (
            "project_too_large",
            "This project is larger than Pluraprint accepts. "
            "Split it into smaller projects and send each one.",
        ),
        ("project_not_found", "Pluraprint no longer has this upload. Send the project again."),
        (
            "upload_conflict",
            "Pluraprint already took a different project for this send. Send it again.",
        ),
        ("busy", "Pluraprint is busy. Try again in a moment."),
        (
            "slicing_unavailable",
            "This Pluraprint server doesn't slice projects from OrcaSlicer. "
            "Ask your administrator.",
        ),
        (
            "print_host_refused",
            "Pluraprint takes projects only through Send to Pluraprint in its panel.",
        ),
        ("limit_exceeded", "The server's own sentence."),
    ],
)
def test_refusals_have_a_sentence(code: str, sentence: str) -> None:
    assert describe(HttpError(400, code, "The server's own sentence."), "2.6.0") == sentence


def test_an_unsupported_version_without_one_known() -> None:
    error = HttpError(400, "orca_version_unsupported", "No.")

    assert "for this OrcaSlicer." in describe(error)


# -- User mode ------------------------------------------------------------------------------

PERSON_TOKEN = "ppo_AbCdEfGh12345678_abcdefghijklmnopqrstuvwxyzABCDEFGHIJ01234-_"


def person_client(*answers: Response | Exception) -> tuple[ServerClient, FakeHttp, list[bool]]:
    asked: list[bool] = []

    def token(refresh: bool) -> str:
        asked.append(refresh)
        return PERSON_TOKEN

    http = FakeHttp(*answers)
    return ServerClient(ORIGIN, token, http, refreshable=False), http, asked


def test_starting_a_sign_in_carries_no_token() -> None:
    sign_in = load_fixture("sign-in.json")
    server, http, asked = person_client(json_response(sign_in, status=201))
    request: SignInStart = {
        "challenge": "A" * 43,
        "deviceName": "Ada's Mac",
        "pluginVersion": "0.1.0",
        "orcaVersion": "2.5.3",
    }

    assert server.start_sign_in(request) == sign_in

    (call,) = http.calls
    assert (call.method, call.url) == ("POST", f"{ORIGIN}{CONNECTIONS_PATH}")
    assert "Authorization" not in call.headers
    assert call.json_body == request
    assert asked == []


def test_redeeming_sends_the_verifier_without_a_token() -> None:
    token = load_fixture("connection-token.json")
    server, http, _ = person_client(json_response(token))

    assert server.redeem("5f0c3a52/../x", "v" * 64) == token

    (call,) = http.calls
    assert call.url == f"{ORIGIN}{CONNECTIONS_PATH}/5f0c3a52%2F..%2Fx/token"
    assert call.json_body == {"verifier": "v" * 64}
    assert "Authorization" not in call.headers


def test_person_requests_carry_the_connection_token() -> None:
    me, job = load_fixture("person-session.json"), load_fixture("job.json")
    server, http, _ = person_client(
        json_response(me), json_response(job), json_response(job), Response(204, {}, b"")
    )

    assert server.me() == me
    assert server.job(1042) == job
    assert server.send_job(1042) == job
    server.sign_out()

    assert [(c.method, c.url) for c in http.calls] == [
        ("GET", f"{ORIGIN}{ME_PATH}"),
        ("GET", f"{ORIGIN}{JOBS_PATH}/1042"),
        ("POST", f"{ORIGIN}{JOBS_PATH}/1042/send"),
        ("DELETE", f"{ORIGIN}{CONNECTIONS_PATH}/current"),
    ]
    assert all(c.headers["Authorization"] == f"Bearer {PERSON_TOKEN}" for c in http.calls)


def test_a_refused_person_token_is_not_retried() -> None:
    server, http, asked = person_client(HttpError(401, "token_invalid", "No."))

    with pytest.raises(HttpError):
        server.me()

    assert len(http.calls) == 1
    assert asked == [False]


@pytest.mark.parametrize(
    ("code", "sentence"),
    [
        ("token_invalid", "Your Pluraprint sign-in has ended. Sign in again to send."),
        ("token_expired", "Your Pluraprint sign-in has ended. Sign in again to send."),
        (
            "personal_disabled",
            "Sending from your own OrcaSlicer is turned off on this Pluraprint. "
            "Ask your administrator, or send from a Pluraprint station.",
        ),
        ("person_forbidden", "The server's own sentence."),
        ("identification_required", "Sign in to Pluraprint to send."),
        (
            "invalid_request",
            "Pluraprint couldn't read the plugin's request. Update the Pluraprint plugin.",
        ),
        ("sign_in_denied", "The sign-in was declined. Sign in again if that wasn't you."),
        ("sign_in_expired", "The sign-in wasn't approved in time. Sign in again."),
        ("sign_in_invalid", "That sign-in can't be used any more. Sign in again."),
        ("job_not_found", "Pluraprint has no job of yours with that number."),
        ("job_unavailable", "The server's own sentence."),
        ("job_changed", "The job changed meanwhile. Check it, then try again."),
        ("project_refused", "The server's own sentence."),
        ("busy", "Pluraprint is busy. Try again in a moment."),
    ],
)
def test_user_mode_refusals_have_a_sentence(code: str, sentence: str) -> None:
    error = HttpError(403, code, "The server's own sentence.")

    assert describe(error, "2.5.3", kiosk=False) == sentence


def test_user_mode_never_mentions_a_kiosk() -> None:
    error = HttpError(401, "http_error", "Pluraprint didn't accept this kiosk.")

    assert describe(error, kiosk=False) == "Pluraprint didn't accept your sign-in. Sign in again."
