"""User mode: a person's own OrcaSlicer, signed in to Pluraprint from the panel."""

from __future__ import annotations

import base64
import hashlib
import json
import stat
import sys
from dataclasses import replace
from typing import Any, cast

import pytest

from pluraprint_orcaslicer.account import ADDRESS_FILE, CONNECTION_FILE, AccountStore
from pluraprint_orcaslicer.agent import Handoff
from pluraprint_orcaslicer.api import BundleAnswer
from pluraprint_orcaslicer.app import (
    JOB_POLL_HIDDEN_SECONDS,
    JOB_POLL_SECONDS,
    ME_REFRESH_SECONDS,
)
from pluraprint_orcaslicer.contracts import (
    Bundle,
    ChannelSession,
    ConnectionToken,
    Job,
    PersonSession,
    ProjectStatus,
    SignIn,
)
from pluraprint_orcaslicer.http import HttpError, NetworkError
from pluraprint_orcaslicer.launch import Launch
from tests.conftest import FakeHost, ManualWorker, load_fixture, schema_errors, selection
from tests.test_app import NOW, Harness, make_harness, status

ORIGIN = "https://print.example.edu"
SHOW = "Show Pluraprint"


def sign_in_doc() -> SignIn:
    return cast("SignIn", load_fixture("sign-in.json"))


def token_doc() -> ConnectionToken:
    return cast("ConnectionToken", load_fixture("connection-token.json"))


def me_doc(**can: bool) -> PersonSession:
    me = cast("PersonSession", load_fixture("person-session.json"))
    return cast("PersonSession", {**me, "can": {**me["can"], **can}})


def job_doc(**changes: Any) -> Job:
    return cast("Job", {**load_fixture("job.json"), **changes})


TOKEN = token_doc()["token"]


def advance(worker: ManualWorker, *, upto: float = 1.0, rounds: int = 20) -> None:
    """Run queued work and delayed work due within ``upto`` seconds, leaving the slow timers
    (the sign-in check every few minutes, job reads) for the test to fire."""
    for _ in range(rounds):
        worker.run()
        due = [entry for entry in worker.later if entry[0] <= upto]
        if not due:
            return
        worker.later = [entry for entry in worker.later if entry[0] > upto]
        for _, task in due:
            task()
    raise AssertionError("the worker kept scheduling work")


def fire(worker: ManualWorker, delay: float) -> None:
    """Fire the delayed tasks due after exactly ``delay`` seconds, then run the queue."""
    due = [entry for entry in worker.later if entry[0] == delay]
    assert due, f"nothing was scheduled after {delay} s: {[d for d, _ in worker.later]}"
    worker.later = [entry for entry in worker.later if entry[0] != delay]
    for _, task in due:
        task()
    worker.run()


@pytest.fixture
def user(
    host: FakeHost, launch: Launch, session_doc: ChannelSession, bundle_doc: Bundle
) -> Harness:
    """User mode: no launch file at all, as after installing the plugin by hand."""
    host.storage_dir().mkdir(parents=True)
    host.selection = selection()
    harness = make_harness(host, launch, session_doc, bundle_doc)
    harness.server.bundles.append(BundleAnswer(harness.bundle, '"etag-1"'))
    harness.server.matchings.append({"printers": 3, "message": None})
    return harness


def save_signed_in(host: FakeHost) -> None:
    store = AccountStore(host.storage_dir())
    store.save_address(ORIGIN)
    store.save_connection(ORIGIN, token_doc())


@pytest.fixture
def signed_in(user: Harness) -> Harness:
    """Signed in before OrcaSlicer started, with presets synced and printers matched."""
    save_signed_in(user.host)
    user.server.mes.append(me_doc())
    user.app.start()
    user.message("ready")
    advance(user.worker)
    user.message("refresh")
    advance(user.worker)
    return user


def account(harness: Harness) -> dict[str, Any]:
    return harness.panel.last_state["account"]


