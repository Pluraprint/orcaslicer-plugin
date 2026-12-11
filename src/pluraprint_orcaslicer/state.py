"""The plugin's state, whether it can send, and what the panel shows.

``State`` is immutable; the app replaces it as a whole. ``blockers`` decides whether
**Send to Pluraprint** is enabled and why not, and ``view`` turns a state into the plain
data the panel page renders. Both are pure, so the panel's behavior is tested here and the
page stays a thin renderer.

The plugin runs in one of two modes. A kiosk (Pluraprint Desktop's ``managed`` launch file) has
a station, Desktop's session and identification. User mode, everywhere else, has ``account``:
the person signs in to Pluraprint from the panel, and the job they sent is followed in it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

from pluraprint_orcaslicer.__about__ import __version__
from pluraprint_orcaslicer.check import Problem, check
from pluraprint_orcaslicer.constants import BUNDLE_NAME_PREFIX, QUALIFIED_ORCA_VERSIONS
from pluraprint_orcaslicer.contracts import (
    ChannelSession,
    Job,
    Matching,
    PersonCan,
    PersonIdentity,
    ProjectResult,
)
from pluraprint_orcaslicer.declaration import refusals
from pluraprint_orcaslicer.launch import Launch
from pluraprint_orcaslicer.manifest import Manifest
from pluraprint_orcaslicer.selection import EMPTY_SELECTION, Selection

Tone = Literal["ok", "warning", "critical", "neutral", "info"]
SendPhase = Literal["idle", "identifying", "exporting", "uploading", "slicing", "ready", "failed"]
SyncStatus = Literal["waiting", "syncing", "synced", "failed"]


@dataclass(frozen=True, slots=True)
class SendState:
    phase: SendPhase = "idle"
    #: Upload progress from 0 to 1, while uploading.
    progress: float | None = None
    message: str | None = None
    result: ProjectResult | None = None

    @property
    def busy(self) -> bool:
        return self.phase in ("identifying", "exporting", "uploading", "slicing")


@dataclass(frozen=True, slots=True)
class SyncState:
    status: SyncStatus = "waiting"
    message: str | None = None
    #: ``time.time()`` of the last successful check with the server.
    checked_at: float | None = None


@dataclass(frozen=True, slots=True)
class SignInState:
    """A sign-in waiting for the person to approve it in their browser."""

    user_code: str
    approve_url: str


@dataclass(frozen=True, slots=True)
class JobState:
    """The job a send made, as the server last described it."""

    job: Job
    #: Whether **Send to print** is on its way.
    sending: bool = False
    #: Why **Send to print** didn't go ahead.
    message: str | None = None


@dataclass(frozen=True, slots=True)
class AccountState:
    """User mode: who is signed in, to which Pluraprint. Never holds the token."""

    #: The Pluraprint address, ``https://host``; None until the person enters one.
    origin: str | None = None
    instance_name: str | None = None
    person: PersonIdentity | None = None
    #: What the person may do, from ``GET me``; None until it answers.
    can: PersonCan | None = None
    app_url: str | None = None
    #: A sign-in is being started.
    starting: bool = False
    sign_in: SignInState | None = None
    #: Why the person is signed out, or the last sign-in failed.
    message: str | None = None
    job: JobState | None = None

    @property
    def signed_in(self) -> bool:
        return self.person is not None


@dataclass(frozen=True, slots=True)
class State:
    launch: Launch | None = None
    launch_error: str | None = None
    orca_version: str | None = None
    #: The last session from Desktop, and whether the channel answers now.
    session: ChannelSession | None = None
    channel_error: str | None = None
    manifest: Manifest | None = None
    sync: SyncState = field(default_factory=SyncState)
    selection: Selection = EMPTY_SELECTION
    matching: Matching | None = None
    send: SendState = field(default_factory=SendState)
    #: Whether the Pluraprint tab is loaded, where a sent job is finished.
    station_tab: bool = False
    #: Whether the sent job's window is open, which is where it is finished then.
    job_window: bool = False
    #: The station sends only for people who identify: the server said so
    #: (``identification_required``). Otherwise nobody need identify to send, and the job is
    #: prepared at the station.
    identify_to_send: bool = False
    #: User mode's sign-in; None on a kiosk.
    account: AccountState | None = None

    @property
    def user_mode(self) -> bool:
        return self.account is not None

    @property
    def connected(self) -> bool:
        return self.session is not None and self.channel_error is None

    @property
    def qualified(self) -> bool:
        return self.orca_version is None or self.orca_version in QUALIFIED_ORCA_VERSIONS

    def problems(self) -> list[Problem]:
        if self.manifest is None:
            return []
        return check(self.selection.read, self.manifest)


@dataclass(frozen=True, slots=True)
class Blocker:
    code: str
    message: str


def blockers(state: State) -> list[Blocker]:
    """Why **Send to Pluraprint** is disabled, most important first; empty when it is enabled."""
    if state.account is not None:
        return _user_blockers(state, state.account)
    if state.launch is None:
        return [Blocker("not_connected", state.launch_error or "Open OrcaSlicer from Pluraprint.")]
    unqualified = _unqualified(state)
    if unqualified is not None:
        return [unqualified]
    if state.session is None:
        return [Blocker("waiting_for_desktop", "Waiting for Pluraprint Desktop…")]
    if state.manifest is None:
        return [_no_presets(state)]

    found: list[Blocker] = []
    if state.channel_error is not None:
        found.append(Blocker("desktop_unreachable", state.channel_error))
    return _selection_blockers(state, found)


#: Blockers User mode's account section explains, so the panel doesn't repeat them.
ACCOUNT_BLOCKERS = frozenset({"address_needed", "not_signed_in", "signing_in"})


def _user_blockers(state: State, account: AccountState) -> list[Blocker]:
    unqualified = _unqualified(state)
    if unqualified is not None:
        return [unqualified]
    if account.origin is None:
        return [Blocker("address_needed", "Enter your Pluraprint address to sign in.")]
    if account.starting or account.sign_in is not None:
        return [Blocker("signing_in", "Approve the sign-in in your browser to send.")]
    if not account.signed_in:
        return [Blocker("not_signed_in", "Sign in to Pluraprint to send.")]
    if account.can is not None and not account.can["send"]:
        return [
            Blocker(
                "send_not_allowed",
                "Your Pluraprint account can't send from OrcaSlicer. Ask your administrator.",
            )
        ]
    if state.manifest is None:
        return [_no_presets(state)]
    return _selection_blockers(state, [])


def _unqualified(state: State) -> Blocker | None:
    if state.qualified:
        return None
    supported = ", ".join(sorted(QUALIFIED_ORCA_VERSIONS))
    return Blocker(
        "orca_unsupported",
        f"This plugin hasn't been qualified on OrcaSlicer {state.orca_version}. "
        f"Use OrcaSlicer {supported}.",
    )


def _no_presets(state: State) -> Blocker:
    message = state.sync.message if state.sync.status == "failed" else None
    return Blocker("no_presets", message or "Loading your printers and materials…")


def _selection_blockers(state: State, found: list[Blocker]) -> list[Blocker]:
    """What in the project or selection stops a send, once presets are loaded."""
    assert state.manifest is not None
    if not state.selection.has_objects:
        found.append(Blocker("empty_plate", "Add a model to the plate."))
    found.extend(Blocker(problem.code, problem.message) for problem in state.problems())
    if (
        not any(blocker.code.endswith(("pluraprint", "unavailable")) for blocker in found)
        and state.matching is not None
        and state.matching["printers"] == 0
    ):
        found.append(Blocker("no_printer", state.matching["message"] or _no_printer(state)))
    found.extend(
        Blocker(refusal.code, refusal.message)
        for refusal in refusals(state.selection, state.manifest)
    )
    if state.send.busy:
        found.append(Blocker("sending", "Sending…"))
    return found


def _no_printer(state: State) -> str:
    if state.user_mode:
        return "No Pluraprint printer can take this job now."
    return "No printer at this site can take this job now."


def display_name(name: str | None) -> str | None:
    if name is None:
        return None
    return name.removeprefix(BUNDLE_NAME_PREFIX)


def view(state: State) -> dict[str, Any]:
    """The panel's view model: plain data, every string ready to show."""
    found = blockers(state)
    notice = _notice(state, found)
    return {
        "type": "state",
        "version": __version__,
        "mode": "user" if state.user_mode else "kiosk",
        "header": _header(state),
        "notice": notice,
        "summary": _summary(state, found, notice),
        "person": _person(state),
        "account": _account(state.account) if state.account is not None else None,
        "job": _job(state) if _shows_job(state) else None,
        "blockers": [{"code": b.code, "message": b.message} for b in found],
        "send": _send(state, found),
        "jobCard": _job_card(state.account) if state.account is not None else None,
        "sync": _sync(state),
        "editing": _editing(state),
    }


