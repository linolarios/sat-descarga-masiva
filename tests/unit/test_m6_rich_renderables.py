"""M6-CLI-3C: the screens — one builder per density, decoration kept decorative (§7b).

These tests assert *text*, never frames: a builder is a pure function of canonical
values plus a theme, so a rendered console is enough to prove what a person sees.
Four properties carry the slice:

- **Density changes layout only.** The enabled key and every deferred label survive
  every width (§7b), and a narrower terminal never gains or loses an option.
- **Decoration is gated, not stylised.** The header stamp and the wide-only motif
  appear only on a decorated surface; an undecorated screen never reads the clock,
  which is what keeps a redirected log and ``--no-animation`` byte-reproducible.
- **No invented arithmetic.** The determinate display carries the ratio it was
  given and nothing else: no percentage, no ETA, no reset hour.
- **Terminal panels print the canonical summary lines**, in their own words.

The clock is always injected and frozen, so no assertion here depends on when the
suite ran.
"""

from __future__ import annotations

import io
import re
from datetime import datetime

from rich.console import Console, RenderableType

from sat_descarga_masiva.application.ports.progress import Activity, UnitProgress
from sat_descarga_masiva.cli import screen
from sat_descarga_masiva.cli.menu import MENU_ACTIONS, deferred_actions, enabled_actions
from sat_descarga_masiva.cli.theme import Theme, default_theme
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification
from sat_descarga_masiva.domain.errors import SatRequestFailedError, SatTimeoutError
from sat_descarga_masiva.domain.model.results import (
    DownloadOutcome,
    Package,
    RequestPackages,
)
from sat_descarga_masiva.domain.model.value_objects import PackageId, RequestId

RID = "4e80345d-917f-40bb-a98f-4a73939353c5"
_FIXED = datetime(2026, 11, 29, 8, 15)
_TIMING = ("mañana", "reinicio", "reset", "esperando", "eta", "countdown", "hora", "%")


