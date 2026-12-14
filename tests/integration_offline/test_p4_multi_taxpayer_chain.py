"""P4, tier-2: one CFDI, two taxpayers, and neither book can see the other (§4/§7).

The scenario is the reason the ``documents`` key is composite. One CFDI — the fixture whose
TFD UUID both books record — is:

- **A's emitido**: A issued it, so it lands in A's books as a document A emitted;
- **B's recibido**: B received it, so it lands in B's books as a document B received.

Both installations are complete (own constancia, own evidence, own chart) and both runs happen
in **one launch**, switching the active taxpayer through ``[C]`` — the same path a person takes.
Afterwards:

- the projection holds two rows for one UUID, each with its own perspective and its own run;
- each taxpayer's History lists only its own run;
- B's run did not touch A's row, A's journal or A's workbook.

The SAT gateway and the folder dialog are the only doubles: they are the boundaries a test
cannot cross for real.
"""

from __future__ import annotations

import time
from pathlib import Path

from fixtures.package_builder import build_package_bytes
from sat_descarga_masiva.application.ports.desktop_screens import (
    HistoryView,
    Period,
    ProcessView,
    ScreenAction,
    ScreenName,
)
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.domain.model.perspective import Perspective
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from support.installation import build_installation, seed_profiles

A = "AAA010101AAA"
B = "BBB010101BBB"
PERIOD = Period(2026, 11)
#: The UUID the shared CFDI's timbre carries: the same document, in two books.
SHARED = Uuid("123e4567-e89b-12d3-a456-426614174000")


def _shared_package() -> bytes:
    """One CFDI as SAT would hand it over: a ZIP whose member is its own UUID.

    Stamped with a date inside ``PERIOD``: a package *is* one month's evidence, and the
    fixtures' own ``2024-01-15`` would be a different period's — filtered out, correctly, and
    then the two books this test is about would have nothing to hold.
    """
    return build_package_bytes(("cfdi_tfd_4_0.xml",), fecha="2026-11-20T10:00:00")


def _provider(tmp_path: Path) -> DesktopScreenProvider:
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        settings_path=tmp_path / "instalacion" / "configuracion.conf",
        data_root=tmp_path / "datos",
    )
    assert isinstance(provider, DesktopScreenProvider)
    # Nobody is selected yet, so seed every configured taxpayer: each is chosen explicitly later.
    seed_profiles(provider.profiles, tmp_path / "datos")
    return provider


def _settle(provider: DesktopScreenProvider, *, limit: float = 60.0) -> None:
    deadline = time.monotonic() + limit
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:  # pragma: no cover - a hang, not a failure
            raise AssertionError("the run never finished")
        time.sleep(0.01)


def _select(provider: DesktopScreenProvider, client: str) -> None:
    """Save one taxpayer the way ``[C]`` does — the only way a choice is recorded."""
    outcome = provider.perform(
        ScreenName.CONFIGURE,
        ScreenAction.SAVE,
        values={"cliente": client, "carpeta_descargas": "descargas"},
    )
    assert outcome.accepted is True, outcome.errors


def _run(provider: DesktopScreenProvider) -> None:
    view = provider.query(ScreenName.PROCESS)
    assert isinstance(view, ProcessView)
    assert view.available is True, view.detail
    started = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)
    assert started.accepted is True
    _settle(provider)
    report = provider.progress.report
    assert report is not None
    if report.status != "completed":
        # The report only names the failed stage; the persisted run says why (the stage message).
        persisted = [
            (run.run_id, [(stage.stage, stage.message) for stage in run.per_stage])
            for client in (A, B)
            for run in provider.runs.for_client(Rfc(client))
        ]
        raise AssertionError(f"{report.detail}: {persisted}")
    assert report.status == "completed", report.detail


def _history(provider: DesktopScreenProvider) -> tuple[str, ...]:
    view = provider.query(ScreenName.HISTORY)
    assert isinstance(view, HistoryView)
    return tuple(record.run_id for record in view.records)


