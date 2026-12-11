from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType

import pytest

from pluraprint_orcaslicer.__about__ import __version__

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "build_plugin.py"
#: `ZOrcaPluginRelease.version` in Pluraprint's `@pluraprint/types/desktop-distribution`.
MANIFEST_VERSION = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")


def load_build() -> ModuleType:
    spec = importlib.util.spec_from_file_location("build_plugin", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("0.1.0", "0.1.0"),
        ("0.2.0.dev0", "0.2.0-dev0"),
        ("0.2.0rc1", "0.2.0-rc1"),
        ("1.10.3b2", "1.10.3-b2"),
    ],
)
def test_versions_are_written_as_manifests_accept_them(version: str, expected: str) -> None:
    build = load_build()
    assert build.manifest_version(version) == expected
    assert MANIFEST_VERSION.match(expected)


@pytest.mark.parametrize("version", ["0.1", "0.1.0.post1", "0.1.0+local", "v0.1.0"])
def test_other_versions_are_refused(version: str) -> None:
    build = load_build()
    with pytest.raises(SystemExit):
        build.manifest_version(version)


def test_the_current_version_is_one_manifests_accept() -> None:
    assert MANIFEST_VERSION.match(load_build().manifest_version(__version__))
