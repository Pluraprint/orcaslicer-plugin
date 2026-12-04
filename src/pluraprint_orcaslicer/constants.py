"""Names shared by the plugin, Pluraprint Desktop and the Pluraprint server."""

from __future__ import annotations

from typing import Final

#: The protocol of ``schemas/protocol-1.json`` this plugin speaks.
PROTOCOL: Final = 1

#: The plugin's key in OrcaSlicer: the stem of the installed file, ``pluraprint.whl``.
#: Presets reference the slicing check through it, so it must never change.
PLUGIN_KEY: Final = "pluraprint"

#: The local preset bundle holding every Pluraprint preset.
BUNDLE_ID: Final = "pluraprint"

#: Orca names a local bundle's presets ``_local/<bundle>/<name>``.
BUNDLE_NAME_PREFIX: Final = f"_local/{BUNDLE_ID}/"

#: Capability names, as OrcaSlicer shows them and presets reference them.
PANEL_CAPABILITY: Final = "Pluraprint"
CHECK_CAPABILITY: Final = "Pluraprint slicing check"
#: The tab's label in Orca. Capability names are unique per type, so it can match the panel's.
TAB_CAPABILITY: Final = "Pluraprint"

#: What a Pluraprint process preset stores so Orca runs the slicing check.
CHECK_REFERENCE: Final = f"{PLUGIN_KEY};;{CHECK_CAPABILITY}"

#: Written by Desktop into the plugin's storage folder. Orca denies plugins any path with a
#: ``config``, ``conf``, ``secret`` or ``cert`` component, so names avoid them.
LAUNCH_FILE: Final = "pluraprint-launch.json"

#: Lets a developer point the plugin at another launch file.
LAUNCH_FILE_ENV: Final = "PLURAPRINT_ORCA_LAUNCH"

#: OrcaSlicer versions this plugin version was qualified on (``docs/qualification.md``).
QUALIFIED_ORCA_VERSIONS: Final = frozenset({"2.5.3"})

#: The printer agent's id. Pluraprint machine presets store it in ``printer_agent``, and Orca's
#: agent registry and saved devices are keyed by it, so it must never change.
AGENT_ID: Final = "pluraprint"
#: The printer agent's capability name and what Orca shows for the agent and its printer.
AGENT_CAPABILITY: Final = "Pluraprint"
#: The virtual printer's device id when a machine preset has no print host to key it by.
DEVICE_ID: Final = "pluraprint"
DEVICE_NAME: Final = "Pluraprint"
