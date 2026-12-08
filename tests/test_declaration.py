from __future__ import annotations

from dataclasses import replace

import pytest

from pluraprint_orcaslicer.__about__ import __version__
from pluraprint_orcaslicer.contracts import ChannelPerson, ChannelSession
from pluraprint_orcaslicer.declaration import (
    REFUSED_PROCESS_SETTINGS,
    DeclarationError,
    Refusal,
    declaration,
    filament_slots,
    is_refused_process_setting,
    matching_request,
    refusals,
    tweaks,
)
from pluraprint_orcaslicer.manifest import Manifest
from pluraprint_orcaslicer.origins import ref_line
from pluraprint_orcaslicer.selection import PresetEdits, Selection
from tests.conftest import (
    BASE_FILAMENT,
    BASE_PROCESS,
    full,
    in_use,
    preset,
    schema_errors,
    selection,
)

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
    edited = in_use(process={"layer_height": "0.16"}, filaments={1: {"nozzle_temperature": "225"}})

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


def test_tweaks_are_every_change_from_the_pluraprint_presets(manifest: Manifest) -> None:
    chosen = selection(filament_settings_id=f'"{full("PLA Red")}";"{full("PLA Red")}"')
    edited = in_use(
        replace(chosen, machine_edits=PresetEdits("m", (("nozzle_diameter", "0.6"),))),
        process={
            "layer_height": "0.16",
            "slicing_pipeline_plugin": "",
            "inherits": "Other",
            "notes": "mine",
            "updated_time": "1800000000",
        },
        filaments={2: {"nozzle_temperature": "225"}},
    )

    # Each slot on its own: only the second slot changed its filament.
    assert tweaks(edited, manifest) == [
        {"scope": "machine", "slot": None, "key": "nozzle_diameter", "value": "0.6"},
        {"scope": "process", "slot": None, "key": "layer_height", "value": "0.16"},
        {"scope": "filament", "slot": 2, "key": "nozzle_temperature", "value": "225"},
    ]


def test_a_saved_copy_is_sent_as_its_pluraprint_preset_with_changes(manifest: Manifest) -> None:
    red = preset(manifest, "filament", "material:7:color:13:BAMBU_LAB_X1C:0.4")
    chosen = selection(filament_settings_id=f'"My hot PLA";"{full("PETG Any color")}"')
    edited = in_use(
        chosen,
        filaments={1: {"nozzle_temperature": "230", "filament_notes": ref_line(red.ref)}},
    )
    # The copy is compared with the Pluraprint filament it was saved from.
    edited = replace(
        edited,
        baselines={**edited.baselines, ("filament", red.full_name): BASE_FILAMENT},
    )

    assert matching_request(edited, manifest)["filaments"][0]["ref"] == red.ref
    assert tweaks(edited, manifest) == [
        {"scope": "filament", "slot": 1, "key": "nozzle_temperature", "value": "230"}
    ]


def test_any_process_is_compared_with_the_printers_default(manifest: Manifest) -> None:
    standard = preset(manifest, "process", "quality:5:BAMBU_LAB_X1C:0.4")
    chosen = selection(print_settings_id="My fine quality")
    edited = in_use(chosen, process={"layer_height": "0.08"})
    edited = replace(edited, baselines={("process", standard.full_name): BASE_PROCESS})

    assert matching_request(edited, manifest)["process"] == standard.ref
    assert tweaks(edited, manifest) == [
        {"scope": "process", "slot": None, "key": "layer_height", "value": "0.08"}
    ]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"printer_settings_id": "Generic printer"}, "Choose a Pluraprint printer"),
        ({"filament_settings_id": f'"{full("PLA Red")}";"Generic PLA"'}, "Filament 2 isn't"),
        ({"filament_settings_id": ""}, "Choose a Pluraprint filament"),
    ],
)
def test_matching_request_refuses_other_presets(
    manifest: Manifest, overrides: dict[str, str], message: str
) -> None:
    with pytest.raises(DeclarationError, match=message):
        matching_request(selection(**overrides), manifest)


