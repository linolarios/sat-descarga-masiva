"""The CLI adapter — §7b's rendering half, and nothing else (§4 #6, §7b).

`cli` parses, validates, loads config and renders; it invokes use cases and owns no
business rule. This slice builds only the presentation layer:

- :mod:`sat_descarga_masiva.cli.labels` — canonical engine vocabulary → es-MX copy;
- :mod:`sat_descarga_masiva.cli.render` — pure fact → static line rendering;
- :mod:`sat_descarga_masiva.cli.reporter` — the non-animated ``ProgressReporter``
  §7b requires for non-TTY output, CI, redirected logs and ``--no-animation``;
- :mod:`sat_descarga_masiva.cli.animation` — the static/live decision, as a pure
  function of the flag and the TTY bit.

Presentation lands before animation on purpose: the static path is the one that
must always work, so it is the one built first. No entry point, no menu and no
composition root exist yet — argv, per-client iteration and wiring belong to the
slices that build them.

Nothing here re-exports another module: each part is imported where it is used, so
a cycle cannot form as the package grows.
"""
