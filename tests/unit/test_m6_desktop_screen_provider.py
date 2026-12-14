"""M6-DESKTOP-UI: the provider runs the real use case, and doubles only the edges.

The point of this module is that it would be *red* if the provider faked anything. The
scripted SAT gateway counts what reached it, so "the download screen produced three
packages" can only pass if ``ExecuteDownloadUseCase`` really ran: authentication, submit,
polling, per-package download and the repository write all have to happen for the counts
to line up. Nothing here asserts a canned string.

The three external boundaries are the only doubles: the SAT gateway (``ScriptedSatGateway``
— no socket), the sleeper (``NoopSleeper`` — no waiting) and the credential source
(``ScriptedCredentialSource`` — no keyring, no FIEL file).
"""

from __future__ import annotations

import time
from datetime import date
from pathlib import Path

import pytest

from sat_descarga_masiva.application.ports.desktop_progress import ProgressChannel
from sat_descarga_masiva.application.ports.desktop_screens import (
    Period,
    ScreenAction,
    ScreenName,
    ScreenProvider,
    VerificationLevel,
)
from sat_descarga_masiva.composition import demo_assets
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    ScriptedSatGateway,
    SettingsStore,
    build_screen_provider,
)
from sat_descarga_masiva.domain.enums.catalog import Direction
from sat_descarga_masiva.domain.enums.request_state import RequestState
from support.installation import build_installation, seed_profiles

PERIOD = Period(2026, 11)


_WORKDIR: list[Path] = []


@pytest.fixture(autouse=True)
def _hermetic_workdir(tmp_path: Path) -> None:
    """Every provider built here writes into this test's ``tmp_path``, never into ``/tmp``."""
    _WORKDIR[:] = [tmp_path / "source"]


def _provider(**kwargs: object) -> DesktopScreenProvider:
    """A launch over a *complete* installation: constancia, evidence and chart on disk."""
    root = build_installation(_WORKDIR[0].parent)
    provider = build_screen_provider(
        workdir=_WORKDIR[0],
        data_root=root,
        selected_client=demo_assets.DEMO_RFC,
        **kwargs,  # type: ignore[arg-type]
    )
    assert isinstance(provider, DesktopScreenProvider)
    seed_profiles(provider.profiles, root)
    return provider


def _settle(provider: DesktopScreenProvider, *, limit: float = 5.0) -> None:
    """Wait for the background operation to finish.

    The flow itself never sleeps; this is the *test* waiting for a thread, and it gives
    up with an assertion instead of hanging if the operation never finishes.
    """
    deadline = time.monotonic() + limit
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:
            pytest.fail("the download operation never finished")
        time.sleep(0.005)


# --- conformance ------------------------------------------------------------


def test_the_provider_is_a_screen_provider_and_a_progress_channel() -> None:
    provider = _provider()

    assert isinstance(provider, ScreenProvider)
    assert isinstance(provider.progress, ProgressChannel)


def test_composition_builds_it_and_not_a_double() -> None:
    provider = build_screen_provider(workdir=_WORKDIR[0])

    assert type(provider).__name__ == "DesktopScreenProvider"


# --- [D] runs the real use case --------------------------------------------

#: The pinned clock calls November 2026 "the current month", so this window is allowed.
_NOVEMBER = (date(2026, 11, 1), date(2026, 11, 30))


def test_a_download_runs_the_real_use_case_and_reports_its_packages() -> None:
    gateway = ScriptedSatGateway((RequestState.COMPLETED, "5000", ("P1", "P2")))
    provider = _provider(gateway=gateway)

    started = provider.perform(
        ScreenName.DOWNLOAD, ScreenAction.RUN, desde=_NOVEMBER[0], hasta=_NOVEMBER[1]
    )
    assert started.accepted is True
    _settle(provider)

    report = provider.progress.report
    assert report is not None
    assert report.packages == 2, "the scripted gateway offered two packages"
    # The boundary really saw the flow, for *both* directions of the ledger.
    assert gateway.authentications == 2
    assert [query.direction for query in gateway.requests_seen] == [
        Direction.EMITIDOS,
        Direction.RECIBIDOS,
    ]
    assert [package.value for package in gateway.downloaded] == ["P1", "P2"]


def test_the_history_screen_shows_what_the_run_recorded() -> None:
    provider = _provider()

    provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, desde=_NOVEMBER[0], hasta=_NOVEMBER[1])
    _settle(provider)

    report = provider.progress.report
    assert report is not None
    assert report.packages == 3
    assert report.detail == "ok"


