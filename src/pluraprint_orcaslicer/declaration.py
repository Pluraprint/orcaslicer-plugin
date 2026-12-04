"""What the plugin tells the server about a project it sends.

The server slices the project itself from the presets the refs name; the declaration says
which presets were chosen, what the person changed for this job, and who sends it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Final, Literal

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

#: Keys that describe a preset rather than a setting, or that the plugin writes; never sent
#: as tweaks. Orca's preset metadata is among them, as the server ignores it in a preset.
_NOT_TWEAKS: Final = frozenset(
    {
        "name",
        "inherits",
        "compatible_printers",
        "compatible_prints",
        "compatible_printers_condition",
        "compatible_prints_condition",
        "printer_settings_id",
        "print_settings_id",
        "filament_settings_id",
        "slicing_pipeline_plugin",
        "plugins",
        "printer_agent",
        "version",
        "is_custom_defined",
        "url",
        "type",
        "setting_id",
        "filament_id",
        "from",
        "description",
        "instantiation",
        "include",
        "renamed_from",
        "base_id",
        "user_id",
        "updated_time",
        "created_time",
    }
)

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


def refusals(selection: Selection) -> list[Refusal]:
    """What in the selection the server refuses, so Send stays disabled until it changes.

    Printer settings are Pluraprint's, so any change to them is refused. Of the process
    settings, ``REFUSED_PROCESS_SETTINGS`` are. A project prints one plate or every plate.
    """
    found: list[Refusal] = []
    if _changes(selection.machine_edits):
        found.append(
            Refusal(
                "printer_changed",
                "Pluraprint uses its own printer settings. Revert your printer changes to send.",
            )
        )
    refused = sorted(
        {key for key, _ in _changes(selection.process_edits) if is_refused_process_setting(key)}
    )
    if refused:
        named = ", ".join(refused[:_NAMED_KEYS])
        if len(refused) > _NAMED_KEYS:
            named += f" and {len(refused) - _NAMED_KEYS} more"
        found.append(
            Refusal(
                "process_setting_refused",
                f"Pluraprint doesn't take changes to {named} from OrcaSlicer. "
                "Revert them in the process preset to send.",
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
    slots: list[FilamentSlot] = []
    colors = selection.colors
    for index, name in enumerate(selection.filaments):
        preset = manifest.find("filament", name)
        if preset is None:
            raise DeclarationError(f"Filament {index + 1} isn't a Pluraprint filament.")
        swatch = colors[index].upper() if index < len(colors) and colors[index] else None
        changed = swatch is not None and (preset.color is None or preset.color.hex != swatch)
        slots.append({"slot": index + 1, "ref": preset.ref, "color": swatch if changed else None})
    if not slots:
        raise DeclarationError("Choose a Pluraprint filament.")
    return slots


def matching_request(selection: Selection, manifest: Manifest) -> MatchingRequest:
    machine = manifest.find("machine", selection.printer)
    process = manifest.find("process", selection.process)
    if machine is None or process is None:
        raise DeclarationError("Choose a Pluraprint printer and process preset.")
    return {
        "machine": machine.ref,
        "process": process.ref,
        "filaments": filament_slots(selection, manifest),
    }


def declaration(
    *,
    selection: Selection,
    manifest: Manifest,
    person: ChannelPerson,
    orca_version: str,
    project_sha256: str,
    edited_from_job_id: int | None = None,
    request_id: str | None = None,
) -> ProjectDeclaration:
    refused = refusals(selection)
    if refused:
        raise DeclarationError(refused[0].message)
    request = matching_request(selection, manifest)
    return {
        "protocol": PROTOCOL,
        "plugin": {"version": __version__},
        "orca": {"version": orca_version},
        "bundleRevision": manifest.revision,
        "projectSha256": project_sha256,
        "machine": request["machine"],
        "process": request["process"],
        "filaments": request["filaments"],
        "tweaks": tweaks(selection),
        "plates": None if selection.plates is None else sorted(set(selection.plates)),
        "person": {"userId": person["userId"], "stationGrants": dict(person["stationGrants"])},
        "requestId": request_id,
        "editedFromJobId": edited_from_job_id,
    }


def tweaks(selection: Selection) -> list[Tweak]:
    result: list[Tweak] = []
    result.extend(_tweaks("machine", selection.machine_edits, slots=[None]))
    result.extend(_tweaks("process", selection.process_edits, slots=[None]))
    edited = selection.filament_edits
    if edited is not None:
        slots = [index + 1 for index, name in enumerate(selection.filaments) if name == edited.name]
        result.extend(_tweaks("filament", edited, slots=slots))
    return result


def _tweaks(
    scope: Literal["machine", "process", "filament"],
    edits: PresetEdits | None,
    slots: Iterable[int | None],
) -> list[Tweak]:
    changes = _changes(edits)
    return [
        {"scope": scope, "slot": slot, "key": key, "value": value}
        for slot in slots
        for key, value in changes
    ]


def _changes(edits: PresetEdits | None) -> list[tuple[str, str]]:
    """The person's changes to a preset, without what describes the preset itself."""
    if edits is None:
        return []
    return [(key, value) for key, value in edits.changes if key not in _NOT_TWEAKS]