class _CountingClock:
    """A clock that records whether anything consulted it."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> datetime:
        self.calls += 1
        return _FIXED


def _theme(*, unicode: bool = True) -> Theme:
    return default_theme(color_system=None, unicode=unicode)


def _chrome(*, decorated: bool = True, clock: _CountingClock | None = None) -> screen.Chrome:
    return screen.Chrome(version="0.1.0", clock=clock or _CountingClock(), decorated=decorated)


def _render(renderable: RenderableType, *, width: int = 100) -> str:
    console = Console(
        record=True,
        width=width,
        force_terminal=False,
        color_system=None,
        file=io.StringIO(),
    )
    console.print(renderable)
    return console.export_text()


def _outcome(
    classification: ErrorClassification,
    *batches: tuple[str, ...],
    state: RequestState = RequestState.COMPLETED,
) -> DownloadOutcome:
    packaged = tuple(
        RequestPackages(RequestId(RID), tuple(Package(PackageId(pid), b"PK") for pid in batch))
        for batch in batches
    )
    return DownloadOutcome(
        request_id=RequestId(RID), state=state, classification=classification, batches=packaged
    )


# --- the stamp ---------------------------------------------------------------


def test_the_stamp_is_an_unambiguous_local_instant() -> None:
    assert screen.stamp_line(_FIXED) == "29/11/2026 08:15"


def test_the_stamp_pads_the_clock_to_two_digits() -> None:
    assert screen.stamp_line(datetime(2026, 1, 2, 7, 5)) == "02/01/2026 07:05"


# --- header density ----------------------------------------------------------


def test_a_wide_decorated_header_carries_stamp_and_version() -> None:
    text = _render(screen.header(100, chrome=_chrome(), theme=_theme()), width=100)

    assert "29/11/2026 08:15" in text
    assert "v0.1.0" in text


def test_a_normal_header_carries_stamp_and_version() -> None:
    text = _render(screen.header(72, chrome=_chrome(), theme=_theme()), width=72)

    assert "29/11/2026 08:15" in text
    assert "v0.1.0" in text


def test_a_narrow_header_keeps_the_version_and_drops_the_stamp() -> None:
    clock = _CountingClock()
    text = _render(screen.header(48, chrome=_chrome(clock=clock), theme=_theme()), width=48)

    assert "v0.1.0" in text
    assert "29/11/2026" not in text
    assert clock.calls == 0


def test_a_very_narrow_header_is_the_title_alone() -> None:
    clock = _CountingClock()
    text = _render(screen.header(40, chrome=_chrome(clock=clock), theme=_theme()), width=40)

    assert text.strip() == screen.APP_TITLE
    assert clock.calls == 0


def test_an_undecorated_header_never_reads_the_clock() -> None:
    clock = _CountingClock()
    text = _render(
        screen.header(100, chrome=_chrome(decorated=False, clock=clock), theme=_theme()),
        width=100,
    )

    assert "29/11/2026" not in text
    assert "v0.1.0" in text
    assert clock.calls == 0


# --- the idle screen, at every density --------------------------------------


def test_a_wide_decorated_screen_carries_copy_actions_and_the_motif() -> None:
    text = _render(
        screen.idle_screen(100, chrome=_chrome(), theme=_theme(), actions=MENU_ACTIONS), width=100
    )

    assert screen.GREETING in text
    assert screen.QUESTION in text
    assert "[S] Salir" in text
    assert screen.DEFERRED_TITLE in text
    assert "S A T" in text  # the decorative motif, asserted as present, not glyph by glyph


def test_a_normal_screen_drops_the_motif_and_keeps_the_stamp() -> None:
    text = _render(
        screen.idle_screen(72, chrome=_chrome(), theme=_theme(), actions=MENU_ACTIONS), width=72
    )

    assert "29/11/2026 08:15" in text
    assert "S A T" not in text
    assert "[S] Salir" in text


def test_a_narrow_screen_keeps_every_label_and_drops_the_chrome() -> None:
    clock = _CountingClock()
    text = _render(
        screen.idle_screen(40, chrome=_chrome(clock=clock), theme=_theme(), actions=MENU_ACTIONS),
        width=40,
    )

    assert "S A T" not in text
    assert "29/11/2026" not in text
    assert clock.calls == 0
    assert "[S] Salir" in text
    assert all(action.label in text for action in deferred_actions(MENU_ACTIONS))


def test_an_undecorated_screen_is_the_static_surface() -> None:
    clock = _CountingClock()
    text = _render(
        screen.idle_screen(
            100, chrome=_chrome(decorated=False, clock=clock), theme=_theme(), actions=MENU_ACTIONS
        ),
        width=100,
    )

    assert "S A T" not in text
    assert "29/11/2026" not in text
    assert clock.calls == 0


def test_a_stream_without_unicode_gets_no_motif_and_ascii_bullets() -> None:
    text = _render(
        screen.idle_screen(
            100, chrome=_chrome(), theme=_theme(unicode=False), actions=MENU_ACTIONS
        ),
        width=100,
    )

    assert "S A T" not in text
    assert "▄" not in text
    assert "* Descargar CFDI" in text


def test_no_line_ever_exceeds_the_console_width() -> None:
    for width in (40, 48, 72, 100):
        text = _render(
            screen.idle_screen(width, chrome=_chrome(), theme=_theme(), actions=MENU_ACTIONS),
            width=width,
        )
        over = [line for line in text.splitlines() if len(line) > width]
        assert over == [], (width, over)


def test_a_deferred_option_never_shows_a_typable_key() -> None:
    text = _render(
        screen.idle_screen(100, chrome=_chrome(), theme=_theme(), actions=MENU_ACTIONS), width=100
    )

    for action in deferred_actions(MENU_ACTIONS):
        assert f"[{action.key.upper()}]" not in text


def test_only_the_enabled_action_carries_a_key() -> None:
    text = _render(screen.action_list(MENU_ACTIONS, theme=_theme()), width=80)

    assert text.count("[") == len(enabled_actions(MENU_ACTIONS))
    assert "[S] Salir" in text


# --- in-flight facts --------------------------------------------------------


def test_the_indeterminate_cell_names_the_activity_and_no_number() -> None:
    text = _render(screen.activity_renderable(Activity.POLLING, theme=_theme()), width=80)

    assert "consultando el estado de la solicitud" in text
    assert not re.search(r"\d", text)


def test_the_determinate_cell_carries_the_real_ratio() -> None:
    text = _render(screen.progress_renderable(UnitProgress(3, 7), theme=_theme()), width=80)

    assert "paquetes: 3/7" in text


def test_the_determinate_cell_has_no_percentage() -> None:
    text = _render(screen.progress_renderable(UnitProgress(1, 3), theme=_theme()), width=80)

    assert "%" not in text
    assert not re.search(r"\b(eta|min|seg|horas?)\b", text.lower())


def test_a_stream_without_unicode_gets_the_ratio_without_a_box_drawn_bar() -> None:
    text = _render(
        screen.progress_renderable(UnitProgress(1, 3), theme=_theme(unicode=False)), width=80
    )

    assert "paquetes: 1/3" in text
    assert "━" not in text


# --- terminal panels --------------------------------------------------------


def _panel(renderable: RenderableType) -> str:
    return _render(renderable, width=100)


def test_a_clean_outcome_panel_prints_the_canonical_summary() -> None:
    outcome = _outcome(ErrorClassification.OK, ("P1", "P2"))

    text = _panel(screen.outcome_panel(outcome, theme=_theme()))

    assert "RESULTADO" in text
    assert f"solicitud: {RID}" in text
    assert "estado: terminada" in text
    assert "resultado: solicitud atendida" in text
    assert "paquetes: 2" in text


def test_an_empty_range_is_reported_without_being_dressed_as_a_failure() -> None:
    text = _panel(screen.outcome_panel(_outcome(ErrorClassification.NOT_FOUND), theme=_theme()))

    assert "resultado: sin CFDI en el periodo" in text


def test_a_pending_download_carries_no_invented_timing() -> None:
    text = _panel(
        screen.outcome_panel(
            _outcome(ErrorClassification.QUOTA_WAIT, state=RequestState.ACCEPTED), theme=_theme()
        )
    )

    assert "resultado: descarga pendiente" in text
    assert [word for word in re.findall(r"\w+", text.lower()) if word in _TIMING] == []


def test_a_partitioned_range_says_why_it_could_not_be_downloaded() -> None:
    text = _panel(
        screen.outcome_panel(
            _outcome(ErrorClassification.PARTITION, state=RequestState.ACCEPTED), theme=_theme()
        )
    )

    assert "resultado: rango no descargable" in text


def test_an_error_panel_keeps_the_label_and_the_sat_context() -> None:
    error = SatRequestFailedError(
        "SECRETO", estado_solicitud=5, cod_estatus="5002", mensaje="Solicitud rechazada"
    )

    text = _panel(screen.error_panel(error, theme=_theme()))

    assert "ERROR" in text
    assert "error: el SAT rechazó la solicitud" in text
    assert "código SAT: 5002" in text
    assert "SECRETO" not in text


def test_an_error_panel_never_prints_the_exception_message() -> None:
    text = _panel(screen.error_panel(SatTimeoutError("boom"), theme=_theme()))

    assert "error: el SAT no resolvió la solicitud a tiempo" in text
    assert "boom" not in text


def test_terminal_panels_do_not_take_a_clock() -> None:
    # A clock parameter here would be a way for decoration to reach a result.
    import inspect

    for builder in (screen.outcome_panel, screen.error_panel, screen.activity_renderable):
        assert "clock" not in inspect.signature(builder).parameters


def test_the_notice_and_prompt_are_single_lines_from_the_theme() -> None:
    theme = _theme()

    assert _render(screen.notice("opción no reconocida", theme=theme)) == (
        f"{theme.bullet} opción no reconocida\n"
    )
    assert "Opción" in _render(screen.prompt_text(theme))


def test_help_copy_lists_every_parsed_option() -> None:
    text = _render(screen.help_text(_theme()), width=100)

    for flag in ("--no-animation", "--version", "--help"):
        assert flag in text
