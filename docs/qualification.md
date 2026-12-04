# Qualification

The plugin refuses OrcaSlicer versions it has not been qualified on (`QUALIFIED_ORCA_VERSIONS` in
`constants.py`). Qualifying a version means running this checklist on Windows x64 and macOS ARM64
with a real Pluraprint server and Desktop, then adding the version.

Record each run (versions, platform, date, result per step) in the pull request that adds the
version.

## Loading

- [ ] Installed as `pluraprint.whl` with grants pre-written, Orca loads the plugin without asking
      for permission, and the panel opens as a one-row bar docked under the 3D view once the 3D
      view shows.
- [ ] The bar shows the person (or **Identify yourself**), the printer, process and filament chips
      with swatches, one line of what matters most and **Send to Pluraprint**, at 1 080p and at a
      narrow window width; a send shows its progress in the button, then the result line with
      **Done**.
- [ ] Docking the panel at the left or right, or dragging it taller, shows the full layout;
      docking it back at the bottom shows the bar. Orca restores the last layout after a restart.
- [ ] Closing the panel shows "The Pluraprint panel is closed." with **Show it**, which reopens it
      where it was. Nothing else reopens it, apart from Orca's Print or Send with the Pluraprint
      printer agent.
- [ ] Closing the panel and running **Pluraprint** from Orca's plugin menu brings it back.
- [ ] After reopening from the notification, disabling the plugin closes the panel (Orca filed it
      under the plugin).
- [ ] After replacing the wheel and removing `__whl_extracted__/pluraprint_orcaslicer`, Orca runs
      the new version (the panel footer shows it).
- [ ] With no launch file, the panel says to open OrcaSlicer from Pluraprint and nothing else
      happens.
- [ ] The panel follows Orca's light and dark themes, and its Content Security Policy blocks a
      test `fetch()` from the page.

## Pluraprint tab

- [ ] The **Pluraprint** tab appears after Orca's own tabs with the Pluraprint icon, in light
      and dark themes.
- [ ] Opening it shows the launcher briefly, with the Pluraprint logo readable in light and dark
      themes, then the station pages, signed in as the station.
- [ ] Reloading the station pages keeps them signed in; the spent sign-in link can't be reused.
- [ ] With Desktop stopped, the launcher waits and signs in once Desktop is back.
- [ ] After **Send to Pluraprint**, the tab shows the job's page and the result card points to it.
- [ ] Idle reset returns the station pages home and forgets the person.
- [ ] Following a link from the station pages to another site and back never signs that site in.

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

- [ ] **Send to Pluraprint** stays disabled with the right reason for: nobody identified, empty
      plate, a non-Pluraprint preset, no printer that fits.
- [ ] Sending a two-plate project with unsaved edits uploads with progress, then shows the job,
      print time, material and cost; the job holds both plates and the edits.
- [ ] Edited settings arrive as tweaks in the declaration.
- [ ] Disconnecting the network mid-upload shows a sentence and leaves no file in
      `storage/outbox/`.
- [ ] Orca's own Print and Send buttons show the warning notification.

## Desktop

- [ ] Identifying with card, PIN and QR shows the person; **Not you?** clears them in Desktop too.
- [ ] Idle reset clears the person and the result card.
- [ ] Quitting Desktop shows the warning notice; restarting it recovers without restarting Orca.
- [ ] A token expiring during a send renews without failing the send.

## Network

- [ ] A server with a certificate from a private CA in the operating system's trust store works.
- [ ] A redirecting server address is refused with the administrator sentence.
- [ ] A system proxy is used for the server and bypassed for `127.0.0.1`.
