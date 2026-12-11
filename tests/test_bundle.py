from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from pluraprint_orcaslicer.bundle import (
    TOMBSTONE_REASON,
    BundleStore,
    RenderedBundle,
    preset_file,
    render,
)
from pluraprint_orcaslicer.constants import AGENT_ID, BUNDLE_ID, CHECK_CAPABILITY, CHECK_REFERENCE
from pluraprint_orcaslicer.contracts import Bundle
from pluraprint_orcaslicer.manifest import Color, Limit, Manifest
from tests.conftest import full, preset


def names(rendered: RenderedBundle, kind: str) -> list[str]:
    return [p.name for p in rendered.manifest.presets if p.kind == kind]


def with_names(bundle: Bundle, *names: str) -> Bundle:
    changed = copy.deepcopy(bundle)
    for raw, name in zip(changed["presets"], names, strict=False):
        raw["name"] = name
    return changed


def test_render_names_presets_safely_and_uniquely(bundle_doc: Bundle) -> None:
    rendered = render(bundle_doc)

    assert names(rendered, "machine") == ["Bambu Lab X1C 0.4", "Prusa MK4- 0.4"]
    assert names(rendered, "process") == ["0.20mm Standard", "0.20mm Standard (2)"]
    assert names(rendered, "filament") == ["PLA Red", "PETG Any color"]
    assert rendered.manifest.presets[0].full_name == full("Bambu Lab X1C 0.4")
    assert set(rendered.files) == {
        "machine/Bambu Lab X1C 0.4.json",
        "machine/Prusa MK4- 0.4.json",
        "process/0.20mm Standard.json",
        "process/0.20mm Standard (2).json",
        "filament/PLA Red.json",
        "filament/PETG Any color.json",
    }


@pytest.mark.parametrize(
    ("wanted", "expected"),
    [
        ('A<b>:c"d/e\\f|g?h*i\x01', "A-b--c-d-e-f-g-h-i-"),
        ("  Trailing dots...  ", "Trailing dots"),
        ("...", "Unnamed"),
        ("x" * 150, "x" * 100),
    ],
)
def test_render_sanitizes_names(bundle_doc: Bundle, wanted: str, expected: str) -> None:
    assert names(render(with_names(bundle_doc, wanted)), "machine")[0] == expected


def test_render_uniquifies_names_ignoring_case(bundle_doc: Bundle) -> None:
    rendered = render(with_names(bundle_doc, "Printer", "PRINTER"))

    assert names(rendered, "machine") == ["Printer", "PRINTER (2)"]


def test_render_records_what_orca_cannot(bundle_doc: Bundle, manifest: Manifest) -> None:
    machine = preset(manifest, "machine", "machine:BAMBU_LAB_X1C:0.4")
    process = preset(manifest, "process", "quality:5:BAMBU_LAB_X1C:0.4")
    red = preset(manifest, "filament", "material:7:color:13:BAMBU_LAB_X1C:0.4")
    petg = preset(manifest, "filament", "material:8:any:BAMBU_LAB_X1C:0.4")

    assert machine.printers == 3
    assert process.machines == ("machine:BAMBU_LAB_X1C:0.4", "machine:RETIRED:0.4")
    assert process.default_on == ("machine:BAMBU_LAB_X1C:0.4",)
    assert process.limits == (Limit("layer_height", "Layer height", 0.08, 0.28, None, "mm"),)
    assert red.material == "PLA"
    assert red.color == Color(name="Red", hex="#D32F2F")
    assert petg.color is None
    assert petg.limits[0].allowed == ("PETG",)
    assert manifest.revision == bundle_doc["revision"]
    assert manifest.orca_version == "2.5.3"
    assert manifest.rendering == "flattened"


def test_render_strips_keys_the_plugin_owns(bundle_doc: Bundle) -> None:
    files = render(bundle_doc).files
    machine = files["machine/Bambu Lab X1C 0.4.json"]
    process = files["process/0.20mm Standard.json"]

    assert "post_process" not in machine
    assert "post_process" not in process
    assert machine["name"] == "Bambu Lab X1C 0.4"
    assert machine["printer_settings_id"] == "Bambu Lab X1C 0.4"
    assert machine["printable_height"] == "250"
    assert (machine["type"], machine["from"], machine["instantiation"]) == (
        "machine",
        "User",
        "true",
    )
    assert "compatible_printers" not in machine
    assert process["print_settings_id"] == "0.20mm Standard"
    assert process["layer_height"] == "0.2"


def test_render_states_a_version_in_every_preset(bundle_doc: Bundle) -> None:
    # Orca refuses a local bundle whose presets have no version it can parse.
    changed = copy.deepcopy(bundle_doc)
    changed["presets"][0]["settings"]["version"] = "not a version"

    files = render(changed).files

    assert {content["version"] for content in files.values()} == {"2.5.3"}


