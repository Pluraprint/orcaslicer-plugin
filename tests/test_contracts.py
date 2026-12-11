"""The samples the tests use are real protocol documents, and contracts.py matches the schema."""

from __future__ import annotations

from typing import Any

import pytest
from jsonschema import Draft202012Validator

from pluraprint_orcaslicer import contracts
from tests.conftest import SCHEMA, load_fixture, schema_errors


def test_schema_is_valid() -> None:
    Draft202012Validator.check_schema(SCHEMA)


@pytest.mark.parametrize(
    ("fixture", "definition"),
    [
        ("launch.json", "Launch"),
        ("session.json", "ChannelSession"),
        ("bundle.json", "Bundle"),
        ("project-ready.json", "ProjectStatus"),
    ],
)
def test_fixture_matches_schema(fixture: str, definition: str) -> None:
    assert schema_errors(definition, load_fixture(fixture)) == []


def test_schema_rejects_a_damaged_sample() -> None:
    bundle = load_fixture("bundle.json")
    bundle["presets"][0]["ref"] = "Not A Ref"

    assert schema_errors("Bundle", bundle) != []


OBJECTS = sorted(name for name, schema in SCHEMA["$defs"].items() if "properties" in schema)


@pytest.mark.parametrize("definition", OBJECTS)
def test_contract_fields_match_schema(definition: str) -> None:
    typed_dict: Any = getattr(contracts, definition)
    properties = set(SCHEMA["$defs"][definition]["properties"])

    assert set(typed_dict.__annotations__) == properties


def test_unions_are_published() -> None:
    message = SCHEMA["$defs"]["TabMessage"]

    assert {"pluraprint.station.open", "pluraprint.station.reset"} == {
        variant["properties"]["type"]["const"] for variant in message["oneOf"]
    }
    assert schema_errors("TabMessage", {"type": "pluraprint.station.reset"}) == []
    assert schema_errors("StationPageRequest", {"target": {"kind": "job", "jobId": 7}}) == []


def test_a_connected_launch_has_no_channel() -> None:
    launch = load_fixture("launch.json")
    connected = {key: value for key, value in launch.items() if key != "channel"}

    assert schema_errors("Launch", {**connected, "mode": "connected"}) == []
    assert schema_errors("Launch", {**connected, "mode": "managed"}) != []
