"""Descargas: the screen offers *this taxpayer's* months, or nothing at all (§7, §4).

The defect this module pins was an inconsistency across one visit:

1. a first visit to ``[D]`` listed three periods;
2. choosing one and pressing Enter reported three packages;
3. closing and reopening the screen reported none;
4. the database held rows the launch did not own;
5. and no taxpayer had been configured at all.

Three separate causes, one shape — *the screen answered with something that was not this
installation's*:

- the periods were the module constant ``DEMO_PERIODS``, handed to every launch regardless of
  who (if anyone) was selected, so a launch with no taxpayer still offered three months;
- a launch with **no data root** fell back to the *build's* client, so ``[D]`` really did
  download three packages for a taxpayer nobody had configured — and the next launch, with
  the folder still unset, had no such client to answer for;
- the count that run reported was the gateway's live answer, while the screen had nothing
  durable to read on re-entry.

The rules now: no taxpayer means no periods (``SIN PERIODOS``) and no operation; the session
fallback is something a *demo* asks for explicitly (``session=True``), never something a
production launch gets by accident; and a period list is derived per taxpayer from what that
taxpayer actually has — the months its retained packages were requested for (§6 manifests) and
the months its own runs recorded — plus, for a download only, the month in progress, because a
request for the current month is not evidence anyone has to hold yet.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fixtures.package_builder import build_package_bytes
from sat_descarga_masiva.application.ports.desktop_screens import (
    DownloadView,
    HistoryView,
    Period,
    ProcessView,
    ScreenAction,
    ScreenName,
    ScreenRequestError,
)
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    ScriptedSatGateway,
    build_screen_provider,
)
from sat_descarga_masiva.composition.seed_evidence import seed
from sat_descarga_masiva.domain.enums.request_state import RequestState
from support.installation import build_installation, seed_profiles

A = "AAA010101AAA"
B = "BBB010101BBB"
NOVEMBER = Period(2026, 11)
OCTOBER = Period(2026, 10)
#: The provider's clock is fixed here, so "the month in progress" is November.
CURRENT = NOVEMBER


def _provider(
    tmp_path: Path,
    *,
    root: Path | None = None,
    session: bool = False,
    gateway: object = None,
    selected: str | None = None,
) -> DesktopScreenProvider:
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        settings_path=tmp_path / "instalacion" / "configuracion.conf",
        data_root=root,
        selected_client=selected,
        session=session,
        gateway=gateway,  # type: ignore[arg-type]
    )
    assert isinstance(provider, DesktopScreenProvider)
    if root is not None:
        seed_profiles(provider.profiles, root)
    return provider


def _seed_month(root: Path, rfc: str, period: str, *, stamp: str) -> None:
    """Put one month's evidence on disk through the production CLI (§6)."""
    package = root.parent / f"evidencia-{rfc}-{period}.zip"
    package.write_bytes(build_package_bytes(("cfdi_tfd_4_0.xml",), fecha=stamp))
    assert seed(root, rfc, package, period=period) >= 1


def _periods(view: object) -> tuple[Period, ...]:
    assert isinstance(view, (DownloadView, ProcessView))
    return view.periods


# --- no taxpayer means no periods -------------------------------------------


def test_a_launch_with_no_taxpayer_offers_no_periods(tmp_path: Path) -> None:
    """The first visit of an installation whose folders hold nobody: three months or none?"""
    root = tmp_path / "datos"
    root.mkdir()
    provider = _provider(tmp_path, root=root)
    try:
        view = provider.query(ScreenName.DOWNLOAD)

        assert isinstance(view, DownloadView)
        assert view.periods == ()
        assert view.available is False
        assert view.detail == "no_taxpayer"
    finally:
        provider.close()


def test_a_launch_with_no_root_never_acts_for_the_builds_client(tmp_path: Path) -> None:
    """The root cause of "3 packages with nobody configured": a silent session fallback.

    A production launch with no data folder has no taxpayer, so the screen offers nothing and
    the gateway is never called. The fallback now belongs to ``session=True`` — the demo — and
    a launch that wants it has to say so.
    """
    gateway = ScriptedSatGateway((RequestState.COMPLETED, "5000", ("P1", "P2", "P3")))
    provider = _provider(tmp_path, gateway=gateway)
    try:
        view = provider.query(ScreenName.DOWNLOAD)

        assert isinstance(view, DownloadView)
        assert view.periods == ()
        assert view.available is False
        assert view.detail == "no_root_chosen"
        refused = provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, period=CURRENT)
        assert (refused.accepted, refused.detail) == (False, "no_root_chosen")
        assert gateway.authentications == 0, "nothing left this machine"
        assert gateway.requests_seen == []
    finally:
        provider.close()


