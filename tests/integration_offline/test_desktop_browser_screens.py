"""M6-DESKTOP-UI step 10: the five screens, driven like a person, over the real transport.

Everything here is the product: the staged allowlist served by the actual dev server, the
actual `bridge.js`, the actual `screens.js`, and a real `DesktopScreenProvider` behind them
— the download flow against `ScriptedSatGateway` (the network boundary) and the process
flow against the committed demo assets. A screen's numbers can only match this module if
the use case really ran.

`FixedProvider` is used for one thing only: the app state the menu needs before any screen
opens. The screens themselves get the real provider, because the point of the milestone is
that the page reads the application rather than the mock.

The driver publishes observations as `data-probe-*` attributes, which render nothing, so
the same page can be measured and photographed.
"""

from __future__ import annotations

import contextlib
import html as html_module
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from fixtures.desktop_browser import (
    CHROME,
    launch,
    probe,
    run_chrome,
    url,
)
from sat_descarga_masiva.application.ports.desktop_screens import ScreenName
from sat_descarga_masiva.composition.providers.desktop import (
    DEMO_RFC,
    DesktopScreenProvider,
    ScriptedSatGateway,
    build_screen_provider,
)
from sat_descarga_masiva.desktop.demo import DemoAppStateProvider
from sat_descarga_masiva.domain.enums.request_state import RequestState
from support.installation import build_installation, seed_launch

pytestmark = pytest.mark.skipif(CHROME is None, reason="no headless Chrome available")

#: A wait and a `text()` helper, injected into every probe body. `until` yields with a
#: 200 ms timer rather than a tight 25 ms one: Chrome's virtual time makes a tight timer
#: burn its whole budget in milliseconds of real time, so a condition waiting on a fetch
#: would time out before the answer arrived. `42` ticks is ~8 s of virtual time, and four
#: Chrome budgets' worth of patience for an answer that never comes — which then shows up
#: as a *missing* observation, an assertion failure rather than a hang.
_UNTIL = """
  function until(test, done, ticks) {
    ticks = ticks || 0;
    if (test() || ticks > 18) { done(); return; }
    setTimeout(function () { until(test, done, ticks + 1); }, 200);
  }
  function text(selector) {
    var node = document.querySelector(selector);
    return node ? node.textContent : null;
  }
  function panelState() {
    return document.getElementById("screen").getAttribute("data-screen-state");
  }
  function panelScreen() {
    return document.getElementById("screen").getAttribute("data-screen");
  }
  //: The fixture installation holds November evidence and the pinned clock is in
  //: November, so both screens offer exactly one month - not a constant list (§7).
  function periodsReady() {
    return document.querySelectorAll("[data-period]").length === 1;
  }
  function runsReady() {
    return document.querySelectorAll("[data-run]").length === 1;
  }
  function doneState() {
    return panelState() === "done";
  }
  function shown(screen, marker) {
    return panelScreen() === screen && document.querySelectorAll(marker).length !== 0;
  }
  function inputsReady() {
    // Four stored settings and four credential fields: the panel carries both forms.
    return document.querySelectorAll(".screen-input").length === 6;
  }
  function refusalShown() {
    return text("#screen-body").indexOf("USA SOLO") >= 0;
  }
  function savedShown() {
    return text("#screen-body").indexOf("CONFIGURACIÓN GUARDADA") >= 0;
  }
  function clientShown() {
    return text("#screen-body").indexOf("CLIENTE SELECCIONADO") >= 0;
  }
  function refusedState() {
    return panelState() === "refused";
  }
  function doneBody() {
    api.mark("body", text("#screen-body"));
  }
"""


def observations(dom: str) -> dict[str, str]:
    """The ``data-probe-*`` attributes the driver published, unescaped."""
    return {
        name: html_module.unescape(value)
        for name, value in re.findall(r'data-probe-([a-z]+)="([^"]*)"', dom)
    }


def _provider(tmp_path: Path) -> tuple[DesktopScreenProvider, ScriptedSatGateway]:
    """A launch over a complete installation, so every screen has a taxpayer to act for."""
    gateway = ScriptedSatGateway((RequestState.COMPLETED, "5000", ("P1", "P2", "P3")))
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        data_root=build_installation(tmp_path / "datos"),
        gateway=gateway,
        selected_client="AAA010101AAA",
    )
    assert isinstance(provider, DesktopScreenProvider)
    seed_launch(provider)
    return provider, gateway