def card(harness: Harness) -> dict[str, Any]:
    return harness.panel.last_state["jobCard"]


# -- Choosing the mode ---------------------------------------------------------------------


def test_without_a_launch_file_the_person_enters_an_address(user: Harness) -> None:
    user.app.start()
    user.message("ready")

    state = user.panel.last_state
    assert state["mode"] == "user"
    assert state["account"]["status"] == "address"
    assert state["notice"] is None  # The account section asks for the address.
    assert [b["code"] for b in state["blockers"]] == ["address_needed"]
    assert state["person"] is None
    assert state["send"]["enabled"] is False
    assert user.server.origins == []  # No server until there is an address.
    assert user.channel.asked == []  # Never Desktop's channel.


def test_a_connected_launch_suggests_the_address_and_never_uses_desktop(
    user: Harness, launch_doc: dict[str, Any]
) -> None:
    document = {k: v for k, v in launch_doc.items() if k != "channel"}
    (user.host.storage_dir() / "pluraprint-launch.json").write_text(
        json.dumps({**document, "mode": "connected"}), encoding="utf-8"
    )

    user.app.start()
    user.message("ready")

    state = user.panel.last_state
    assert state["account"]["status"] == "signedOut"
    assert state["account"]["host"] == "print.example.edu"
    assert state["header"]["instance"] == "Example Makerspace"
    assert [b["code"] for b in state["blockers"]] == ["not_signed_in"]
    assert user.server.origins == [ORIGIN]
    assert user.server.refreshable == [False]
    assert user.channel.asked == []


def test_a_managed_launch_is_still_a_kiosk(
    host: FakeHost,
    launch_doc: dict[str, Any],
    launch: Launch,
    session_doc: ChannelSession,
    bundle_doc: Bundle,
) -> None:
    storage = host.storage_dir()
    storage.mkdir(parents=True)
    (storage / "pluraprint-launch.json").write_text(json.dumps(launch_doc), encoding="utf-8")
    save_signed_in(host)  # A person's connection never applies on a kiosk.
    harness = make_harness(host, launch, session_doc, bundle_doc)

    harness.app.start()
    harness.message("ready")

    state = harness.panel.last_state
    assert state["mode"] == "kiosk"
    assert state["account"] is None
    assert harness.server.refreshable == [True]


def test_the_tab_explains_station_pages_are_for_kiosks(user: Harness) -> None:
    from tests.test_app import TabRecorder

    tab = TabRecorder()
    user.app.attach_tab(tab)
    user.app.start()

    assert tab.messages[-1]["status"] == "unavailable"
    assert "only on Pluraprint kiosks" in tab.messages[-1]["message"]


# -- Signing in ----------------------------------------------------------------------------


def test_sign_in_with_the_browser(user: Harness) -> None:
    user.app.start()
    user.message("ready")
    user.server.sign_ins.append(sign_in_doc())

    user.panel.on_message({"type": "signIn", "address": " print.example.edu/jobs "})

    assert account(user)["status"] == "starting"
    user.worker.run()

    (request,) = user.server.sign_in_requests
    assert schema_errors("SignInStart", request) == []
    assert request["orcaVersion"] == "2.5.3"
    assert user.server.origins == [ORIGIN]
    assert AccountStore(user.host.storage_dir()).load_address() == ORIGIN
    assert user.host.opened_links == ["https://print.example.edu/orca/approve?code=KDPT-7WQM"]
    assert account(user)["status"] == "approving"
    assert account(user)["code"] == "KDPT-7WQM"
    assert [b["code"] for b in user.panel.last_state["blockers"]] == ["signing_in"]

    # Not approved yet: ask again after pollSeconds, or the Retry-After when longer.
    user.server.tokens.append(HttpError(409, "sign_in_pending", "Not yet.", retry_after=8))
    fire(user.worker, 5.0)
    assert account(user)["status"] == "approving"

    user.server.tokens.append(token_doc())
    user.server.mes.append(me_doc())
    fire(user.worker, 8.0)

    # The verifier redeemed is the one whose hash was sent, and it was the same both times.
    (first, verifier), second = user.server.redeemed
    assert second == (first, verifier)
    assert first == sign_in_doc()["id"]
    digest = hashlib.sha256(verifier.encode()).digest()
    assert request["challenge"] == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()

    assert account(user)["status"] == "signedIn"
    assert account(user)["person"] == {
        "name": "Ada Lovelace",
        "email": "ada@example.edu",
        "initial": "A",
    }
    assert ("info", "Signed in to Pluraprint as Ada Lovelace.") in user.host.notifications
    assert user.server.me_tokens == [TOKEN]
    path = user.host.storage_dir() / CONNECTION_FILE
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    advance(user.worker)
    assert user.server.renderings == ["flattened"]
    user.message("refresh")
    advance(user.worker)
    assert user.panel.last_state["send"]["enabled"] is True


