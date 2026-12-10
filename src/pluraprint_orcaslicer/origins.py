"""Which Pluraprint preset each preset in use comes from, and what the project changes.

People print with their own settings: the server slices a project with the Pluraprint presets
it comes from plus every setting the project changes, within the limits Pluraprint sets
(``docs/architecture.md#project-settings``). A preset in use comes from a Pluraprint preset when:

- it **is** one (found by name in the manifest);
- it is a **copy** a person saved from one: Orca copies every setting, including the line
  ``pluraprint-ref: <ref>`` the plugin writes into its notes, and that line names the preset;
- for the process only, it is any other process preset: it is compared with the printer's
  **default** Pluraprint process, so a person's own quality settings travel as changes.

The printer and the material must be Pluraprint's, since they decide where the job prints.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

from pluraprint_orcaslicer.manifest import Kind, Manifest, PresetInfo
from pluraprint_orcaslicer.selection import PresetKey, SelectedPreset, Selection, Settings

#: The line naming the Pluraprint preset a preset was saved from, kept in its notes.
REF_LINE_PREFIX: Final = "pluraprint-ref: "
#: The notes setting of each kind of preset.
NOTES_KEY: Final[Mapping[Kind, str]] = {
    "machine": "printer_notes",
    "process": "notes",
    "filament": "filament_notes",
}
_REF: Final = re.compile(re.escape(REF_LINE_PREFIX) + r"([A-Za-z0-9:._@-]+)")

#: Keys that describe a preset rather than a setting, or that the plugin writes; never sent
#: as changes. Orca's preset metadata is among them, as the server ignores it in a preset.
NOT_SETTINGS: Final = frozenset(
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
        *NOTES_KEY.values(),
    }
)

How = Literal["preset", "copy", "default"]


@dataclass(frozen=True, slots=True)
class Origin:
    """The Pluraprint preset a preset in use is compared with, and why."""

    preset: PresetInfo
    how: How


def ref_line(ref: str) -> str:
    return f"{REF_LINE_PREFIX}{ref}"


def with_ref_line(notes: str, ref: str) -> str:
    """Notes ending with the line naming ``ref``, replacing an earlier one."""
    kept = [line for line in notes.splitlines() if not line.startswith(REF_LINE_PREFIX)]
    return "\n".join([*kept, ref_line(ref)])


def marked_ref(notes: str | None) -> str | None:
    """The ref a preset's notes name. Orca may hand notes back with newlines escaped."""
    if not notes:
        return None
    found = _REF.findall(notes)
    return found[-1] if found else None


def machine_origin(manifest: Manifest, name: str | None) -> Origin | None:
    found = manifest.find("machine", name)
    return Origin(found, "preset") if found is not None else None


def process_origin(
    manifest: Manifest, name: str | None, notes: str | None, machine: PresetInfo | None
) -> Origin | None:
    found = manifest.find("process", name)
    if found is not None:
        return Origin(found, "preset")
    ref = marked_ref(notes)
    copied = manifest.by_ref("process", ref) if ref else None
    if copied is not None:
        return Origin(copied, "copy")
    default = default_process(manifest, machine)
    return Origin(default, "default") if default is not None else None


def filament_origin(manifest: Manifest, name: str | None, notes: str | None) -> Origin | None:
    found = manifest.find("filament", name)
    if found is not None:
        return Origin(found, "preset")
    ref = marked_ref(notes)
    copied = manifest.by_ref("filament", ref) if ref else None
    return Origin(copied, "copy") if copied is not None else None


def default_process(manifest: Manifest, machine: PresetInfo | None) -> PresetInfo | None:
    """The process a printer's own settings are compared with: its default, else its first."""
    if machine is None:
        return None
    offered = [
        process
        for process in manifest.of_kind("process")
        if process.available and machine.ref in process.machines
    ]
    for process in offered:
        if machine.ref in process.default_on:
            return process
    return offered[0] if offered else None


@dataclass(frozen=True, slots=True)
class Origins:
    machine: Origin | None
    process: Origin | None
    #: One per filament slot.
    filaments: tuple[Origin | None, ...]

    def baselines(self) -> set[PresetKey]:
        """The Pluraprint presets the presets in use are compared with."""
        found: set[PresetKey] = set()
        if self.process is not None:
            found.add(("process", self.process.preset.full_name))
        found.update(("filament", origin.preset.full_name) for origin in self.filaments if origin)
        return found

    def process_changes(self, selection: Selection) -> list[tuple[str, str]]:
        if self.process is None:
            return []
        baseline = selection.baselines.get(("process", self.process.preset.full_name))
        return changes(selection.process_preset, baseline)

    def filament_changes(self, selection: Selection, slot: int) -> list[tuple[str, str]]:
        """What filament ``slot`` (1-based) changes from the Pluraprint filament it comes from."""
        origin = self.filaments[slot - 1] if slot <= len(self.filaments) else None
        presets = selection.filament_presets
        if origin is None or slot > len(presets):
            return []
        baseline = selection.baselines.get(("filament", origin.preset.full_name))
        return changes(presets[slot - 1], baseline)


def resolve(selection: Selection, manifest: Manifest) -> Origins:
    machine = machine_origin(manifest, selection.printer)
    process = selection.process_preset
    names = selection.filaments
    presets = selection.filament_presets
    return Origins(
        machine=machine,
        process=process_origin(
            manifest,
            selection.process,
            _notes(process, "process"),
            machine.preset if machine else None,
        ),
        filaments=tuple(
            filament_origin(
                manifest,
                name,
                _notes(presets[index] if index < len(presets) else None, "filament"),
            )
            for index, name in enumerate(names)
        ),
    )


def changes(preset: SelectedPreset | None, baseline: Settings | None) -> list[tuple[str, str]]:
    """What ``preset`` sets differently from the Pluraprint preset it is compared with."""
    if preset is None or baseline is None:
        return []
    return sorted(
        (key, value)
        for key, value in preset.settings.items()
        if key not in NOT_SETTINGS and baseline.get(key) != value
    )


def _notes(preset: SelectedPreset | None, kind: Kind) -> str | None:
    return None if preset is None else preset.settings.get(NOTES_KEY[kind])