@contextlib.contextmanager
def serving(tmp_path: Path) -> Iterator[tuple[Any, DesktopScreenProvider, ScriptedSatGateway]]:
    """A staged surface with the real screen provider behind it, served over loopback."""
    provider, gateway = _provider(tmp_path)
    handle = launch(
        DemoAppStateProvider(),
        tmp_path,
        screens=provider,
        progress=provider.progress,
    )
    try:
        yield handle, provider, gateway
    finally:
        handle.close()


def recorded(handle: Any, name: str, body: str) -> dict[str, str]:
    staged = handle.staged_dir
    assert staged is not None and staged.is_dir()
    page = probe(staged, name, _UNTIL + body)
    return observations(run_chrome(url(handle, page), mode="dom"))


# --- every screen opens, from the keyboard and from the pointer -------------

#: Each screen’s marker and how many the fixture installation offers. D/P show one month
#: because that is the month this taxpayer holds evidence for (§7).
_OPENS = [
    ("D", "download", "[data-period]", 1),
    ("P", "process", "[data-period]", 1),
    ("H", "history", "#screen-body", 0),
    ("V", "verify", "[data-check]", 6),
    # Four settings and four credential fields: one screen, two forms.
    ("C", "configure", ".screen-input", 6),
]


@pytest.mark.parametrize(("key", "screen", "marker", "count"), _OPENS)
def test_a_menu_key_opens_its_screen(
    tmp_path: Path, key: str, screen: str, marker: str, count: int
) -> None:
    body = f"""
  api.click("{key}");
  until(function () {{ return shown("{screen}", "{marker}"); }}, function () {{
    api.mark("screen", panelScreen());
    api.mark("rows", String(document.querySelectorAll("{marker}").length));
  }});
"""
    with serving(tmp_path) as (handle, _provider_, _gateway):
        seen = recorded(handle, f"open-{key.lower()}", body)

    assert seen.get("screen") == screen
    if count:
        assert seen.get("rows") == str(count)


def test_the_pointer_and_the_keyboard_open_the_same_screen(tmp_path: Path) -> None:
    """A click on the menu row is a selection and an activation, exactly like `Enter`."""
    body = """
  var row = document.querySelector('#menu .row[data-key="V"]');
  row.click();
  until(function () { return panelScreen() === "verify"; }, function () {
    api.mark("screen", panelScreen());
  });
"""
    with serving(tmp_path) as (handle, _provider_, _gateway):
        seen = recorded(handle, "pointer", body)

    assert seen.get("screen") == "verify"


# --- the real operations ----------------------------------------------------

_DOWNLOAD = """
  api.click("D");
  until(function () {
    return document.querySelectorAll('.screen-input[data-field="desde"]').length === 1;
  }, function () {
    var desde = document.querySelector('.screen-input[data-field="desde"]');
    desde.value = "2026-11-01";
    desde.dispatchEvent(new Event("input", { bubbles: true }));
    var hasta = document.querySelector('.screen-input[data-field="hasta"]');
    hasta.value = "2026-11-30";
    hasta.dispatchEvent(new Event("input", { bubbles: true }));
    api.key("Enter");
    until(doneState, function () {
      api.mark("state", panelState());
      api.mark("body", text("#screen-body"));
    });
  });
"""


def test_a_download_runs_the_real_use_case_and_reports_it(tmp_path: Path) -> None:
    with serving(tmp_path) as (handle, _provider_, gateway):
        seen = recorded(handle, "download", _DOWNLOAD)

    body = seen.get("body", "")
    assert seen.get("state") == "done"
    assert "TERMINADA" in body
    assert "PAQUETES" in body
    assert "XML" in body
    # Both directions were executed, and each has its own row: EMITIDOS delivered the three
    # packages, RECIBIDOS answered the empty-period case explicitly.
    assert "EMITIDOS" in body
    assert "RECIBIDOS" in body
    assert "SIN CFDI EN EL PERIODO" in body
    assert [package.value for package in gateway.downloaded] == ["P1", "P2", "P3"]


_PROCESS = """
  api.click("P");
  until(periodsReady, function () {
    api.key("Enter");
    until(doneState, function () {
      api.mark("body", text("#screen-body"));
      api.key("H");
      until(runsReady, function () {
        api.mark("run", document.querySelector("[data-run]").getAttribute("data-run"));
        api.key("Enter");
        setTimeout(function () {
          api.mark("detail", text("#screen-body"));
        }, 1200);
      });
    });
  });
"""


