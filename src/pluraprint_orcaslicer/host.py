"""What the plugin needs from OrcaSlicer.

``orca_host.OrcaHost`` implements this on the ``orca`` module; tests use a fake. Keeping the
plugin's logic behind this boundary lets it run and be tested without OrcaSlicer, and keeps
every call into Orca's API in one place, where its threading rules are documented.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any, Literal, Protocol

from pluraprint_orcaslicer.selection import PresetKey, Selection, Settings

MessageHandler = Callable[[Any], None]
NotificationLevel = Literal["info", "warning", "error"]


class Panel(Protocol):
    def post(self, message: dict[str, Any]) -> None:
        """Send a message to the page. Safe from any thread."""
        ...

    def show(self) -> None: ...

    def hide(self) -> None:
        """Hide the panel without closing it; its page keeps running."""
        ...

    def is_open(self) -> bool: ...


class Window(Protocol):
    def post(self, message: dict[str, Any]) -> None:
        """Send a message to whatever page the window shows. Safe from any thread."""
        ...

    def close(self) -> None:
        """Close the window, which calls its ``on_close``. Safe from any thread."""
        ...

    def is_open(self) -> bool: ...


class Host(Protocol):
    def storage_dir(self) -> Path:
        """The plugin's own folder, ``<datadir>/orca_plugins/plugin_data/pluraprint``."""
        ...

    def orca_version(self) -> str:
        """UI thread only."""
        ...

    def bundle_dir(self, bundle_id: str) -> Path:
        """Where Orca loads the local bundle from, for the active preset folder. UI thread only."""
        ...

    def read_selection(self, keys: Collection[str]) -> Selection:
        """The selection, with the resolved values of ``keys``. UI thread only."""
        ...

    def read_presets(self, keys: Collection[PresetKey]) -> Mapping[PresetKey, Settings]:
        """Every setting of each named preset Orca has. UI thread only."""
        ...

    def export_project(self, path: Path) -> None:
        """Write the open project, unsaved edits included, to ``path``. UI thread only."""
        ...

    def reload_bundle(self, bundle_id: str) -> None:
        """Reload a local bundle; blocks until Orca's UI thread has. Not from the UI thread."""
        ...

    def open_panel(
        self, html: str, on_message: MessageHandler, on_close: Callable[[], None]
    ) -> Panel:
        """Open the panel, where the person left it last time. Any thread with the plugin's
        identity: one of the plugin's own threads or an Orca callback into the plugin.

        Orca calls ``on_close`` on its UI thread when the person closes the panel.
        """
        ...

    def open_window(
        self, html: str, title: str, on_message: MessageHandler, on_close: Callable[[], None]
    ) -> Window:
        """Open a modeless window over Orca. Any thread with the plugin's identity, like
        ``open_panel``; Orca creates the window on its UI thread afterwards, and a ``post()``
        made before the page has loaded can be dropped.

        Orca calls ``on_message`` and ``on_close`` on its UI thread.
        """
        ...

    def notify(
        self,
        level: NotificationLevel,
        text: str,
        *,
        link: str | None = None,
        on_link: Callable[[], None] | None = None,
    ) -> None:
        """Show a notification over the 3D view, with an optional link. Not from the slicing thread.

        Orca calls ``on_link`` on its UI thread when the link is clicked, and closes the
        notification.
        """
        ...

    def open_link(self, url: str) -> bool:
        """Open ``url`` with the application that handles its scheme. False when it couldn't."""
        ...
