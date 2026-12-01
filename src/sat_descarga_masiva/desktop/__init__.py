"""The desktop adapter (M6-DESKTOP-P1): a WebView surface over the application port.

Nothing here is imported by the engine, and nothing here imports the engine's
adapters: the package depends on the standard library plus
``application.ports.desktop``, and on ``webview``/``http.server`` only inside the
module that owns that transport. The composition root (``composition.desktop``) is
the single place where a provider is built and a surface is launched.

Module map:

- ``contract`` — envelope, the four error codes, application value → wire dict;
- ``menu_map`` — the `[D]`…`[S]` keys → application commands (and exit);
- ``bridge`` — transport-agnostic dispatch, lifecycle lock, close handshake;
- ``api`` — the four methods a WebView may call;
- ``demo`` — the P1 provider (a fixed, honest snapshot);
- ``platform_backend`` — which GUI backend this platform gets;
- ``runtime_assets`` — the exact files a surface ships, and the only stager;
- ``devserver`` — the loopback HTTP transport (dev and browser E2E);
- ``host`` — the native pywebview window.
"""

from __future__ import annotations

__all__: tuple[str, ...] = ()