def test_a_process_run_reports_the_stages_and_lands_in_history(tmp_path: Path) -> None:
    with serving(tmp_path) as (handle, provider, _gateway):
        seen = recorded(handle, "process", _PROCESS)

    body = seen.get("body", "")
    assert "COMPLETADA" in body
    assert "DOCUMENTOS" in body
    assert "PROCESADOS=1" in body
    assert "EN CUARENTENA=1" in body
    # No INGESTA: the evidence was extracted when it was downloaded, so this run reads it
    # instead of ingesting a package — the stage list says what happened, not what could.
    # No REGISTRO either: onboarding belongs to `[C]`, and Process only reads the profile.
    for stage in ("FISCAL", "CONTABILIDAD", "EXPORTACIÓN", "DIOT"):
        assert stage in body, stage
    assert "REGISTRO" not in body, "Process no longer onboards"
    for identifier in ("parsed=", "quarantined=", "onboarding", "ingestion"):
        assert identifier not in body, f"{identifier} is an internal identifier"
    # The run the screen listed is the run the orchestrator persisted.
    assert seen.get("run") == f"process-{DEMO_RFC}-2026-11"
    assert provider.runs.get(f"process-{DEMO_RFC}-2026-11") is not None
    assert f"process-{DEMO_RFC}-2026-11" in seen.get("detail", "")
    assert "PROCESO" in seen.get("detail", "")


# --- the form ---------------------------------------------------------------

_CONFIGURE = """
  api.click("C");
  until(inputsReady, function () {
    var client = document.querySelector('select.screen-input');
    if (client && !client.value) {
      client.value = client.options[1].value;
      client.dispatchEvent(new Event("change", { bubbles: true }));
    }
    var field = document.querySelector('.screen-input[data-field="carpeta_descargas"]');
    field.focus();
    field.value = "/etc/passwd";
    field.dispatchEvent(new Event("input", { bubbles: true }));
    // Enter never saves: the one write is the `GUARDAR CONFIGURACIÓN` button.
    field.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    document.querySelector("[data-credentials-install]").click();
    until(refusalShown, function () {
      api.mark("refused", text("#screen-body"));
      var second = document.querySelector('.screen-input[data-field="carpeta_descargas"]');
      second.value = "CFDI 2026";
      second.dispatchEvent(new Event("input", { bubbles: true }));
      document.querySelector("[data-credentials-install]").click();
      until(savedShown, function () {
        api.mark("saved", text("#screen-body"));
      });
    });
  });
"""


_PICK_CLIENT = """
  api.click("C");
  until(function () { return document.querySelectorAll("select.screen-input").length === 1; },
    function () {
      var select = document.querySelector('select.screen-input[data-field="cliente"]');
      api.mark("options", Array.prototype.map.call(select.options, function (option) {
        return option.value;
      }).join(","));
      select.value = "BBB010101BBB";
      select.dispatchEvent(new Event("change", { bubbles: true }));
      until(clientShown, function () {
        api.mark("saved", text("#screen-body"));
      });
    });
"""


def test_the_client_field_is_a_choice_of_the_installed_taxpayers(tmp_path: Path) -> None:
    """``[C]`` offers the client folders as a dropdown, and the choice is what is saved."""
    root = tmp_path / "instalacion"
    for name in ("AAA010101AAA", "BBB010101BBB"):
        (root / name).mkdir(parents=True)
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        data_root=root,
        settings_path=tmp_path / "configuracion.conf",
    )
    handle = launch(DemoAppStateProvider(), tmp_path, screens=provider, progress=provider.progress)
    try:
        seen = recorded(handle, "configure-client", _PICK_CLIENT)
        chosen = {field.field: field.value for field in provider.query(ScreenName.CONFIGURE).fields}
    finally:
        handle.close()
        provider.close()

    # The empty first option is the panel's "nothing chosen yet", not a taxpayer.
    assert seen.get("options") == ",AAA010101AAA,BBB010101BBB"
    assert "CLIENTE SELECCIONADO" in seen.get("saved", ""), "a chosen taxpayer says so"
    assert chosen["cliente"] == "BBB010101BBB"