def _shows_job(state: State) -> bool:
    if state.manifest is None:
        return False
    if state.account is not None:
        return state.account.signed_in
    return state.session is not None


def _header(state: State) -> dict[str, Any]:
    account = state.account
    if account is not None:
        return {
            "instance": account.instance_name or _host(account.origin),
            "station": None,
            "site": None,
        }
    session = state.session
    station = session["station"] if session else None
    site = station["site"] if station else None
    return {
        "instance": state.launch.instance_name if state.launch else None,
        "station": station["name"] if station else None,
        "site": site["name"] if site else None,
    }


def _notice(state: State, found: list[Blocker]) -> dict[str, Any] | None:
    """A banner for states that stop everything, so the rest of the panel can stay quiet."""
    if not found:
        return None
    first = found[0]
    if first.code in ("not_connected", "orca_unsupported", "send_not_allowed"):
        return {"tone": "critical", "text": first.message}
    if first.code in ("waiting_for_desktop", "desktop_unreachable"):
        return {"tone": "warning", "text": first.message}
    if first.code == "no_presets":
        return {
            "tone": "critical" if state.sync.status == "failed" else "info",
            "text": first.message,
        }
    return None


def _summary(
    state: State, found: list[Blocker], notice: dict[str, Any] | None
) -> dict[str, Any] | None:
    """The one line the compact bar has room for: what matters most right now."""
    send = state.send
    if state.account is not None and state.account.job is not None:
        return None  # The job card's line takes its place.
    if send.phase == "ready" and send.result is not None:
        return None  # The result line takes its place.
    if send.phase == "failed" and send.message:
        return {"tone": "critical", "text": send.message}
    if send.busy:
        return {"tone": "info", "text": send.message or _busy_text(send)}
    if state.account is not None and state.account.message and not state.account.signed_in:
        return {"tone": "critical", "text": state.account.message}
    waiting = [blocker for blocker in found if blocker.code != "sending"]
    if waiting:
        tone = notice["tone"] if notice is not None else "warning"
        return {"tone": tone, "text": waiting[0].message}
    return _matching(state)