def test_the_session_launch_the_demo_asks_for_still_acts_for_its_client(
    tmp_path: Path,
) -> None:
    """``--demo`` draws for a client it names; that is a request, not a default."""
    provider = _provider(tmp_path, session=True)
    try:
        view = provider.query(ScreenName.DOWNLOAD)

        assert isinstance(view, DownloadView)
        assert view.periods == (CURRENT,), "the month a first request would ask for"
        assert view.available is True
    finally:
        provider.close()


# --- the periods are the taxpayer's own -------------------------------------


def test_the_periods_are_the_months_this_taxpayer_has_evidence_for(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    build_installation(root, A, evidence=False)
    _seed_month(root, A, "2026-10", stamp="2026-10-09T10:00:00")
    provider = _provider(tmp_path, root=root, selected=A)
    try:
        download = provider.query(ScreenName.DOWNLOAD)
        process = provider.query(ScreenName.PROCESS)

        assert _periods(download) == (NOVEMBER, OCTOBER), "newest first, plus the month in progress"
        assert _periods(process) == (OCTOBER,), "a process run needs evidence to read"
    finally:
        provider.close()


def test_two_taxpayers_do_not_share_a_period_list(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    build_installation(root, A, evidence=False)
    build_installation(root, B, evidence=False)
    _seed_month(root, A, "2026-10", stamp="2026-10-09T10:00:00")
    _seed_month(root, B, "2026-12", stamp="2026-12-09T10:00:00")
    provider = _provider(tmp_path, root=root)
    try:
        provider.perform(ScreenName.CONFIGURE, ScreenAction.SAVE, values={"cliente": A})
        a_periods = _periods(provider.query(ScreenName.DOWNLOAD))
        provider.perform(ScreenName.CONFIGURE, ScreenAction.SAVE, values={"cliente": B})
        b_periods = _periods(provider.query(ScreenName.DOWNLOAD))

        assert OCTOBER in a_periods
        assert Period(2026, 12) not in a_periods
        assert Period(2026, 12) in b_periods
        assert OCTOBER not in b_periods
    finally:
        provider.close()


def test_a_month_with_no_evidence_is_not_offered_for_processing(tmp_path: Path) -> None:
    """``[P]`` on a month with nothing to read can only fail, so it is not an option."""
    root = tmp_path / "datos"
    build_installation(root, A, evidence=False)
    _seed_month(root, A, "2026-10", stamp="2026-10-09T10:00:00")
    provider = _provider(tmp_path, root=root, selected=A)
    try:
        with pytest.raises(ScreenRequestError):
            provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=NOVEMBER)
    finally:
        provider.close()


# --- re-entry answers the same thing ----------------------------------------


def test_coming_back_to_the_screen_answers_what_it_answered_before(tmp_path: Path) -> None:
    """Navigation is not a data source: leaving and returning cannot change the facts."""
    root = tmp_path / "datos"
    build_installation(root, A)
    provider = _provider(tmp_path, root=root)
    try:
        first = provider.query(ScreenName.DOWNLOAD)
        provider.query(ScreenName.HISTORY)
        provider.query(ScreenName.CONFIGURE)
        second = provider.query(ScreenName.DOWNLOAD)

        assert isinstance(first, DownloadView) and isinstance(second, DownloadView)
        assert first.periods == second.periods
        assert (first.available, first.detail) == (second.available, second.detail)
    finally:
        provider.close()


def test_no_taxpayer_is_no_taxpayer_before_and_after_a_save_that_names_nobody(
    tmp_path: Path,
) -> None:
    """The unconfigured state is stable: ``[C]`` without a client does not invent one."""
    root = tmp_path / "datos"
    root.mkdir()
    provider = _provider(tmp_path, root=root)
    try:
        before = provider.query(ScreenName.DOWNLOAD)
        provider.perform(ScreenName.CONFIGURE, ScreenAction.SAVE, values={})
        after = provider.query(ScreenName.DOWNLOAD)

        assert isinstance(before, DownloadView) and isinstance(after, DownloadView)
        assert before.periods == after.periods == ()
        assert before.detail == after.detail == "no_taxpayer"
    finally:
        provider.close()


def test_the_history_screen_does_not_list_another_launchs_rows(tmp_path: Path) -> None:
    """The same rule as the periods, on the screen that reads rows: nobody selected, no list."""
    root = tmp_path / "datos"
    build_installation(root, A)
    build_installation(root, B)
    provider = _provider(tmp_path, root=root)
    try:
        history = provider.query(ScreenName.HISTORY)

        assert isinstance(history, HistoryView)
        assert history.records == ()
        assert history.detail == "ambiguous_taxpayer"
    finally:
        provider.close()
