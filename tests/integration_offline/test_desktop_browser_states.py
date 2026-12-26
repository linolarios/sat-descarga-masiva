"""M6-DESKTOP-P1.1: what the window shows when the state is not the happy path.

The P0 gate proves that a ready demo still looks exactly like the approved design.
This module proves the other half of the milestone: that every *other* answer — a
refusal, a missing client, a lost backend, a command the application did not offer —
reaches the screen as itself, and that a transient message gives the line back.

Everything here drives the real staged page over the real loopback transport in a
real browser, through ``fixtures.desktop_browser``:

- ``probe`` writes a page that waits for the boot to settle, acts like a person
  (a click, an arrow key, ``Esc``), and publishes what it saw in ``data-probe-*``
  attributes. Attributes render nothing, so a probed page can also be photographed.
- ``FixedProvider`` answers with one fixed state, which is how a not-ready surface and
  a clientless surface are staged without inventing adapter behaviour.
- ``launch(staged_token=...)`` is the honest disconnected case: the page loads (static
  files are not token-gated) and every ``POST /api/*`` comes back 403, so the bridge
  rejects with ``BACKEND_UNAVAILABLE``.

Three states are pinned as references next to ``candidate.png``: a not-ready surface, a
clientless one, and the deferred notice. The thresholds are the P0 ones — a new state
gets its own reference, never a looser ruler — and references are only written when
``SAT_UPDATE_REFERENCES=1`` is set, so an ordinary run cannot quietly accept a drift.
The disconnected surface is asserted, not pinned: its frame is composed after a
*refused* fetch, and a frame taken a moment early is a skeleton or a fallback font.
Pinning that would pin the boot flash as truth, which is the one thing this milestone
exists to prevent, so the content is checked on the DOM instead.
"""

from __future__ import annotations

