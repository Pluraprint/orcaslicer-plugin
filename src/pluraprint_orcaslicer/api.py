"""The Pluraprint server's OrcaSlicer API (``/api/slicing/v1/orca``)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, cast
from urllib.parse import quote, urlencode

from pluraprint_orcaslicer.contracts import (
    Bundle,
    BundleQuery,
    Matching,
    MatchingRequest,
    ProjectDeclaration,
    ProjectStatus,
)
from pluraprint_orcaslicer.http import (
    HttpClient,
    HttpError,
    Multipart,
    ProgressCallback,
    Response,
)

BUNDLE_PATH: Final = "/api/slicing/v1/orca/bundle"
MATCHING_PATH: Final = "/api/slicing/v1/orca/matching"
PROJECTS_PATH: Final = "/api/slicing/v1/orca/projects"
#: Makes a retried upload return the first upload's status instead of making a second job.
IDEMPOTENCY_HEADER: Final = "Idempotency-Key"

#: Error codes after which a fresh token is worth one more try.
_TOKEN_CODES: Final = frozenset({"token_expired", "token_missing", "token_invalid"})

#: How the server renders presets: on Orca's stock profiles, or with every setting written out.
Rendering = Literal["inheriting", "flattened"]


@dataclass(frozen=True, slots=True)
class BundleAnswer:
    """``bundle`` is None when the server's bundle still matches ``etag``."""

    bundle: Bundle | None
    etag: str | None


class ServerClient:
    def __init__(
        self,
        origin: str,
        token: Callable[[bool], str],
        http: HttpClient,
    ) -> None:
        """``token(refresh)`` returns the current bearer token, or a new one when asked."""
        self._origin = origin
        self._token = token
        self._http = http

    def bundle(
        self,
        etag: str | None,
        orca_version: str | None = None,
        rendering: Rendering | None = None,
    ) -> BundleAnswer:
        """The station's presets, rendered for ``orca_version`` when the server can.

        ``rendering="flattened"`` asks for presets that don't rely on Orca's stock profiles,
        for an Orca that Pluraprint Desktop didn't set up.
        """
        headers = {"If-None-Match": etag} if etag else {}
        query: BundleQuery = {}
        if orca_version:
            query["orcaVersion"] = orca_version
        if rendering:
            query["rendering"] = rendering
        path = f"{BUNDLE_PATH}?{urlencode(query)}" if query else BUNDLE_PATH
        response = self._send("GET", path, headers=headers)
        if response.status == 304:
            return BundleAnswer(bundle=None, etag=etag)
        return BundleAnswer(
            bundle=cast("Bundle", response.json()), etag=response.headers.get("etag")
        )

    def matching(self, request: MatchingRequest) -> Matching:
        return cast("Matching", self._send("POST", MATCHING_PATH, json_body=request).json())

    def upload(
        self,
        project: Path,
        declaration: ProjectDeclaration,
        progress: ProgressCallback | None = None,
        *,
        idempotency_key: str,
    ) -> ProjectStatus:
        """Send to Pluraprint: the ``declaration`` field, then the ``project`` file.

        The server verifies the person from the declaration before it reads the project, so
        the order matters. ``idempotency_key`` names one send; its retries reuse it.
        """
        body = Multipart(
            fields={"declaration": declaration},
            file_field="project",
            file_path=project,
            file_name="project.3mf",
            file_type="model/3mf",
        )
        response = self._send(
            "POST",
            PROJECTS_PATH,
            headers={IDEMPOTENCY_HEADER: idempotency_key},
            multipart=body,
            progress=progress,
            timeout=600,
        )
        return cast("ProjectStatus", response.json())

    def project(self, project_id: str) -> ProjectStatus:
        path = f"{PROJECTS_PATH}/{quote(project_id, safe='')}"
        return cast("ProjectStatus", self._send("GET", path).json())

    def _send(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: object = None,
        multipart: Multipart | None = None,
        progress: ProgressCallback | None = None,
        timeout: float | None = None,
    ) -> Response:
        refreshed = False
        while True:
            request_headers = {"Authorization": f"Bearer {self._token(refreshed)}"}
            request_headers.update(headers or {})
            try:
                return self._http.request(
                    method,
                    f"{self._origin}{path}",
                    headers=request_headers,
                    json_body=json_body,
                    multipart=multipart,
                    progress=progress,
                    timeout=timeout,
                )
            except HttpError as error:
                if error.status == 401 and error.code in _TOKEN_CODES and not refreshed:
                    refreshed = True
                    continue
                raise


def describe(error: HttpError, orca_version: str | None = None) -> str:
    """One sentence for the panel about a refused request, by the server's stable code."""
    match error.code:
        case "orca_version_unsupported":
            version = f"OrcaSlicer {orca_version}" if orca_version else "this OrcaSlicer"
            return (
                f"This Pluraprint server can't prepare presets for {version}. "
                "Ask your administrator to update Pluraprint."
            )
        case "print_settings_unavailable":
            return "Pluraprint is still preparing its print settings. Trying again shortly."
        case "station_forbidden":
            return "This kiosk isn't allowed to send from OrcaSlicer. Ask your administrator."
        case "identification_required":
            return "This station sends only for people who identify. Identify, then send again."
        case "invalid_request":
            return "Pluraprint couldn't read the plugin's request. Update Pluraprint Desktop."
        case "project_refused":
            # The server says what to change.
            return error.message
        case "project_too_large":
            return (
                "This project is larger than Pluraprint accepts. "
                "Split it into smaller projects and send each one."
            )
        case "project_not_found":
            return "Pluraprint no longer has this upload. Send the project again."
        case "upload_conflict":
            return "Pluraprint already took a different project for this send. Send it again."
        case "busy":
            return "Pluraprint is busy. Try again in a moment."
        case "slicing_unavailable":
            return (
                "This Pluraprint server doesn't slice projects from OrcaSlicer. "
                "Ask your administrator."
            )
        case "print_host_refused":
            return "Pluraprint takes projects only through Send to Pluraprint in its panel."
        case code if code in _TOKEN_CODES:
            return "Pluraprint didn't accept this kiosk. Restart Pluraprint Desktop."
        case _:
            return error.message
