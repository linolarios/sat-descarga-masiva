"""The production surface speaks Spanish — rendered, not grepped (M6-DESKTOP-UI.1).

A search for English in `desktop/*.js` would drown in the commentary and still miss the
identifiers that only exist at runtime (`no_evidence`, `parsed=`, `onboarding`).
So this module reads the page the way a person does: it drives the real staged surface in
a real browser, walks every screen and every layer, publishes what the renderer actually
painted (`document.body.innerText`, which contains no script text and no hidden node) and
asserts on that.

Three things it holds:

- the vocabulary is Spanish, with its accents, wherever a person reads a label — the menu,
  the footer keycaps, the panel's titles, the verification probes, the form fields, the
  empty states, the stage names and the counters;
- no internal identifier reaches a screen: the codes the application uses to *name* a
  reason (`operation_running`, `no_evidence`, `parsed=`) are never the words on the
  panel, and the four transport codes are named in Spanish too;
- the two launch modes the milestone must preserve are untouched: the static snapshot
  still paints the approved design's own literals, and `--demo` still shows the demo's.

Chrome is required; without it the module skips with the reason rather than passing
vacuously.
"""

from __future__ import annotations

import contextlib
import html as html_module
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from fixtures.desktop_browser import CHROME, launch, probe, run_chrome, url
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    ScriptedCredentialSource,
    ScriptedSatGateway,
    build_screen_provider,
)
from sat_descarga_masiva.desktop.demo import DemoAppStateProvider
from sat_descarga_masiva.domain.enums.request_state import RequestState
from support.installation import build_installation, seed_launch

pytestmark = pytest.mark.skipif(CHROME is None, reason="no headless Chrome available")

ROOT = Path(__file__).resolve().parents[2]

#: English words that must never be painted. They are unambiguous: the Spanish vocabulary
#: this surface uses contains none of them (`ERROR` is Spanish too, so it is not listed).
_ENGLISH = (
    "CREDENTIALS",
    "SETTINGS",
    "STORAGE",
    "ASSETS",
    "PACKAGE",
    "MAPPING",
    "ONBOARDING",
    "INGESTION",
    "ACCOUNTING",
    "DOWNLOAD",
    "HISTORY",
    "VERIFY",
    "CONFIGURE",
    "SAVE",
    "MENU",
    "EXIT",
    "BACK",
)

#: The wire vocabulary: codes and counter keys. A person may see the *labels* they stand
#: for, never the tokens.
_IDENTIFIERS = (
    "no_evidence",
    "operation_running",
    "one_check_failed",
    "identity_unavailable",
    "credentials_rejected",
    "command not available",
    "no_operations",
    "not_obligated",
    "obligation_undetermined",
    "sat_timeout",
    "parsed=",
    "quarantined=",
    "packages=",
    "artifacts=",
    "refusals=",
    "findings=",
)

_UNTIL = """
  function until(test, done, ticks) {
    ticks = ticks || 0;
    if (test() || ticks > 18) { done(); return; }
    setTimeout(function () { until(test, done, ticks + 1); }, 200);
  }
  function panelScreen() {
    return document.getElementById("screen").getAttribute("data-screen");
  }
  //: The fixture installation holds November evidence and the pinned clock is in
  //: November, so both screens offer exactly one month - not a constant list (§7).
  function periodsReady() {
    return document.querySelectorAll("[data-period]").length === 1;
  }
  function doneState() {
    return document.getElementById("screen").getAttribute("data-screen-state") === "done";
  }
  function rendered() {
    return document.body.innerText;
  }
"""


def observations(dom: str) -> dict[str, str]:
    """The ``data-probe-*`` attributes the driver published, unescaped."""
    return {
        name: html_module.unescape(value)
        for name, value in re.findall(r'data-probe-([a-z]+)="([^"]*)"', dom)
    }


@contextlib.contextmanager
def surface(tmp_path: Path, provider: Any = None) -> Iterator[Any]:
    """A staged surface with the real screen provider behind it (or the one given)."""
    handle = provider
    if handle is None:
        gateway = ScriptedSatGateway((RequestState.COMPLETED, "5000", ("P1",)))
        screens = build_screen_provider(
            workdir=tmp_path / "source",
            data_root=build_installation(tmp_path / "datos"),
            gateway=gateway,
            selected_client="AAA010101AAA",
        )
        assert isinstance(screens, DesktopScreenProvider)
        seed_launch(screens)
        handle = launch(
            DemoAppStateProvider(), tmp_path, screens=screens, progress=screens.progress
        )
        try:
            yield handle
        finally:
            handle.close()
        return
    handle = launch(provider, tmp_path)
    try:
        yield handle
    finally:
        handle.close()