import contextlib
import html as html_module
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from fixtures.desktop_browser import (
    CHROME,
    HARD_DELTA,
    MAE_LIMIT,
    SURFACE_HEIGHT,
    SURFACE_WIDTH,
    FixedProvider,
    capture,
    compare,
    launch,
    probe,
    run_chrome,
    url,
)
from sat_descarga_masiva.application.ports.desktop import (
    AppCommand,
    AppState,
    ClientSummary,
    CommandResult,
    CredentialState,
    CredentialSummary,
    SatAuthentication,
)
from sat_descarga_masiva.application.ports.desktop_screens import ScreenAction, ScreenName
from sat_descarga_masiva.composition.providers.desktop import (
    DEMO_RFC,
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.desktop.demo import DemoAppStateProvider
from support.installation import build_installation, seed_launch

pytestmark = pytest.mark.skipif(CHROME is None, reason="no headless Chrome available")

_EVIDENCE = Path(__file__).resolve().parents[2] / "desktop" / "design" / "evidence"

#: The client the demo reports, so a state reads like the application it came from.
ACME = ClientSummary(name="ACME SA DE CV")

ALL_COMMANDS = tuple(AppCommand)


# --- the scaffolding every test here shares ----------------------------------


def state(
    *,
    ready: bool = True,
    detail: str | None = None,
    client: ClientSummary | None = ACME,
    credentials: CredentialSummary | None = None,
    commands: tuple[AppCommand, ...] = ALL_COMMANDS,
) -> AppState:
    """An application state built from the port's own types, never from raw dicts."""
    return AppState(
        ready=ready,
        detail=detail,
        client=client,
        credentials=credentials
        or CredentialSummary(
            state=CredentialState.CONFIGURED, authentication=SatAuthentication.VERIFIED
        ),
        available_commands=commands,
    )


@contextlib.contextmanager
def serving(provider: Any, tmp_path: Path, **kwargs: Any) -> Iterator[Any]:
    handle = launch(provider, tmp_path, **kwargs)
    try:
        yield handle
    finally:
        handle.close()


def observations(dom: str) -> dict[str, str]:
    """The ``data-probe-*`` attributes a driver published, unescaped."""
    return {
        name: html_module.unescape(value)
        for name, value in re.findall(r'data-probe-([a-z]+)="([^"]*)"', dom)
    }


def page_for(handle: Any, name: str, body: str, *, revert_ms: int | None = None) -> str:
    """Write a probe page into ``handle``'s staging root and return its filename."""
    staged = handle.staged_dir
    assert staged is not None and staged.is_dir()
    return probe(staged, name, body, revert_ms=revert_ms)


def recorded(handle: Any, name: str, body: str, *, revert_ms: int | None = None) -> dict[str, str]:
    """Drive a probe page served by ``handle`` and return what it recorded."""
    page = page_for(handle, name, body, revert_ms=revert_ms)
    return observations(run_chrome(url(handle, page), mode="dom"))


def photographed(
    handle: Any,
    name: str,
    body: str,
    destination: Path,
    *,
    revert_ms: int | None = None,
) -> None:
    """Drive a probe page and photograph it once it has settled."""
    page = page_for(handle, name, body, revert_ms=revert_ms)
    capture(url(handle, page), destination, expect="data-probe-")


def gate(reference: str, rendered: Path) -> None:
    """Hold a frame to its own pinned reference, or pin it on request."""
    target = _EVIDENCE / reference
    if os.environ.get("SAT_UPDATE_REFERENCES") == "1":
        target.write_bytes(rendered.read_bytes())
    assert target.exists(), f"{reference} is missing; pin it with SAT_UPDATE_REFERENCES=1"

    mae, hard, size = compare(target, rendered)

    assert size == (SURFACE_WIDTH, SURFACE_HEIGHT)
    assert mae <= MAE_LIMIT, f"{reference}: mean absolute error {mae:.4f} exceeds {MAE_LIMIT}"
    assert hard == 0, f"{reference}: {hard} pixels differ by more than {HARD_DELTA}"


#: Watch the status line and publish its history as it changes.
_WATCH = """
  var history = [];
  function note() {
    var now = api.label();
    if (history[history.length - 1] !== now) history.push(now);
    api.mark("history", history.join(" | "));
  }
"""


# --- a healthy surface -------------------------------------------------------


def test_a_ready_surface_shows_the_application_state(tmp_path: Path) -> None:
    body = """
  api.mark("label", api.label());
  api.mark("client", api.text(".client-value"));
  api.mark("fiel", api.text("#fiel-value"));
  api.mark("check", api.text("#fiel-check"));
  api.mark("dimmed", api.dimmed());
"""
    with serving(DemoAppStateProvider(), tmp_path) as handle:
        seen = recorded(handle, "ready", body)

    assert seen["label"] == "SISTEMA LISTO"
    assert seen["client"] == "ACME SA DE CV"
    assert seen["fiel"] == "LISTA"
    assert seen["check"] == "\u2713"
    assert seen["dimmed"] == "0"


def test_the_window_holds_the_keyboard_from_the_first_frame(tmp_path: Path) -> None:
    """No click is needed before the arrow keys work: the surface takes the focus."""
    with serving(DemoAppStateProvider(), tmp_path) as handle:
        seen = recorded(handle, "focus", 'api.mark("focused", api.focused());')

    assert seen["focused"] == "design-surface"


# --- the pointer and the keyboard reach the same place -----------------------


def test_a_click_selects_and_activates(tmp_path: Path) -> None:
    provider = FixedProvider(state())
    body = (
        _WATCH
        + """
  api.click("H");
  setTimeout(function () { note(); api.mark("selected", api.current()); }, 60);
"""
    )
    with serving(provider, tmp_path) as handle:
        seen = recorded(handle, "click", body)

    assert seen["selected"] == "H"
    assert seen["history"].split(" | ")[-1] == "EN DESARROLLO"
    assert provider.calls == [AppCommand.HISTORY]


def test_an_arrow_key_moves_the_selection_and_asks_nothing(tmp_path: Path) -> None:
    provider = FixedProvider(state())
    body = """
  api.key("ArrowDown");
  api.mark("first", api.current());
  api.key("ArrowDown");
  api.mark("second", api.current());
  api.key("ArrowUp");
  api.mark("third", api.current());
"""
    with serving(provider, tmp_path) as handle:
        seen = recorded(handle, "arrows", body)

    # The menu is C, A, D, P, H, V, S and opens on C: Down, Down, Up walks C -> A -> D -> A.
    assert (seen["first"], seen["second"], seen["third"]) == ("A", "D", "A")
    assert provider.calls == [], "moving the selection is not asking for anything"


def test_escape_at_the_menu_never_leaves_the_application(tmp_path: Path) -> None:
    """`Esc` dismisses the topmost layer; at the menu there is none, so it does nothing.

    The window closing is an explicit action (`S`), and this is the assertion that keeps
    it that way: one keypress too many must not end a session.
    """
    provider = FixedProvider(state())
    with serving(provider, tmp_path) as handle:
        seen = recorded(
            handle,
            "escape-idle",
            """
  api.key("Escape");
  setTimeout(function () {
    api.mark("selected", api.current());
    api.mark("focused", api.focused());
  }, 60);
""",
        )

        deadline = time.monotonic() + 2
        while not handle.bridge.closed and time.monotonic() < deadline:
            time.sleep(0.02)

        assert handle.bridge.closed is False, "Escape must never ask for a shutdown"
        assert handle.shutdown_requested.is_set() is False

    assert seen["selected"] == "C", "Escape does not walk the selection to the exit row"
    assert seen["focused"] == "design-surface", "the keyboard stays on the menu"
    assert provider.calls == []


def test_s_still_leaves_the_window(tmp_path: Path) -> None:
    """The explicit exit is unchanged: `S` answers `exit` and the shutdown follows."""
    provider = FixedProvider(state())
    with serving(provider, tmp_path) as handle:
        seen = recorded(handle, "exit", 'api.key("S"); api.mark("selected", api.current());')

        assert seen["selected"] == "S"
        deadline = time.monotonic() + 10
        while not handle.shutdown_requested.is_set() and time.monotonic() < deadline:
            time.sleep(0.05)

        assert handle.shutdown_requested.is_set(), "the window was never asked to close"
        handle.thread.join(5)
        assert handle.bridge.closed is True
    assert provider.calls == [], "exit is lifecycle: the application is not asked"


# --- the three answers a command can get -------------------------------------


def test_a_deferred_command_is_reported_and_taken_back(tmp_path: Path) -> None:
    """The line says the work has not started, then hands itself back."""
    provider = FixedProvider(state())
    body = (
        _WATCH
        + """
  api.click("D");
  (function tick(n) {
    note();
    var done = history.length > 1 && history[history.length - 1] === "SISTEMA LISTO";
    if (!done && n < 600) setTimeout(function () { tick(n + 1); }, 10);
  })(0);
"""
    )
    with serving(provider, tmp_path) as handle:
        seen = recorded(handle, "deferred", body, revert_ms=120)

    assert seen["history"] == "SISTEMA LISTO | EN DESARROLLO | SISTEMA LISTO"
    assert provider.calls == [AppCommand.DOWNLOAD]


def test_a_refusal_shows_the_applications_own_words(tmp_path: Path) -> None:
    provider = FixedProvider(
        state(), refusal=CommandResult(accepted=False, detail="EL PERIODO EST\u00c1 VAC\u00cdO")
    )
    body = (
        _WATCH
        + """
  api.click("P");
  setTimeout(function () { note(); }, 60);
"""
    )
    with serving(provider, tmp_path) as handle:
        seen = recorded(handle, "refused", body)

    assert seen["history"].split(" | ")[-1] == "EL PERIODO EST\u00c1 VAC\u00cdO"
    assert provider.calls == [AppCommand.PROCESS_PERIOD]


def test_an_unavailable_command_never_reaches_the_application(tmp_path: Path) -> None:
    """A dimmed row is answered locally; the application is never asked for it."""
    offered = tuple(command for command in ALL_COMMANDS if command is not AppCommand.PROCESS_PERIOD)
    provider = FixedProvider(state(commands=offered))
    body = (
        _WATCH
        + """
  api.mark("dimmed", api.dimmed());
  api.click("P");
  setTimeout(function () { note(); }, 60);
"""
    )
    with serving(provider, tmp_path) as handle:
        seen = recorded(handle, "unavailable", body)

    assert seen["dimmed"] == "1"
    assert seen["history"].split(" | ")[-1] == "NO DISPONIBLE"
    assert provider.calls == []


# --- the frames that are pinned ----------------------------------------------


def test_a_not_ready_surface_is_pinned_and_says_why(tmp_path: Path) -> None:
    provider = FixedProvider(
        state(
            ready=False,
            detail="FALTA CARGAR LA FIEL",
            credentials=CredentialSummary(state=CredentialState.NOT_CONFIGURED),
        )
    )
    body = """
  api.mark("label", api.label());
  api.mark("fiel", api.text("#fiel-value"));
  api.mark("check", api.text("#fiel-check"));
  api.mark("styled", document.querySelector("#fiel-value").className);
"""
    frame = tmp_path / "notready.png"
    with serving(provider, tmp_path) as handle:
        seen = recorded(handle, "notready", body)
        photographed(handle, "notready-frame", 'api.mark("label", api.label());', frame)

    assert seen["label"] == "FALTA CARGAR LA FIEL"
    assert seen["fiel"] == "NO CONFIGURADA"
    # No credential, no check mark: a cross would be a claim about SAT this state never made.
    assert seen["check"] == ""
    assert "is-not-ready" in seen["styled"]
    gate("candidate_notready.png", frame)


def test_a_state_without_a_client_claims_no_client(tmp_path: Path) -> None:
    provider = FixedProvider(state(client=None))
    body = 'api.mark("client", api.text(".client-value"));'
    frame = tmp_path / "noclient.png"
    with serving(provider, tmp_path) as handle:
        seen = recorded(handle, "noclient", body)
        photographed(
            handle, "noclient-frame", 'api.mark("client", api.text(".client-value"));', frame
        )

    assert seen["client"] == "SIN CONTRIBUYENTE"
    gate("candidate_noclient.png", frame)


def test_a_lost_backend_is_never_a_healthy_surface(tmp_path: Path) -> None:
    """The page loads; every API call is refused. Nothing on screen may sound healthy."""
    frame = tmp_path / "disconnected.png"
    with serving(DemoAppStateProvider(), tmp_path, staged_token="stale-token") as handle:
        page = page_for(handle, "disconnected", 'api.mark("label", api.label());')
        dom = capture(url(handle, page), frame, expect='data-sat-bridge="unavailable"')

    assert 'data-sat-error="BACKEND_UNAVAILABLE"' in dom
    for healthy in ("SISTEMA LISTO", "ACME SA DE CV", "LISTA"):
        assert healthy not in dom, f"a lost backend still showed {healthy}"
    assert "SIN CONEXI\u00d3N" in dom, "the status line never said the bridge was gone"
    assert "SIN CONTRIBUYENTE" in dom, "a lost backend still claimed a client"


def test_the_deferred_notice_is_pinned(tmp_path: Path) -> None:
    """The notice is transient, so the frame is taken with the revert pinned far out."""
    provider = FixedProvider(state())
    body = 'api.click("D"); setTimeout(function () { api.mark("label", api.label()); }, 80);'
    frame = tmp_path / "deferred.png"
    with serving(provider, tmp_path) as handle:
        photographed(handle, "deferred-frame", body, frame, revert_ms=10_000_000)

    gate("candidate_deferred.png", frame)


def test_the_accounts_editor_is_pinned(tmp_path: Path) -> None:
    """``[A]`` with a saved draft: two accounts typed, every other role still blank.

    The provider is the real one over a real installation, so the frame is what a person
    sees after GENERAR and one GUARDAR. The page is photographed only once the editor has
    drawn its rows, so the frame is never a half-painted panel.
    """
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        data_root=build_installation(tmp_path / "datos", chart=False),
        selected_client=DEMO_RFC,
    )
    assert isinstance(provider, DesktopScreenProvider)
    seed_launch(provider)
    try:
        generated = provider.perform(ScreenName.ACCOUNTS, ScreenAction.GENERATE)
        assert generated.accepted
        saved = provider.perform(
            ScreenName.ACCOUNTS,
            ScreenAction.SAVE,
            values={"ingresos": "401-001", "gasto": "601-001"},
        )
        assert saved.accepted

        body = """
  api.click("A");
  (function wait(n) {
    var rows = document.querySelectorAll("[data-role-input]").length;
    if (rows > 0 || n > 400) {
      api.mark("rows", rows);
      api.mark("screen", document.getElementById("screen").getAttribute("data-screen") || "");
      return;
    }
    setTimeout(function () { wait(n + 1); }, 10);
  })(0);
"""
        frame = tmp_path / "accounts.png"
        with serving(
            DemoAppStateProvider(), tmp_path, screens=provider, progress=provider.progress
        ) as handle:
            seen = recorded(handle, "accounts", body)
            photographed(handle, "accounts-frame", body, frame)
    finally:
        provider.close()

    assert int(seen["rows"]) > 2, "the editor drew no role rows"
    gate("candidate_accounts.png", frame)