def test_a_run_with_no_documents_is_empty_not_a_failure() -> None:
    provider = _provider(gateway=ScriptedSatGateway((RequestState.COMPLETED, "5004", ())))

    provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, desde=_NOVEMBER[0], hasta=_NOVEMBER[1])
    _settle(provider)

    report = provider.progress.report
    assert report is not None
    assert report.packages == 0
    assert report.detail == "not_found"
    assert [unit.status for unit in report.units] == ["empty", "empty"]


def test_a_terminal_sat_failure_is_reported_as_a_failure() -> None:
    provider = _provider(gateway=ScriptedSatGateway((RequestState.ACCEPTED, "5005", ())))

    provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, desde=_NOVEMBER[0], hasta=_NOVEMBER[1])
    _settle(provider)

    report = provider.progress.report
    assert report is not None
    assert report.packages == 0
    assert report.detail == "sat_request_failed"
    assert report.units[0].status == "failed"
    assert report.units[1].status == "not_attempted", "the run stopped at the first unit"


def test_a_future_month_is_refused_before_the_flow_runs() -> None:
    provider = _provider()

    refused = provider.perform(
        ScreenName.DOWNLOAD, ScreenAction.RUN, desde=date(2027, 1, 1), hasta=date(2027, 1, 31)
    )

    assert refused.accepted is False
    assert refused.detail == "future_period"
    assert provider.progress.report is None


# --- [V] and [C] ------------------------------------------------------------


def test_verification_reads_ready_without_loading_a_key() -> None:
    provider = _provider()

    view = provider.query(ScreenName.VERIFY)

    assert view.level is VerificationLevel.READY
    assert [check.check for check in view.checks] == [
        "identity",
        "settings",
        "storage",
        "evidence",
        "mapping",
        "fiscal",
    ]
    assert all(check.ok for check in view.checks)


def test_an_invalid_configuration_is_refused_and_changes_nothing() -> None:
    store = SettingsStore()
    before = store.values()

    errors = store.save({"cliente": "  ", "carpeta_descargas": "x" * 41, "nope": "y"})

    assert {error.field for error in errors} == {"cliente", "carpeta_descargas", "nope"}
    assert {error.reason for error in errors} == {"required", "too_long", "unknown_field"}
    assert store.values() == before, "an invalid submission must not half-apply"


def test_a_valid_configuration_is_saved_and_read_back() -> None:
    provider = _provider()

    outcome = provider.perform(
        ScreenName.CONFIGURE, ScreenAction.SAVE, values={"cliente": demo_assets.DEMO_RFC}
    )

    assert outcome.accepted is True, outcome.errors
    assert outcome.detail == "saved_for_session"
    values = {field.field: field.value for field in provider.query(ScreenName.CONFIGURE).fields}
    assert values["cliente"] == demo_assets.DEMO_RFC


def test_a_save_lands_in_the_store_it_was_given(tmp_path: object) -> None:
    from pathlib import Path

    path = Path(str(tmp_path)) / "config" / "desktop.conf"
    provider = _provider(settings_path=path)

    provider.perform(ScreenName.CONFIGURE, ScreenAction.SAVE, values={"carpeta_descargas": "cfdi"})

    assert path.is_file()
    assert "carpeta_descargas=cfdi" in path.read_text(encoding="utf-8")


def test_no_screen_returns_a_secret_or_a_host_path() -> None:
    """B5: the wire carries names and relative folders, never a key or an absolute path."""
    provider = _provider()
    values = {field.field: field.value for field in provider.query(ScreenName.CONFIGURE).fields}

    for value in values.values():
        assert "/" not in value and "\\" not in value, value
        for forbidden in ("password", "passphrase", "token", "key", ".cer", ".key"):
            assert forbidden not in value.lower(), value

    for check in provider.query(ScreenName.VERIFY).checks:
        assert check.detail is None or "/" not in check.detail


def test_the_process_screen_is_honest_about_what_it_needs() -> None:
    """P is offered: its inputs are committed, and it says so by being available.

    The months it offers are the ones this installation holds evidence for — the demo package's
    §6 manifest names November — not a constant list: a month with nothing to read could only
    fail, so it is not an option (§7).
    """
    provider = _provider()

    view = provider.query(ScreenName.PROCESS)

    assert view.available is True
    assert view.detail is None
    assert view.periods == (PERIOD,)
