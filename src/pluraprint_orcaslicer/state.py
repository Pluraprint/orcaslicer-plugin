"""The plugin's state, whether it can send, and what the panel shows.

``State`` is immutable; the app replaces it as a whole. ``blockers`` decides whether
**Send to Pluraprint** is enabled and why not, and ``view`` turns a state into the plain
data the panel page renders. Both are pure, so the panel's behavior is tested here and the
page stays a thin renderer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pluraprint_orcaslicer.__about__ import __version__
from pluraprint_orcaslicer.check import Problem, check
from pluraprint_orcaslicer.constants import BUNDLE_NAME_PREFIX, QUALIFIED_ORCA_VERSIONS
from pluraprint_orcaslicer.contracts import ChannelSession, Matching, ProjectResult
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
    if state.launch is None:
        return [Blocker("not_connected", state.launch_error or "Open OrcaSlicer from Pluraprint.")]
    if not state.qualified:
        supported = ", ".join(sorted(QUALIFIED_ORCA_VERSIONS))
        return [
            Blocker(
                "orca_unsupported",
                f"This plugin hasn't been qualified on OrcaSlicer {state.orca_version}. "
                f"Use OrcaSlicer {supported}.",
            )
        ]
    if state.session is None:
        return [Blocker("waiting_for_desktop", "Waiting for Pluraprint Desktop…")]
    if state.manifest is None:
        message = state.sync.message if state.sync.status == "failed" else None
        return [Blocker("no_presets", message or "Loading your printers and materials…")]

    found: list[Blocker] = []
    if state.channel_error is not None:
        found.append(Blocker("desktop_unreachable", state.channel_error))
    if not state.selection.has_objects:
        found.append(Blocker("empty_plate", "Add a model to the plate."))
    found.extend(Blocker(problem.code, problem.message) for problem in state.problems())
    if (
        not any(blocker.code.endswith(("pluraprint", "unavailable")) for blocker in found)
        and state.matching is not None
        and state.matching["printers"] == 0
    ):
        found.append(
            Blocker(
                "no_printer",
                state.matching["message"] or "No printer at this site can take this job now.",
            )
        )
    found.extend(
        Blocker(refusal.code, refusal.message)
        for refusal in refusals(state.selection, state.manifest)
    )
    if state.send.busy:
        found.append(Blocker("sending", "Sending…"))
    return found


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
        "header": _header(state),
        "notice": notice,
        "summary": _summary(state, found, notice),
        "person": _person(state),
        "job": _job(state) if state.manifest is not None and state.session is not None else None,
        "blockers": [{"code": b.code, "message": b.message} for b in found],
        "send": _send(state, found),
        "sync": _sync(state),
        "editing": _editing(state),
    }


def _header(state: State) -> dict[str, Any]:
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
    if first.code in ("not_connected", "orca_unsupported"):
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
    if send.phase == "ready" and send.result is not None:
        return None  # The result line takes its place.
    if send.phase == "failed" and send.message:
        return {"tone": "critical", "text": send.message}
    if send.busy:
        return {"tone": "info", "text": send.message or _busy_text(send)}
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
        "detail": _printers(printer.printers) if printer and printer.available else None,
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


def _printers(count: int) -> str:
    if count == 0:
        return "No printer at this site right now"
    return "1 printer at this site" if count == 1 else f"{count} printers at this site"


def _matching(state: State) -> dict[str, Any] | None:
    matching = state.matching
    if matching is None or state.problems():
        return None
    count = matching["printers"]
    if count == 0:
        return {
            "tone": "critical",
            "text": matching["message"] or "No printer at this site can take this job now.",
        }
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
    duration = result.get("durationSeconds")
    if duration is not None:
        facts.append({"label": "Print time", "value": _duration(duration)})
    grams = result.get("materialGrams")
    if grams is not None:
        facts.append({"label": "Material", "value": f"{grams:.0f} g"})
    cost = result.get("cost")
    if cost is not None:
        facts.append({"label": "Cost", "value": f"{cost['amount']:.2f} {cost['currency']}"})
    models = result.get("models") or []
    if len(models) > 1:
        facts.append({"label": "Prints on", "value": ", ".join(models)})
    hint = f"Finish it in {where}: owner, colors and approval." if where else None
    line = f"Sent · Job #{result['jobId']}"
    if where:
        line += f" · Finish in {where}"
    return {"title": "Sent to Pluraprint", "facts": facts, "hint": hint, "line": line}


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
