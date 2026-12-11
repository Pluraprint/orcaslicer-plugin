"""Shared fixtures: protocol samples, a fake OrcaSlicer host and schema validation."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol, cast

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from pluraprint_orcaslicer.bundle import render
from pluraprint_orcaslicer.constants import BUNDLE_NAME_PREFIX, CHECK_CAPABILITY, LAUNCH_FILE_ENV
from pluraprint_orcaslicer.contracts import Bundle, ChannelSession, ProjectStatus
from pluraprint_orcaslicer.host import MessageHandler, NotificationLevel
from pluraprint_orcaslicer.http import HttpClient, Multipart, ProgressCallback, Response
from pluraprint_orcaslicer.launch import Launch, parse_launch
from pluraprint_orcaslicer.manifest import Kind, Manifest, PresetInfo
from pluraprint_orcaslicer.selection import PresetKey, SelectedPreset, Selection, Settings
from pluraprint_orcaslicer.worker import Task, Worker

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SCHEMA: dict[str, Any] = json.loads((ROOT / "schemas" / "protocol-1.json").read_text("utf-8"))


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class _Validator(Protocol):
    def iter_errors(self, instance: Any) -> Iterable[ValidationError]: ...


def schema_errors(definition: str, instance: Any) -> list[str]:
    """Why ``instance`` does not match ``$defs[definition]`` of the protocol schema."""
    validator = cast(
        "_Validator",
        Draft202012Validator(
            {**SCHEMA, "$ref": f"#/$defs/{definition}"},
            format_checker=Draft202012Validator.FORMAT_CHECKER,
        ),
    )
    return [
        f"{list(error.absolute_path)}: {error.message}" for error in validator.iter_errors(instance)
    ]


def full(name: str) -> str:
    """The name Orca gives a preset of the Pluraprint bundle."""
    return f"{BUNDLE_NAME_PREFIX}{name}"


def preset(manifest: Manifest, kind: Kind, ref: str) -> PresetInfo:
    found = manifest.by_ref(kind, ref)
    assert found is not None, f"{kind} {ref} is not in the manifest"
    return found


#: Resolved settings for a selection Pluraprint accepts, serialized as Orca writes them.
READY_CONFIG: Mapping[str, str] = {
    "printer_settings_id": full("Bambu Lab X1C 0.4"),
    "print_settings_id": full("0.20mm Standard"),
    "filament_settings_id": f'"{full("PLA Red")}";"{full("PETG Any color")}"',
    "filament_colour": "#D32F2F;#00AE42",
    "slicing_pipeline_plugin": CHECK_CAPABILITY,
    "layer_height": "0.2",
    "nozzle_temperature": "220,240",
    "filament_type": "PLA;PETG",
}


def selection(**overrides: str) -> Selection:
    """A selection on a plate with a model, from ``READY_CONFIG`` with ``overrides``."""
    return Selection(config={**READY_CONFIG, **overrides}, has_objects=True)


#: What the Pluraprint process and filaments of ``READY_CONFIG`` set, for comparing.
BASE_PROCESS: Mapping[str, str] = {"layer_height": "0.2", "post_process": ""}
BASE_FILAMENT: Mapping[str, str] = {"nozzle_temperature": "220"}


def in_use(
    chosen: Selection | None = None,
    *,
    process: Mapping[str, str] | None = None,
    filaments: Mapping[int, Mapping[str, str]] | None = None,
) -> Selection:
    """``chosen`` with its presets as they will slice: the Pluraprint presets it names, with
    ``process`` and each 1-based slot's ``filaments`` settings changed."""
    chosen = chosen or selection()
    process_name = chosen.process or ""
    baselines: dict[PresetKey, Settings] = {("process", process_name): BASE_PROCESS}
    baselines.update({("filament", name): BASE_FILAMENT for name in chosen.filaments})
    changed = filaments or {}
    return replace(
        chosen,
        process_preset=SelectedPreset(process_name, {**BASE_PROCESS, **(process or {})}),
        filament_presets=tuple(
            SelectedPreset(name, {**BASE_FILAMENT, **changed.get(index + 1, {})})
            for index, name in enumerate(chosen.filaments)
        ),
        baselines=baselines,
    )


