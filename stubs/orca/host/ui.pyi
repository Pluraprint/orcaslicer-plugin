from collections.abc import Callable
from enum import Enum
from typing import Any

class NotificationLevel(Enum):
    RegularNotificationLevel = 2
    WarningNotificationLevel = 6
    ErrorNotificationLevel = 8

WINDOW_MODELESS: int
WINDOW_MODAL: int

class UiWindow:
    @property
    def id(self) -> int: ...
    def post(self, data: Any) -> None: ...
    def close(self) -> None: ...
    def is_open(self) -> bool: ...

def create_window(
    html: str,
    title: str = ...,
    width: int = ...,
    height: int = ...,
    on_message: Callable[[Any], None] | None = ...,
    on_close: Callable[[], None] | None = ...,
    style: int = ...,
    on_submit: Callable[[Any], None] | None = ...,
) -> UiWindow: ...

class UiDockPanel:
    @property
    def id(self) -> int: ...
    def post(self, data: Any) -> None: ...
    def show(self) -> None: ...
    def hide(self) -> None: ...
    def close(self) -> None: ...
    def is_open(self) -> bool: ...

def create_dock_panel(
    html: str,
    title: str = ...,
    width: int = ...,
    height: int = ...,
    on_message: Callable[[Any], None] | None = ...,
    on_close: Callable[[], None] | None = ...,
    dock: str = ...,
) -> UiDockPanel: ...
def push_notification(
    notification_level: NotificationLevel,
    text: str,
    hyper_text: str = ...,
    on_click: Callable[[], bool | None] | None = ...,
) -> None: ...
def message(text: str, title: str = ..., buttons: str = ..., icon: str = ...) -> str: ...
