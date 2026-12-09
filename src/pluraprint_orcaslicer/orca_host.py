"""``Host`` on OrcaSlicer 2.5's ``orca`` module.

Every call into Orca's plugin API lives here. Threading rules (from Orca's bindings):

- ``preset_bundle()``, ``plater()``, ``app_info()`` and ``export_3mf_copy()`` belong to the UI
  thread; the app calls them only from panel messages, which Orca delivers there.
- ``preset.bundles.reload_local()`` and ``ui.push_notification()`` marshal to the UI thread
  and block the caller until it has run them; the app calls them from its worker.
- ``ui.create_dock_panel()``, ``ui.create_window()`` and their handles' ``post()``, ``close()``
  and ``is_open()`` may be called from any thread: creation, posts and closes are queued to the
  UI thread in order. Both files the new pane or window under the plugin that is running on the
  calling thread, which is how Orca closes it when the plugin unloads (and remembers a pane's
  layout), so the app opens them only from its own threads or from Orca's calls into the
  plugin, never from a bare UI callback such as a notification link or ``queue_on_main``.
- A panel's or window's ``on_message`` and ``on_close`` and a notification's ``on_click`` run on
  the UI thread (``src/slic3r/plugin/host/PluginHostUi.cpp``).
- ``printer_address()`` reads the preset bundle, so it belongs to the UI thread too; the printer
  agent calls it from ``start_discovery``, which Orca calls there.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Collection
from pathlib import Path, PurePath
from typing import Any

import orca  # Exists only inside OrcaSlicer; see stubs/orca.

from pluraprint_orcaslicer.agent import PrinterAddress
from pluraprint_orcaslicer.constants import PLUGIN_KEY
from pluraprint_orcaslicer.host import MessageHandler, NotificationLevel
from pluraprint_orcaslicer.selection import (
    PresetEdits,
    PresetKey,
    SelectedPreset,
    Selection,
    Settings,
)

PANEL_TITLE = "Pluraprint"
#: The panel opens as a compact bar under the 3D view; the person can dock it at a side or float
#: it, and Orca restores where they left it. Sizes are in DIPs; a bottom dock uses the height.
PANEL_DOCK = "bottom"
PANEL_WIDTH = 720
PANEL_HEIGHT = 92
#: The job window, in DIPs; Orca centers it on its main window.
WINDOW_WIDTH = 900
WINDOW_HEIGHT = 700

_LEVELS = {
    "info": "RegularNotificationLevel",
    "warning": "WarningNotificationLevel",
    "error": "ErrorNotificationLevel",
}


class _DockPanel:
    def __init__(self, handle: Any) -> None:
        self._handle = handle

    def post(self, message: dict[str, Any]) -> None:
        self._handle.post(message)

    def show(self) -> None:
        self._handle.show()

    def hide(self) -> None:
        self._handle.hide()

    def is_open(self) -> bool:
        return bool(self._handle.is_open())


class _Window:
    def __init__(self, handle: Any) -> None:
        self._handle = handle

    def post(self, message: dict[str, Any]) -> None:
        self._handle.post(message)

    def close(self) -> None:
        self._handle.close()

    def is_open(self) -> bool:
        return bool(self._handle.is_open())


class OrcaHost:
    def __init__(self, module_file: str) -> None:
        self._module_file = Path(module_file)

    def storage_dir(self) -> Path:
        try:
            return Path(orca.host.plugin.storage())
        except RuntimeError:
            # Outside a plugin callback Orca cannot tell which plugin is asking.
            return self._data_dir() / "orca_plugins" / "plugin_data" / PLUGIN_KEY

    def orca_version(self) -> str:
        return str(orca.host.app_info()["version"])

    def bundle_dir(self, bundle_id: str) -> Path:
        return self._data_dir() / "user" / self._preset_folder() / "_local" / bundle_id

    def read_selection(self, keys: Collection[str]) -> Selection:
        bundle = orca.host.preset_bundle()
        config: dict[str, str] = {}
        for key in keys:
            value = bundle.full_config_value(key)
            if value is not None:
                config[key] = str(value)
        plater = orca.host.plater()
        return Selection(
            config=config,
            machine_edits=_edits(bundle.printers),
            process_preset=_in_use(bundle.prints.get_edited_preset()),
            filament_presets=_filaments_in_use(bundle),
            has_objects=plater.model().object_count() > 0,
            project_dirty=bool(plater.is_project_dirty()),
        )

    def read_presets(self, keys: Collection[PresetKey]) -> dict[PresetKey, Settings]:
        bundle = orca.host.preset_bundle()
        collections = {"process": bundle.prints, "filament": bundle.filaments}
        found: dict[PresetKey, Settings] = {}
        for key in keys:
            kind, name = key
            preset = collections[kind].find_preset(name)
            if preset is not None:
                found[key] = _settings(preset)
        return found

    def export_project(self, path: Path) -> None:
        orca.host.plater().export_3mf_copy(str(path))

    def printer_address(self) -> PrinterAddress:
        """Where the selected machine preset says its printer is. UI thread only."""
        bundle = orca.host.preset_bundle()

        def value(key: str) -> str:
            found = bundle.full_config_value(key)
            return "" if found is None else str(found)

        return PrinterAddress(value("print_host"), value("printhost_port"), value("printer_model"))

    def reload_bundle(self, bundle_id: str) -> None:
        orca.host.preset.bundles.reload_local(bundle_id)

    def open_panel(
        self, html: str, on_message: MessageHandler, on_close: Callable[[], None]
    ) -> _DockPanel:
        handle = orca.host.ui.create_dock_panel(
            html=html,
            title=PANEL_TITLE,
            width=PANEL_WIDTH,
            height=PANEL_HEIGHT,
            on_message=on_message,
            on_close=on_close,
            dock=PANEL_DOCK,
        )
        return _DockPanel(handle)

    def open_window(
        self, html: str, title: str, on_message: MessageHandler, on_close: Callable[[], None]
    ) -> _Window:
        handle = orca.host.ui.create_window(
            html=html,
            title=title,
            width=WINDOW_WIDTH,
            height=WINDOW_HEIGHT,
            on_message=on_message,
            on_close=on_close,
            style=orca.host.ui.WINDOW_MODELESS,
        )
        return _Window(handle)

    def notify(
        self,
        level: NotificationLevel,
        text: str,
        *,
        link: str | None = None,
        on_link: Callable[[], None] | None = None,
    ) -> None:
        levels = orca.host.ui.NotificationLevel
        if link is None or on_link is None:
            orca.host.ui.push_notification(getattr(levels, _LEVELS[level]), text)
            return

        def clicked() -> bool:
            on_link()
            return True  # Close the notification.

        orca.host.ui.push_notification(getattr(levels, _LEVELS[level]), text, link, clicked)

    def open_link(self, url: str) -> bool:
        """Open ``url`` through the system, so its application comes to the front: OrcaSlicer is
        in front and asks for it, which the system honours and a background app can't do."""
        try:
            if sys.platform == "darwin":
                subprocess.run(["/usr/bin/open", url], check=True, timeout=10)  # noqa: S603
            elif sys.platform == "win32":
                os.startfile(url)  # type: ignore[attr-defined]  # noqa: S606
            else:
                subprocess.run(["xdg-open", url], check=True, timeout=10)  # noqa: S603, S607
        except (OSError, subprocess.SubprocessError):
            return False
        return True

    def _data_dir(self) -> Path:
        """Orca's data directory: the parent of ``orca_plugins``, where the plugin is installed."""
        parts = self._module_file.resolve().parts
        if "orca_plugins" not in parts:
            raise RuntimeError(
                "The Pluraprint plugin must be installed in OrcaSlicer's orca_plugins"
            )
        return Path(*parts[: parts.index("orca_plugins")])

    def _preset_folder(self) -> str:
        """The active user's preset folder: ``default`` unless signed in to a cloud account.

        Orca does not let plugins read its configuration, so the folder is read from where
        the loaded user presets live; with none loaded, it is ``default``.
        """
        bundle = orca.host.preset_bundle()
        for collection in (bundle.prints, bundle.filaments, bundle.printers):
            for index in range(collection.size()):
                folder = _user_folder(collection.preset(index).file)
                if folder:
                    return folder
        return "default"


