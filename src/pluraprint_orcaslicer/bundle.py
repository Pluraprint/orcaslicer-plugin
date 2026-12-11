"""Write Pluraprint's presets as an OrcaSlicer local preset bundle.

The server renders each preset's settings; the plugin names them, ties processes and
filaments to their printers, points every process at the slicing check, and writes the
bundle where Orca loads local bundles: ``<datadir>/user/<folder>/_local/pluraprint/``.

A preset that is in use when it disappears from the server's bundle is kept with the same
name and marked unavailable (a *tombstone*), so Orca's selection holds while the panel and
the slicing check explain why it can no longer be used.

The new bundle is written beside the old one and swapped in by renaming folders, so Orca
never reads a half-written bundle.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import time
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final, cast

from pluraprint_orcaslicer.__about__ import __version__
from pluraprint_orcaslicer.constants import AGENT_ID, BUNDLE_ID, CHECK_CAPABILITY, CHECK_REFERENCE
from pluraprint_orcaslicer.contracts import (
    Bundle,
    BundleFilament,
    BundleMachine,
    BundleProcess,
    SettingLimit,
)
from pluraprint_orcaslicer.manifest import Color, Kind, Limit, Manifest, PresetInfo
from pluraprint_orcaslicer.origins import NOTES_KEY, with_ref_line

_log = logging.getLogger(__name__)

#: Orca's folder for each kind, and the key naming a preset's own settings.
_FOLDER: Final[Mapping[Kind, str]] = {
    "machine": "machine",
    "process": "process",
    "filament": "filament",
}
_SETTINGS_ID: Final[Mapping[Kind, str]] = {
    "machine": "printer_settings_id",
    "process": "print_settings_id",
    "filament": "filament_settings_id",
}
#: Keys the plugin owns; the server's values for them are ignored.
_OWNED_KEYS: Final = frozenset(
    {
        "name",
        "type",
        "version",
        "from",
        "instantiation",
        "compatible_printers",
        "compatible_prints",
        "slicing_pipeline_plugin",
        "plugins",
        "printer_agent",
        # Orca's interface runs post-processing scripts when it slices; never from a preset.
        "post_process",
        *_SETTINGS_ID.values(),
    }
)
_UNSAFE: Final = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_MAX_NAME: Final = 100

TOMBSTONE_REASON: Final = "No longer offered at this kiosk's site."


@dataclass(frozen=True, slots=True)
class RenderedBundle:
    manifest: Manifest
    #: Path inside the bundle folder → preset JSON.
    files: Mapping[str, Mapping[str, Any]]


def preset_file(preset: PresetInfo) -> str:
    return f"{_FOLDER[preset.kind]}/{preset.name}.json"


def render(
    bundle: Bundle,
    previous: Manifest | None = None,
    previous_files: Mapping[str, Mapping[str, Any]] | None = None,
    in_use: Collection[str] = (),
) -> RenderedBundle:
    """Render the server's bundle, keeping presets in ``in_use`` (full names) as tombstones."""
    names = _Names()
    presets: list[PresetInfo] = []
    contents: list[dict[str, Any]] = []
    for raw in bundle["presets"]:
        info = _info(raw, names.claim(raw["kind"], raw["name"]))
        presets.append(info)
        contents.append(_settings(raw))

    version = _preset_version(bundle)
    machine_names = {p.ref: p.full_name for p in presets if p.kind == "machine"}
    files: dict[str, dict[str, Any]] = {}
    for info, settings in zip(presets, contents, strict=True):
        files[preset_file(info)] = _preset_json(info, settings, machine_names, version)

    if previous is not None and previous_files is not None:
        for old in previous.presets:
            if old.full_name not in in_use or names.taken(old.kind, old.name):
                continue
            content = previous_files.get(preset_file(old))
            if content is None:
                continue
            tombstone = replace(
                old,
                available=False,
                unavailable_reason=old.unavailable_reason or TOMBSTONE_REASON,
            )
            names.claim(old.kind, old.name)
            presets.append(tombstone)
            files[preset_file(tombstone)] = _from_older_plugin(old.kind, content, version)

    manifest = Manifest(
        revision=bundle["revision"],
        orca_version=bundle["orca"]["version"],
        rendering=bundle["rendering"],
        presets=tuple(presets),
    )
    return RenderedBundle(manifest=manifest, files=files)


def _info(raw: BundleMachine | BundleProcess | BundleFilament, name: str) -> PresetInfo:
    match raw["kind"]:
        case "machine":
            machine = raw
            return PresetInfo(
                kind="machine", ref=machine["ref"], name=name, printers=machine["printers"]
            )
        case "process":
            process = raw
            return PresetInfo(
                kind="process",
                ref=process["ref"],
                name=name,
                machines=tuple(process["machines"]),
                default_on=tuple(process.get("defaultOn", [])),
                limits=_limits(process.get("limits", [])),
            )
        case "filament":
            filament = raw
            material = filament["material"]
            color = material["color"]
            return PresetInfo(
                kind="filament",
                ref=filament["ref"],
                name=name,
                machines=tuple(filament["machines"]),
                limits=_limits(filament.get("limits", [])),
                material=material["name"],
                color=Color(name=color["name"], hex=color["hex"].upper()) if color else None,
            )


def _limits(raw: list[SettingLimit]) -> tuple[Limit, ...]:
    return tuple(
        Limit(
            key=limit["key"],
            label=limit["label"],
            min=limit["min"],
            max=limit["max"],
            allowed=None if limit["allowed"] is None else tuple(limit["allowed"]),
            unit=limit["unit"],
        )
        for limit in raw
    )