def test_render_keeps_the_print_host(bundle_doc: Bundle) -> None:
    """Orca's own Print without printer agents reaches the server's print host and is refused."""
    machine = render(bundle_doc).files["machine/Bambu Lab X1C 0.4.json"]

    assert machine["host_type"] == "octoprint"
    assert machine["print_host"] == "https://print.example.edu/api/slicing/v1/orca/print-host"
    assert machine["printer_agent"] == "pluraprint"


def test_render_ties_processes_and_filaments_to_full_machine_names(bundle_doc: Bundle) -> None:
    files = render(bundle_doc).files

    # The process's unknown machine ref is dropped.
    assert files["process/0.20mm Standard.json"]["compatible_printers"] == [
        full("Bambu Lab X1C 0.4")
    ]
    assert files["process/0.20mm Standard (2).json"]["compatible_printers"] == [
        full("Prusa MK4- 0.4")
    ]
    assert files["filament/PLA Red.json"]["compatible_printers"] == [
        full("Bambu Lab X1C 0.4"),
        full("Prusa MK4- 0.4"),
    ]
    assert files["filament/PLA Red.json"]["compatible_prints"] == []
    # Orca refuses the key on any other kind.
    assert "compatible_prints" not in files["process/0.20mm Standard.json"]
    assert files["filament/PLA Red.json"]["filament_settings_id"] == "PLA Red"


def test_render_points_processes_at_the_slicing_check(bundle_doc: Bundle) -> None:
    files = render(bundle_doc).files

    for path in ("process/0.20mm Standard.json", "process/0.20mm Standard (2).json"):
        assert files[path]["slicing_pipeline_plugin"] == [CHECK_CAPABILITY]
        assert files[path]["plugins"] == [CHECK_REFERENCE]
    assert "slicing_pipeline_plugin" not in files["filament/PLA Red.json"]
    assert "plugins" not in files["machine/Bambu Lab X1C 0.4.json"]


def test_render_routes_machines_through_the_printer_agent(bundle_doc: Bundle) -> None:
    changed = copy.deepcopy(bundle_doc)
    for raw in changed["presets"]:
        raw["settings"]["printer_agent"] = "moonraker"
    files = render(changed).files

    assert files["machine/Bambu Lab X1C 0.4.json"]["printer_agent"] == AGENT_ID
    assert files["machine/Prusa MK4- 0.4.json"]["printer_agent"] == AGENT_ID
    assert "printer_agent" not in files["process/0.20mm Standard.json"]
    assert "printer_agent" not in files["filament/PLA Red.json"]


def without(bundle: Bundle, ref: str) -> Bundle:
    changed = copy.deepcopy(bundle)
    changed["presets"] = [p for p in changed["presets"] if p["ref"] != ref]
    changed["revision"] = "rev-2"
    return changed


def test_render_keeps_presets_in_use_as_tombstones(bundle_doc: Bundle) -> None:
    first = render(bundle_doc)

    second = render(
        without(bundle_doc, "material:7:color:13:BAMBU_LAB_X1C:0.4"),
        previous=first.manifest,
        previous_files=first.files,
        in_use={full("PLA Red"), full("Bambu Lab X1C 0.4")},
    )

    tombstone = second.manifest.find("filament", full("PLA Red"))
    assert tombstone is not None
    assert not tombstone.available
    assert tombstone.unavailable_reason == TOMBSTONE_REASON
    assert second.files["filament/PLA Red.json"] == first.files["filament/PLA Red.json"]
    assert second.manifest.revision == "rev-2"


def test_tombstones_from_an_older_plugin_are_made_valid_for_orca(bundle_doc: Bundle) -> None:
    first = render(bundle_doc)
    # What plugin 0.1.0 wrote: no version, and compatible_prints on every kind.
    older: dict[str, dict[str, Any]] = {
        path: {
            **{key: value for key, value in content.items() if key != "version"},
            "compatible_prints": [],
        }
        for path, content in first.files.items()
    }
    gone = copy.deepcopy(bundle_doc)
    gone["presets"] = [p for p in gone["presets"] if p["kind"] != "process"]
    gone["revision"] = "rev-2"

    second = render(
        gone,
        previous=first.manifest,
        previous_files=older,
        in_use={full("0.20mm Standard"), full("PLA Red")},
    )

    process = second.files["process/0.20mm Standard.json"]
    assert process["version"] == "2.5.3"
    assert "compatible_prints" not in process
    assert second.files["filament/PLA Red.json"]["compatible_prints"] == []


def test_render_drops_removed_presets_not_in_use(bundle_doc: Bundle) -> None:
    first = render(bundle_doc)

    second = render(
        without(bundle_doc, "material:7:color:13:BAMBU_LAB_X1C:0.4"),
        previous=first.manifest,
        previous_files=first.files,
        in_use={full("PETG Any color")},
    )

    assert second.manifest.by_ref("filament", "material:7:color:13:BAMBU_LAB_X1C:0.4") is None
    assert "filament/PLA Red.json" not in second.files