@pytest.fixture(autouse=True)
def _no_launch_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(LAUNCH_FILE_ENV, raising=False)


@pytest.fixture
def launch_doc() -> dict[str, Any]:
    return load_fixture("launch.json")


@pytest.fixture
def launch(launch_doc: dict[str, Any]) -> Launch:
    return parse_launch(launch_doc)


@pytest.fixture
def bundle_doc() -> Bundle:
    return cast("Bundle", load_fixture("bundle.json"))


@pytest.fixture
def session_doc() -> ChannelSession:
    return cast("ChannelSession", load_fixture("session.json"))


@pytest.fixture
def ready_status() -> ProjectStatus:
    return cast("ProjectStatus", load_fixture("project-ready.json"))


@pytest.fixture
def manifest(bundle_doc: Bundle) -> Manifest:
    return render(bundle_doc).manifest


@pytest.fixture
def ready_selection() -> Selection:
    return selection()


# -- Fake OrcaSlicer ----------------------------------------------------------------------


class FakePanel:
    def __init__(self, html: str, on_message: MessageHandler, on_close: Callable[[], None]) -> None:
        self.html = html
        self.on_message = on_message
        self.on_close = on_close
        self.messages: list[dict[str, Any]] = []
        self.open = True
        self.shown = 0
        #: Whether the person can see it; Orca shows a new panel until it is hidden.
        self.visible = True

    def post(self, message: dict[str, Any]) -> None:
        self.messages.append(copy.deepcopy(message))

    def show(self) -> None:
        self.shown += 1
        self.visible = True

    def hide(self) -> None:
        self.visible = False

    def is_open(self) -> bool:
        return self.open

    @property
    def last_state(self) -> dict[str, Any]:
        return next(m for m in reversed(self.messages) if m["type"] == "state")


class FakeWindow:
    def __init__(
        self, html: str, title: str, on_message: MessageHandler, on_close: Callable[[], None]
    ) -> None:
        self.html = html
        self.title = title
        self.on_message = on_message
        self.on_close = on_close
        self.messages: list[dict[str, Any]] = []
        self.open = True

    def post(self, message: dict[str, Any]) -> None:
        self.messages.append(copy.deepcopy(message))

    def close(self) -> None:
        # Orca closes the window later on its UI thread, then calls on_close.
        if self.open:
            self.open = False
            self.on_close()

    def is_open(self) -> bool:
        return self.open

    @property
    def nonce(self) -> str:
        return self.html.split('data-nonce="', 1)[1].split('"', 1)[0]