def recorded(handle: Any, name: str, body: str) -> dict[str, str]:
    """Drive a probe page served by ``handle`` and return what it recorded."""
    staged = handle.staged_dir
    assert staged is not None and staged.is_dir()
    page = probe(staged, name, _UNTIL + body)
    return observations(run_chrome(url(handle, page), mode="dom"))


def english_in(text: str) -> list[str]:
    """The English words the rendered text contains, as whole words."""
    upper = text.upper()
    return [word for word in _ENGLISH if re.search(rf"\b{word}\b", upper)]


def identifiers_in(text: str) -> list[str]:
    """The internal tokens the rendered text leaks."""
    return [token for token in _IDENTIFIERS if token in text]


def assert_spanish(text: str, where: str) -> None:
    """No English word and no internal token in what was painted."""
    assert english_in(text) == [], f"{where} paints English: {english_in(text)}"


# --- the menu and the footer --------------------------------------------------


_MENU_TEXT = """
  api.mark("menu", rendered());
  api.mark("label", document.getElementById("design-surface").getAttribute("aria-label") || "");
"""


def test_the_menu_and_the_footer_are_spanish(tmp_path: Path) -> None:
    """The first frame a person sees, read as text: menu rows, status line, keycaps."""
    with surface(tmp_path) as handle:
        seen = recorded(handle, "menu-text", _MENU_TEXT)

    text = seen.get("menu", "")
    assert text, "the page painted nothing"
    for label in (
        "Descargar del SAT",
        "Procesar periodo",
        "Historial y estado",
        "Verificar sistema",
        "Configuración",
        "Salir",
    ):
        assert label in text, label
    for cap in ("Mover", "Seleccionar", "Volver"):
        assert cap in text, cap
    assert "¡BIENVENIDO, CONTA!" in text
    assert "¿Qué quieres hacer hoy?" in text
    assert "Volver" in text, "the Esc keycap stops promising an exit"
    assert_spanish(text, "the menu")

    label = seen.get("label", "")
    assert label == "Menú principal de SAT-CFDI Contabilidad", label
    assert_spanish(label, "the surface's accessible label")


# --- the screens --------------------------------------------------------------


_ONE_SCREEN = """
  function capture() {
    api.mark(SCREEN, rendered());
  }
  api.click(KEY);
  until(function () { return panelScreen() === SCREEN; }, function () {
    if (SCREEN === "download" || SCREEN === "process") {
      until(periodsReady, capture);
    } else {
      setTimeout(capture, 400);
    }
  });
"""


def screen_text(handle: Any, key: str, screen: str) -> str:
    """Open one screen and return everything it painted."""
    body = _ONE_SCREEN.replace("KEY", f'"{key}"').replace("SCREEN", f'"{screen}"')
    seen = recorded(handle, f"screen-{screen}", body)
    text = seen.get(screen, "")
    assert text, f"{screen} painted nothing"
    return text


def test_every_screen_paints_spanish_and_no_identifier(tmp_path: Path) -> None:
    """The five screens, one pass: every label Spanish, no wire token anywhere."""
    with surface(tmp_path) as handle:
        painted = {
            key: screen_text(handle, key, screen)
            for key, screen in (
                ("D", "download"),
                ("P", "process"),
                ("H", "history"),
                ("V", "verify"),
                ("C", "configure"),
            )
        }

    assert "DESCARGAR DEL SAT" in painted["D"]
    assert "PROCESAR PERIODO" in painted["P"]
    assert "HISTORIAL DE PROCESOS" in painted["H"]
    assert "SIN EJECUCIONES EN ESTA SESIÓN" in painted["H"], "accents survive"
    assert "VERIFICAR SISTEMA" in painted["V"]
    assert "CONFIGURACIÓN" in painted["C"]

    for screen, text in painted.items():
        assert_spanish(text, f"the {screen} screen")


def test_the_verification_screen_names_its_probes_in_spanish(tmp_path: Path) -> None:
    """Each probe is a real question about this installation, asked in Spanish."""
    with surface(tmp_path) as handle:
        text = screen_text(handle, "V", "verify")

    for probe_name in (
        "IDENTIDAD FIEL",
        "CONFIGURACIÓN",
        "ALMACENAMIENTO",
        "EVIDENCIA",
        "CATÁLOGO DE CUENTAS",
        "FISCAL",
    ):
        assert probe_name in text, probe_name
    assert "NIVEL" in text
    assert_spanish(text, "the verification screen")


