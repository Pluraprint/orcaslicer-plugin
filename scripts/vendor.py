"""Vendor the plugin's few third-party packages into ``src/pluraprint_orcaslicer/_vendor``.

OrcaSlicer would try to install declared dependencies from the network, which kiosks and
air-gapped sites cannot do, so the plugin declares none and carries what it needs. Each
package is pinned with its wheel's SHA-256 below; the script downloads the wheel from PyPI,
verifies it, and copies the package and its licence.

    uv run poe vendor
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "src" / "pluraprint_orcaslicer" / "_vendor"


@dataclass(frozen=True)
class Package:
    name: str
    version: str
    wheel_sha256: str
    #: Path of the licence inside the wheel.
    licence: str


PACKAGES = (
    # Verifies TLS with the operating system's trust store (Windows, macOS).
    Package(
        name="truststore",
        version="0.10.5",
        wheel_sha256="9aaaedaefaf06d8b206278cf8b5012bc897f485a874503501e12d776df78951c",
        licence="truststore-0.10.5.dist-info/licenses/LICENSE",
    ),
)


def wheel_url(package: Package) -> str:
    with urllib.request.urlopen(
        f"https://pypi.org/pypi/{package.name}/{package.version}/json", timeout=30
    ) as response:
        release = json.load(response)
    for file in release["urls"]:
        if file["packagetype"] == "bdist_wheel" and file["filename"].endswith("-py3-none-any.whl"):
            return str(file["url"])
    raise SystemExit(f"{package.name} {package.version} has no pure-Python wheel")


def vendor(package: Package) -> None:
    with urllib.request.urlopen(wheel_url(package), timeout=60) as response:
        data = response.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != package.wheel_sha256:
        raise SystemExit(f"{package.name}: SHA-256 {digest} does not match the pin")
    target = VENDOR / package.name
    shutil.rmtree(target, ignore_errors=True)
    with zipfile.ZipFile(io.BytesIO(data)) as wheel:
        names = wheel.namelist()
        for name in names:
            if name.startswith(f"{package.name}/") and not name.endswith("/"):
                destination = VENDOR / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(wheel.read(name))
        licence = next((n for n in names if n.lower() == package.licence.lower()), None)
        if licence is None:
            raise SystemExit(f"{package.name}: licence {package.licence} not found in the wheel")
        (VENDOR / f"{package.name}.LICENSE").write_bytes(wheel.read(licence))
    print(f"Vendored {package.name} {package.version}")


def main() -> int:
    VENDOR.mkdir(parents=True, exist_ok=True)
    for package in PACKAGES:
        vendor(package)
    lines = [f"{package.name}=={package.version}" for package in PACKAGES]
    (VENDOR / "vendor.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
