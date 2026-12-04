# Pluraprint plugin for OrcaSlicer

Prepare a print in OrcaSlicer and send it to [Pluraprint](https://pluraprint.com), with your
organization's printers, materials and print qualities already loaded.

The plugin adds a **Pluraprint** bar under Orca's 3D view. It shows who is sending, which
Pluraprint printer, process and filaments are selected, and how many printers at your site can
take the job; dock it at a side or make it taller for the full panel. If you close it, the
notification that follows brings it back with **Show it**. **Send to Pluraprint** stays disabled, with the reason, until the job is one
Pluraprint would accept. A **Pluraprint** tab after Orca's own shows your station's Pluraprint
pages, and the job you just sent opens in its own window, ready for its owner, colors and
approval.

> [!NOTE]
> The plugin is in early development and speaks a draft protocol. It needs a Pluraprint server
> and Pluraprint Desktop releases that support it, which are not available yet.

## What it does

- **Keeps presets current.** Pluraprint's printers, processes and materials appear as a local
  preset bundle (`_local/pluraprint/…`) that follows what can print at your site right now.
  Presets that are in use when something is withdrawn stay until you switch away from them.
- **Checks before slicing.** Pluraprint's process presets run a slicing check that stops a slice
  Pluraprint would refuse, such as a material the printer can't use or a setting outside the
  range your organization allows.
- **Sends the whole project.** The editable 3MF, unsaved edits included, goes to Pluraprint with
  a declaration of the selected presets and any settings you changed. Pluraprint slices it again
  on the server, so the estimate you see is the one the print will use.
  Pluraprint keeps its own printer settings, scripts and G-code, so changes to them keep
  **Send to Pluraprint** disabled until you revert them.
- **Follows the job.** The panel shows uploading and slicing progress, then the job number, print
  time, material and, when Pluraprint gives one, cost, and a window opens on the job's page. The next job replaces it, and
  Desktop's idle reset closes it.
- **Makes Orca's Print button send to Pluraprint (experimental).** As an OrcaSlicer printer
  agent, the plugin offers one virtual Pluraprint printer, and Orca's **Print** and **Send** hand
  the project to **Send to Pluraprint**. It needs Orca's printer agents turned on, which Desktop
  does; see [Desktop integration](docs/desktop-integration.md#orcas-print-and-send).
- **Brings the station pages into Orca.** Desktop signs the tab and the job window in with
  one-time links, so neither holds a password or a lasting key.

## Requirements

- OrcaSlicer 2.5.3 on Windows or macOS. Other versions are refused until they have been
  [qualified](docs/qualification.md).
- Pluraprint Desktop, which installs the plugin, starts OrcaSlicer and identifies the person at
  the kiosk. The plugin never stores a long-lived credential: Desktop hands it short-lived tokens
  over a loopback channel.

Desktop installs and updates the plugin; you don't install it from Orca's Plugins window. See
[Desktop integration](docs/desktop-integration.md) for what Desktop sets up.

## Privacy and network use

The plugin talks to two places: Pluraprint Desktop on `127.0.0.1`, and the Pluraprint server
your organization runs, whose station pages the tab shows. It sends the project you choose to
send, the selected presets, Orca's version and the plugin's own status. It sends nothing to
anyone else, and has no analytics.

## Development

```bash
uv sync
uv run poe check     # lint, strict type check and tests
uv run poe build     # dist/pluraprint.whl
```

See [Development](docs/development.md) for the layout, the protocol schema and how to try the
plugin in OrcaSlicer, and [Architecture](docs/architecture.md) for how it works inside Orca.

## Contributing and security

Contributions are welcome; read [CONTRIBUTING.md](CONTRIBUTING.md) first. Report vulnerabilities
privately as described in [SECURITY.md](SECURITY.md).

## License

[AGPL-3.0-only](LICENSE). The plugin vendors [truststore](https://github.com/sethmlarson/truststore)
under the MIT license; see `src/pluraprint_orcaslicer/_vendor/`.

## Trademarks

Pluraprint and the Pluraprint logo are trademarks of Lemony Click. The logo files in
`src/pluraprint_orcaslicer/ui/brand/` are included so the plugin can identify itself; the
AGPL-3.0 license covers the code and does not grant any right to use the Pluraprint name or logo
for other purposes. If you distribute a modified version, remove them and use your own name.
