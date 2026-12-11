# Qualification

The plugin refuses OrcaSlicer versions it has not been qualified on (`QUALIFIED_ORCA_VERSIONS` in
`constants.py`). Qualifying a version means running this checklist on Windows x64 and macOS ARM64
with a real Pluraprint server and Desktop, then adding the version. The [User mode](#user-mode)
section runs on a computer with no kiosk setup; the rest is a kiosk's.

Record each run (versions, platform, date, result per step) in the pull request that adds the
version.

## Loading

- [ ] Installed as `pluraprint.whl` with grants pre-written, Orca loads the plugin without asking
      for permission and shows no panel; presets sync and the selection is read with the panel
      hidden (its page keeps running).
- [ ] **Pluraprint** in Orca's plugin menu shows the panel as a one-row bar docked under the 3D
      view, without a flash of it at start when hidden. After a restart it is shown again.
- [ ] The bar shows the person (or **Not identified**), the printer, process and filament chips
      with swatches, one line of what matters most and **Send to Pluraprint**, at 1 080p and at a
      narrow window width; a send shows its progress in the button, then the result line with
      **Done**.
- [ ] Docking the panel at the left or right, or dragging it taller, shows the full layout;
      docking it back at the bottom shows the bar. Orca restores the last layout after a restart.
- [ ] Closing the panel hides it, with no notification, and it stays hidden after a restart;
      nothing but the plugin menu and a **Show Pluraprint** link shows it again.
- [ ] After showing it from a notification's link, disabling the plugin closes the panel (Orca
      filed it under the plugin).
- [ ] After replacing the wheel and removing `__whl_extracted__/pluraprint_orcaslicer`, Orca runs
      the new version (the panel footer shows it).
- [ ] With no launch file, the panel asks for the Pluraprint address and nothing reaches the
      network until the person signs in.
- [ ] The panel follows Orca's light and dark themes, and its Content Security Policy blocks a
      test `fetch()` from the page.

## User mode

On OrcaSlicer 2.5.3, installed once from Orca's Plugins window with no launch file, and once by
Desktop as a connected install (launch file without a channel). Use a test server with
**OrcaSlicer on people's own computers** on, and two people: one whose role may send to print
from OrcaSlicer, and one whose role finishes at a station.

- [ ] Sign in: entering `print.example.edu` (no scheme) opens the browser on the approval page,
      and the panel and bar show the same code as the page. Approving signs the panel in within
      a few seconds, names the person, and syncs presets. `http://` addresses are refused.
- [ ] A first sign-in to a new address works, or Orca asks for network access; note which, and
      whether a restart was needed.
