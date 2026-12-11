from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from pluraprint_orcaslicer.channel import STATION_PAGE_PATH, ChannelClient
from pluraprint_orcaslicer.contracts import StationHome, StationJob, StationPage
from pluraprint_orcaslicer.http import HttpError, NetworkError
from pluraprint_orcaslicer.launch import Launch
from pluraprint_orcaslicer.tab import Connection, StationView
from tests.conftest import FakeHttp, json_response

ORIGIN = "https://print.example.edu"
NONCE = "launcher-nonce-0000000000000001"
LINK = f"{ORIGIN}/station/sign-in?ticket=once"


class FakeChannel(ChannelClient):
    def __init__(self, launch: Launch) -> None:
        super().__init__(launch, FakeHttp())
        self.answers: list[StationPage | Exception] = []
        self.targets: list[StationHome | StationJob] = []

    def station_page(self, target: StationHome | StationJob) -> StationPage:
        self.targets.append(target)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class FakeTab:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def post(self, message: dict[str, Any]) -> None:
        self.messages.append(message)

    @property
    def statuses(self) -> list[tuple[str, str | None]]:
        return [(m["status"], m["message"]) for m in self.messages if m["type"] == "status"]

    @property
    def navigations(self) -> list[dict[str, Any]]:
        return [m for m in self.messages if m["type"] == "navigate"]


class Setup:
    def __init__(self, launch: Launch) -> None:
        self.tasks: list[Callable[[], None]] = []
        self.nonces = iter([NONCE, "launcher-nonce-0000000000000002"])
        self.channel = FakeChannel(launch)
        self.handle = FakeTab()
        self.tab = StationView(self.tasks.append, make_nonce=lambda: next(self.nonces))
        self.tab.attach(self.handle)

    def connect(self) -> None:
        self.tab.set_connection(Connection(self.channel, ORIGIN))

    def run(self) -> None:
        while self.tasks:
            self.tasks.pop(0)()

    def page(self, url: str = LINK) -> StationPage:
        return {"url": url, "expiresAt": "2026-12-03T09:01:00Z"}


@pytest.fixture
def setup(launch: Launch) -> Setup:
    return Setup(launch)


def test_the_launcher_is_signed_in_and_sent_to_the_station_pages(setup: Setup) -> None:
    setup.connect()
    html = setup.tab.html()
    setup.channel.answers.append(setup.page())

    setup.tab.on_message({"type": "ready", "nonce": NONCE})
    setup.run()

    assert f'data-nonce="{NONCE}"' in html
    assert setup.channel.targets == [{"kind": "home"}]
    assert setup.handle.navigations == [{"type": "navigate", "nonce": NONCE, "url": LINK}]


def test_a_spent_launcher_cannot_ask_again(setup: Setup) -> None:
    setup.connect()
    setup.tab.html()
    setup.channel.answers.append(setup.page())
    setup.tab.on_message({"type": "ready", "nonce": NONCE})
    setup.run()

    # Whatever page the tab shows now, it can't mint another link with the old nonce.
    setup.tab.on_message({"type": "ready", "nonce": NONCE})
    setup.run()

    assert len(setup.channel.targets) == 1


@pytest.mark.parametrize(
    "message",
    [
        {"type": "ready"},
        {"type": "ready", "nonce": "someone-elses-nonce-000000000"},
        {"type": "ready", "nonce": 7},
        {"type": "navigate", "nonce": NONCE},
        "ready",
        None,
    ],
)
def test_messages_without_the_launcher_nonce_are_ignored(setup: Setup, message: object) -> None:
    setup.connect()
    setup.tab.html()

    setup.tab.on_message(message)
    setup.run()

    assert setup.channel.targets == []


def test_the_launcher_waits_for_desktop(setup: Setup) -> None:
    setup.tab.set_connection(Connection(None, None, "waiting", None))
    setup.tab.html()
    setup.tab.on_message({"type": "ready", "nonce": NONCE})
    setup.run()

    assert setup.channel.targets == []
    assert setup.handle.statuses[-1] == ("waiting", None)

    setup.channel.answers.append(setup.page())
    setup.connect()
    setup.run()

    assert setup.handle.navigations[0]["url"] == LINK


def test_an_unconnected_orca_explains(setup: Setup) -> None:
    setup.tab.set_connection(
        Connection(None, None, "unavailable", "Open OrcaSlicer from Pluraprint.")
    )

    assert setup.handle.statuses == [("unavailable", "Open OrcaSlicer from Pluraprint.")]


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (HttpError(403, "station_pages_off", "This station can't show its pages here."), None),
        (NetworkError("The connection was refused."), "Can't reach Pluraprint Desktop."),
        ("https://elsewhere.example.com/sign-in", "Pluraprint Desktop sent a link to another"),
        ("https://print.example.edu:8443/sign-in", "Pluraprint Desktop sent a link to another"),
        ("http://print.example.edu/sign-in", "Pluraprint Desktop sent a link to another"),
        ("https://user@print.example.edu/sign-in", "Pluraprint Desktop sent a link to another"),
        ("https://[::1/sign-in", "Pluraprint Desktop sent a link to another"),
    ],
)
def test_failures_are_shown_and_can_be_retried(
    setup: Setup, answer: Exception | str, message: str | None
) -> None:
    setup.connect()
    setup.tab.html()
    setup.channel.answers.append(answer if isinstance(answer, Exception) else setup.page(answer))

    setup.tab.on_message({"type": "ready", "nonce": NONCE})
    setup.run()

    assert setup.handle.navigations == []
    status, text = setup.handle.statuses[-1]
    assert status == "failed"
    assert text is not None
    assert text.startswith(message or "This station can't show its pages here.")

    setup.channel.answers.append(setup.page())
    setup.tab.on_message({"type": "retry", "nonce": NONCE})
    setup.run()

    assert setup.handle.navigations[0]["url"] == LINK


