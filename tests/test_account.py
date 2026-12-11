from __future__ import annotations

import base64
import hashlib
import json
import stat
import sys
from pathlib import Path
from typing import cast

import pytest

from pluraprint_orcaslicer.account import (
    ADDRESS_FILE,
    CONNECTION_FILE,
    DEVICE_NAME_LENGTH,
    AccountStore,
    AddressError,
    Verifier,
    device_name,
    normalize_address,
    same_origin_link,
    timestamp,
    web_link,
)
from pluraprint_orcaslicer.contracts import ConnectionToken
from tests.conftest import load_fixture, schema_errors

ORIGIN = "https://print.example.edu"


@pytest.fixture
def token_doc() -> ConnectionToken:
    return cast("ConnectionToken", load_fixture("connection-token.json"))


@pytest.mark.parametrize(
    ("typed", "origin"),
    [
        ("print.example.edu", ORIGIN),
        ("  https://print.example.edu  ", ORIGIN),
        ("https://Print.Example.edu/jobs/12?tab=prepare#x", ORIGIN),
        ("https://print.example.edu:8443/", "https://print.example.edu:8443"),
        ("HTTPS://print.example.edu", ORIGIN),
    ],
)
def test_addresses_are_normalized_to_an_https_origin(typed: str, origin: str) -> None:
    assert normalize_address(typed) == origin


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "   ",
        "ftp://print.example.edu",
        "https://",
        "https://admin@print.example.edu",
        "https://:pw@print.example.edu",
        "https://print.example.edu:70000",
        "https://[::1",
        "https://print example.edu",
    ],
)
def test_unusable_addresses_are_refused(typed: str) -> None:
    with pytest.raises(AddressError, match="Pluraprint address"):
        normalize_address(typed)


def test_plain_http_is_refused() -> None:
    with pytest.raises(AddressError, match="https://"):
        normalize_address("http://print.example.edu")


def test_the_verifier_is_random_and_sends_only_its_hash() -> None:
    first, second = Verifier.new(), Verifier.new()

    assert first.value != second.value
    assert len(first.value) == 64
    assert all(c.isalnum() or c in "-_" for c in first.value)
    digest = hashlib.sha256(first.value.encode()).digest()
    assert first.challenge == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    assert len(first.challenge) == 43
    assert first.value not in repr(first)
    assert schema_errors("ConnectionRedeem", {"verifier": first.value}) == []


def test_device_name_is_short_and_printable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("socket.gethostname", lambda: "Adas-MacBook\x07.local")
    assert device_name() == "Adas-MacBook"

    monkeypatch.setattr("socket.gethostname", lambda: "x" * 200)
    assert len(device_name()) == DEVICE_NAME_LENGTH

    monkeypatch.setattr("socket.gethostname", lambda: "")
    monkeypatch.setattr("platform.node", lambda: "")
    assert device_name() == "OrcaSlicer"


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://print.example.edu/jobs/1", True),
        ("https://PRINT.example.edu/jobs/1", True),
        ("http://print.example.edu/jobs/1", False),
        ("https://evil.example.com/jobs/1", False),
        ("https://print.example.edu@evil.example.com/", False),
        ("javascript:alert(1)", False),
        ("file:///etc/passwd", False),
        ("https://print.example.edu:99999/", False),
    ],
)
def test_same_origin_links(url: str, allowed: bool) -> None:
    assert same_origin_link(url, (ORIGIN, None)) is allowed


def test_web_links_allow_https_pages_elsewhere_but_nothing_odd() -> None:
    assert web_link("https://app.example.edu/approve", ORIGIN)
    assert not web_link("http://app.example.edu/approve", ORIGIN)
    assert not web_link("https://user@app.example.edu/approve", ORIGIN)
    assert not web_link("pluraprint-desktop://identify", ORIGIN)


def test_timestamps() -> None:
    assert timestamp("2027-01-15T08:00:00Z") == 1_800_000_000.0
    assert timestamp("2027-01-15T08:00:00") is None  # No zone: unreadable.
    assert timestamp("soon") is None


def test_the_address_is_remembered(tmp_path: Path) -> None:
    store = AccountStore(tmp_path)
    assert store.load_address() is None

    store.save_address(ORIGIN)

    assert AccountStore(tmp_path).load_address() == ORIGIN
    assert json.loads((tmp_path / ADDRESS_FILE).read_text()) == {"origin": ORIGIN}


def test_a_damaged_address_file_is_ignored(tmp_path: Path) -> None:
    (tmp_path / ADDRESS_FILE).write_text("{not json")
    assert AccountStore(tmp_path).load_address() is None

    (tmp_path / ADDRESS_FILE).write_text(json.dumps({"origin": "http://print.example.edu"}))
    assert AccountStore(tmp_path).load_address() is None


def test_the_connection_is_saved_privately_and_read_back(
    tmp_path: Path, token_doc: ConnectionToken
) -> None:
    store = AccountStore(tmp_path)

    saved = store.save_connection(ORIGIN, token_doc)

    path = tmp_path / CONNECTION_FILE
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == [CONNECTION_FILE]  # No temporary left.
    assert token_doc["token"] not in repr(saved)
    loaded = store.load_connection(ORIGIN)
    assert loaded == saved
    assert loaded is not None
    assert loaded.person["name"] == "Ada Lovelace"


def test_a_connection_is_only_used_for_its_own_server(
    tmp_path: Path, token_doc: ConnectionToken
) -> None:
    store = AccountStore(tmp_path)
    store.save_connection(ORIGIN, token_doc)

    assert store.load_connection("https://other.example.edu") is None


@pytest.mark.parametrize(
    "document",
    [
        "{broken",
        json.dumps({"origin": ORIGIN, "token": "not-a-token", "expiresAt": "x", "person": {}}),
        json.dumps({"origin": ORIGIN}),
    ],
)
def test_a_damaged_connection_file_means_signed_out(tmp_path: Path, document: str) -> None:
    (tmp_path / CONNECTION_FILE).write_text(document)

    assert AccountStore(tmp_path).load_connection(ORIGIN) is None


def test_a_token_of_an_unknown_form_is_not_saved(
    tmp_path: Path, token_doc: ConnectionToken
) -> None:
    bad = cast("ConnectionToken", {**token_doc, "token": "Bearer abc"})

    with pytest.raises(ValueError, match="unknown form"):
        AccountStore(tmp_path).save_connection(ORIGIN, bad)
    assert not (tmp_path / CONNECTION_FILE).exists()


def test_signing_out_deletes_the_file(tmp_path: Path, token_doc: ConnectionToken) -> None:
    store = AccountStore(tmp_path)
    store.save_connection(ORIGIN, token_doc)
    store.save_address(ORIGIN)

    store.delete_connection()
    store.delete_connection()  # Already gone: nothing to do.

    assert not (tmp_path / CONNECTION_FILE).exists()
    assert store.load_address() == ORIGIN  # The address stays for the next sign-in.


def test_a_failed_write_leaves_no_temporary_file(
    tmp_path: Path, token_doc: ConnectionToken, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_self: Path, _target: Path) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", refuse)

    with pytest.raises(OSError, match="disk full"):
        AccountStore(tmp_path).save_connection(ORIGIN, token_doc)
    assert list(tmp_path.iterdir()) == []


def test_fixtures_match_the_protocol(token_doc: ConnectionToken) -> None:
    assert schema_errors("ConnectionToken", token_doc) == []
    assert schema_errors("SignIn", load_fixture("sign-in.json")) == []
    assert schema_errors("PersonSession", load_fixture("person-session.json")) == []
    assert schema_errors("Job", load_fixture("job.json")) == []