def test_the_form_refuses_a_host_path_and_then_saves_a_folder_name(tmp_path: Path) -> None:
    with serving(tmp_path) as (handle, provider, _gateway):
        seen = recorded(handle, "configure", _CONFIGURE)
        stored = provider.query(ScreenName.CONFIGURE)

    assert "USA SOLO UN NOMBRE DE CARPETA" in seen.get("saved", "") + seen.get("refused", "")
    assert "CONFIGURACIÓN GUARDADA" in seen.get("saved", ""), "a valid save says so"
    values = {field.field: field.value for field in stored.fields}
    assert values["carpeta_descargas"] == "CFDI 2026"


def test_the_credentials_section_masks_the_password_and_offers_the_pickers(tmp_path: Path) -> None:
    """``[C]`` carries two forms: the settings and the FIEL. The FIEL's password is masked.

    A page that drew the password in a plain box would put it on screen for whoever walks past,
    and a page that offered no show/hide control would make a mistyped secret unfixable. The
    three pickers are the only way a path enters the form (§B5), and the install button is the
    only thing that submits the credentials group.
    """
    with serving(tmp_path) as (handle, _provider_, _gateway):
        seen = recorded(handle, "configure-credentials", _CREDENTIALS)

    assert seen.get("masked") == "password", "the password is drawn masked"
    assert seen.get("shown") == "text", "VER reveals it for the person typing it"
    assert seen.get("hidden") == "password", "and OCULTAR puts it back"
    # The fixture's constancia is detected and validated on its own, so no CSF picker is offered:
    # `ELEGIR CSF` appears only when nothing was found or the detected document failed.
    assert seen.get("picks") == "folder,certificate,private_key"
    assert seen.get("install") == "1"


_CREDENTIALS = """
  api.click("C");
  until(inputsReady, function () {
    var password = document.querySelector('.screen-input[data-field="credencial_password"]');
    api.mark("masked", password ? password.type : "missing");
    var toggle = document.querySelector("[data-secret-toggle]");
    toggle.click();
    api.mark("shown", password.type);
    toggle.click();
    api.mark("hidden", password.type);
    api.mark("picks", Array.prototype.map.call(
      document.querySelectorAll("[data-pick]"),
      function (node) { return node.getAttribute("data-pick"); }
    ).join(","));
    api.mark("install", String(document.querySelectorAll("[data-credentials-install]").length));
  });
"""


_HISTORY_EMPTY = """
  api.click("H");
  until(function () { return text("#screen-body").indexOf("SIN EJECUCIONES") >= 0; }, function () {
    api.mark("empty", text("#screen-body"));
    api.mark("runs", String(document.querySelectorAll("[data-run]").length));
  });
"""


def test_history_is_empty_before_any_run_and_says_so(tmp_path: Path) -> None:
    """An empty list is a fact, not a blank panel: the screen says why it is empty."""
    with serving(tmp_path) as (handle, _provider_, _gateway):
        seen = recorded(handle, "history-empty", _HISTORY_EMPTY)

    assert "SIN EJECUCIONES EN ESTA SESIÓN" in seen.get("empty", "")
    assert seen.get("runs") == "0"


# --- going back, and what the panel may never show ---------------------------

_BACK = """
  api.click("D");
  until(function () { return panelScreen() === "download"; }, function () {
    api.key("Escape");
    until(function () { return panelScreen() === ""; }, function () {
      api.mark("open", String(window.SatScreens.isOpen()));
      api.mark("selected", api.current());
      api.mark("caps", text(".cap-label.l3"));
      api.mark("focused", api.focused());
    });
  });
"""


def test_escape_returns_to_the_menu_and_keeps_the_selection(tmp_path: Path) -> None:
    """`Esc` inside a screen is "back", not "exit": the window must survive it."""
    with serving(tmp_path) as (handle, _provider_, _gateway):
        seen = recorded(handle, "back", _BACK)

        deadline = time.monotonic() + 5
        while not handle.bridge.closed and time.monotonic() < deadline:
            time.sleep(0.02)

        assert handle.bridge.closed is False, "a back must never ask for a shutdown"

    assert seen.get("open") == "false"
    assert seen.get("selected") == "D", "the menu remembers where the person was"
    assert seen.get("caps") == "Volver"
    assert seen.get("focused") == "design-surface", "the keyboard goes back to the menu"