def _user_folder(file: str) -> str | None:
    parts = PurePath(file.replace("\\", "/")).parts if file else ()
    if "user" not in parts:
        return None
    index = parts.index("user")
    return parts[index + 1] if index + 1 < len(parts) else None


def _settings(preset: Any) -> dict[str, str]:
    return {
        key: str(value)
        for key in preset.config_keys()
        if (value := preset.config_value(key)) is not None
    }


def _in_use(preset: Any) -> SelectedPreset:
    return SelectedPreset(name=str(preset.name), settings=_settings(preset))


def _filaments_in_use(bundle: Any) -> tuple[SelectedPreset | None, ...]:
    """Each slot's filament preset; a slot using the preset being edited gets its edits."""
    edited = bundle.filaments.get_edited_preset()
    edited_name = str(edited.name) if edited.is_dirty else None
    in_use: list[SelectedPreset | None] = []
    for preset in bundle.current_filament_presets():
        if preset is None:
            in_use.append(None)
        elif str(preset.name) == edited_name:
            in_use.append(_in_use(edited))
        else:
            in_use.append(_in_use(preset))
    return tuple(in_use)


def _edits(collection: Any) -> PresetEdits | None:
    edited = collection.get_edited_preset()
    if not edited.is_dirty:
        return None
    saved = collection.get_selected_preset()
    changes = [
        (key, value)
        for key in edited.config_keys()
        if (value := edited.config_value(key)) is not None and value != saved.config_value(key)
    ]
    return PresetEdits(name=str(edited.name), changes=tuple(sorted(changes)))