def test_an_unreadable_answer_fails(setup: Setup) -> None:
    setup.connect()
    setup.tab.html()
    setup.channel.answers.append({"expiresAt": "2026-12-03T09:01:00Z"})  # pyright: ignore[reportArgumentType]

    setup.tab.on_message({"type": "ready", "nonce": NONCE})
    setup.run()

    assert setup.handle.statuses[-1] == (
        "failed",
        "Pluraprint Desktop sent an answer this plugin can't read.",
    )


def test_a_launcher_reloaded_mid_sign_in_gets_its_own_link(setup: Setup) -> None:
    setup.connect()
    setup.tab.html()
    setup.tab.on_message({"type": "ready", "nonce": NONCE})
    second = setup.tab.html()  # Orca reloaded the plugin's page.
    setup.tab.on_message({"type": "ready", "nonce": "launcher-nonce-0000000000000002"})
    setup.channel.answers += [setup.page(), setup.page(f"{ORIGIN}/second")]
    setup.run()

    assert "launcher-nonce-0000000000000002" in second
    assert setup.handle.navigations == [
        {"type": "navigate", "nonce": "launcher-nonce-0000000000000002", "url": f"{ORIGIN}/second"}
    ]


def test_open_steers_station_pages_and_a_waiting_launcher(setup: Setup) -> None:
    setup.connect()
    setup.tab.html()
    setup.channel.answers.append(setup.page())

    setup.tab.open({"kind": "job", "jobId": 1042})
    setup.run()

    assert {"type": "pluraprint.station.open", "target": {"kind": "job", "jobId": 1042}} in (
        setup.handle.messages
    )
    assert setup.channel.targets == [{"kind": "job", "jobId": 1042}]


def test_open_after_the_launcher_left_only_broadcasts(setup: Setup) -> None:
    setup.connect()
    setup.tab.open({"kind": "job", "jobId": 7})
    setup.run()

    assert setup.channel.targets == []
    assert setup.handle.messages[-1]["type"] == "pluraprint.station.open"


def test_reset_sends_station_pages_home(setup: Setup) -> None:
    setup.connect()
    setup.tab.open({"kind": "job", "jobId": 7})
    setup.tab.reset()
    setup.tab.html()
    setup.channel.answers.append(setup.page())
    setup.tab.on_message({"type": "ready", "nonce": NONCE})
    setup.run()

    assert setup.handle.messages[-2] == {"type": "status", "status": "opening", "message": None}
    assert {"type": "pluraprint.station.reset"} in setup.handle.messages
    assert setup.channel.targets == [{"kind": "home"}]


def test_a_detached_tab_posts_nothing(setup: Setup) -> None:
    setup.tab.detach()
    setup.connect()
    setup.tab.reset()

    assert not setup.tab.attached
    assert setup.handle.messages == []


def test_a_failing_tab_does_not_break_the_caller(setup: Setup) -> None:
    class Closed:
        def post(self, message: dict[str, Any]) -> None:
            raise RuntimeError("the tab is closing")

    setup.tab.attach(Closed())
    setup.tab.reset()


def test_channel_asks_desktop_for_a_station_page(launch: Launch) -> None:
    page: StationPage = {"url": LINK, "expiresAt": "2026-12-03T09:01:00Z"}
    http = FakeHttp(json_response(page))

    assert ChannelClient(launch, http).station_page({"kind": "job", "jobId": 3}) == page

    (call,) = http.calls
    assert (call.method, call.url) == ("POST", f"{launch.channel_url}{STATION_PAGE_PATH}")
    assert call.json_body == {"target": {"kind": "job", "jobId": 3}}
    assert call.headers == {"Authorization": f"Bearer {launch.channel_key}"}


def test_a_job_window_asks_desktop_without_window_when_desktop_predates_it(setup: Setup) -> None:
    setup.connect()
    setup.tab.open({"kind": "job", "jobId": 7, "window": True})
    setup.tab.html()
    setup.channel.answers += [
        HttpError(400, "invalid_request", "Send the station page's target."),
        setup.page(),
    ]

    setup.tab.on_message({"type": "ready", "nonce": NONCE})
    setup.run()

    assert setup.channel.targets == [
        {"kind": "job", "jobId": 7, "window": True},
        {"kind": "job", "jobId": 7},
    ]
    assert setup.handle.navigations[0]["url"] == LINK


def test_done_reaches_only_a_job_window_once(launch: Launch) -> None:
    outcomes: list[str] = []
    window = StationView(lambda task: task(), on_done=outcomes.append)
    window.open({"kind": "job", "jobId": 7, "window": True})
    tab = StationView(lambda task: task())

    done = {"type": "pluraprint.station.done", "jobId": 7, "outcome": "queued"}
    tab.on_message(done)
    window.on_message(done)
    window.on_message(done)

    assert outcomes == ["queued"]
