"""Build the plugin as OrcaSlicer installs it.

Builds the wheel with ``uv build``, checks it is what Orca's loader expects (pure Python, one
top-level package, no declared dependencies), and copies it to ``dist/pluraprint.whl``.

Orca keys a local plugin by the installed file's stem, and Pluraprint's process presets
reference the slicing check through that key, so the file is always ``pluraprint.whl``;
the versioned wheel stays beside it with a SHA-256 for release manifests.

    uv run poe build
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
PACKAGE = "pluraprint_orcaslicer"
INSTALL_NAME = "pluraprint.whl"


def build() -> Path:
    shutil.rmtree(DIST, ignore_errors=True)
    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(DIST)], check=True, cwd=ROOT)
    wheels = sorted(DIST.glob(f"{PACKAGE}-*-py3-none-any.whl"))
    if len(wheels) != 1:
        raise SystemExit(f"expected one pure-Python wheel in {DIST}, found {wheels}")
    return wheels[0]


def verify(wheel: Path) -> None:
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        tops = {name.split("/", 1)[0] for name in names if not name.endswith(".dist-info/")}
        tops = {top for top in tops if not top.endswith(".dist-info")}
        if tops != {PACKAGE}:
            raise SystemExit(f"wheel must hold only {PACKAGE}/, found {sorted(tops)}")
        metadata_name = next(n for n in names if n.endswith(".dist-info/METADATA"))
        metadata = archive.read(metadata_name).decode("utf-8")
        if "\nRequires-Dist:" in metadata:
            raise SystemExit("the plugin must declare no dependencies; vendor them instead")
        for required in (
            f"{PACKAGE}/ui/panel.html",
            f"{PACKAGE}/ui/panel.js",
            f"{PACKAGE}/ui/panel.css",
            f"{PACKAGE}/ui/tab.html",
            f"{PACKAGE}/ui/tab.js",
            f"{PACKAGE}/ui/tab.css",
            f"{PACKAGE}/ui/brand/icon-tiny-rounded.svg",
            f"{PACKAGE}/ui/brand/logo-full-on-light.svg",
            f"{PACKAGE}/ui/brand/logo-full-on-dark.svg",
        ):
            if required not in names:
                raise SystemExit(f"{required} is missing from the wheel")
        if any("__pycache__" in name for name in names):
            raise SystemExit("the wheel contains __pycache__ folders")


def main() -> int:
    wheel = build()
    verify(wheel)
    installed = DIST / INSTALL_NAME
    shutil.copyfile(wheel, installed)
    digest = hashlib.sha256(installed.read_bytes()).hexdigest()
    (DIST / f"{INSTALL_NAME}.sha256").write_text(f"{digest}  {INSTALL_NAME}\n", encoding="utf-8")
    print(f"{wheel.name}\n{installed.relative_to(ROOT)}  sha256 {digest}", file=sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
