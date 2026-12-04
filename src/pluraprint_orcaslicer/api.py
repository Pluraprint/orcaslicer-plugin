"""The Pluraprint server's OrcaSlicer API (``/api/slicing/v1/orca``)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, cast
from urllib.parse import quote

from pluraprint_orcaslicer.contracts import (
    Bundle,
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

#: Error codes after which a fresh token is worth one more try.
_TOKEN_CODES: Final = frozenset({"token_expired", "token_invalid"})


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

    def bundle(self, etag: str | None, orca_version: str | None = None) -> BundleAnswer:
        """The station's presets, rendered for ``orca_version`` when the server can."""
        headers = {"If-None-Match": etag} if etag else {}
        query = f"?orcaVersion={quote(orca_version, safe='')}" if orca_version else ""
        response = self._send("GET", BUNDLE_PATH + query, headers=headers)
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
    ) -> ProjectStatus:
        body = Multipart(
            fields={"declaration": declaration},
            file_field="project",
            file_path=project,
            file_name="project.3mf",
            file_type="model/3mf",
        )
        response = self._send("POST", PROJECTS_PATH, multipart=body, progress=progress, timeout=600)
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