def test_one_cfdi_lands_in_the_two_books_that_hold_it(tmp_path: Path) -> None:
    datos = tmp_path / "datos"
    package = _shared_package()
    build_installation(datos, A, package=package)
    build_installation(datos, B, package=package)
    provider = _provider(tmp_path)
    try:
        _select(provider, A)
        _run(provider)
        a_row = provider.documents.get(Rfc(A), SHARED)
        assert a_row is not None
        assert a_row.perspective is Perspective.EMITIDO
        assert _history(provider) == (f"process-{A}-2026-11",)

        _select(provider, B)
        _run(provider)
        b_row = provider.documents.get(Rfc(B), SHARED)
        assert b_row is not None
        assert b_row.perspective is Perspective.RECIBIDO
        assert _history(provider) == (f"process-{B}-2026-11",)

        # One UUID, two rows — and B's run left A's row exactly as it was.
        a_after = provider.documents.get(Rfc(A), SHARED)
        assert a_after == a_row
        assert a_after.contributor_rfc != b_row.contributor_rfc
    finally:
        provider.close()


def test_neither_taxpayer_claims_the_others_report(tmp_path: Path) -> None:
    datos = tmp_path / "datos"
    package = _shared_package()
    build_installation(datos, A, package=package)
    build_installation(datos, B, package=package)
    provider = _provider(tmp_path)
    try:
        _select(provider, A)
        _run(provider)
        _select(provider, B)
        _run(provider)
    finally:
        provider.close()

    output = datos / "output"
    names = {path.name for path in output.iterdir() if path.is_file()}
    assert names == {f"{A}_202611.xlsx", f"{B}_202611.xlsx"}


def test_each_run_row_names_its_own_taxpayer(tmp_path: Path) -> None:
    datos = tmp_path / "datos"
    package = _shared_package()
    build_installation(datos, A, package=package)
    build_installation(datos, B, package=package)
    provider = _provider(tmp_path)
    try:
        _select(provider, A)
        _run(provider)
        _select(provider, B)
        _run(provider)

        for client in (A, B):
            runs = provider.runs.for_client(Rfc(client))
            assert [run.run_id for run in runs] == [f"process-{client}-2026-11"]
            assert all(run.client_rfc == Rfc(client) for run in runs)
    finally:
        provider.close()


def test_the_regimen_is_read_from_the_taxpayers_own_constancia(tmp_path: Path) -> None:
    """Read-only, and derived: the CSF is the only honest source of a régimen (§7a)."""
    datos = tmp_path / "datos"
    package = _shared_package()
    build_installation(datos, A, package=package)
    build_installation(datos, B, package=package)
    provider = _provider(tmp_path)
    try:
        _select(provider, A)
        _run(provider)
        fields = {field.field: field for field in provider.query(ScreenName.CONFIGURE).fields}

        assert fields["regimen"].read_only is True
        assert fields["regimen"].value == "601", "the code B's and A's constancias state"
        assert fields["carpeta_datos"].read_only is True
    finally:
        provider.close()


def test_a_scripted_installation_reports_its_missing_fiel_honestly(tmp_path: Path) -> None:
    """No ``.cer`` anywhere: the header says the credential is not configured, and runs work.

    The scripted credential boundary is what authorises a run offline (§B5, Increment F), so
    the two facts do not contradict each other — and neither is dressed up as a live SAT
    session this build never opened.
    """
    from sat_descarga_masiva.composition.desktop import build_provider

    datos = tmp_path / "datos"
    package = _shared_package()
    build_installation(datos, A, package=package)
    build_installation(datos, B, package=package)
    provider = _provider(tmp_path)
    try:
        _select(provider, A)
        header = build_provider(screens=provider).app_state()
        assert header.credentials.state.value == "not_configured"
        assert not list((datos / A / "identidad").glob("*.cer"))

        _run(provider)
        assert provider.progress.report is not None
        assert provider.progress.report.status == "completed"
    finally:
        provider.close()