def _busy_text(send: SendState) -> str:
    if send.phase == "uploading" and send.progress is not None:
        return f"Uploading {round(send.progress * 100)}%"
    if send.phase == "slicing":
        return "Pluraprint is slicing the project…"
    if send.phase == "uploading":
        return "Uploading…"
    if send.phase == "identifying":
        return "Identify in Pluraprint Desktop. The project sends once you have."
    return "Preparing the project…"


def _person(state: State) -> dict[str, Any] | None:
    if state.session is None:
        return None
    person = state.session.get("person")
    if person is None:
        return {"identified": False, "name": None, "required": state.identify_to_send}
    return {"identified": True, "name": person["displayName"], "required": state.identify_to_send}


def _job(state: State) -> dict[str, Any]:
    manifest = state.manifest
    assert manifest is not None
    selection = state.selection
    problems = state.problems()

    def tone_for(codes: tuple[str, ...], slot: int | None = None) -> Tone:
        for problem in problems:
            if problem.code in codes and problem.slot == slot:
                return "critical"
        return "ok"

    printer = manifest.find("machine", selection.printer)
    printer_row = {
        "label": "Printer",
        "name": display_name(selection.printer) or "None",
        "detail": _printers(printer.printers, user=state.user_mode)
        if printer and printer.available
        else None,
        "tone": tone_for(("printer_not_pluraprint", "printer_unavailable")),
    }
    process_row = {
        "label": "Process",
        "name": display_name(selection.process) or "None",
        "detail": None,
        "tone": tone_for(
            ("process_not_pluraprint", "process_unavailable", "process_not_for_printer")
        ),
    }
    colors = selection.colors
    filaments: list[dict[str, Any]] = []
    for index, name in enumerate(selection.filaments):
        slot = index + 1
        preset = manifest.find("filament", name)
        swatch = colors[index] if index < len(colors) else None
        filaments.append(
            {
                "slot": slot,
                "name": display_name(name) or "None",
                "swatch": swatch or (preset.color.hex if preset and preset.color else None),
                "tone": tone_for(
                    (
                        "filament_not_pluraprint",
                        "filament_unavailable",
                        "filament_not_for_printer",
                        "limit_exceeded",
                    ),
                    slot,
                ),
            }
        )
    return {
        "printer": printer_row,
        "process": process_row,
        "filaments": filaments,
        "matching": _matching(state),
    }


