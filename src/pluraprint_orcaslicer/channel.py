"""The local channel to Pluraprint Desktop.

Desktop serves a small HTTP API on ``127.0.0.1``, authorized by the key in the launch file.
It owns the station's identity and its realtime stream; through the channel it gives the
plugin short-lived server tokens, the person identified at the kiosk, and a sync hint that
changes whenever the station's printers, materials or print settings may have changed.
"""

from __future__ import annotations

from typing import Final, cast

from pluraprint_orcaslicer.contracts import (
    ChannelReport,
    ChannelSession,
    StationHome,
    StationJob,
    StationPage,
)
from pluraprint_orcaslicer.http import HttpClient
from pluraprint_orcaslicer.launch import Launch

SESSION_PATH: Final = "/v1/session"
REPORT_PATH: Final = "/v1/report"
CLEAR_PERSON_PATH: Final = "/v1/person/clear"
REQUEST_PERSON_PATH: Final = "/v1/person/request"
STATION_PAGE_PATH: Final = "/v1/station-page"

#: Desktop holds a session request this long when nothing changes.
LONG_POLL_SECONDS: Final = 25


class ChannelClient:
    def __init__(self, launch: Launch, http: HttpClient | None = None) -> None:
        """A kiosk's channel; a launch without one (``connected`` mode) has none to talk to."""
        if launch.channel_url is None or launch.channel_key is None:
            raise ValueError("this launch file names no channel to Pluraprint Desktop")
        self._url = launch.channel_url
        self._key = launch.channel_key
        # Loopback traffic must never go through a proxy.
        self._http = http or HttpClient(use_proxies=False, timeout=LONG_POLL_SECONDS + 10)

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._key}"}

    def session(self, after: int | None = None) -> ChannelSession:
        """The current session; with ``after``, waits until the revision passes it."""
        query = "" if after is None else f"?after={after}"
        response = self._http.request(
            "GET",
            f"{self._url}{SESSION_PATH}{query}",
            headers=self._headers,
            timeout=LONG_POLL_SECONDS + 10 if after is not None else 10,
        )
        return cast("ChannelSession", response.json())

    def report(self, report: ChannelReport) -> None:
        self._http.request(
            "POST",
            f"{self._url}{REPORT_PATH}",
            headers=self._headers,
            json_body=report,
            timeout=10,
        )

    def clear_person(self) -> None:
        self._http.request(
            "POST",
            f"{self._url}{CLEAR_PERSON_PATH}",
            headers=self._headers,
            json_body={},
            timeout=10,
        )

    def request_person(self) -> None:
        """Ask Desktop to bring its identification forward; the session names the person."""
        self._http.request(
            "POST",
            f"{self._url}{REQUEST_PERSON_PATH}",
            headers=self._headers,
            json_body={},
            timeout=10,
        )

    def station_page(self, target: StationHome | StationJob) -> StationPage:
        """A one-time link that signs the Pluraprint tab in to a station page."""
        response = self._http.request(
            "POST",
            f"{self._url}{STATION_PAGE_PATH}",
            headers=self._headers,
            json_body={"target": target},
            timeout=15,
        )
        return cast("StationPage", response.json())