- [ ] `pluraprint-connection.json` in the plugin's storage folder is readable only by the user
      (`ls -l` on macOS; the file's ACL on Windows) and holds no copy of the token anywhere else
      (Orca's log, the panel's page).
- [ ] Declining the sign-in, letting it expire and **Cancel** each end it with the right sentence,
      and a new sign-in works afterwards.
- [ ] Send: **Send to Pluraprint** and Orca's **Print** through the printer agent both send as
      the signed-in person; the job in Pluraprint has them as its owner. No tab, job window or
      station page opens; the job card appears with swatches, estimate, cost and steps, in light
      and dark themes, in the full layout and the bar.
- [ ] Send to print: for the person allowed to, the card's **Send to print** queues the job, the
      card updates and a notification says it is queued.
- [ ] Finish at a station: for the person whose role sends only at a station, the card says to
      finish at a station; the job is there to approve, set up and queue in person. A job that
      needs a decision offers **Open in Pluraprint**, which opens its Prepare in the browser.
- [ ] Approving or rejecting the job in Pluraprint updates the card within about 10 seconds with
      the panel shown, and within about a minute with it hidden, with a notification.
- [ ] Material limits: a non-Pluraprint filament, or a project setting outside its limit, keeps
      **Send to Pluraprint** disabled with the reason, as on a kiosk.
- [ ] Sign out: the connection disappears from the person's connections in Pluraprint, the file
      is deleted, and the address is remembered for the next sign-in.
- [ ] A revoked connection: disconnecting this computer in Pluraprint signs the panel out at its
      next request with "Your Pluraprint sign-in has ended" and a notification.
- [ ] The setting turned off: with **OrcaSlicer on people's own computers** off, the panel signs
      out with the administrator sentence, and signing in is refused the same way.
- [ ] Restarting OrcaSlicer keeps the person signed in without the browser.
- [ ] Orca's Device (Web) tab for a Pluraprint printer shows no station pages, and the Pluraprint
      tab explains that station pages are on kiosks.

## Pluraprint tab

- [ ] The **Pluraprint** tab appears after Orca's own tabs with the Pluraprint icon, in light
      and dark themes.
- [ ] Opening it shows the launcher briefly, with the Pluraprint logo readable in light and dark
      themes, then the station pages, signed in as the station.
- [ ] Reloading the station pages keeps them signed in; the spent sign-in link can't be reused.
- [ ] With Desktop stopped, the launcher waits and signs in once Desktop is back.
- [ ] After **Send to Pluraprint**, the tab shows the job's page.
- [ ] Idle reset returns the station pages home and forgets the person.
- [ ] Following a link from the station pages to another site and back never signs that site in.

## Job window

- [ ] After **Send to Pluraprint** reaches its job, a window titled "Pluraprint · Job #…" opens
      in front of Orca, centered on it, shows the launcher briefly, then the job's Prepare alone
      (no station tabs) signed in as the station. The result card says to finish it in its
      window. No "Sent to Pluraprint as job" notification appears.
- [ ] Buttons, selects and list rows in the window and the tab are not filled with Orca's teal;
      only the primary action is.
- [ ] Queueing or approving the job closes the window, and a notification says the job is in the
      queue. Rejecting or cancelling it closes the window without one.
- [ ] The same happens after **Print** and **Send** through the printer agent.
- [ ] Links in the window's station pages load in the window and stay on the instance's origin;
      note what a link that opens a new window (`target="_blank"`) does.
- [ ] The station pages in the window hear `pluraprint.station.open` and `pluraprint.station.reset`
      through the bridge, and a test `window.orca.postMessage({type: "ready"})` without the
      nonce from the station pages gets no link.
- [ ] Reloading the window keeps the station pages signed in, or leaves the spent launcher
      waiting; it never signs in again with the old link.
- [ ] A second send closes the first window and opens one for the new job; there is never more
      than one.
- [ ] Closing the window points the result card to the tab; sending again opens a new window.
- [ ] Idle reset closes the window.
- [ ] Disabling the plugin closes the window (Orca filed it under the plugin).
- [ ] The window follows Orca's light and dark themes and can be resized and maximized.

## Presets

- [ ] On first start the Pluraprint printers, processes and filaments appear under
      `_local/pluraprint/`, and each process lists only its own printers
      (`compatible_printers` with full names).
- [ ] Changing a material on the server updates Orca's lists within seconds, without a restart.
- [ ] Withdrawing the selected filament on the server keeps it selected, the check refuses it,
      and choosing another removes it on the next sync.
- [ ] A reload with an edited, selected Pluraprint preset does not discard the edit.
- [ ] Starting offline shows the last presets.

## Slicing check

- [ ] A Pluraprint process slices normally with Pluraprint presets.
- [ ] A non-Pluraprint filament, a filament the printer can't use, and a setting outside a limit
      each fail the slice with the panel's sentence.
- [ ] Disabling the plugin makes Pluraprint processes refuse to slice.

## Sending

- [ ] **Send to Pluraprint** stays disabled with the right reason for: empty plate, a
      non-Pluraprint preset, no printer that fits. Nobody identified doesn't disable it.
- [ ] Sending a two-plate project with unsaved edits uploads with progress, then shows the job,
      print time, material and cost (when the server gives one); the job holds both plates and
      the edits.
- [ ] Edited settings arrive as tweaks in the declaration: unsaved edits, a process or filament
      preset saved from a Pluraprint one (its notes keep the `pluraprint-ref` line), a person's own
      process preset, and settings a reopened project brings with it; each filament slot on its
      own. A value outside a material's limit blocks the send with the limit's sentence.
- [ ] Disconnecting the network mid-upload shows a sentence and leaves no file in
      `storage/outbox/`.
- [ ] With printer agents off, Orca's own Print and Send upload to the print host every
      Pluraprint machine preset names (`<origin>/api/slicing/v1/orca/print-host`); Orca's
      connection test for it passes, and the upload gets the server's clear refusal pointing to
      **Send to Pluraprint**, shown by Orca as is. Orca also shows the warning notification with
      **Show Pluraprint**. No job is made. A print to one of the person's own printers shows no
      warning.
- [ ] Changing a printer setting disables **Send to Pluraprint** with "Pluraprint uses its own
      printer settings. Revert your printer changes to send."; reverting enables it again.
- [ ] Changing `post_process`, `filename_format` or a G-code template in the process preset
      disables **Send to Pluraprint** with a sentence naming the setting; other process changes
      (layer height, supports) are sent as tweaks.
- [ ] With the server's upload admission saturated, the panel shows "Pluraprint is busy,
      retrying…" and the send completes once the server takes it, as one job.
- [ ] A job's result without a cost shows no cost.

## Printer agent (experimental)

With `"use_printer_agents": true` in `OrcaSlicer.conf`:

- [ ] Orca lists the **Pluraprint** printer agent, with the plugin's version, and the plugin
      loads without an error about a conflicting agent id.
- [ ] Selecting a Pluraprint machine preset switches to the agent, and the print dialog and the
      Device tab show one printer, online and idle, keyed by the preset's print host (the
      server's host name). It stays
      online for several minutes without any real printer on the network.
- [ ] With a preset without a print host, the printer appears as **Pluraprint** (`pluraprint`)
      and can be selected without entering an access code.
- [ ] **Print** with a person identified: Orca's dialog accepts the printer (model, storage) and
      its job passes `verify_job`; the panel stays as it was, the project is exported, Orca's job
      shows upload progress and succeeds, and the job window opens with the job. The job holds
      every plate and unsaved edits, not Orca's sliced file.
- [ ] **Print** with nobody identified, at a station that lets anyone upload and slice: the job
      is sent with no person and its window opens, where the person identifies to prepare it.
- [ ] **Print** with nobody identified, at a station that wants people identified: a notification
      asks to identify in Pluraprint Desktop, Desktop comes to the front with its identification,
      and once someone identifies the print goes ahead and
      OrcaSlicer comes back to the front. Nobody identifying within three minutes fails Orca's
      job with a sentence. The next Print asks before exporting.
- [ ] The Device (Web) tab of a Pluraprint printer shows the station's pages once the Pluraprint
      tab or a job window has opened, and how to sign in before.
- [ ] **Send** (send to printer storage) does the same.
- [ ] With an empty plate or a non-Pluraprint filament, Orca's job fails and a notification gives
      the panel's reason with **Show Pluraprint**; nothing is uploaded.
- [ ] Pressing **Send to Pluraprint**, then Orca's **Print** while it uploads, fails the Print
      with "Pluraprint is already sending a project…".
- [ ] Cancelling Orca's job during the upload stops it, leaves nothing in `storage/outbox/`, and
      the panel returns to idle.
- [ ] Orca's job succeeding doesn't hide the panel's result; note where Orca goes afterwards
      (2.5.3 jumps to the Device tab).
- [ ] Print and Send through the agent show no warning notification; a print-host upload does.
- [ ] Device commands from Orca's Device tab (temperatures, axes, camera) show Orca's "not
      supported" message and reach no printer.
- [ ] Disabling the plugin or its printer agent capability leaves Orca without a live printer
      agent for Pluraprint presets, and re-enabling restores it.
- [ ] Where Orca includes OrcaSlicer#16709: **Print** and **Send** skip Orca's dialogs
      (`DialogMode.Takeover`) and go straight to the hand-off, for all plates and for one plate.

## Desktop

- [ ] Identifying in any way the station offers shows the person; **Not you?** clears them in Desktop too.
- [ ] Idle reset clears the person and the result card.
- [ ] Quitting Desktop shows the warning notice; restarting it recovers without restarting Orca.
- [ ] A token expiring during a send renews without failing the send.

## Network

- [ ] A server with a certificate from a private CA in the operating system's trust store works.
- [ ] A redirecting server address is refused with the administrator sentence.
- [ ] A system proxy is used for the server and bypassed for `127.0.0.1`.
