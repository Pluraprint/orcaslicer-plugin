"""What the plugin tells the server about a project it sends.

The server slices the project itself from the presets the refs name; the declaration says
which presets were chosen, what the person changed for this job, and who sends it.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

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

#: Keys that describe a preset rather than a setting; never sent as tweaks.
_NOT_TWEAKS = frozenset(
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
        "post_process",
    }
)


class DeclarationError(Exception):
    """The selection cannot be declared; the panel shows why before this happens."""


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
        "plates": None,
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
    if edits is None:
        return []
    changes = [(key, value) for key, value in edits.changes if key not in _NOT_TWEAKS]
    return [
        {"scope": scope, "slot": slot, "key": key, "value": value}
        for slot in slots
        for key, value in changes
    ]
