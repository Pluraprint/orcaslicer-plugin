# Architecture

The plugin is a small controller between three parties: OrcaSlicer, Pluraprint Desktop on the
same computer, and the Pluraprint server.

```text
 OrcaSlicer ─────────────── plugin ─────────────── Pluraprint server
 panel, presets,      App (controller)       GET  …/orca/bundle     presets
 slicing thread       Worker (one thread)    POST …/orca/matching   printers that fit
                            │                POST …/orca/projects   send a project
                            │                GET  …/orca/projects/{id}
                     Desktop's local channel (127.0.0.1)
                     GET /v1/session   station, token, person, sync hint
                     POST /v1/report   plugin, Orca and project status
                     POST /v1/person/clear
```

Every request and response is typed by `schemas/protocol-1.json`, exported from Pluraprint, and
`contracts.py` is generated from it.

## Modules

| Module | Responsibility |
| --- | --- |
| `plugin.py` | What Orca loads: the package class, the panel capability and the slicing check. The only module that imports `orca`, with `orca_host.py` |
| `orca_host.py` | `OrcaHost`, the one implementation of the `Host` protocol (`host.py`) on Orca's API |
| `app.py` | `App`: the state machine. Starts the channel loop, syncs presets, sends projects, renders the panel |
| `state.py` | Immutable `State`, `blockers()` (why Send is disabled) and `view()` (the panel's view model) |
| `bundle.py`, `manifest.py` | Render a server bundle into Orca preset files; swap them into place; remember what each preset is |
| `selection.py`, `check.py` | Read what is selected in Orca and decide what Pluraprint would refuse |
| `declaration.py` | Build the declaration that travels with a project |
| `launch.py`, `channel.py`, `api.py`, `http.py`, `tls.py` | The launch file, the local channel, the server API and a standard-library HTTP client |
| `tab.py` | `StationTab`: signs the Pluraprint tab in to the station pages and steers them |
| `ui/` | The panel page (a renderer for the view model), the tab's launcher page and Pluraprint's brand marks (`ui/brand/`), inlined into both |

Everything except `plugin.py` and `orca_host.py` runs without Orca, which is how the test suite
covers the behavior.

## Threads

Orca is strict about threads, and the plugin follows three rules:

1. **Orca's UI thread** runs panel messages. Reading the selected presets, exporting the project
   and reading Orca's version happen only there.
2. **The plugin's worker** (one thread, `worker.py`) does all network and file work, one task at
   a time, so state changes never race.
3. **Orca's slicing thread** runs the slicing check, which reads only the cached manifest and the
   slice's own configuration.

Lifecycle events arrive on whatever thread raised them. Instead of reading Orca there, the app
posts `refresh` to the page, and the page's reply arrives back on the UI thread. The page also
asks for a refresh every two seconds while it is open, which catches changes Orca raises no
event for. `panel.post()` is safe from any thread, so the worker renders by posting a new view
model whenever the state changes.

Orca can drop a post sent before the page has loaded, so the page always starts the conversation
with `ready`.

## The panel

The panel opens as a dock pane under the 3D view, 92 DIPs tall, where the page shows a one-row
bar; docked at a side or made taller, it shows the full layout. Both are CSS layouts of the same
view model, chosen by the viewport's height and aspect, so `view()` carries a one-line `summary`
for the bar. Orca remembers where the person left the pane.

Closing the pane calls `on_close` on Orca's UI thread. The app leaves it closed and pushes a
notification with a **Show it** link. Orca files a pane under the plugin that is running on the
thread that opens it, so the link's callback, which runs on the UI thread outside any plugin call,
opens the pane from a short-lived plugin thread. Only the printer agent's Print and Send reopen a
closed pane on their own (`App.request_attention`).

## Presets

The server's bundle lists every preset this station may use, with Orca settings, the machines a
process or filament suits, and setting limits. The plugin asks for it with Orca's version and, in
`connected` mode (an Orca that Desktop didn't set up), for `flattened` presets that don't rely on
Orca's stock profiles. While the server is still preparing print settings it answers
`print_settings_unavailable`, and the plugin retries after the `Retry-After` it gives. `bundle.render()` writes them as Orca user presets
under `_local/pluraprint/`:

- names are sanitized and made unique, and `compatible_printers` uses Orca's full
  `_local/pluraprint/…` names;
- settings the plugin owns, such as `post_process`, are removed from what the server sent;
- each process names the slicing check in `slicing_pipeline_plugin` and `plugins`;
- a preset that disappears from the bundle while it is selected is kept as a tombstone the check
  refuses, so Orca never loses the person's current selection mid-edit.

`BundleStore.write()` builds the new folder beside the live one and swaps it in with renames, then
asks Orca to reload the bundle. The manifest (what each preset is, its limits and availability) is
saved in the plugin's storage folder so the slicing check and panel work while offline.

## The Pluraprint tab

Orca's tabs load a plugin's HTML, and links in them load in the same tab. The tab starts on the
plugin's launcher page, which asks for a one-time sign-in link; the plugin gets one from Desktop
(`POST /v1/station-page`) and the launcher replaces itself with it. The server signs the tab's
browser in as the station and redirects to the station pages, which then run as in any kiosk.

Orca injects its message bridge into every page the tab shows and doesn't say which page sent a
message. So each launcher load carries a fresh random nonce, only a message with the current
nonce gets a link, the link is posted with that nonce, and a launcher that has left can't ask
again. A link is only followed when it is on the instance's own origin.

Afterwards the plugin steers the station pages with two broadcasts they handle through
`window.orca.onMessage`: open a job (after **Send to Pluraprint**) and reset (Desktop's idle
reset). Orca has no API to bring a tab to the front, so the panel's result card points to it.

## Sending

**Send to Pluraprint** exports a copy of the project on the UI thread into `storage/outbox/`, then
the worker uploads it as multipart with the declaration, streaming from disk with progress. The
app polls the project until the server has sliced it or refused it, for at most 15 minutes, and
removes the exported file either way.