def test_the_token_never_reaches_the_panel(signed_in: Harness) -> None:
    assert TOKEN not in json.dumps(signed_in.panel.messages)
    assert TOKEN not in repr(signed_in.app.state)


def test_an_unusable_address_is_explained(user: Harness) -> None:
    user.app.start()
    user.message("ready")

    user.panel.on_message({"type": "signIn", "address": "http://print.example.edu"})

    assert account(user)["message"] == {
        "tone": "critical",
        "text": "Pluraprint's address must start with https://.",
    }
    assert user.worker.tasks == []


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (
            HttpError(403, "sign_in_denied", "Denied."),
            "The sign-in was declined. Sign in again if that wasn't you.",
        ),
        (
            HttpError(410, "sign_in_expired", "Expired."),
            "The sign-in wasn't approved in time. Sign in again.",
        ),
        (
            HttpError(403, "personal_disabled", "Off."),
            "Sending from your own OrcaSlicer is turned off on this Pluraprint. "
            "Ask your administrator, or send from a Pluraprint station.",
        ),
    ],
)
def test_a_refused_sign_in_ends(user: Harness, error: HttpError, message: str) -> None:
    user.app.start()
    user.server.sign_ins.append(sign_in_doc())
    user.panel.on_message({"type": "signIn", "address": ORIGIN})
    user.worker.run()

    user.server.tokens.append(error)
    fire(user.worker, 5.0)

    assert account(user)["status"] == "signedOut"
    assert account(user)["message"] == {"tone": "critical", "text": message}
    assert user.worker.later == []
    assert not (user.host.storage_dir() / CONNECTION_FILE).exists()


def test_a_sign_in_nobody_approves_expires(user: Harness) -> None:
    user.app.start()
    user.server.sign_ins.append(sign_in_doc())
    user.panel.on_message({"type": "signIn", "address": ORIGIN})
    user.worker.run()

    user.clock.now = NOW + 11 * 60
    fire(user.worker, 5.0)

    assert user.server.redeemed == []
    assert account(user)["message"]["text"] == "The sign-in wasn't approved in time. Sign in again."


def test_cancel_stops_asking(user: Harness) -> None:
    user.app.start()
    user.server.sign_ins.append(sign_in_doc())
    user.panel.on_message({"type": "signIn", "address": ORIGIN})
    user.worker.run()

    user.message("cancelSignIn")
    fire(user.worker, 5.0)

    assert user.server.redeemed == []
    assert account(user)["status"] == "signedOut"
    assert account(user)["message"] is None


def test_the_approval_page_can_be_opened_again(user: Harness) -> None:
    user.app.start()
    user.server.sign_ins.append(sign_in_doc())
    user.panel.on_message({"type": "signIn", "address": ORIGIN})
    user.worker.run()

    user.message("openApproval")
    user.worker.run()

    assert len(user.host.opened_links) == 2