_ALL_SCREENS = """
  var keys = ["D", "P", "H", "V", "C"];
  var index = 0;
  function next() {
    if (index >= keys.length) {
      api.mark("seen", String(index));
      api.mark("html", document.documentElement.innerHTML);
      return;
    }
    var key = keys[index];
    index += 1;
    api.click(key);
    until(function () { return panelScreen() !== ""; }, function () {
      next();
    });
  }
  next();
"""


def test_no_screen_shows_a_secret_or_a_host_path(tmp_path: Path) -> None:
    """B5: the wire carries names, folders and counts — never a key, a token or a path."""
    with serving(tmp_path) as (handle, _provider_, _gateway):
        seen = recorded(handle, "all", _ALL_SCREENS)

    assert seen.get("seen") == "5", "the driver visited every screen"
    page = seen.get("html", "").lower()
    for forbidden in ("/home/", "/etc/", "password", ".key", ".cer", "passphrase"):
        assert forbidden not in page, forbidden


# --- the honest failure and the honest refusal -------------------------------


def _hostile(tmp_path: Path) -> tuple[DesktopScreenProvider, ScriptedSatGateway]:
    """A taxpayer whose only evidence is the CFDI 3.3: the fiscal stage quarantines it.

    A real stage failure — §11 says 3.3 is never a partial parse — so the run is persisted as
    failed at ``fiscal`` and the panel has a stage to name.
    """
    from sat_descarga_masiva.composition import demo_assets

    root = build_installation(tmp_path / "datos")
    extracted = root / demo_assets.DEMO_RFC / "source" / "extracted"
    for path in extracted.rglob("*.xml"):
        if path.stem == demo_assets.PROJECTED_UUID:
            path.unlink()
    gateway = ScriptedSatGateway((RequestState.COMPLETED, "5000", ("P1",)))
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        data_root=root,
        gateway=gateway,
        selected_client="AAA010101AAA",
    )
    assert isinstance(provider, DesktopScreenProvider)
    seed_launch(provider)
    return provider, gateway


_FAILED_RUN = """
  api.click("P");
  until(periodsReady, function () {
    api.key("Enter");
    until(doneState, function () {
      api.mark("body", text("#screen-body"));
    });
  });
"""


def test_a_failed_run_is_drawn_as_a_failure_with_its_stage(tmp_path: Path) -> None:
    """A run that fails is still a run: the panel shows the status and the stage."""
    provider, gateway = _hostile(tmp_path)
    handle = launch(DemoAppStateProvider(), tmp_path, screens=provider, progress=provider.progress)
    try:
        seen = recorded(handle, "failed-run", _FAILED_RUN)
    finally:
        handle.close()

    body = seen.get("body", "")
    assert gateway.authentications == 0, "the process flow never touches the SAT"
    assert "FALLO" in body
    assert "ETAPA FALLIDA" in body
    assert "FISCAL" in body, "the failed stage is named in Spanish"
    assert "fiscal" not in body, "an internal stage identifier never reaches a person"


_REFUSED = """
  api.click("P");
  until(refusedState, doneBody);
"""


def test_a_screen_without_its_inputs_says_so_and_does_not_run(tmp_path: Path) -> None:
    """``no_evidence`` is the provider's answer, and the panel repeats it.

    The refusal arrives **on entry**: the screen offers no period for a taxpayer with no
    evidence, so there is nothing to press Enter on — which is the point (a month with no
    evidence is not an option, §7). The panel therefore has to say *why* before any key.
    """
    gateway = ScriptedSatGateway((RequestState.COMPLETED, "5000", ()))
    root = build_installation(tmp_path / "datos", evidence=False)
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        data_root=root,
        gateway=gateway,
        selected_client="AAA010101AAA",
    )
    assert isinstance(provider, DesktopScreenProvider)
    seed_launch(provider)
    handle = launch(DemoAppStateProvider(), tmp_path, screens=provider, progress=provider.progress)
    try:
        seen = recorded(handle, "no-assets", _REFUSED)
    finally:
        handle.close()

    body = seen.get("body", "")
    assert "NO DISPONIBLE" in body
    assert "NO HAY EVIDENCIA" in body, "the provider's code, in Spanish"
    assert "no_evidence" not in body, "the code itself is not the message"
    assert "FALLO" not in body, "nothing ran, so nothing failed"
