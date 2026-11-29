"""The CLI adapter — §7b's presentation half, and nothing else (§4 #6, §7b).

`cli` parses, validates, loads config and renders; it invokes use cases and owns no
business rule. CLI-3 builds the whole presentation layer:

- :mod:`sat_descarga_masiva.cli.labels` — canonical engine vocabulary → es-MX copy;
- :mod:`sat_descarga_masiva.cli.render` — pure fact → static line rendering;
- :mod:`sat_descarga_masiva.cli.theme` — the only place a colour or glyph is named;
- :mod:`sat_descarga_masiva.cli.screen` — pure screen and panel builders;
- :mod:`sat_descarga_masiva.cli.reporter` — the stable-line ``ProgressReporter``;
- :mod:`sat_descarga_masiva.cli.rich_reporter` — the one live region, with its own
  lock, its own refresh monitor and a non-raising surface;
- :mod:`sat_descarga_masiva.cli.clock` — the injected header clock (presentation
  time, never the engine's);
- :mod:`sat_descarga_masiva.cli.menu` — the action catalogue, enabled or announced;
- :mod:`sat_descarga_masiva.cli.input` — one line at a time, EOF included;
- :mod:`sat_descarga_masiva.cli.animation` — the static/live decision;
- :mod:`sat_descarga_masiva.cli.shell` — draw, read, dispatch, return a code;
- :mod:`sat_descarga_masiva.cli.options` — argv → options, refusing rather than
  exiting;
- :mod:`sat_descarga_masiva.cli.version` — the installed version, or ``dev``;
- :mod:`sat_descarga_masiva.cli.main` — the presentation composition root;
- :mod:`sat_descarga_masiva.cli.__main__` — ``python -m`` delegation only.

Only ``Salir`` is enabled: every other option is announced under ``PRÓXIMAMENTE``
until the slice that builds its flow. No composition of a use case, an adapter or a
credential lives here yet — CLI-4 owns that wiring.

Nothing here re-exports another module: each part is imported where it is used, so
a cycle cannot form as the package grows.
"""