def test_an_odd_approval_link_is_not_opened(user: Harness) -> None:
    user.app.start()
    user.server.sign_ins.append(
        cast("SignIn", {**sign_in_doc(), "approveUrl": "http://elsewhere.example.com/x"})
    )
    user.panel.on_message({"type": "signIn", "address": ORIGIN})
    user.worker.run()

    assert user.host.opened_links == []
    assert account(user)["status"] == "signedOut"
    assert "won't open" in account(user)["message"]["text"]


def test_an_unreachable_server_is_explained(user: Harness) -> None:
    user.app.start()
    user.server.sign_ins.append(NetworkError("The connection was refused."))
    user.panel.on_message({"type": "signIn", "address": ORIGIN})
    user.worker.run()

    assert account(user)["message"]["text"] == (
        "Couldn't reach print.example.edu. The connection was refused."
    )


def test_another_address_forgets_the_old_servers_presets(signed_in: Harness) -> None:
    signed_in.message("signOut")
    signed_in.worker.run()
    assert signed_in.app.state.manifest is not None
    signed_in.server.sign_ins.append(sign_in_doc())

    signed_in.panel.on_message({"type": "signIn", "address": "other.example.edu"})
    signed_in.worker.run()

    assert signed_in.app.state.manifest is None
    assert signed_in.server.origins[-1] == "https://other.example.edu"
    saved = json.loads((signed_in.host.storage_dir() / ADDRESS_FILE).read_text())
    assert saved == {"origin": "https://other.example.edu"}


# -- Signed in -----------------------------------------------------------------------------


def test_a_saved_sign_in_is_used_and_checked(signed_in: Harness) -> None:
    state = signed_in.panel.last_state
    assert state["account"]["status"] == "signedIn"
    assert state["blockers"] == []
    assert state["job"]["printer"]["detail"] == "3 printers"
    assert signed_in.server.me_tokens == [TOKEN]
    assert ME_REFRESH_SECONDS in [delay for delay, _ in signed_in.worker.later]


def test_an_ended_saved_sign_in_is_dropped(user: Harness) -> None:
    save_signed_in(user.host)
    user.clock.now = NOW + 365 * 24 * 3600

    user.app.start()
    user.message("ready")

    assert account(user)["status"] == "signedOut"
    assert account(user)["message"]["text"] == (
        "Your Pluraprint sign-in has ended. Sign in again to send."
    )
    assert not (user.host.storage_dir() / CONNECTION_FILE).exists()


def test_a_person_who_may_not_send_is_told(signed_in: Harness) -> None:
    signed_in.server.mes.append(me_doc(send=False))
    fire(signed_in.worker, ME_REFRESH_SECONDS)

    state = signed_in.panel.last_state
    assert [b["code"] for b in state["blockers"]] == ["send_not_allowed"]
    assert state["notice"]["tone"] == "critical"


def test_a_revoked_connection_signs_out_here(signed_in: Harness) -> None:
    signed_in.server.mes.append(HttpError(401, "token_invalid", "Revoked."))
    fire(signed_in.worker, ME_REFRESH_SECONDS)

    message = "Your Pluraprint sign-in has ended. Sign in again to send."
    assert account(signed_in)["status"] == "signedOut"
    assert account(signed_in)["message"] == {"tone": "critical", "text": message}
    assert signed_in.panel.last_state["summary"] == {"tone": "critical", "text": message}
    assert ("warning", message) in signed_in.host.notifications
    assert signed_in.host.links[message][0] == SHOW
    assert not (signed_in.host.storage_dir() / CONNECTION_FILE).exists()


def test_the_setting_turned_off_signs_out_here(signed_in: Harness) -> None:
    signed_in.server.mes.append(HttpError(403, "personal_disabled", "Off."))
    fire(signed_in.worker, ME_REFRESH_SECONDS)

    assert account(signed_in)["status"] == "signedOut"
    assert "turned off" in account(signed_in)["message"]["text"]