def test_tombstone_yields_to_a_new_preset_with_its_name(bundle_doc: Bundle) -> None:
    first = render(bundle_doc)
    renamed = without(bundle_doc, "material:7:color:13:BAMBU_LAB_X1C:0.4")
    renamed["presets"][-1]["name"] = "PLA Red"  # PETG now uses the old name.

    second = render(
        renamed, previous=first.manifest, previous_files=first.files, in_use={full("PLA Red")}
    )

    (red,) = [p for p in second.manifest.presets if p.name == "PLA Red"]
    assert red.ref == "material:8:any:BAMBU_LAB_X1C:0.4"
    assert red.available


def test_tombstone_needs_its_previous_file(bundle_doc: Bundle) -> None:
    first = render(bundle_doc)

    second = render(
        without(bundle_doc, "material:7:color:13:BAMBU_LAB_X1C:0.4"),
        previous=first.manifest,
        previous_files={},
        in_use={full("PLA Red")},
    )

    assert second.manifest.by_ref("filament", "material:7:color:13:BAMBU_LAB_X1C:0.4") is None


def test_manifest_finds_presets_by_name_and_ref(manifest: Manifest) -> None:
    red = manifest.find("filament", full("PLA Red"))

    assert red is not None
    assert manifest.find("filament", "PLA Red") is red
    assert manifest.find("machine", full("PLA Red")) is None
    assert manifest.find("filament", "Generic PLA") is None
    assert manifest.find("filament", None) is None
    assert manifest.by_ref("filament", "material:7:color:13:BAMBU_LAB_X1C:0.4") is red
    assert [p.ref for p in manifest.of_kind("machine")] == [
        "machine:BAMBU_LAB_X1C:0.4",
        "machine:PRUSA_MK4:0.4",
    ]
    assert preset_file(red) == "filament/PLA Red.json"


# -- BundleStore --------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path: Path) -> BundleStore:
    return BundleStore(tmp_path / "orca" / "_local" / BUNDLE_ID, tmp_path / "storage")


def test_store_round_trip(store: BundleStore, bundle_doc: Bundle) -> None:
    rendered = render(bundle_doc)

    store.write(rendered)

    assert store.load_manifest() == rendered.manifest
    assert store.read_files(rendered.manifest) == rendered.files
    metadata = json.loads((store.bundle_dir / "bundle_metadata.json").read_text("utf-8"))
    assert metadata["id"] == BUNDLE_ID
    assert metadata["version"] == bundle_doc["revision"]


def test_store_swap_leaves_no_staging_or_temporary_files(
    store: BundleStore, bundle_doc: Bundle, tmp_path: Path
) -> None:
    store.write(render(bundle_doc))
    store.write(render(without(bundle_doc, "material:7:color:13:BAMBU_LAB_X1C:0.4")))

    storage = tmp_path / "storage"
    assert sorted(p.name for p in storage.iterdir()) == ["manifest.json"]
    assert not (store.bundle_dir / "filament" / "PLA Red.json").exists()
    assert (store.bundle_dir / "filament" / "PETG Any color.json").is_file()
    assert not list(store.bundle_dir.rglob(".*.tmp"))
    loaded = store.load_manifest()
    assert loaded is not None
    assert loaded.revision == "rev-2"


def test_store_restores_the_old_bundle_when_the_swap_fails(
    store: BundleStore, bundle_doc: Bundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.write(render(bundle_doc))
    rename = Path.rename

    def refuse_staging(self: Path, target: Path) -> Path:
        if self.name == "bundle-staging":
            raise PermissionError("in use")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", refuse_staging)

    with pytest.raises(PermissionError):
        store.write(render(without(bundle_doc, "material:7:color:13:BAMBU_LAB_X1C:0.4")))

    assert (store.bundle_dir / "filament" / "PLA Red.json").is_file()
    loaded = store.load_manifest()
    assert loaded is not None
    assert loaded.revision == bundle_doc["revision"]


def test_store_without_a_bundle_has_no_manifest(store: BundleStore) -> None:
    assert store.load_manifest() is None


def test_store_ignores_a_manifest_without_its_bundle(
    store: BundleStore, bundle_doc: Bundle
) -> None:
    store.write(render(bundle_doc))
    (store.bundle_dir / "bundle_metadata.json").unlink()

    assert store.load_manifest() is None


def test_store_ignores_a_damaged_manifest(
    store: BundleStore, bundle_doc: Bundle, tmp_path: Path
) -> None:
    store.write(render(bundle_doc))
    (tmp_path / "storage" / "manifest.json").write_text('{"revision": 1}', encoding="utf-8")

    assert store.load_manifest() is None


def test_store_skips_unreadable_presets(store: BundleStore, bundle_doc: Bundle) -> None:
    rendered = render(bundle_doc)
    store.write(rendered)
    (store.bundle_dir / "filament" / "PLA Red.json").write_text("{", encoding="utf-8")

    files = store.read_files(rendered.manifest)

    assert "filament/PLA Red.json" not in files
    assert "filament/PETG Any color.json" in files
