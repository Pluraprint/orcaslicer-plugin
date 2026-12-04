"""The plugin's view of the Pluraprint presets OrcaSlicer has loaded.

Orca keys presets by name; Pluraprint keys them by ``ref``. The manifest maps one to the other
and remembers what Orca's preset files cannot carry: availability, limits and the printers a
preset reaches. It is rebuilt with every bundle and read by the panel and the slicing check,
so it is immutable and replaced as a whole.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, cast

from pluraprint_orcaslicer.constants import BUNDLE_NAME_PREFIX

Kind = Literal["machine", "process", "filament"]


@dataclass(frozen=True, slots=True)
class Limit:
    key: str
    label: str
    min: float | None = None
    max: float | None = None
    allowed: tuple[str, ...] | None = None
    unit: str | None = None


@dataclass(frozen=True, slots=True)
class Color:
    name: str
    hex: str


@dataclass(frozen=True, slots=True)
class PresetInfo:
    kind: Kind
    ref: str
    #: The name in the bundle; Orca shows it and prefixes it with ``_local/pluraprint/``.
    name: str
    #: Machine refs a process or filament preset is offered on.
    machines: tuple[str, ...] = ()
    limits: tuple[Limit, ...] = ()
    #: Machine refs on which a process preset is the organization's default.
    default_on: tuple[str, ...] = ()
    #: For machine presets: printers at the site this preset reaches now.
    printers: int = 0
    #: For filament presets: the material and its color (None for "Any color").
    material: str | None = None
    color: Color | None = None
    #: False for a preset kept only because it is in use (a tombstone).
    available: bool = True
    unavailable_reason: str | None = None

    @property
    def full_name(self) -> str:
        return f"{BUNDLE_NAME_PREFIX}{self.name}"


@dataclass(frozen=True, slots=True)
class Manifest:
    revision: str
    orca_version: str
    rendering: str
    presets: tuple[PresetInfo, ...]
    _by_name: dict[str, PresetInfo] = field(init=False, repr=False, compare=False)
    _by_ref: dict[tuple[Kind, str], PresetInfo] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        by_name: dict[str, PresetInfo] = {}
        by_ref: dict[tuple[Kind, str], PresetInfo] = {}
        for preset in self.presets:
            by_name[preset.full_name] = preset
            by_ref[(preset.kind, preset.ref)] = preset
        object.__setattr__(self, "_by_name", by_name)
        object.__setattr__(self, "_by_ref", by_ref)

    def find(self, kind: Kind, name: str | None) -> PresetInfo | None:
        """The Pluraprint preset Orca knows by ``name``, which may lack the bundle prefix."""
        if not name:
            return None
        preset = self._by_name.get(name) or self._by_name.get(f"{BUNDLE_NAME_PREFIX}{name}")
        return preset if preset is not None and preset.kind == kind else None

    def by_ref(self, kind: Kind, ref: str) -> PresetInfo | None:
        return self._by_ref.get((kind, ref))

    def of_kind(self, kind: Kind) -> Iterable[PresetInfo]:
        return (preset for preset in self.presets if preset.kind == kind)

    def to_json(self) -> str:
        return json.dumps(
            {
                "revision": self.revision,
                "orcaVersion": self.orca_version,
                "rendering": self.rendering,
                "presets": [asdict(preset) for preset in self.presets],
            },
            ensure_ascii=False,
            indent=2,
        )

    @classmethod
    def from_json(cls, text: str) -> Manifest:
        data = cast("dict[str, Any]", json.loads(text))
        presets: list[PresetInfo] = []
        for raw in cast("list[dict[str, Any]]", data["presets"]):
            color = raw.get("color")
            presets.append(
                PresetInfo(
                    kind=raw["kind"],
                    ref=raw["ref"],
                    name=raw["name"],
                    machines=tuple(raw.get("machines", ())),
                    limits=tuple(_limit(limit) for limit in raw.get("limits", ())),
                    default_on=tuple(raw.get("default_on", ())),
                    printers=int(raw.get("printers", 0)),
                    material=raw.get("material"),
                    color=Color(**color) if color else None,
                    available=bool(raw.get("available", True)),
                    unavailable_reason=raw.get("unavailable_reason"),
                )
            )
        return cls(
            revision=data["revision"],
            orca_version=data["orcaVersion"],
            rendering=data["rendering"],
            presets=tuple(presets),
        )


def _limit(raw: dict[str, Any]) -> Limit:
    allowed = raw.get("allowed")
    return Limit(
        key=raw["key"],
        label=raw["label"],
        min=raw.get("min"),
        max=raw.get("max"),
        allowed=None if allowed is None else tuple(allowed),
        unit=raw.get("unit"),
    )
