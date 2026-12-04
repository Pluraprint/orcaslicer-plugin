from __future__ import annotations

from pluraprint_orcaslicer.channel import (
    CLEAR_PERSON_PATH,
    LONG_POLL_SECONDS,
    REPORT_PATH,
    SESSION_PATH,
    ChannelClient,
)
from pluraprint_orcaslicer.contracts import ChannelReport, ChannelSession
from pluraprint_orcaslicer.http import Response
from pluraprint_orcaslicer.launch import Launch
from tests.conftest import FakeHttp, json_response

CHANNEL = "http://127.0.0.1:47615"


def test_session_uses_the_channel_key(launch: Launch, session_doc: ChannelSession) -> None:
    http = FakeHttp(json_response(session_doc))

    assert ChannelClient(launch, http).session() == session_doc

    (call,) = http.calls
    assert (call.method, call.url, call.timeout) == ("GET", f"{CHANNEL}{SESSION_PATH}", 10)
    assert call.headers == {"Authorization": f"Bearer {launch.channel_key}"}


def test_session_after_a_revision_long_polls(launch: Launch, session_doc: ChannelSession) -> None:
    http = FakeHttp(json_response(session_doc))

    ChannelClient(launch, http).session(after=4)

    assert http.calls[0].url == f"{CHANNEL}{SESSION_PATH}?after=4"
    assert http.calls[0].timeout is not None
    assert http.calls[0].timeout > LONG_POLL_SECONDS


def test_report_and_clear_person_post_json(launch: Launch) -> None:
    empty = Response(status=204, headers={}, body=b"")
    http = FakeHttp(empty, empty)
    channel = ChannelClient(launch, http)
    report: ChannelReport = {
        "plugin": {"version": "0.1.0"},
        "orca": {"version": "2.5.3", "qualified": True},
        "bundleRevision": None,
        "project": {"dirty": False, "hasObjects": False},
        "problems": [],
    }

    channel.report(report)
    channel.clear_person()

    assert [(c.method, c.url, c.json_body) for c in http.calls] == [
        ("POST", f"{CHANNEL}{REPORT_PATH}", report),
        ("POST", f"{CHANNEL}{CLEAR_PERSON_PATH}", {}),
    ]
    assert all(c.headers["Authorization"] == f"Bearer {launch.channel_key}" for c in http.calls)