def _settings(raw: BundleMachine | BundleProcess | BundleFilament) -> dict[str, Any]:
    return {key: value for key, value in raw["settings"].items() if key not in _OWNED_KEYS}


def _preset_version(bundle: Bundle) -> str:
    """The version every preset file states; Orca refuses a local preset without one.

    The Orca version the bundle was rendered for, as Orca writes its own presets.
    """
    return bundle["orca"]["version"]


def _from_older_plugin(kind: Kind, content: Mapping[str, Any], version: str) -> dict[str, Any]:
    """A kept preset file as Orca accepts it, whichever plugin version wrote it."""
    fixed = {**content, "version": version}
    if kind != "filament":
        fixed.pop("compatible_prints", None)
    return fixed


def _preset_json(
    info: PresetInfo, settings: Mapping[str, Any], machine_names: Mapping[str, str], version: str
) -> dict[str, Any]:
    content: dict[str, Any] = {
        "type": info.kind,
        "name": info.name,
        "version": version,
        "from": "User",
        "instantiation": "true",
        **settings,
        _SETTINGS_ID[info.kind]: info.name,
    }
    if info.kind != "machine":
        # Orca offers a process or filament only with the printers named here, so its own
        # lists show only combinations Pluraprint resolved. Refs without a machine preset in
        # this bundle are dropped; a preset left with none is offered nowhere.
        content["compatible_printers"] = [
            machine_names[ref] for ref in info.machines if ref in machine_names
        ]
    if info.kind == "filament":
        # Only filaments have this key; Orca refuses a process preset that sets it.
        content["compatible_prints"] = []
    if info.kind != "machine":
        # A copy a person saves keeps its notes, and this line names the preset it came from,
        # so the copy can be sent with its changes (``origins``).
        key = NOTES_KEY[info.kind]
        given: object = settings.get(key)
        if isinstance(given, list):  # filament_notes is a list, one per filament.
            given = cast("list[object]", given)[0] if given else ""
        notes = with_ref_line(str(given or ""), info.ref)
        content[key] = [notes] if info.kind == "filament" else notes
    if info.kind == "machine":
        # Orca's Print and Send go through the Pluraprint printer agent when Orca uses printer
        # agents (``use_printer_agents``); otherwise Orca ignores this.
        content["printer_agent"] = AGENT_ID
    if info.kind == "process":
        content["slicing_pipeline_plugin"] = [CHECK_CAPABILITY]
        content["plugins"] = [CHECK_REFERENCE]
    return content


class _Names:
    """Orca-safe, unique preset names per kind."""

    def __init__(self) -> None:
        self._taken: dict[Kind, set[str]] = {"machine": set(), "process": set(), "filament": set()}

    def taken(self, kind: Kind, name: str) -> bool:
        return name.casefold() in self._taken[kind]

    def claim(self, kind: Kind, wanted: str) -> str:
        base = _UNSAFE.sub("-", wanted).strip().rstrip(".")[:_MAX_NAME] or "Unnamed"
        name, counter = base, 2
        while self.taken(kind, name):
            name, counter = f"{base} ({counter})", counter + 1
        self._taken[kind].add(name.casefold())
        return name


class BundleStore:
    """The bundle folder Orca reads and the plugin's own copies beside it."""

    def __init__(self, bundle_dir: Path, storage_dir: Path) -> None:
        self.bundle_dir = bundle_dir
        self._storage = storage_dir
        self._staging = storage_dir / "bundle-staging"
        self._previous = storage_dir / "bundle-previous"
        self._manifest_path = storage_dir / "manifest.json"

    def load_manifest(self) -> Manifest | None:
        """The manifest of the bundle on disk, for an offline start."""
        try:
            manifest = Manifest.from_json(self._manifest_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            _log.warning("bundle.manifest_unreadable", exc_info=True)
            return None
        return manifest if (self.bundle_dir / "bundle_metadata.json").is_file() else None

    def read_files(self, manifest: Manifest) -> dict[str, dict[str, Any]]:
        files: dict[str, dict[str, Any]] = {}
        for preset in manifest.presets:
            path = self.bundle_dir / preset_file(preset)
            try:
                files[preset_file(preset)] = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                _log.warning("bundle.preset_unreadable", extra={"preset": preset.ref})
        return files

    def write(self, rendered: RenderedBundle) -> None:
        """Write the bundle and swap it in. Orca still has to reload it."""
        self._storage.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(self._staging, ignore_errors=True)
        self._staging.mkdir(parents=True)
        for folder in _FOLDER.values():
            (self._staging / folder).mkdir()
        _write_json(
            self._staging / "bundle_metadata.json",
            {
                "id": BUNDLE_ID,
                "name": "Pluraprint",
                "version": rendered.manifest.revision,
                "description": "Printers, qualities and materials from Pluraprint.",
                "author": f"Pluraprint plugin {__version__}",
                "updated_time": int(time.time()),
            },
        )
        for relative, content in rendered.files.items():
            _write_json(self._staging / relative, content)

        self.bundle_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(self._previous, ignore_errors=True)
        if self.bundle_dir.exists():
            self.bundle_dir.rename(self._previous)
        try:
            self._staging.rename(self.bundle_dir)
        except OSError:
            if self._previous.exists() and not self.bundle_dir.exists():
                self._previous.rename(self.bundle_dir)
            raise
        shutil.rmtree(self._previous, ignore_errors=True)
        _write_text(self._manifest_path, rendered.manifest.to_json())


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    _write_text(path, json.dumps(value, ensure_ascii=False, indent=2))


def _write_text(path: Path, text: str) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text + "\n", encoding="utf-8")
    temporary.replace(path)