def _printers(count: int, *, user: bool = False) -> str:
    if user:
        if count == 0:
            return "No printer for it right now"
        return "1 printer" if count == 1 else f"{count} printers"
    if count == 0:
        return "No printer at this site right now"
    return "1 printer at this site" if count == 1 else f"{count} printers at this site"


def _matching(state: State) -> dict[str, Any] | None:
    matching = state.matching
    if matching is None or state.problems():
        return None
    count = matching["printers"]
    if count == 0:
        return {"tone": "critical", "text": matching["message"] or _no_printer(state)}
    text = "1 printer can take this job" if count == 1 else f"{count} printers can take this job"
    return {"tone": "ok", "text": text}


def _send(state: State, found: list[Blocker]) -> dict[str, Any]:
    send = state.send
    labels: dict[SendPhase, str] = {
        "idle": "Send to Pluraprint",
        "identifying": "Waiting for you to identify…",
        "exporting": "Preparing project…",
        "uploading": "Uploading…",
        "slicing": "Slicing…",
        "ready": "Send to Pluraprint",
        "failed": "Send to Pluraprint",
    }
    result = send.result
    if state.account is not None and state.account.job is not None:
        result = None  # The job card shows it.
    return {
        "enabled": not found,
        "label": labels[send.phase],
        "phase": send.phase,
        "progress": send.progress,
        "message": send.message,
        "result": _result(result, where=_where(state))
        if send.phase == "ready" and result is not None
        else None,
    }


def _where(state: State) -> str | None:
    """Where the person finishes a sent job: its window, else the Pluraprint tab."""
    if state.job_window:
        return "its window"
    if state.station_tab:
        return "the Pluraprint tab"
    return None


def _result(result: ProjectResult, *, where: str | None) -> dict[str, Any]:
    facts: list[dict[str, str]] = [{"label": "Job", "value": f"#{result['jobId']}"}]
    facts.extend(
        _amounts(result.get("durationSeconds"), result.get("materialGrams"), result.get("cost"))
    )
    models = result.get("models") or []
    if len(models) > 1:
        facts.append({"label": "Prints on", "value": ", ".join(models)})
    hint = f"Finish it in {where}: owner, colors and approval." if where else None
    line = f"Sent · Job #{result['jobId']}"
    if where:
        line += f" · Finish in {where}"
    return {"title": "Sent to Pluraprint", "facts": facts, "hint": hint, "line": line}


def _amounts(duration: float | None, grams: float | None, cost: Any) -> list[dict[str, str]]:
    """Print time, material and cost, leaving out what is unknown."""
    facts: list[dict[str, str]] = []
    if duration is not None:
        facts.append({"label": "Print time", "value": _duration(duration)})
    if grams is not None:
        facts.append({"label": "Material", "value": f"{grams:.0f} g"})
    if cost is not None:
        facts.append({"label": "Cost", "value": f"{cost['amount']:.2f} {cost['currency']}"})
    return facts


def _duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    hours, minutes = divmod(minutes, 60)
    if hours == 0:
        return f"{max(minutes, 1)} min"
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