def test_sign_out_ends_the_connection_on_the_server_first(signed_in: Harness) -> None:
    signed_in.message("signOut")
    signed_in.worker.run()

    assert signed_in.server.sign_outs == [TOKEN]
    assert not (signed_in.host.storage_dir() / CONNECTION_FILE).exists()
    assert account(signed_in)["status"] == "signedOut"
    assert account(signed_in)["message"] is None
    assert AccountStore(signed_in.host.storage_dir()).load_address() == ORIGIN


def test_sign_out_works_offline(signed_in: Harness) -> None:
    signed_in.server.sign_out_error = NetworkError("The network is unavailable.")

    signed_in.message("signOut")
    signed_in.worker.run()

    assert account(signed_in)["status"] == "signedOut"
    assert not (signed_in.host.storage_dir() / CONNECTION_FILE).exists()


# -- Sending -------------------------------------------------------------------------------


def send(harness: Harness, answer: ProjectStatus | Exception, *, me: Any = None) -> None:
    harness.server.mes.append(me or me_doc())
    harness.server.uploads.append(answer)
    harness.message("send")
    harness.worker.run()


def test_send_declares_no_person_and_follows_the_job(
    signed_in: Harness, ready_status: ProjectStatus
) -> None:
    signed_in.server.jobs.append(job_doc())

    send(signed_in, ready_status)

    ((_, declaration),) = signed_in.server.uploaded
    assert schema_errors("ProjectDeclaration", declaration) == []
    assert "person" not in declaration
    assert declaration["editedFromJobId"] is None
    assert signed_in.server.me_tokens[-1] == TOKEN  # Checked right before the send.
    assert signed_in.server.job_requests == [1042]
    assert signed_in.host.windows == []  # No job window, tab or station page.
    assert ("info", "Sent to Pluraprint as job #1042. Ready to send to print") in (
        signed_in.host.notifications
    )
    view = card(signed_in)
    assert view["number"] == "#1042"
    assert view["title"] == "Benchy"
    assert view["headline"] == "Ready to send to print"
    assert view["facts"] == [
        {"label": "Printer", "value": "Bambu Lab X1C"},
        {"label": "Print time", "value": "1 h 30 min"},
        {"label": "Material", "value": "23 g"},
        {"label": "Cost", "value": "1.17 USD"},
    ]
    assert view["materials"][1] == {"slot": 2, "name": "PETG Any color", "color": None}
    assert [s["stateLabel"] for s in view["steps"]] == ["Done", "Skipped", "Now"]
    assert view["action"] == {
        "kind": "send",
        "label": "Send to print",
        "enabled": True,
        "busy": False,
    }
    assert signed_in.panel.last_state["send"]["result"] is None  # The card replaces it.
    # Hidden panel: read the job again slowly.
    assert JOB_POLL_HIDDEN_SECONDS in [delay for delay, _ in signed_in.worker.later]


def test_the_job_is_read_often_while_the_panel_is_shown(
    signed_in: Harness, ready_status: ProjectStatus
) -> None:
    signed_in.app.open_panel()
    signed_in.server.jobs.append(job_doc(next="wait", status="awaiting_approval"))

    send(signed_in, ready_status)

    assert JOB_POLL_SECONDS in [delay for delay, _ in signed_in.worker.later]


def test_send_to_print_from_the_card(signed_in: Harness, ready_status: ProjectStatus) -> None:
    signed_in.server.jobs.append(job_doc())
    send(signed_in, ready_status)
    queued = job_doc(
        status="queued", next="done", headline="In the queue", message="It prints soon."
    )
    signed_in.server.sends.append(queued)

    signed_in.message("sendToPrint")
    signed_in.worker.run()

    assert signed_in.server.sent_jobs == [1042]
    assert card(signed_in)["headline"] == "In the queue"
    assert card(signed_in)["action"] is None
    assert card(signed_in)["tone"] == "ok"
    assert ("info", "Job #1042: In the queue") in signed_in.host.notifications


