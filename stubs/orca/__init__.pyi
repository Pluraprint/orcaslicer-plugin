# The parts of OrcaSlicer 2.5's embedded `orca` module this plugin uses. Orca generates
# complete stubs with scripts/generate_orca_python_stubs.py; these are hand-written from the
# v2.5.3 bindings (src/slic3r/plugin) and cover only what the plugin calls.

from collections.abc import Callable
from enum import Enum
from typing import Any, TypeVar

from . import host as host
from . import pages as pages
from . import printer_agent as printer_agent
from . import script as script
from . import slicing as slicing

_T = TypeVar("_T", bound=type)

class PluginResult(Enum):
    Success = 0
    Skipped = 1
    RecoverableError = 2
    FatalError = 3

class ExecutionResult:
    status: PluginResult
    message: str
    data: str
    @staticmethod
    def success(message: str = "", data: str = "") -> ExecutionResult: ...
    @staticmethod
    def skipped(message: str = "") -> ExecutionResult: ...
    @staticmethod
    def failure(status: PluginResult, message: str, data: str = "") -> ExecutionResult: ...

class LifecycleEvent(Enum):
    NewProject = 0
    ProjectOpened = 1
    ProjectClosed = 4
    PresetSelected = 20
    UploadStarted = 28
    PrintJobStarted = 30
    SendJobStarted = 32

class LifecycleEventContext:
    name: str
    msg: str
    device_id: str
    index: int
    dirty: bool

class PythonPluginBase:
    def get_name(self) -> str: ...
    def on_load(self) -> None: ...
    def on_unload(self) -> None: ...
    def on_lifecycle_event(self, event: LifecycleEvent, context: LifecycleEventContext) -> None: ...
    def get_config(self) -> str: ...
    def save_config(self, config: str) -> bool: ...

class base:
    def register_capabilities(self) -> None: ...

def plugin(cls: _T) -> _T: ...
def register_capability(capability: type[PythonPluginBase]) -> None: ...
def request_permissions(
    fs_read: list[str] = ...,
    fs_readwrite: list[str] = ...,
    network_http: list[str] = ...,
    network_socket: list[str] = ...,
    process: list[str] = ...,
    threading: bool = ...,
    network: list[str] = ...,
) -> None: ...

_Callback = Callable[..., Any]