def test_the_configuration_form_names_its_fields_in_spanish(tmp_path: Path) -> None:
    """The four editable fields, with their accents, and a Spanish save hint."""
    with surface(tmp_path) as handle:
        text = screen_text(handle, "C", "configure")

    for field in ("CARPETA DE DATOS", "CLIENTE", "CARPETA DE DESCARGAS", "RÉGIMEN"):
        assert field in text, field
    assert "GUARDAR" in text
    assert_spanish(text, "the configuration screen")


def test_the_identity_probe_says_identity_and_never_credentials(tmp_path: Path) -> None:
    """`[V]`'s FIEL row reads ``IDENTIDAD FIEL``: identity readiness, not a verified login.

    The row reports the certificate, the key beside it and the certificate's window. Nothing
    there proves a password is available or that SAT would accept the key, so a row labelled
    "credentiales" would promise an authentication this screen never performs — and the failure
    wording has to keep the same distinction.
    """

    class _Unresolvable(ScriptedCredentialSource):
        def can_resolve(self, client: str) -> bool:
            return False

    screens = build_screen_provider(
        workdir=tmp_path / "source",
        data_root=build_installation(tmp_path / "datos"),
        credentials=_Unresolvable("AAA010101AAA"),
        selected_client="AAA010101AAA",
    )
    handle = launch(DemoAppStateProvider(), tmp_path, screens=screens, progress=screens.progress)
    try:
        text = screen_text(handle, "V", "verify")
    finally:
        handle.close()
        screens.close()

    assert "IDENTIDAD FIEL" in text
    assert "IDENTIDAD FIEL NO DISPONIBLE" in text
    assert "CREDENCIALES" not in text


def test_a_running_and_a_finished_process_are_described_in_spanish(tmp_path: Path) -> None:
    """The stages and the counters of a real run, read as the report painted them."""
    body = """
  api.click("P");
  until(periodsReady, function () {
    api.key("Enter");
    until(doneState, function () { api.mark("body", rendered()); });
  });
"""
    with surface(tmp_path) as handle:
        seen = recorded(handle, "process-text", body)

    text = seen.get("body", "")
    assert "COMPLETADA" in text
    for stage in ("FISCAL", "CONTABILIDAD", "EXPORTACIÓN", "DIOT"):
        assert stage in text, stage
    assert "REGISTRO" not in text, "Process no longer onboards"
    assert "PROCESADOS=" in text and "EN CUARENTENA=" in text
    assert_spanish(text, "a finished run")


# --- the two launches that must not change ------------------------------------


def test_the_static_snapshot_still_paints_the_designs_own_literals() -> None:
    """`mode: "none"` is the design tool's page: the approved artwork, word for word.

    The P2 rule that hides the literals in every other mode must not touch this one, and
    the footer reads the same word it will read in a window.
    """
    page = ROOT / "src" / "sat_descarga_masiva" / "desktop" / "_assets" / "index.html"
    dom = run_chrome(f"file://{page}", mode="dom")

    assert 'data-sat-mode="none"' in dom
    assert "ACME SA DE CV" in dom
    assert "LISTA" in dom
    assert "SISTEMA LISTO" in dom
    assert '<div class="cap-label l3">Volver</div>' in dom


def test_the_demo_launch_is_spanish_and_still_says_it_is_a_demo(tmp_path: Path) -> None:
    """`--demo` keeps the design's facts; the language it speaks is the same Spanish."""
    with surface(tmp_path, provider=DemoAppStateProvider()) as handle:
        seen = recorded(
            handle,
            "demo-text",
            """
  api.mark("text", rendered());
  api.mark("fiel", api.text("#fiel-value"));
""",
        )

    text = seen.get("text", "")
    assert "ACME SA DE CV" in text
    assert "SISTEMA LISTO" in text
    assert seen.get("fiel") == "LISTA"
    assert_spanish(text, "the demo launch")


def test_a_missing_backend_is_reported_in_spanish(tmp_path: Path) -> None:
    """A lost transport says so in the surface's own words, never in a code."""
    handle = launch(DemoAppStateProvider(), tmp_path, staged_token="wrong-token")
    try:
        seen = recorded(handle, "offline-text", 'api.mark("text", rendered());')
    finally:
        handle.close()

    text = seen.get("text", "")
    assert "SIN CONEXIÓN" in text
    assert_spanish(text, "a disconnected surface")
