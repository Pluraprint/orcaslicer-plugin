# Desktop integration

Pluraprint Desktop installs the plugin and, on a kiosk, prepares OrcaSlicer before starting it
and serves the local channel. This page is the plugin's side of that contract. Paths below are
relative to OrcaSlicer's data directory.

## Kiosks and people's own computers

| Launch file `mode` | Plugin mode | What Desktop does |
| --- | --- | --- |
| `managed` | Kiosk mode | Installs, updates, writes grants and the launch file with a channel, serves the channel, identifies people |
| `connected` | User mode | Installs and updates, writes grants and a launch file without a channel. Nothing else |
| No launch file | User mode | Nothing: the person installed the plugin themselves |

Connected installs run User mode: the person signs in to Pluraprint from the panel, and the
plugin talks only to the server (see [Architecture](architecture.md#user-mode)). Desktop's
connected-OrcaSlicer identification (`pluraprint-desktop://identify`) is no longer used. The
launch file's `instance` only suggests the address to sign in to; the person can enter another.

## Installing and updating

Orca loads each plugin from its own folder under `orca_plugins/`, here `orca_plugins/pluraprint/`.

1. Copy the wheel to `orca_plugins/pluraprint/pluraprint.whl`. The wheel's file name is the
   plugin's key.
2. Remove `orca_plugins/pluraprint/__whl_extracted__/pluraprint_orcaslicer/` if it exists. Orca extracts a
   wheel only when that folder is missing, so skipping this step keeps the old code running.
3. Write the plugin's enablement and grants in `orca_plugins/pluraprint/.install_state.json` before Orca
   starts. Orca denies a permission prompt raised off its UI thread, and the plugin asks from its
   load path, so the grants must already be there:
   - `threading`;
   - `network_http` for the Pluraprint server's origin and, on a kiosk, `http://127.0.0.1`;
   - nothing else, and never `full_access`. Orca's data directory, which holds the preset bundle
     and the plugin's storage, is readable and writable without a grant.

Reinstalling from Orca's Plugins window resets grants; rewrite them on every launch.

## The launch file

Before each start, write `orca_plugins/plugin_data/pluraprint/pluraprint-launch.json`, or set
`PLURAPRINT_ORCA_LAUNCH` to another path. Its shape is `Launch` in `schemas/protocol-1.json`. A
kiosk's:

```json
{
  "protocol": 1,
  "mode": "managed",
  "instance": { "origin": "https://print.example.edu", "name": "Example Makerspace" },
  "channel": { "url": "http://127.0.0.1:49152", "key": "<43 to 128 URL-safe characters>" },
  "writtenAt": "2026-12-03T09:00:00Z"
}
```

Generate a new channel key for every launch. The plugin refuses a channel that is not plain HTTP
on `127.0.0.1` with an explicit port.

A person's own OrcaSlicer gets `"mode": "connected"` and no `channel`; one written anyway is
ignored. The plugin uses `instance.origin` only when it is `https`.

The plugin keeps its own files beside the launch file: `pluraprint-address.json` (the address
the person entered) and `pluraprint-connection.json` (their connection token, owner-only).
Desktop should neither write nor read them, and must not delete them when it rewrites the launch
file.

## The local channel

Kiosks only. Every call carries `Authorization: Bearer <channel key>`.

| Call | Purpose |
| --- | --- |
| `GET /v1/session[?after=<revision>]` | The current `ChannelSession`. With `after`, held for up to 25 seconds until the revision moves past it, then answered either way |
| `POST /v1/report` | The plugin's `ChannelReport`: its version, Orca's version, bundle revision, unsaved work and problems |
| `POST /v1/person/clear` | The person pressed **Not you?** |
| `POST /v1/person/request` | A send the station takes only from someone identified, with nobody identified: Desktop brings its identification forward, and the session names the person once they identify |
| `POST /v1/station-page` | A `StationPage`: a one-time sign-in link to the station pages for a `StationTarget` (home or a job) |

The session carries a short-lived server token for the station, the identified person, a sync
hint that changes whenever preset-relevant data on the server changes, a reset counter for idle
reset, and the job a project was opened from. The plugin renews the token through the session
before it expires.

## The Pluraprint tab and the job window

Kiosks only.

For `POST /v1/station-page`, Desktop asks the server for a one-time sign-in link for this station
and the requested target: the station's home or a job, for the tab or (with `window: true`, the
job's Prepare alone) the job window. Desktop passes `window` through to the server. The link
must be on the instance origin from the launch file; the plugin refuses any other. Opening it
signs that browser in as the station and redirects to
the target, so a reload never replays it. It carries no person: the station pages identify people
as they do in any kiosk.

## Presets

The plugin writes its presets to `user/<preset folder>/_local/pluraprint/`. Desktop should not
write there. Processes reference the slicing check as `pluraprint;;Pluraprint slicing check`, so
the plugin must be installed and enabled for those presets to slice.

## Orca's Print and Send

Pluraprint machine presets point Orca's print host at the instance's upload endpoint and name the
Pluraprint printer agent (`printer_agent`, which the plugin writes; don't change it).

Turn on Orca's printer agents before every start, so **Print** and **Send** become
**Send to Pluraprint**: in `OrcaSlicer.conf` (JSON, in Orca's data directory), set
`"use_printer_agents": true` in the `"app"` object, keeping every other key. Orca's default is
off. The printer agent is experimental; see [Architecture](architecture.md#the-printer-agent-experimental).

With printer agents off, **Print** and **Send** upload to the print host instead. That upload has
no editable project, so the server refuses it with "Use Send to Pluraprint in the Pluraprint
panel.", and the plugin shows a warning and opens its panel.
