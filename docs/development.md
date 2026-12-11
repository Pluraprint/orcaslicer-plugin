# Development

## Setup

You need [uv](https://docs.astral.sh/uv/). It installs Python 3.12, the version OrcaSlicer 2.5
embeds, and the development tools.

```bash
uv sync
```

| Task | What it runs |
| --- | --- |
| `uv run poe check` | Lint, format check, strict pyright and pytest |
| `uv run poe fix` | `ruff check --fix` and `ruff format` |
| `uv run poe test` | pytest; add `--cov` for a coverage report |
| `uv run poe build` | Builds the wheel, verifies it and writes `dist/pluraprint.whl`, its SHA-256 and `dist/pluraprint-plugin.json` |
| `uv run poe contracts` | Regenerates `contracts.py` from `schemas/protocol-1.json` |
| `uv run poe vendor` | Re-vendors pinned runtime packages into `_vendor/` |

## Layout

```text
src/pluraprint_orcaslicer/   the plugin package (see architecture.md)
stubs/orca/                  type stubs for the parts of Orca's API the plugin uses
schemas/protocol-1.json      the protocol, exported from Pluraprint
scripts/                     build, contract generation and vendoring
tests/                       unit tests; everything except plugin.py and orca_host.py
```

`orca` exists only inside OrcaSlicer. The stubs describe OrcaSlicer 2.5.3's Python API as the
plugin uses it; update them when qualifying a new Orca version.

## The protocol

Pluraprint owns the protocol. Its Zod schemas live in Pluraprint's `@pluraprint/types` package
and are exported as one JSON Schema document. To take a protocol change:

1. Replace `schemas/protocol-1.json` with the new export.
2. Run `uv run poe contracts`.
3. Fix whatever `uv run poe check` reports.

The generated types are `TypedDict`s on the standard library alone, because they ship inside the
wheel.

## The wheel

Orca loads a plugin from a wheel and keys it by the installed file's name, so the plugin is always
installed as `pluraprint.whl`. Pluraprint's process presets reference the slicing check as
`pluraprint;;Pluraprint slicing check`; renaming the file breaks that reference. The build
refuses a wheel with declared dependencies, more than one top-level package, compiled caches or a
missing panel file.

`dist/pluraprint-plugin.json` describes the build as Pluraprint's engine manifest names a
plugin: its version (SemVer, so `0.2.0.dev0` is `0.2.0-dev0`), the OrcaSlicer versions in
`QUALIFIED_ORCA_VERSIONS`, and the wheel's SHA-256 and size.

## Trying it in OrcaSlicer

### With Pluraprint Desktop

A development build of Desktop (`bun run --cwd apps/desktop tauri dev` in the Pluraprint
repository) installs a local build instead of the release's plugin when
`PLURAPRINT_DEV_ORCA_PLUGIN` names this repository's `dist/` folder:

```bash
uv run poe build
PLURAPRINT_DEV_ORCA_PLUGIN="$PWD/dist" bun run --cwd ../pluraprint/apps/desktop tauri dev
```

Pair Desktop with a development server: a kiosk needs a station template that turns on
OrcaSlicer; a person's own computer needs only **OrcaSlicer on people's own computers**, on by
default, and runs User mode. Use **Install plugin** in Desktop's Settings › Slicer › OrcaSlicer. After each build,
**Update plugin** installs it again. Installed Desktop builds ignore the variable.

### Without Desktop

Without a launch file the plugin runs User mode, which needs only a Pluraprint server:

1. Build with `uv run poe build`.
2. Install `dist/pluraprint.whl` from Orca's Plugins window and grant threading and network
   access when asked. Orca asks only on its UI thread; see
   [Desktop integration](desktop-integration.md) for the grants Desktop writes ahead of time.
3. Show the panel from Orca's plugin menu, enter the server's `https` address and sign in.

To try Kiosk mode without Desktop, start OrcaSlicer with `PLURAPRINT_ORCA_LAUNCH` naming a
`managed` launch file of your own (see `Launch` in the schema). A stub channel is enough to see
the panel; sending needs a real Desktop and server.

After installing a new build, remove the plugin's `__whl_extracted__/pluraprint_orcaslicer`
folder or Orca keeps running the previous one.
