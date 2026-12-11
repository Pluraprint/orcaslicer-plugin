"""What the plugin tells the server about a project it sends.

The server slices the project itself from the presets the refs name; the declaration says
which Pluraprint presets the project's presets come from, every setting the project changes
from them (``origins``), and who sends it.
"""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Final

from pluraprint_orcaslicer import origins
from pluraprint_orcaslicer.__about__ import __version__
from pluraprint_orcaslicer.constants import PROTOCOL
from pluraprint_orcaslicer.contracts import (
    ChannelPerson,
    FilamentSlot,
    MatchingRequest,
    ProjectDeclaration,
    Tweak,
)
from pluraprint_orcaslicer.manifest import Manifest
from pluraprint_orcaslicer.selection import PresetEdits, Selection

#: Process settings the server refuses to take from a project (``fnmatch`` patterns): scripts
#: (``post_process``), the output's name, every G-code template and Orca's read-only options.
#: Mirrors the server's ``isTweakableProcessOption``; a change to one of them blocks the send.
REFUSED_PROCESS_SETTINGS: Final = (
    "post_process",
    "filename_format",
    "*_gcode",
    "start_end_points",
)

#: How many refused keys a sentence names before it stops listing.
_NAMED_KEYS: Final = 3


@dataclass(frozen=True, slots=True)
class Refusal:
    """A change the server would refuse, found before sending."""

    code: str
    message: str


class DeclarationError(Exception):
    """The selection cannot be declared; the panel shows why before this happens."""


def refusals(selection: Selection, manifest: Manifest | None) -> list[Refusal]:
    """What in the selection the server refuses, so Send stays disabled until it changes.

    Printer settings are Pluraprint's, so any change to them is refused. Of the process
    settings, ``REFUSED_PROCESS_SETTINGS`` are. A project prints one plate or every plate.
    """
    found: list[Refusal] = []
    if _without_metadata(selection.machine_edits):
        found.append(
            Refusal(
                "printer_changed",
                "Pluraprint uses its own printer settings. Revert your printer changes to send.",
            )
        )
    process_changes = (
        origins.resolve(selection, manifest).process_changes(selection) if manifest else []
    )
    refused = sorted({key for key, _ in process_changes if is_refused_process_setting(key)})
    if refused:
        named = ", ".join(refused[:_NAMED_KEYS])
        if len(refused) > _NAMED_KEYS:
            named += f" and {len(refused) - _NAMED_KEYS} more"
        found.append(
            Refusal(
                "process_setting_refused",
                f"Pluraprint doesn't take {named} from OrcaSlicer. "
                "Use the Pluraprint process preset's value to send.",
            )
        )
    if selection.plates is not None and len(set(selection.plates)) > 1:
        found.append(
            Refusal(
                "plates_refused",
                "Pluraprint prints one plate or every plate. Choose one plate, or send them all.",
            )
        )
    return found


def is_refused_process_setting(key: str) -> bool:
    return any(fnmatchcase(key, pattern) for pattern in REFUSED_PROCESS_SETTINGS)


def filament_slots(selection: Selection, manifest: Manifest) -> list[FilamentSlot]:
    resolved = origins.resolve(selection, manifest)
    slots: list[FilamentSlot] = []
    colors = selection.colors
    for index, origin in enumerate(resolved.filaments):
        if origin is None:
            raise DeclarationError(f"Filament {index + 1} isn't a Pluraprint filament.")
        preset = origin.preset
        swatch = colors[index].upper() if index < len(colors) and colors[index] else None
        changed = swatch is not None and (preset.color is None or preset.color.hex != swatch)
        slots.append({"slot": index + 1, "ref": preset.ref, "color": swatch if changed else None})
    if not slots:
        raise DeclarationError("Choose a Pluraprint filament.")
    return slots


def matching_request(selection: Selection, manifest: Manifest) -> MatchingRequest:
    resolved = origins.resolve(selection, manifest)
    if resolved.machine is None or resolved.process is None:
        raise DeclarationError("Choose a Pluraprint printer.")
    return {
        "machine": resolved.machine.preset.ref,
        "process": resolved.process.preset.ref,
        "filaments": filament_slots(selection, manifest),
    }


def declaration(
    *,
    selection: Selection,
    manifest: Manifest,
    person: ChannelPerson | None,
    orca_version: str,
    project_sha256: str,
    edited_from_job_id: int | None = None,
    request_id: str | None = None,
) -> ProjectDeclaration:
    refused = refusals(selection, manifest)
    if refused:
        raise DeclarationError(refused[0].message)
    request = matching_request(selection, manifest)
    result: ProjectDeclaration = {
        "protocol": PROTOCOL,
        "plugin": {"version": __version__},
        "orca": {"version": orca_version},
        "bundleRevision": manifest.revision,
        "projectSha256": project_sha256,
        "machine": request["machine"],
        "process": request["process"],
        "filaments": request["filaments"],
        "tweaks": tweaks(selection, manifest),
        "plates": None if selection.plates is None else sorted(set(selection.plates)),
        "requestId": request_id,
        "editedFromJobId": edited_from_job_id,
    }
    # Nobody identified: the station decides whether anyone may send (``identification_required``
    # when it doesn't), and the job is then prepared at the station.
    if person is not None:
        result["person"] = {
            "userId": person["userId"],
            "stationGrants": dict(person["stationGrants"]),
        }
    return result


def tweaks(selection: Selection, manifest: Manifest) -> list[Tweak]:
    """Every setting the project changes from the Pluraprint presets it comes from.

    The printer's unsaved edits are included so the server can name them when it refuses them;
    the panel refuses them first.
    """
    resolved = origins.resolve(selection, manifest)
    result: list[Tweak] = [
        {"scope": "machine", "slot": None, "key": key, "value": value}
        for key, value in _without_metadata(selection.machine_edits)
    ]
    result.extend(
        {"scope": "process", "slot": None, "key": key, "value": value}
        for key, value in resolved.process_changes(selection)
    )
    for slot in range(1, len(resolved.filaments) + 1):
        result.extend(
            {"scope": "filament", "slot": slot, "key": key, "value": value}
            for key, value in resolved.filament_changes(selection, slot)
        )
    return result


def _without_metadata(edits: PresetEdits | None) -> list[tuple[str, str]]:
    """A preset's unsaved edits, without what describes the preset itself."""
    if edits is None:
        return []
    return [(key, value) for key, value in edits.changes if key not in origins.NOT_SETTINGS]
