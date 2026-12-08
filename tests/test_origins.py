from __future__ import annotations

import pytest

from pluraprint_orcaslicer.bundle import render
from pluraprint_orcaslicer.contracts import Bundle
from pluraprint_orcaslicer.manifest import Manifest
from pluraprint_orcaslicer.origins import (
    default_process,
    marked_ref,
    process_origin,
    ref_line,
    with_ref_line,
)
from tests.conftest import preset

X1C = "machine:BAMBU_LAB_X1C:0.4"


@pytest.mark.parametrize(
    ("notes", "ref"),
    [
        ("pluraprint-ref: material:7:any:X", "material:7:any:X"),
        ("Runs hot.\npluraprint-ref: quality:5:X", "quality:5:X"),
        # Orca hands notes back with newlines escaped.
        ("Runs hot.\\npluraprint-ref: quality:5:X", "quality:5:X"),
        ("Copied twice.\npluraprint-ref: a\npluraprint-ref: b", "b"),
        ("No line here.", None),
        ("", None),
        (None, None),
    ],
)
def test_marked_ref(notes: str | None, ref: str | None) -> None:
    assert marked_ref(notes) == ref


def test_with_ref_line_replaces_an_earlier_line() -> None:
    notes = with_ref_line("Runs hot.\npluraprint-ref: old", "new")

    assert notes == "Runs hot.\npluraprint-ref: new"
    assert with_ref_line("", "new") == ref_line("new")


def test_the_printers_default_process_is_its_baseline(manifest: Manifest) -> None:
    machine = preset(manifest, "machine", X1C)

    origin = process_origin(manifest, "My own quality", None, machine)

    assert origin is not None
    assert origin.how == "default"
    assert origin.preset == default_process(manifest, machine)
    assert X1C in origin.preset.default_on


def test_a_process_copy_is_found_by_its_ref_line(manifest: Manifest) -> None:
    machine = preset(manifest, "machine", X1C)
    standard = preset(manifest, "process", "quality:5:BAMBU_LAB_X1C:0.4")

    origin = process_origin(manifest, "Mine", f"Faster.\n{ref_line(standard.ref)}", machine)

    assert origin is not None
    assert (origin.preset, origin.how) == (standard, "copy")


def test_the_bundle_names_each_preset_in_its_notes(bundle_doc: Bundle) -> None:
    files = render(bundle_doc).files

    process = files["process/0.20mm Standard.json"]
    filament = files["filament/PLA Red.json"]
    assert marked_ref(process["notes"]) == "quality:5:BAMBU_LAB_X1C:0.4"
    assert filament["filament_notes"] == [ref_line("material:7:color:13:BAMBU_LAB_X1C:0.4")]
    assert "printer_notes" not in files["machine/Bambu Lab X1C 0.4.json"]
