from __future__ import annotations

from pluraprint_orcaslicer.selection import Selection
from tests.conftest import READY_CONFIG, full


def test_selection_reads_presets_and_colors(ready_selection: Selection) -> None:
    assert ready_selection.printer == full("Bambu Lab X1C 0.4")
    assert ready_selection.process == full("0.20mm Standard")
    assert ready_selection.filaments == [full("PLA Red"), full("PETG Any color")]
    assert ready_selection.colors == ["#D32F2F", "#00AE42"]
    assert ready_selection.read("layer_height") == READY_CONFIG["layer_height"]
    assert ready_selection.read("missing") is None


def test_names_in_use(ready_selection: Selection) -> None:
    assert ready_selection.names_in_use() == {
        full("Bambu Lab X1C 0.4"),
        full("0.20mm Standard"),
        full("PLA Red"),
        full("PETG Any color"),
    }


def test_empty_values_read_as_nothing() -> None:
    selection = Selection(
        config={"printer_settings_id": "", "print_settings_id": "", "filament_settings_id": ""}
    )

    assert selection.printer is None
    assert selection.process is None
    assert selection.filaments == []
    assert selection.colors == []
    assert selection.names_in_use() == set()
