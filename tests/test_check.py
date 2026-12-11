from __future__ import annotations

from dataclasses import replace

import pytest

from pluraprint_orcaslicer.bundle import render
from pluraprint_orcaslicer.check import Problem, check, failure_message
from pluraprint_orcaslicer.contracts import Bundle
from pluraprint_orcaslicer.manifest import Manifest
from tests.conftest import full, selection


def problems(manifest: Manifest, *, require_check: bool = True, **overrides: str) -> list[Problem]:
    return check(selection(**overrides).read, manifest, require_check=require_check)


def codes(found: list[Problem]) -> list[tuple[str, int | None]]:
    return [(problem.code, problem.slot) for problem in found]


def unavailable(manifest: Manifest, ref: str, reason: str | None = None) -> Manifest:
    presets = tuple(
        replace(p, available=False, unavailable_reason=reason) if p.ref == ref else p
        for p in manifest.presets
    )
    return Manifest(manifest.revision, manifest.orca_version, manifest.rendering, presets)


def test_a_pluraprint_selection_has_no_problems(manifest: Manifest) -> None:
    assert problems(manifest) == []


def test_printer_not_pluraprint(manifest: Manifest) -> None:
    found = problems(manifest, printer_settings_id="Bambu Lab X1 Carbon 0.4 nozzle")

    assert codes(found) == [("printer_not_pluraprint", None)]
    assert found[0].message == "Choose a Pluraprint printer. This one isn't set up in Pluraprint."


def test_any_process_is_allowed_on_a_pluraprint_printer(manifest: Manifest) -> None:
    # It is compared with the printer's default process, and needs no slicing check.
    assert problems(manifest, print_settings_id="My own quality") == []


def test_without_a_pluraprint_printer_only_the_printer_is_named(manifest: Manifest) -> None:
    found = problems(manifest, printer_settings_id="Generic", print_settings_id="Mine")

    assert codes(found)[0] == ("printer_not_pluraprint", None)
    assert ("process_not_pluraprint", None) not in codes(found)


def test_a_copy_saved_from_a_pluraprint_filament_is_that_filament(manifest: Manifest) -> None:
    found = problems(
        manifest,
        filament_settings_id=f'"My PLA";"{full("PETG Any color")}"',
        filament_notes='"Hot.\\npluraprint-ref: material:7:color:13:BAMBU_LAB_X1C:0.4";""',
    )

    assert found == []


def test_filament_not_pluraprint(manifest: Manifest) -> None:
    found = problems(manifest, filament_settings_id=f'"{full("PLA Red")}";"Generic PLA"')

    assert codes(found) == [("filament_not_pluraprint", 2)]
    assert found[0].message == (
        "Filament 2: choose a Pluraprint filament, or one you saved from one."
    )


def test_unparsable_filament_list_is_one_unknown_filament(manifest: Manifest) -> None:
    found = problems(manifest, filament_settings_id='"PLA')

    assert codes(found) == [("filament_not_pluraprint", 1)]


@pytest.mark.parametrize(
    ("ref", "code", "slot"),
    [
        ("machine:BAMBU_LAB_X1C:0.4", "printer_unavailable", None),
        ("quality:5:BAMBU_LAB_X1C:0.4", "process_unavailable", None),
        ("material:8:any:BAMBU_LAB_X1C:0.4", "filament_unavailable", 2),
    ],
)
def test_unavailable_presets(manifest: Manifest, ref: str, code: str, slot: int | None) -> None:
    found = problems(unavailable(manifest, ref))

    assert codes(found) == [(code, slot)]
    assert "can't be used now. It's no longer offered." in found[0].message


def test_unavailable_reason_is_shown(manifest: Manifest) -> None:
    found = problems(unavailable(manifest, "machine:BAMBU_LAB_X1C:0.4", "Retired for repairs."))

    assert found[0].message == "Bambu Lab X1C 0.4 can't be used now. Retired for repairs."


def test_presets_not_for_the_printer(manifest: Manifest) -> None:
    found = problems(manifest, printer_settings_id=full("Prusa MK4- 0.4"))

    assert codes(found) == [("process_not_for_printer", None), ("filament_not_for_printer", 2)]
    assert found[0].message == (
        "0.20mm Standard isn't offered for Prusa MK4- 0.4. Choose another process preset."
    )
    assert found[1].message == "Filament 2: PETG Any color isn't loaded on any Prusa MK4- 0.4."


@pytest.mark.parametrize(
    ("overrides", "slot", "message"),
    [
        ({"layer_height": "0.3"}, None, "Layer height above 0.28 mm isn't allowed."),
        ({"layer_height": "0.05"}, None, "Layer height below 0.08 mm isn't allowed."),
        (
            {"nozzle_temperature": "250,240"},
            1,
            "Filament 1: Nozzle temperature above 230 °C isn't allowed.",
        ),
        (
            {"filament_type": "PLA;PLA"},
            2,
            "Filament 2: Filament type “PLA” isn't allowed here.",
        ),
    ],
)
def test_limit_exceeded(
    manifest: Manifest, overrides: dict[str, str], slot: int | None, message: str
) -> None:
    found = check(selection(**overrides).read, manifest)

    assert found == [Problem("limit_exceeded", message, slot)]


def test_limits_read_the_last_value_for_later_slots(manifest: Manifest) -> None:
    # Orca repeats the last item for slots past the end of a list.
    found = problems(manifest, nozzle_temperature="250", filament_type="PETG")

    assert codes(found) == [("limit_exceeded", 1)]


def test_limits_skip_missing_and_non_numeric_values(manifest: Manifest) -> None:
    config = selection(layer_height="nil").config
    read = {key: value for key, value in config.items() if key != "nozzle_temperature"}.get

    assert check(read, manifest) == []


def test_percent_limits_have_no_space(bundle_doc: Bundle) -> None:
    process = bundle_doc["presets"][2]
    assert process["kind"] == "process"
    process["limits"] = [
        {
            "key": "sparse_infill_density",
            "label": "Infill",
            "min": None,
            "max": 50,
            "allowed": None,
            "unit": "%",
        }
    ]
    manifest = render(bundle_doc).manifest

    found = problems(manifest, sparse_infill_density="60%")

    assert [p.message for p in found] == ["Infill above 50% isn't allowed."]


def test_check_removed(manifest: Manifest) -> None:
    assert codes(problems(manifest, slicing_pipeline_plugin="")) == [("check_removed", None)]
    assert problems(manifest, slicing_pipeline_plugin="", require_check=False) == []


def test_problems_are_ordered_most_fundamental_first(manifest: Manifest) -> None:
    found = problems(
        unavailable(manifest, "quality:5:BAMBU_LAB_X1C:0.4"),
        printer_settings_id="Someone else's printer",
        filament_settings_id=f'"Generic PLA";"{full("PETG Any color")}"',
        filament_type="PLA;PLA",
        slicing_pipeline_plugin="",
    )

    assert codes(found) == [
        ("printer_not_pluraprint", None),
        ("process_unavailable", None),
        ("filament_not_pluraprint", 1),
        ("limit_exceeded", 2),
        ("check_removed", None),
    ]


def test_failure_message() -> None:
    first = Problem("check_removed", "First.")
    second = Problem("printer_not_pluraprint", "Second.")

    assert failure_message([first]) == "First."
    assert failure_message([first, second, second]) == "First. (2 more in the Pluraprint panel)"