def _sync(state: State) -> dict[str, Any]:
    sync = state.sync
    if sync.status == "syncing":
        return {"tone": "info", "text": "Updating presets…"}
    if sync.status == "failed" and state.manifest is not None:
        return {"tone": "warning", "text": sync.message or "Couldn't update presets."}
    if state.manifest is not None:
        return {"tone": "neutral", "text": "Presets up to date"}
    return {"tone": "neutral", "text": None}


def _editing(state: State) -> dict[str, Any] | None:
    session = state.session
    job = session.get("openedJob") if session else None
    if job is None:
        return None
    return {"text": f"Editing a copy of {job['label']}"}


# -- User mode ------------------------------------------------------------------------------


def _host(origin: str | None) -> str | None:
    if origin is None:
        return None
    return urlsplit(origin).netloc or origin


def _account(account: AccountState) -> dict[str, Any]:
    """The account section: the address form, the sign-in code, or who is signed in."""
    if account.starting:
        status = "starting"
    elif account.sign_in is not None:
        status = "approving"
    elif account.person is not None:
        status = "signedIn"
    elif account.origin is None:
        status = "address"
    else:
        status = "signedOut"
    person = account.person
    return {
        "status": status,
        "origin": account.origin,
        "host": _host(account.origin),
        "code": account.sign_in.user_code if account.sign_in is not None else None,
        "person": {
            "name": person["name"] or person["email"] or "Signed in",
            "email": person["email"],
            "initial": (person["name"] or person["email"] or "?").strip()[:1].upper() or "?",
        }
        if person is not None
        else None,
        "message": {"tone": "critical", "text": account.message} if account.message else None,
    }


_NEXT_TONES: dict[str, Tone] = {
    "send": "info",
    "open": "warning",
    "station": "info",
    "wait": "neutral",
    "done": "ok",
}
#: Job statuses that end a job without printing it.
ENDED_STATUSES = frozenset({"rejected", "refused", "cancelled", "canceled", "failed", "expired"})
_STEP_STATES = {"done": "Done", "current": "Now", "waiting": "Waiting", "skipped": "Skipped"}


def _job_card(account: AccountState) -> dict[str, Any] | None:
    """The sent job, as the server describes it, and what the person can do next."""
    followed = account.job
    if followed is None:
        return None
    job = followed.job
    facts: list[dict[str, str]] = []
    if job["printerModel"]:
        facts.append({"label": "Printer", "value": job["printerModel"]})
    facts.extend(_amounts(job["durationSeconds"], job["materialGrams"], job["cost"]))
    tone = (
        "critical" if job["status"] in ENDED_STATUSES else _NEXT_TONES.get(job["next"], "neutral")
    )
    number = f"#{job['jobId']}"
    return {
        "id": job["jobId"],
        "number": number,
        "title": job["name"] or f"Job {number}",
        "headline": job["headline"],
        "tone": tone,
        "message": job["message"] or None,
        "facts": facts,
        "materials": [
            {"slot": m["slot"], "name": m["name"], "color": m["color"]} for m in job["materials"]
        ],
        "steps": [
            {
                "label": step["label"],
                "state": step["state"],
                "stateLabel": _STEP_STATES.get(step["state"], step["state"]),
                "detail": step["detail"],
            }
            for step in job["steps"]
        ],
        "action": _job_action(job, followed, account.can),
        "error": followed.message,
        "line": f"Job {number} · {job['headline']}",
    }


def _job_action(job: Job, followed: JobState, can: PersonCan | None) -> dict[str, Any] | None:
    match job["next"]:
        case "send":
            allowed = can is None or can["sendToPrint"]
            return {
                "kind": "send",
                "label": "Sending to print…" if followed.sending else "Send to print",
                "enabled": allowed and not followed.sending,
                "busy": followed.sending,
            }
        case "open":
            return {"kind": "open", "label": "Open in Pluraprint", "enabled": True, "busy": False}
        case "station":
            return {
                "kind": "station",
                "label": "Finish at a Pluraprint station",
                "enabled": False,
                "busy": False,
            }
        case _:
            return None