def test_a_job_that_cant_be_sent_says_why(signed_in: Harness, ready_status: ProjectStatus) -> None:
    signed_in.server.jobs.append(job_doc())
    send(signed_in, ready_status)
    signed_in.server.sends.append(
        HttpError(409, "job_unavailable", "The printer for this job is offline.")
    )

    signed_in.message("sendToPrint")
    signed_in.worker.run()

    assert card(signed_in)["error"] == "The printer for this job is offline."
    assert card(signed_in)["action"]["enabled"] is True


def test_a_changed_job_is_read_again(signed_in: Harness, ready_status: ProjectStatus) -> None:
    signed_in.server.jobs.append(job_doc())
    send(signed_in, ready_status)
    signed_in.server.sends.append(HttpError(409, "job_changed", "Changed."))
    signed_in.server.jobs.append(job_doc(next="open", headline="Needs your decision"))

    signed_in.message("sendToPrint")
    signed_in.worker.run()

    assert card(signed_in)["headline"] == "Needs your decision"
    assert card(signed_in)["action"]["kind"] == "open"
    assert card(signed_in)["error"] == "The job changed meanwhile. Check it, then try again."


@pytest.mark.parametrize(
    ("changes", "action"),
    [
        ({"next": "open"}, {"kind": "open", "label": "Open in Pluraprint"}),
        ({"next": "station"}, {"kind": "station", "label": "Finish at a Pluraprint station"}),
        ({"next": "wait"}, None),
        ({"next": "done"}, None),
    ],
)
def test_the_card_offers_what_comes_next(
    signed_in: Harness,
    ready_status: ProjectStatus,
    changes: dict[str, Any],
    action: dict[str, Any] | None,
) -> None:
    signed_in.server.jobs.append(job_doc(**changes))

    send(signed_in, ready_status)

    shown = card(signed_in)["action"]
    if action is None:
        assert shown is None
    else:
        assert {k: shown[k] for k in action} == action


def test_a_role_that_sends_only_at_a_station_cant_send_to_print(
    signed_in: Harness, ready_status: ProjectStatus
) -> None:
    signed_in.server.jobs.append(job_doc())

    send(signed_in, ready_status, me=me_doc(sendToPrint=False))

    assert card(signed_in)["action"]["enabled"] is False


def test_open_in_pluraprint(signed_in: Harness, ready_status: ProjectStatus) -> None:
    signed_in.server.jobs.append(job_doc(next="open"))
    send(signed_in, ready_status)

    signed_in.message("openJob")
    signed_in.worker.run()

    assert signed_in.host.opened_links == ["https://print.example.edu/jobs/1042/prepare"]


def test_a_foreign_job_link_is_not_opened(signed_in: Harness, ready_status: ProjectStatus) -> None:
    signed_in.server.jobs.append(job_doc(next="open", url="https://evil.example.com/jobs/1"))
    send(signed_in, ready_status)

    signed_in.message("openJob")
    signed_in.worker.run()

    assert signed_in.host.opened_links == []


def test_following_notifies_meaningful_changes_until_done(
    signed_in: Harness, ready_status: ProjectStatus
) -> None:
    signed_in.server.jobs.append(job_doc(next="wait", status="awaiting_approval"))
    send(signed_in, ready_status)
    count = len(signed_in.host.notifications)

    # Nothing changed: no notification.
    signed_in.server.jobs.append(job_doc(next="wait", status="awaiting_approval"))
    fire(signed_in.worker, JOB_POLL_HIDDEN_SECONDS)
    assert len(signed_in.host.notifications) == count

    signed_in.server.jobs.append(
        job_doc(next="done", status="rejected", headline="Staff turned it down")
    )
    fire(signed_in.worker, JOB_POLL_HIDDEN_SECONDS)

    assert signed_in.host.notifications[-1] == ("warning", "Job #1042: Staff turned it down")
    assert card(signed_in)["tone"] == "critical"
    assert JOB_POLL_HIDDEN_SECONDS not in [delay for delay, _ in signed_in.worker.later]


