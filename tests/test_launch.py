from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pluraprint_orcaslicer.constants import LAUNCH_FILE, LAUNCH_FILE_ENV
from pluraprint_orcaslicer.launch import LaunchError, launch_path, parse_launch, read_launch

DAMAGED = "damaged"
INVALID_SERVER = "invalid server address"


def with_changes(document: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """``document`` with ``section.field`` changes, given as ``section__field=value``."""
    changed = json.loads(json.dumps(document))
    for path, value in changes.items():
        *parents, name = path.split("__")
        target = changed
        for parent in parents:
            target = target[parent]
        target[name] = value
    return changed


def test_parse_launch_accepts_a_valid_document(launch_doc: dict[str, Any]) -> None:
    launch = parse_launch(launch_doc)

    assert launch.mode == "managed"
    assert launch.origin == "https://print.example.edu"
    assert launch.instance_name == "Example Makerspace"
    assert launch.channel_url == "http://127.0.0.1:47615"
    assert launch.channel_key == launch_doc["channel"]["key"]


def test_parse_launch_normalizes_addresses(launch_doc: dict[str, Any]) -> None:
    launch = parse_launch(
        with_changes(
            launch_doc,
            mode="connected",
            instance__origin="http://print.example.edu:8080/app/?x=1",
            instance__name="",
            channel__url="http://127.0.0.1:47615/",
        )
    )

    assert launch.mode == "connected"
    assert launch.origin == "http://print.example.edu:8080"
    assert launch.instance_name is None
    assert launch.channel_url is None  # User mode never uses Desktop's channel.


def test_a_kiosk_channel_drops_its_trailing_slash(launch_doc: dict[str, Any]) -> None:
    launch = parse_launch(with_changes(launch_doc, channel__url="http://127.0.0.1:47615/"))

    assert launch.channel_url == "http://127.0.0.1:47615"


def test_a_connected_launch_needs_no_channel(launch_doc: dict[str, Any]) -> None:
    document = {key: value for key, value in launch_doc.items() if key != "channel"}

    launch = parse_launch({**document, "mode": "connected"})

    assert launch.mode == "connected"
    assert launch.origin == "https://print.example.edu"
    assert launch.instance_name == "Example Makerspace"
    assert (launch.channel_url, launch.channel_key) == (None, None)


@pytest.mark.parametrize("channel", [None, "http://127.0.0.1:47615", {"url": "https://x"}])
def test_a_connected_launch_ignores_any_channel(
    launch_doc: dict[str, Any], channel: object
) -> None:
    launch = parse_launch({**launch_doc, "mode": "connected", "channel": channel})

    assert launch.channel_url is None
    assert launch.channel_key is None


def test_a_managed_launch_needs_its_channel(launch_doc: dict[str, Any]) -> None:
    document = {key: value for key, value in launch_doc.items() if key != "channel"}

    with pytest.raises(LaunchError, match=DAMAGED):
        parse_launch(document)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"protocol": 2}, "doesn't match Pluraprint Desktop"),
        ({"mode": "kiosk"}, DAMAGED),
        ({"instance": None}, DAMAGED),
        ({"channel": "http://127.0.0.1:47615"}, DAMAGED),
        ({"channel__url": "https://127.0.0.1:47615"}, DAMAGED),
        ({"channel__url": "http://localhost:47615"}, DAMAGED),
        ({"channel__url": "http://192.168.1.20:47615"}, DAMAGED),
        ({"channel__url": "http://127.0.0.1"}, DAMAGED),
        ({"channel__url": "http://127.0.0.1:99999"}, DAMAGED),
        ({"channel__url": 47615}, DAMAGED),
        ({"channel__key": "too-short"}, DAMAGED),
        ({"channel__key": "x" * 42 + "!"}, DAMAGED),
        ({"channel__key": None}, DAMAGED),
        ({"instance__origin": 42}, DAMAGED),
        ({"instance__origin": "ftp://print.example.edu"}, INVALID_SERVER),
        ({"instance__origin": "print.example.edu"}, INVALID_SERVER),
        ({"instance__origin": "https://"}, INVALID_SERVER),
        ({"instance__origin": "https://admin@print.example.edu"}, INVALID_SERVER),
        ({"instance__origin": "https://:secret@print.example.edu"}, INVALID_SERVER),
        ({"instance__origin": "https://[::1"}, INVALID_SERVER),
        ({"instance__origin": "https://print.example.edu:70000"}, INVALID_SERVER),
    ],
)
def test_parse_launch_rejects(
    launch_doc: dict[str, Any], changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(LaunchError, match=message):
        parse_launch(with_changes(launch_doc, **changes))


def test_parse_launch_rejects_a_document_that_is_not_an_object() -> None:
    with pytest.raises(LaunchError, match=DAMAGED):
        parse_launch(["protocol", 1])


def test_repr_hides_the_channel_key(launch_doc: dict[str, Any]) -> None:
    launch = parse_launch(launch_doc)

    assert launch_doc["channel"]["key"] not in repr(launch)
    assert "channel_url='http://127.0.0.1:47615'" in repr(launch)


def test_read_launch_reads_the_file(tmp_path: Path, launch_doc: dict[str, Any]) -> None:
    path = tmp_path / LAUNCH_FILE
    path.write_text(json.dumps(launch_doc), encoding="utf-8")

    assert read_launch(path).origin == "https://print.example.edu"


def test_read_launch_explains_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(LaunchError, match="Open it from Pluraprint Desktop"):
        read_launch(tmp_path / LAUNCH_FILE)


def test_read_launch_explains_an_unreadable_file(tmp_path: Path) -> None:
    with pytest.raises(LaunchError, match="can't be read"):
        read_launch(tmp_path)  # A folder, not a file.


def test_read_launch_rejects_damaged_json(tmp_path: Path) -> None:
    path = tmp_path / LAUNCH_FILE
    path.write_text('{"protocol": 1,', encoding="utf-8")

    with pytest.raises(LaunchError, match=DAMAGED):
        read_launch(path)


def test_launch_path_is_in_the_storage_folder(tmp_path: Path) -> None:
    assert launch_path(tmp_path) == tmp_path / LAUNCH_FILE


def test_launch_path_can_be_overridden(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    override = tmp_path / "elsewhere" / "launch.json"
    monkeypatch.setenv(LAUNCH_FILE_ENV, str(override))

    assert launch_path(tmp_path / "storage") == override
