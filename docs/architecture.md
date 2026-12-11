# Architecture

The plugin is a small controller between OrcaSlicer, the Pluraprint server and, on a kiosk,
Pluraprint Desktop on the same computer.

```text
 OrcaSlicer ─────────────── plugin ─────────────── Pluraprint server
 panel, presets,      App (controller)       GET  …/orca/bundle     presets
 slicing thread       Worker (one thread)    POST …/orca/matching   printers that fit
                            │                POST …/orca/projects   send a project
                            │                GET  …/orca/projects/{id}
                     Desktop's local channel (127.0.0.1)
                     GET /v1/session   station, token, person, sync hint
                     POST /v1/report   plugin, Orca and project status
                     POST /v1/person/clear, /v1/person/request
```

## Modes

The launch file decides the mode once, at start (`App.start`):

| | Kiosk mode | User mode |
| --- | --- | --- |
| When | Desktop's launch file says `managed` | Anything else: no launch file, a `connected` one, or one that can't be read |
| Who sends | The person Desktop identifies, or nobody (the station's template decides) | The person signed in, named by their connection token |
| Server token | The station's, short-lived, renewed through Desktop's session | The person's connection token, stored by the plugin |
| Presets | As the server renders them | `rendering=flattened`, since Desktop may not have set Orca up |
| After a send | The Pluraprint tab and a job window show the job's Prepare | A job card in the panel follows the job |
| Desktop channel, tab, job window, identification | Yes | Never |

Both modes keep the preset checks, the slicing check and the project-setting limits, and the
server enforces them again. In User mode a declaration carries no person and `editedFromJobId`
is null: the token says who sends. `State.account` is set only in User mode, and `blockers()` and
`view()` branch on it.

## User mode

### Signing in

The person enters their Pluraprint address once. `account.normalize_address` keeps only
`https://host[:port]`, refuses plain HTTP and user names, and the address is remembered in
`pluraprint-address.json`. A `connected` launch file's `instance.origin` suggests it.

**Sign in** starts a browser sign-in with PKCE (RFC 7636), on the worker:

1. A random 64-character verifier (`secrets`) stays in memory. `POST …/orca/connections` carries
   only its base64url SHA-256 as `challenge`, with the computer's name (`deviceName`, at most 80
   characters), the plugin's and Orca's versions. No token.
2. The panel shows the answer's `userCode` large, and the system browser opens `approveUrl`
   (`Host.open_link`) on Pluraprint's address or another `https` page. The person checks the code
   and approves. **Open the page again** and **Cancel** stay available.
3. The worker posts the verifier to `…/connections/{id}/token` every `pollSeconds`, longer when
   `sign_in_pending` carries a `Retry-After`, until it gets the token, the sign-in is denied or
   expires (`sign_in_denied`, `sign_in_expired`, `sign_in_invalid`), or `expiresAt` passes.
4. `GET …/orca/me` learns `can.send` and `can.sendToPrint`, then presets sync and printers match.
   It is asked again every ten minutes and right before every send.

### Storage

The token, when it ends, the person and the address it belongs to are kept in
`pluraprint-connection.json` in the plugin's storage folder. `AccountStore` writes it to a new
file created owner-only (0600) and renames it into place, so it is never partly written or
briefly readable by others. A connection is used only for the address it was issued for. The
token never enters `State`, the panel's view model, logs or `repr()`; the page never sees it.

A kiosk's token is renewed through Desktop. A person's is not (`ServerClient(refreshable=False)`):
`401 token_*` or `403 personal_disabled` from any request signs out here, deletes the file and
shows why, with a notification. **Sign out** sends `DELETE …/connections/current`, then deletes
the file whether or not the server answered.

### Following the job

When the project is ready, the worker reads `GET …/orca/jobs/{id}` and the panel shows a job card:
name, printer model, material swatches, print time, grams, cost, headline and the print rules'
steps. Its action follows the job's `next`:

| `next` | The card offers |
| --- | --- |
| `send` | **Send to print**: `POST …/jobs/{id}/send`, then the job as it is afterwards. Disabled when `can.sendToPrint` is false |
| `open` | **Open in Pluraprint**: the job's `url` in the browser, only on Pluraprint's address or its `appUrl` |
| `station` | "Finish at a Pluraprint station" |
| `wait`, `done` | Status only |

The worker reads the job every 10 seconds while the panel is shown and every minute while it is
hidden, until `next` is `done`; **Done** stops following it. A notification follows the first
read and any change of `next`, or a status of queued, awaiting approval or an ending one.
`job_changed` reads the job again; `job_unavailable` shows the server's sentence on the card.

