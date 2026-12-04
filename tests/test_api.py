from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from pluraprint_orcaslicer.api import (
    BUNDLE_PATH,
    MATCHING_PATH,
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
)
from pluraprint_orcaslicer.http import HttpError, Response
from tests.conftest import FakeHttp, json_response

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

    status = server.upload(project, declaration, progress=progress)

    assert status == ready_status
    (call,) = http.calls
    assert (call.method, call.url, call.timeout) == ("POST", f"{ORIGIN}{PROJECTS_PATH}", 600)
    assert call.progress is progress
    assert call.multipart is not None
    assert call.multipart.fields == {"declaration": declaration}
    assert call.multipart.file_field == "project"
    assert call.multipart.file_path == project
    assert call.multipart.file_name == "project.3mf"
    assert call.multipart.file_type == "model/3mf"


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
        ("limit_exceeded", "The server's own sentence."),
    ],
)
def test_refusals_have_a_sentence(code: str, sentence: str) -> None:
    assert describe(HttpError(400, code, "The server's own sentence."), "2.6.0") == sentence


def test_an_unsupported_version_without_one_known() -> None:
    error = HttpError(400, "orca_version_unsupported", "No.")

    assert "for this OrcaSlicer." in describe(error)
