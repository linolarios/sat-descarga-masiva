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

import pytest

from sat_descarga_masiva.application.ports.desktop_progress import ProgressChannel
from sat_descarga_masiva.application.ports.desktop_screens import (
    OperationStatus,
    Period,
    ScreenAction,
    ScreenName,
    ScreenProvider,
    ScreenRequestError,
    VerificationLevel,
)
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    ScriptedSatGateway,
    SettingsStore,
    build_screen_provider,
)
from sat_descarga_masiva.domain.enums.request_state import RequestState

PERIOD = Period(2026, 11)


def _provider(**kwargs: object) -> DesktopScreenProvider:
    provider = build_screen_provider(**kwargs)  # type: ignore[arg-type]
    assert isinstance(provider, DesktopScreenProvider)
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
    assert type(build_screen_provider()).__name__ == "DesktopScreenProvider"


# --- [D] runs the real use case --------------------------------------------


def test_a_download_runs_the_real_use_case_and_reports_its_packages() -> None:
    gateway = ScriptedSatGateway((RequestState.COMPLETED, "5000", ("P1", "P2")))
    provider = _provider(gateway=gateway)

    started = provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, period=PERIOD)
    assert started.accepted is True
    _settle(provider)

    report = provider.progress.report
    assert report is not None
    assert report.packages == 2, "the scripted gateway offered two packages"
    # The boundary really saw the flow: auth, submit, poll, and one fetch per package.
    assert gateway.authentications == 1
    assert len(gateway.requests_seen) == 1
    assert [package.value for package in gateway.downloaded] == ["P1", "P2"]


def test_the_history_screen_shows_what_the_run_recorded() -> None:
    provider = _provider()

    provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, period=PERIOD)
    _settle(provider)

    view = provider.query(ScreenName.HISTORY)
    assert view.records
    assert view.records[0].period == PERIOD
    assert view.records[0].outcome is OperationStatus.COMPLETED
    assert view.records[0].packages == 3


def test_a_run_with_no_documents_is_empty_not_a_failure() -> None:
    provider = _provider(gateway=ScriptedSatGateway((RequestState.COMPLETED, "5004", ())))

    provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, period=PERIOD)
    _settle(provider)

    record = provider.query(ScreenName.HISTORY).records[0]
    assert record.outcome is OperationStatus.EMPTY
    assert record.packages == 0
    assert record.detail == "not_found"


def test_a_terminal_sat_failure_is_reported_as_a_failure() -> None:
    provider = _provider(gateway=ScriptedSatGateway((RequestState.ACCEPTED, "5005", ())))

    provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, period=PERIOD)
    _settle(provider)

    record = provider.query(ScreenName.HISTORY).records[0]
    assert record.outcome is OperationStatus.FAILED
    assert record.detail == "sat_request_failed"


def test_a_period_that_was_not_offered_is_refused_before_the_flow_runs() -> None:
    provider = _provider()

    with pytest.raises(ScreenRequestError):
        provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, period=Period(2024, 1))


# --- [V] and [C] ------------------------------------------------------------


def test_verification_reads_ready_without_loading_a_key() -> None:
    provider = _provider()

    view = provider.query(ScreenName.VERIFY)

    assert view.level is VerificationLevel.READY
    assert [check.check for check in view.checks] == ["credentials", "settings", "storage"]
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
        ScreenName.CONFIGURE, ScreenAction.SAVE, values={"cliente": "OTRO DESPACHO"}
    )

    assert outcome.accepted is True
    assert outcome.detail == "saved_for_session"
    values = {field.field: field.value for field in provider.query(ScreenName.CONFIGURE).fields}
    assert values["cliente"] == "OTRO DESPACHO"


def test_a_save_lands_in_the_store_it_was_given(tmp_path: object) -> None:
    from pathlib import Path

    path = Path(str(tmp_path)) / "config" / "desktop.conf"
    provider = _provider(settings_path=path)

    provider.perform(ScreenName.CONFIGURE, ScreenAction.SAVE, values={"ejercicio": "2025"})

    assert path.is_file()
    assert "ejercicio=2025" in path.read_text(encoding="utf-8")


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


def test_the_process_screen_is_honest_about_not_being_wired() -> None:
    """P refuses rather than inventing a summary, and says so in its own view."""
    provider = _provider()

    view = provider.query(ScreenName.PROCESS)
    outcome = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)

    assert view.available is False
    assert view.detail == "process_unavailable"
    assert outcome.accepted is False
    assert outcome.result is None