def test_done_stops_following(signed_in: Harness, ready_status: ProjectStatus) -> None:
    signed_in.server.jobs.append(job_doc(next="wait"))
    send(signed_in, ready_status)

    signed_in.message("dismiss")
    fire(signed_in.worker, JOB_POLL_HIDDEN_SECONDS)

    assert signed_in.server.job_requests == [1042]  # The pending read did nothing.
    assert signed_in.panel.last_state["jobCard"] is None


def test_a_job_read_survives_a_network_error(
    signed_in: Harness, ready_status: ProjectStatus
) -> None:
    signed_in.server.jobs.extend([NetworkError("offline"), job_doc()])
    send(signed_in, ready_status)
    assert signed_in.panel.last_state["jobCard"] is None

    fire(signed_in.worker, JOB_POLL_HIDDEN_SECONDS)

    assert card(signed_in)["number"] == "#1042"


def test_a_send_refused_for_a_disabled_setting_signs_out(signed_in: Harness) -> None:
    send(signed_in, HttpError(403, "personal_disabled", "Off."))

    assert signed_in.app.state.send.phase == "failed"
    assert "turned off" in (signed_in.app.state.send.message or "")
    assert account(signed_in)["status"] == "signedOut"


def test_a_send_is_refused_when_the_role_changed(signed_in: Harness) -> None:
    send(signed_in, status("received"), me=me_doc(send=False))

    assert signed_in.server.uploaded == []
    assert signed_in.app.state.send.message == (
        "Your Pluraprint account can't send from OrcaSlicer. Ask your administrator."
    )
    assert signed_in.outbox == []


def test_material_limits_still_apply(signed_in: Harness) -> None:
    signed_in.host.selection = selection(printer_settings_id="My own printer")
    signed_in.message("refresh")

    codes = [b["code"] for b in signed_in.panel.last_state["blockers"]]
    assert "printer_not_pluraprint" in codes
    assert signed_in.panel.last_state["send"]["enabled"] is False


def test_orca_print_signed_out_says_sign_in(user: Harness) -> None:
    user.app.start()
    user.message("ready")
    handoff = Handoff()

    user.app.hand_off(handoff, lambda task: task())
    user.worker.run()

    reason = "Enter your Pluraprint address to sign in."
    assert handoff.state.phase == "failed"
    assert handoff.state.message == reason
    assert user.host.notifications == [("error", reason)]
    assert user.host.links[reason][0] == SHOW


def test_orca_print_sends_as_the_signed_in_person(
    signed_in: Harness, ready_status: ProjectStatus
) -> None:
    signed_in.server.mes.append(me_doc())
    signed_in.server.uploads.append(ready_status)
    signed_in.server.jobs.append(job_doc())
    handoff = Handoff()

    signed_in.app.hand_off(handoff, lambda task: task())
    signed_in.worker.run()

    assert handoff.state.phase == "sent"
    assert "person" not in signed_in.server.uploaded[0][1]
    assert card(signed_in)["number"] == "#1042"


def test_matching_waits_for_a_sign_in(user: Harness) -> None:
    save_signed_in(user.host)
    user.server.mes.append(me_doc())
    user.app.start()
    user.message("ready")
    advance(user.worker)
    user.message("refresh")
    advance(user.worker)
    requests = len(user.server.matching_requests)
    user.message("signOut")
    user.worker.run()

    user.host.selection = replace(user.host.selection, project_dirty=True)
    user.host.selection = selection(layer_height="0.24")
    user.message("refresh")
    advance(user.worker)

    assert len(user.server.matching_requests) == requests
