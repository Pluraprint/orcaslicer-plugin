from __future__ import annotations

from dataclasses import replace

import pytest

from pluraprint_orcaslicer.__about__ import __version__
from pluraprint_orcaslicer.contracts import ChannelPerson, ChannelSession
from pluraprint_orcaslicer.declaration import (
    DeclarationError,
    declaration,
    filament_slots,
    matching_request,
    tweaks,
)
from pluraprint_orcaslicer.manifest import Manifest
from pluraprint_orcaslicer.selection import PresetEdits, Selection
from tests.conftest import full, schema_errors, selection

SHA256 = "0123456789abcdef" * 4


@pytest.fixture
def person(session_doc: ChannelSession) -> ChannelPerson:
    person = session_doc["person"]
    assert person is not None
    return person


def test_declaration_matches_the_schema(
    ready_selection: Selection, manifest: Manifest, person: ChannelPerson
) -> None:
    declared = declaration(
        selection=ready_selection,
        manifest=manifest,
        person=person,
        orca_version="2.5.3",
        project_sha256=SHA256,
        edited_from_job_id=12,
        request_id="request-1",
    )

    assert schema_errors("ProjectDeclaration", declared) == []
    assert declared == {
        "protocol": 1,
        "plugin": {"version": __version__},
        "orca": {"version": "2.5.3"},
        "bundleRevision": "rev-2026-12-01",
        "projectSha256": SHA256,
        "machine": "machine:BAMBU_LAB_X1C:0.4",
        "process": "quality:5:BAMBU_LAB_X1C:0.4",
        "filaments": [
            {"slot": 1, "ref": "material:7:color:13:BAMBU_LAB_X1C:0.4", "color": None},
            {"slot": 2, "ref": "material:8:any:BAMBU_LAB_X1C:0.4", "color": "#00AE42"},
        ],
        "tweaks": [],
        "plates": None,
        "person": {"userId": person["userId"], "stationGrants": person["stationGrants"]},
        "requestId": "request-1",
        "editedFromJobId": 12,
    }


def test_declaration_with_tweaks_matches_the_schema(
    manifest: Manifest, person: ChannelPerson
) -> None:
    edited = replace(
        selection(),
        process_edits=PresetEdits(full("0.20mm Standard"), (("layer_height", "0.16"),)),
        filament_edits=PresetEdits(full("PLA Red"), (("nozzle_temperature", "225"),)),
    )

    declared = declaration(
        selection=edited,
        manifest=manifest,
        person=person,
        orca_version="2.5.3",
        project_sha256=SHA256,
    )

    assert schema_errors("ProjectDeclaration", declared) == []
    assert declared["editedFromJobId"] is None
    assert declared["requestId"] is None
    assert len(declared["tweaks"]) == 2


def test_matching_request_matches_the_schema(
    ready_selection: Selection, manifest: Manifest
) -> None:
    request = matching_request(ready_selection, manifest)

    assert schema_errors("MatchingRequest", request) == []
    assert (request["machine"], request["process"]) == (
        "machine:BAMBU_LAB_X1C:0.4",
        "quality:5:BAMBU_LAB_X1C:0.4",
    )


@pytest.mark.parametrize(
    ("colors", "expected"),
    [
        ("#D32F2F;#00AE42", [None, "#00AE42"]),
        ("#d32f2f;#00ae42", [None, "#00AE42"]),
        ("#1E88E5;", ["#1E88E5", None]),
        ("", [None, None]),
    ],
)
def test_filament_color_is_declared_only_when_changed(
    manifest: Manifest, colors: str, expected: list[str | None]
) -> None:
    slots = filament_slots(selection(filament_colour=colors), manifest)

    assert [slot["color"] for slot in slots] == expected


def test_tweaks_leave_out_preset_identity_keys() -> None:
    edited = Selection(
        config={"filament_settings_id": f"{full('PLA Red')};{full('PETG')};{full('PLA Red')}"},
        machine_edits=PresetEdits("m", (("nozzle_diameter", "0.6"), ("name", "Mine"))),
        process_edits=PresetEdits(
            "p",
            (
                ("layer_height", "0.16"),
                ("post_process", "/usr/bin/evil"),
                ("slicing_pipeline_plugin", ""),
                ("inherits", "Other"),
            ),
        ),
        filament_edits=PresetEdits(full("PLA Red"), (("nozzle_temperature", "225"),)),
    )

    assert tweaks(edited) == [
        {"scope": "machine", "slot": None, "key": "nozzle_diameter", "value": "0.6"},
        {"scope": "process", "slot": None, "key": "layer_height", "value": "0.16"},
        {"scope": "filament", "slot": 1, "key": "nozzle_temperature", "value": "225"},
        {"scope": "filament", "slot": 3, "key": "nozzle_temperature", "value": "225"},
    ]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"printer_settings_id": "Generic printer"}, "printer and process"),
        ({"print_settings_id": "Generic process"}, "printer and process"),
        ({"filament_settings_id": f'"{full("PLA Red")}";"Generic PLA"'}, "Filament 2 isn't"),
        ({"filament_settings_id": ""}, "Choose a Pluraprint filament"),
    ],
)
def test_matching_request_refuses_other_presets(
    manifest: Manifest, overrides: dict[str, str], message: str
) -> None:
    with pytest.raises(DeclarationError, match=message):
        matching_request(selection(**overrides), manifest)
