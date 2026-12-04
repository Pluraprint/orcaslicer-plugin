# Contributing

Thanks for helping. Issues and pull requests are welcome; for a larger change, open an issue
first so we can agree on the approach.

## Ground rules

- **Standard library only at runtime.** OrcaSlicer's embedded Python has no third-party
  packages, and a plugin that declares dependencies makes Orca try to install them. If something
  is truly needed, vendor it with `scripts/vendor.py`, pinned by hash, with its license.
- **The protocol comes from Pluraprint.** `schemas/protocol-1.json` is exported from Pluraprint's
  shared types, and `src/pluraprint_orcaslicer/contracts.py` is generated from it. Don't edit
  either by hand; a protocol change starts in Pluraprint.
- **Respect Orca's threads.** Anything that touches Orca's UI, plater or presets runs on the UI
  thread; network work runs on the plugin's worker. [Architecture](docs/architecture.md) explains
  how the panel keeps the two apart.
- **Never log secrets.** Tokens, the channel key, server addresses with credentials and people's
  details stay out of logs, errors and reprs.
- **Write for people at a kiosk.** Messages in the panel are one plain sentence that says what to
  do next.

## Before you open a pull request

```bash
uv run poe fix       # format and apply safe lint fixes
uv run poe check     # ruff, pyright (strict) and pytest
uv run poe build     # when packaging or the panel changed
```

Changes to the panel or to how the plugin calls Orca also need a pass through the relevant
[qualification](docs/qualification.md) steps in a real OrcaSlicer.

Use [Conventional Commits](https://www.conventionalcommits.org/) for commit subjects and pull
request titles, for example `fix(panel): keep the person card when Desktop reconnects`.

By contributing you agree that your contribution is licensed under the
[AGPL-3.0](LICENSE).