# -- What the server refuses ---------------------------------------------------------------


def test_nothing_is_refused_without_changes(ready_selection: Selection, manifest: Manifest) -> None:
    assert refusals(in_use(ready_selection), manifest) == []


def test_printer_changes_are_refused() -> None:
    edited = replace(selection(), machine_edits=PresetEdits("m", (("print_host", "10.0.0.5"),)))

    assert refusals(edited, None) == [
        Refusal(
            "printer_changed",
            "Pluraprint uses its own printer settings. Revert your printer changes to send.",
        )
    ]


def test_printer_preset_identity_is_not_a_change() -> None:
    edited = replace(
        selection(), machine_edits=PresetEdits("m", (("name", "Mine"), ("printer_agent", "")))
    )

    assert refusals(edited, None) == []


@pytest.mark.parametrize(
    ("key", "refused"),
    [
        ("post_process", True),
        ("filename_format", True),
        ("machine_start_gcode", True),
        ("high_precision_gcode", True),
        ("process_change_extrusion_role_gcode", True),
        ("start_end_points", True),
        ("layer_height", False),
        ("gcode_comments", False),
        ("enable_support", False),
    ],
)
def test_refused_process_settings_mirror_the_server(key: str, refused: bool) -> None:
    assert is_refused_process_setting(key) is refused


def test_refused_process_changes_are_named(manifest: Manifest) -> None:
    edited = in_use(
        process={
            "layer_height": "0.16",
            "post_process": "/usr/bin/evil",
            "filename_format": "{input_filename_base}.gcode",
        }
    )

    assert refusals(edited, manifest) == [
        Refusal(
            "process_setting_refused",
            "Pluraprint doesn't take filename_format, post_process from OrcaSlicer. "
            "Use the Pluraprint process preset's value to send.",
        )
    ]


def test_many_refused_process_changes_are_counted(manifest: Manifest) -> None:
    keys = ("a_gcode", "b_gcode", "c_gcode", "d_gcode", "post_process")
    edited = in_use(process=dict.fromkeys(keys, "x"))

    (refusal,) = refusals(edited, manifest)
    assert "a_gcode, b_gcode, c_gcode and 2 more" in refusal.message


def test_refused_patterns_are_one_constant() -> None:
    assert "post_process" in REFUSED_PROCESS_SETTINGS
    assert "*_gcode" in REFUSED_PROCESS_SETTINGS


@pytest.mark.parametrize(("plates", "refused"), [(None, False), ((2,), False), ((2, 2), False)])
def test_one_plate_or_every_plate_is_accepted(
    plates: tuple[int, ...] | None, refused: bool
) -> None:
    assert bool(refusals(replace(selection(), plates=plates), None)) is refused


def test_a_subset_of_plates_is_refused() -> None:
    assert refusals(replace(selection(), plates=(1, 2)), None) == [
        Refusal(
            "plates_refused",
            "Pluraprint prints one plate or every plate. Choose one plate, or send them all.",
        )
    ]


def test_one_plate_is_declared(manifest: Manifest, person: ChannelPerson) -> None:
    declared = declaration(
        selection=replace(selection(), plates=(2, 2)),
        manifest=manifest,
        person=person,
        orca_version="2.5.3",
        project_sha256=SHA256,
    )

    assert declared["plates"] == [2]
    assert schema_errors("ProjectDeclaration", declared) == []


def test_a_refused_selection_is_never_declared(manifest: Manifest, person: ChannelPerson) -> None:
    edited = replace(selection(), machine_edits=PresetEdits("m", (("nozzle_diameter", "0.6"),)))

    with pytest.raises(DeclarationError, match="its own printer settings"):
        declaration(
            selection=edited,
            manifest=manifest,
            person=person,
            orca_version="2.5.3",
            project_sha256=SHA256,
        )