### Network grants

The plugin asks Orca for network access when it loads (`_network_grants` in `plugin.py`): the
launch file's server, and the remembered address. An address entered for the first time is
asked for at the next start, unless Desktop wrote the grant ahead of time. Whether Orca 2.5.3
lets the first sign-in reach a new address before that restart is on the
[qualification](qualification.md#user-mode) checklist.

Every request and response is typed by `schemas/protocol-1.json`, exported from Pluraprint, and
`contracts.py` is generated from it.

## Modules

| Module | Responsibility |
| --- | --- |
| `plugin.py` | What Orca loads: the package class, the panel, the tab, the slicing check and the printer agent. The only module that imports `orca`, with `orca_host.py` |
| `agent.py` | `PluraprintAgent`: the printer agent's virtual printer and its hand-off of Orca's Print and Send to the app (experimental) |
| `orca_host.py` | `OrcaHost`, the one implementation of the `Host` protocol (`host.py`) on Orca's API |
| `app.py` | `App`: the state machine. Chooses the mode, starts the channel loop (kiosk) or signs in (User mode), syncs presets, sends projects, follows the job, renders the panel |
| `account.py` | User mode's address, PKCE verifier and connection file |
| `state.py` | Immutable `State`, `blockers()` (why Send is disabled) and `view()` (the panel's view model) |
| `bundle.py`, `manifest.py` | Render a server bundle into Orca preset files; swap them into place; remember what each preset is |
| `selection.py`, `origins.py`, `check.py` | Read what is selected in Orca, find the Pluraprint preset each comes from and what the project changes, and decide what Pluraprint would refuse |
| `declaration.py` | Build the declaration that travels with a project |
| `launch.py`, `channel.py`, `api.py`, `http.py`, `tls.py` | The launch file, the local channel, the server API and a standard-library HTTP client |
| `tab.py` | `StationView`: signs the Pluraprint tab or the job window in to the station pages and steers them |
| `ui/` | The panel page (a renderer for the view model), the launcher page of the tab and the job window, and Pluraprint's brand marks (`ui/brand/`), inlined into both |

Everything except `plugin.py` and `orca_host.py` runs without Orca, which is how the test suite
covers the behavior.

## Threads

Orca is strict about threads, and the plugin follows three rules:

1. **Orca's UI thread** runs panel messages. Reading the selected presets, exporting the project
   and reading Orca's version happen only there.
2. **The plugin's worker** (one thread, `worker.py`) does all network and file work, one task at
   a time, so state changes never race. It also opens the job window: Orca's `create_window`
   creates the window on the UI thread itself, and files it under the plugin running on the
   calling thread, which a plugin thread is and a UI-thread callback is not.
3. **Orca's slicing thread** runs the slicing check, which reads only the cached manifest and the
   slice's own configuration.
4. **Orca's job thread** runs a Print or Send through the printer agent and waits in
   `PluraprintAgent.hand_over()` while the UI thread exports and the worker uploads.

Lifecycle events arrive on whatever thread raised them. Instead of reading Orca there, the app
posts `refresh` to the page, and the page's reply arrives back on the UI thread. The page also
asks for a refresh every two seconds while it is open, which catches changes Orca raises no
event for. `panel.post()` is safe from any thread, so the worker renders by posting a new view
model whenever the state changes.

Orca can drop a post sent before the page has loaded, so the page always starts the conversation
with `ready`.

## The panel

The panel is optional: a status and troubleshooting view. Orca's **Print** and **Send** go to
Pluraprint through the printer agent, Orca's job shows the upload, a notification says what needs
the person, and a job window opens when Pluraprint has the job.

The app still creates the panel at start, hidden: its page is what runs the plugin's work on
Orca's UI thread (reading the selection, Orca's version, the preset folder), and a hidden pane
keeps its page running. **Pluraprint** in Orca's plugin menu shows it, and the plugin remembers
the choice in `panel.json` in its storage folder; closing it hides it from then on, and a hidden
one takes its place. Notifications that need the panel carry a **Show Pluraprint** link. Orca
files a pane under the plugin that is running on the thread that opens it, so the link's
callback, which runs on the UI thread outside any plugin call, shows the pane from a short-lived
plugin thread.

Shown, the panel is a dock pane under the 3D view, 92 DIPs tall, where the page shows a one-row
bar; docked at a side or made taller, it shows the full layout. Both are CSS layouts of the same
view model, chosen by the viewport's height and aspect, so `view()` carries a one-line `summary`
for the bar. Orca remembers where the person left the pane.

A print to a Pluraprint printer that doesn't go through the agent (printer agents off) never
reaches Pluraprint, and a notification says how to send it. Prints to the person's own printers
are left alone.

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
- each process and filament ends its notes with the line naming it ([Project settings](#project-settings));
- a preset that disappears from the bundle while it is selected is kept as a tombstone the check
  refuses, so Orca never loses the person's current selection mid-edit.

`BundleStore.write()` builds the new folder beside the live one and swaps it in with renames, then
asks Orca to reload the bundle. The manifest (what each preset is, its limits and availability) is
saved in the plugin's storage folder so the slicing check and panel work while offline.

## The Pluraprint tab and the job window

Kiosk mode only. In User mode the tab explains that station pages are on kiosks.

Two places show Pluraprint's station pages: the **Pluraprint** tab after Orca's own, and a job
window that opens when a send has made a job. Each is a `StationView` with its own launcher
nonce, target and handle.

Orca's tabs and plugin windows load a plugin's HTML, and links in them load in the same tab or
window. Both start on the plugin's launcher page, which asks for a one-time sign-in link; the
plugin gets one from Desktop (`POST /v1/station-page`) and the launcher replaces itself with it.
The server signs that browser in as the station and redirects to the station pages, which then
run as in any kiosk.

Orca injects its message bridge into every page a tab or window shows (a window's bridge is a
user script, `WebDialog::add_user_scripts`) and doesn't say which page sent a message. So each
launcher carries a fresh random nonce, only a message with the current nonce gets a link, the
link is posted with that nonce, and a launcher that has left can't ask again. A link is only
followed when it is on the instance's own origin. A window's page is fixed when it opens, so if
Orca reloads it the spent launcher stays put instead of asking again.

Orca 2.5.3 has no API to bring a tab to the front, so a send would otherwise finish out of
sight. When a send reaches `ready` with a job, the worker opens a modeless window
(`orca.host.ui.create_window`, 900 × 700, titled "Pluraprint · Job #1042") on that job's
Prepare alone: the target carries `window: true`, and the server sends it to the job's own
page (`/station/job/1042`) without the station's navigation. The launcher asks to sign in only
once it has loaded, since Orca can drop a post made before then. There is one job window: the
next job closes it and opens a new one, in front and with its own title, and the panel's result
card points to it while it is open. If Orca can't open a window, a notification names the job
instead.

When the job leaves Prepare, the page posts `pluraprint.station.done` with the job and an
outcome (`queued`, or `closed` for a job rejected, cancelled or not shown there). The plugin
closes the window from the worker and, for `queued`, notifies that the job is in the queue. The
message carries no nonce, since station pages never had one; the view honors it only for its
own job, once, so a page can do no more than close the window it is in. A Desktop from before
job windows refuses `window` with `invalid_request`, and the plugin asks again for the job's
page over the station.

The tab also opens the job, and the plugin steers its station pages with two broadcasts they
handle through `window.orca.onMessage`: open a job and reset. Desktop's idle reset sends the
tab home and closes the job window.

## Sending

**Send to Pluraprint** exports a copy of the project on the UI thread into `storage/outbox/`, then
the worker uploads it as `multipart/form-data`, streaming from disk with progress: the
`declaration` JSON field first, since the server verifies the person before it reads the project,
then one `project` file. Each send carries a fresh `Idempotency-Key` header (from `secrets`), and
every retry of that send reuses it, so the server never makes a second job from one send. When the
server answers `busy` (429), the panel says "Pluraprint is busy, retrying…" and the worker uploads
again after the `Retry-After` it gives, bounded to 30 seconds, up to four attempts in all. The app
polls the project until the server has sliced it or refused it, for at most 15 minutes, and
removes the exported file either way. A result without a cost shows no cost.

## Project settings

People print with their own settings. The server slices a project with the Pluraprint presets
its presets come from, plus every setting the project changes from them, within the limits
Pluraprint sets for each material. `origins.py` finds where each preset in use comes from:

- the printer must **be** a Pluraprint printer preset;
- a filament is a Pluraprint filament, or a **copy** a person saved from one: every preset the
  plugin writes ends its notes (`notes`, `filament_notes`) with `pluraprint-ref: <ref>`, and
  Orca copies the notes with the settings, so the line names the material;
- the process is a Pluraprint process, a copy of one, or **any other** process preset, which is
  compared with the printer's default Pluraprint process.

The declaration's `tweaks` are every setting each preset in use sets differently from its
Pluraprint preset, read as Orca serializes both (`Host.read_presets`), for the process and for
each filament slot on its own; unsaved edits, saved copies and settings a reopened project
brought with it all count. The slicing check and the panel check the values that will slice
against the limits of the Pluraprint preset each one comes from, and the server checks the
changes again (`processTweaksIssue`, `filamentTweaksProblem`) before it slices.

The server refuses some changes outright, so **Send to Pluraprint** stays disabled while the
selection has one (`declaration.refusals`, shown by `state.blockers`):

- any change to the printer (machine) preset, since Pluraprint uses its own printer settings;
- a change to a process setting in `REFUSED_PROCESS_SETTINGS`: `post_process`,
  `filename_format`, every `*_gcode` template and Orca's read-only options, mirroring the
  server's own list;
- a subset of more than one plate. Orca 2.5 gives plugins no plate list, so the plugin sends
  every plate today.

The slicing check doesn't repeat these: it sees resolved settings, not what the project changed.
Errors the server answers are shown by their stable code (`api.describe`); `project_refused`
shows the server's own sentence.

## The printer agent (experimental)

Orca's **Print** and **Send** stay on screen. With Orca's `use_printer_agents` preference on, which
Desktop sets, they go through the printer agent of the selected machine preset, and every
Pluraprint machine preset names Pluraprint's (`printer_agent: pluraprint`, owned by the plugin).
The server's machine presets also carry `host_type: "octoprint"` and `print_host:
<origin>/api/slicing/v1/orca/print-host`, which `bundle.render` keeps. With printer agents off,
Orca's own Print and Send upload there instead of to a printer, and the server's print-host
endpoint refuses the upload with a sentence Orca shows as is, pointing to **Send to Pluraprint**.
The agent (`agent.py`, bound in `plugin.py`) turns them into **Send to Pluraprint**:

- **One virtual printer.** Orca keys a non-Bambu agent's printer by the machine preset's print
  host (`GUI_App::select_machine`), adds it with the preset's model and connects it, so the agent
  accepts any device id Orca connects and reports an idle printer with working storage, repeated
  every 10 seconds so Orca keeps it online. Only a preset without a print host has the agent
  announce a printer itself, as `pluraprint`. Commands other than status and version requests
  answer Orca's "not supported".
- **The hand-off.** Orca 2.5.3 opens its own print dialog, then runs a job that first checks the
  connection with an empty `verify_job` (answered at once) and then calls `start_local_print` (or
  `start_send_gcode_to_sdcard` for Send) on its job thread. The agent ignores the sliced file Orca
  made, creates a `Handoff` and asks the app to send. The app exports the project
  on the UI thread through Orca's queue for it (`set_queue_on_main_fn`, else a round trip through
  the page), and uploads it as **Send to Pluraprint** does, reporting progress to Orca's job. The
  job succeeds once the server has the project; the panel follows the slicing.
- **Identifying.** Nobody need identify to send where the station lets anyone upload and have
  the server slice: the declaration leaves `person` out and the job is prepared at the station,
  where the person identifies. Where the station wants people identified, the server answers
  `identification_required`; the app remembers it (`identify_to_send`), a notification asks, and
  the send waits, for up to three minutes, until the session names someone; then it sends again.
  Beside a person's own OrcaSlicer the app opens Desktop's
  `pluraprint-desktop://identify?server=…&pid=…` link: OrcaSlicer is in front, so the system
  brings Desktop forward, which Desktop can't do by itself, and Desktop gives OrcaSlicer the screen
  back afterwards. A kiosk's Desktop is asked over the channel (`POST /v1/person/request`), as is
  any Desktop the link couldn't be opened for. A send from the panel waits the same way.
- **Refusals and cancelling.** If **Send to Pluraprint** would be disabled for another reason,
  the job fails and a notification gives the panel's reason with **Show Pluraprint**. Cancelling
  Orca's job stops the upload.
- **Orca's dialogs.** With OrcaSlicer#16709, an agent can take over Orca's print and send dialogs;
  the agent answers `DialogMode.Takeover`, so Print goes straight to the hand-off. Orca 2.5.3 has
  no such mode and shows its dialog.

PrintJobStarted and SendJobStarted for the agent's printer don't warn; every other Print, Send or
upload Orca starts does.