class FakeHost:
    """``Host`` without OrcaSlicer: records what the app asks of Orca."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.version = "2.5.3"
        self.selection = Selection()
        self.export_error: Exception | None = None
        self.reload_error: Exception | None = None
        self.exported: list[Path] = []
        self.reloads: list[str] = []
        self.notifications: list[tuple[NotificationLevel, str]] = []
        #: Links shown in notifications, by notification text.
        self.links: dict[str, tuple[str, Callable[[], None]]] = {}
        self.panel: FakePanel | None = None
        self.windows: list[FakeWindow] = []
        self.window_error: Exception | None = None
        #: Links opened through the system, and whether opening them works.
        self.opened_links: list[str] = []
        self.links_open = True

    def storage_dir(self) -> Path:
        return self.root / "storage"

    def orca_version(self) -> str:
        return self.version

    def bundle_dir(self, bundle_id: str) -> Path:
        return self.root / "orca" / "user" / "default" / "_local" / bundle_id

    def read_selection(self, keys: Collection[str]) -> Selection:
        # Like Orca, return only the settings asked for.
        config = {key: value for key, value in self.selection.config.items() if key in keys}
        return replace(self.selection, config=config, baselines={})

    def read_presets(self, keys: Collection[PresetKey]) -> dict[PresetKey, Settings]:
        # The selection's baselines stand for the presets Orca has.
        known = self.selection.baselines
        return {key: known[key] for key in keys if key in known}

    def export_project(self, path: Path) -> None:
        if self.export_error is not None:
            raise self.export_error
        path.write_bytes(b"PK\x03\x04 a 3MF project")
        self.exported.append(path)

    def reload_bundle(self, bundle_id: str) -> None:
        if self.reload_error is not None:
            raise self.reload_error
        self.reloads.append(bundle_id)

    def open_panel(
        self, html: str, on_message: MessageHandler, on_close: Callable[[], None]
    ) -> FakePanel:
        self.panel = FakePanel(html, on_message, on_close)
        return self.panel

    def open_window(
        self, html: str, title: str, on_message: MessageHandler, on_close: Callable[[], None]
    ) -> FakeWindow:
        if self.window_error is not None:
            raise self.window_error
        window = FakeWindow(html, title, on_message, on_close)
        self.windows.append(window)
        return window

    def open_link(self, url: str) -> bool:
        self.opened_links.append(url)
        return self.links_open

    @property
    def open_windows(self) -> list[FakeWindow]:
        return [window for window in self.windows if window.open]

    def notify(
        self,
        level: NotificationLevel,
        text: str,
        *,
        link: str | None = None,
        on_link: Callable[[], None] | None = None,
    ) -> None:
        self.notifications.append((level, text))
        if link is not None and on_link is not None:
            self.links[text] = (link, on_link)


@pytest.fixture
def host(tmp_path: Path) -> FakeHost:
    return FakeHost(tmp_path)


class ManualWorker(Worker):
    """A worker that runs nothing until the test says so, on the test's thread."""

    def __init__(self) -> None:
        super().__init__()
        self.tasks: list[Task] = []
        self.later: list[tuple[float, Task]] = []
        self.started = False

    def start(self) -> None:
        self.started = True

    def submit(self, task: Task) -> None:
        if not self.stopped:
            self.tasks.append(task)

    def submit_later(self, delay: float, task: Task) -> None:
        if not self.stopped:
            self.later.append((delay, task))

    def run(self) -> None:
        """Run the queued tasks, and any they queue, but not the delayed ones."""
        while self.tasks:
            self.tasks.pop(0)()

    def run_later(self) -> list[float]:
        """Fire the delayed tasks once, then run the queue; returns their delays."""
        due, self.later = self.later, []
        for _, task in due:
            task()
        self.run()
        return [delay for delay, _ in due]

    def settle(self, rounds: int = 10) -> None:
        """Run until nothing is queued or delayed."""
        for _ in range(rounds):
            self.run()
            if not self.later:
                return
            self.run_later()
        raise AssertionError("the worker kept scheduling work")


# -- Fake HTTP ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Call:
    method: str
    url: str
    headers: Mapping[str, str]
    json_body: Any
    multipart: Multipart | None
    progress: ProgressCallback | None
    timeout: float | None


class FakeHttp(HttpClient):
    """Answers requests from a script of responses and errors, and records them."""

    def __init__(self, *answers: Response | Exception) -> None:
        super().__init__(use_proxies=False)
        self.answers = list(answers)
        self.calls: list[Call] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        json_body: Any = None,
        multipart: Multipart | None = None,
        progress: ProgressCallback | None = None,
        timeout: float | None = None,
    ) -> Response:
        self.calls.append(
            Call(method, url, dict(headers or {}), json_body, multipart, progress, timeout)
        )
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def json_response(
    body: object, status: int = 200, headers: Mapping[str, str] | None = None
) -> Response:
    return Response(status=status, headers=dict(headers or {}), body=json.dumps(body).encode())
