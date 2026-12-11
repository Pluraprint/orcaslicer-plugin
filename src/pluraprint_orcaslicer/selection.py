"""What is selected in OrcaSlicer, captured on the UI thread as plain data."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from pluraprint_orcaslicer.orca_values import parse_strings

#: Reads one resolved setting, serialized as Orca writes it; None when it does not exist.
ConfigReader = Callable[[str], str | None]

#: The resolved settings the readiness rules and the slicing check read.
SELECTION_KEYS = (
    "printer_settings_id",
    "print_settings_id",
    "filament_settings_id",
    "filament_colour",
    "slicing_pipeline_plugin",
    # Name the Pluraprint preset a person's copy was saved from (``origins``).
    "notes",
    "filament_notes",
)


#: A preset's settings, serialized as Orca writes them.
Settings = Mapping[str, str]
#: A process or filament preset, by kind and full name.
PresetKey = tuple[Literal["process", "filament"], str]


@dataclass(frozen=True, slots=True)
class PresetEdits:
    """Unsaved edits to one preset, as ``(key, serialized value)`` pairs."""

    name: str
    changes: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class SelectedPreset:
    """A preset in use as it will slice: its name and every setting, unsaved edits included."""

    name: str
    settings: Settings = field(default_factory=dict[str, str])


@dataclass(frozen=True, slots=True)
class Selection:
    #: Every resolved setting (``PresetBundle.full_config``), serialized.
    config: Mapping[str, str] = field(default_factory=dict[str, str])
    #: Edits not saved to the selected printer preset; Pluraprint refuses any.
    machine_edits: PresetEdits | None = None
    #: The process preset, and each filament slot's preset, as they will slice.
    process_preset: SelectedPreset | None = None
    filament_presets: tuple[SelectedPreset | None, ...] = ()
    #: The Pluraprint presets they are compared with, by kind and full name
    #: (``origins.Origins.baselines``).
    baselines: Mapping[PresetKey, Settings] = field(default_factory=dict[PresetKey, Settings])
    has_objects: bool = False
    project_dirty: bool = False
    #: 1-based plates to send, or None for every plate with objects. Orca 2.5 gives plugins no
    #: plate list, so this stays None there.
    plates: tuple[int, ...] | None = None

    def read(self, key: str) -> str | None:
        return self.config.get(key)

    @property
    def printer(self) -> str | None:
        return self.config.get("printer_settings_id") or None

    @property
    def process(self) -> str | None:
        return self.config.get("print_settings_id") or None

    @property
    def filaments(self) -> list[str]:
        value = self.config.get("filament_settings_id")
        return parse_strings(value) if value else []

    @property
    def colors(self) -> list[str]:
        value = self.config.get("filament_colour")
        return parse_strings(value) if value else []

    def names_in_use(self) -> set[str]:
        names = {name for name in (self.printer, self.process) if name}
        names.update(name for name in self.filaments if name)
        return names


EMPTY_SELECTION = Selection()
