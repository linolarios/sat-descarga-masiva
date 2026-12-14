"""P3: the taxpayer selected in ``[C]`` is the one every screen acts for.

The header has always named the installation's client while the screens acted for the
demo's. ``DesktopScreenProvider`` now resolves the *active* taxpayer on every request from
the persisted selection and the client folders that exist
(``client_layout.select_client``), so this module pins the consequences: one rule for
"who", a refusal instead of a silent fallback, isolation between taxpayers, and a switch
that takes effect without a restart.

Every screen is exercised through the port — ``query`` and ``perform`` — because "which
taxpayer" is only worth anything if the answer is the same on the four screens that touch
one and in the requests that leave the machine.
"""

from __future__ import annotations

import shutil
import time
from datetime import date, datetime
from pathlib import Path

import pytest

from sat_descarga_masiva.application.ports.desktop_screens import (
    Period,
    ScreenAction,
    ScreenName,
    ScreenRequestError,
    VerificationLevel,
)
from sat_descarga_masiva.composition.providers.app_state import RealAppStateProvider
from sat_descarga_masiva.composition.providers.desktop import (
    DEMO_RFC,
    DesktopScreenProvider,
    ScriptedCredentialSource,
    ScriptedSatGateway,
    SettingsStore,
    build_screen_provider,
)
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.model.ledger import JobStatus
from sat_descarga_masiva.domain.model.pipeline_run import (
    PipelineFlow,
    PipelineRun,
    process_run_id,
)
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.client_layout import known_clients
from sat_descarga_masiva.infrastructure.persistence.memory import (
    InMemoryContributorProfileRepository,
)
from sat_descarga_masiva.infrastructure.runtime import SystemClock
from support.installation import build_installation, seed_profiles

#: The taxpayer the committed demo package belongs to (``DemoAssets.client_rfc``).
CLIENT_A = "AAA010101AAA"
#: A second, real taxpayer folder: a client the application can hold but not yet process.
CLIENT_B = "BBB010101BBB"
#: A well-formed RFC that no folder answers to: the value a typo or a stale file produces.
NEITHER = "CCC010101CCC"
#: A third client, so removing one folder still leaves more than one to choose from.
CLIENT_C = "DDD010101DDD"

PERIOD = Period(2026, 11)
#: The allowed one-month window against the provider's fixed clock.
NOVEMBER = (date(2026, 11, 1), date(2026, 11, 30))
STAMP = datetime(2026, 11, 28, 10, 24)
FORM = {"carpeta_descargas": "descargas"}


# --- the launcher -----------------------------------------------------------


def _installation(tmp_path: Path, *clients: str) -> Path:
    """A data root holding the folders a person created, as §7 says they do.

    Each folder is a *complete* installation — its constancia, its own evidence and its own
    chart — because ``[P]`` refuses a taxpayer that lacks any of the three, and a test of
    "which taxpayer is active" must not fail for a reason that is not about selection.
    """
    root = tmp_path / "instalacion"
    root.mkdir(exist_ok=True)
    for name in clients:
        build_installation(root, name)
    return root


def _launch(
    tmp_path: Path,
    data_root: Path | None,
    *,
    settings_path: Path | None = None,
    gateway: ScriptedSatGateway | None = None,
    credentials: ScriptedCredentialSource | None = None,
) -> DesktopScreenProvider:
    """One desktop launch: the real provider over this test's own paths."""
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        data_root=data_root,
        settings_path=settings_path,
        gateway=gateway,
        credentials=credentials,
    )
    assert isinstance(provider, DesktopScreenProvider)
    if data_root is not None:
        seed_profiles(provider.profiles, data_root)
    return provider


def _settle(provider: DesktopScreenProvider, *, limit: float = 10.0) -> None:
    """Wait for the operation thread, and fail rather than hang if it never ends."""
    deadline = time.monotonic() + limit
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:
            pytest.fail("the operation never finished")
        time.sleep(0.005)


def _download(provider: DesktopScreenProvider) -> None:
    started = provider.perform(
        ScreenName.DOWNLOAD, ScreenAction.RUN, desde=NOVEMBER[0], hasta=NOVEMBER[1]
    )
    assert started.accepted is True
    _settle(provider)


def _select(provider: DesktopScreenProvider, client: str) -> None:
    """Save one taxpayer the way ``[C]`` does — the only way a choice is recorded."""
    outcome = provider.perform(
        ScreenName.CONFIGURE, ScreenAction.SAVE, values={"cliente": client, **FORM}
    )
    assert outcome.accepted is True, outcome.errors


def _asked(provider: DesktopScreenProvider, credentials: ScriptedCredentialSource) -> str | None:
    """Who the provider acts for, asked through a real read: ``[V]``'s credential probe.

    ``None`` means the screen asked about nobody, which is the answer for a launch with no
    active taxpayer — and is why no probe can quietly fall back to the demo client.
    """
    credentials.asked.clear()
    provider.query(ScreenName.VERIFY)
    return credentials.asked[-1] if credentials.asked else None


class _RecordingCredentials(ScriptedCredentialSource):
    """The scripted credential source, remembering whom it was asked about."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[str] = []

    def can_resolve(self, client: str) -> bool:
        self.asked.append(client)
        return super().can_resolve(client)


def _run(client: str, period: str) -> PipelineRun:
    """One persisted Process run, as the orchestrator records it."""
    rfc = Rfc(client)
    return PipelineRun(
        run_id=process_run_id(rfc, period),
        flow=PipelineFlow.PROCESS,
        client_rfc=rfc,
        status=JobStatus.COMPLETED,
        started_at=STAMP,
        period=period,
        per_stage=(),
        finished_at=STAMP,
    )


# --- nobody selected: refusals, not a stand-in -------------------------------


def test_an_installation_with_no_client_folder_selects_nobody(tmp_path: Path) -> None:
    """Zero clients: no screen has a taxpayer, and ``[H]`` says which emptiness it is."""
    provider = _launch(tmp_path, _installation(tmp_path))
    try:
        download = provider.query(ScreenName.DOWNLOAD)
        process = provider.query(ScreenName.PROCESS)
        history = provider.query(ScreenName.HISTORY)

        assert (download.available, download.detail) == (False, "no_taxpayer")
        assert (process.available, process.detail) == (False, "no_taxpayer")
        assert (history.records, history.detail) == ((), "no_taxpayer")
        assert provider.query(ScreenName.VERIFY).level is VerificationLevel.FAILED
    finally:
        provider.close()


def test_verify_reports_on_the_active_taxpayer_and_never_on_the_demo(tmp_path: Path) -> None:
    """``[V]``'s probes answer for the active taxpayer; with none, they answer for nobody.

    The chart this build ships is the demo's, so a readiness screen that resolved it for the
    demo RFC would report a passing check on behalf of a taxpayer nobody selected — the same
    silent substitution the rest of this correction removes.
    """
    provider = _launch(tmp_path, _installation(tmp_path))
    try:
        checks = {check.check: check.ok for check in provider.query(ScreenName.VERIFY).checks}

        assert checks["identity"] is False
        assert checks["mapping"] is False
    finally:
        provider.close()


def test_the_only_client_is_offered_but_never_selected_on_its_own(tmp_path: Path) -> None:
    """A folder that exists is not a choice: nobody acts until a person selects the client."""
    root = _installation(tmp_path, CLIENT_A)
    provider = _launch(tmp_path, root)
    try:
        assert provider.settings.values()["cliente"] == ""
        assert provider.query(ScreenName.DOWNLOAD).available is False
        assert provider.query(ScreenName.DOWNLOAD).detail == "no_taxpayer"
        assert provider.query(ScreenName.PROCESS).available is False
        assert provider.query(ScreenName.PROCESS).detail == "no_taxpayer"
    finally:
        provider.close()


def test_the_only_client_acts_once_it_is_selected(tmp_path: Path) -> None:
    root = _installation(tmp_path, CLIENT_A)
    gateway = ScriptedSatGateway((RequestState.COMPLETED, "5000", ("P1",)))
    provider = _launch(tmp_path, root, gateway=gateway)
    try:
        _select(provider, CLIENT_A)

        assert provider.query(ScreenName.DOWNLOAD).available is True
        assert provider.query(ScreenName.PROCESS).available is True

        _download(provider)

        assert [query.rfc_solicitante.value for query in gateway.requests_seen] == [
            CLIENT_A,
            CLIENT_A,
        ], "both directions of the ledger name the only client"
    finally:
        provider.close()


def test_two_clients_without_a_selection_select_nobody(tmp_path: Path) -> None:
    """Nothing is chosen, so nobody is selected — not the demo, and not the first folder."""
    root = _installation(tmp_path, CLIENT_A, CLIENT_B)
    provider = _launch(tmp_path, root)
    try:
        assert provider.settings.values()["cliente"] == ""
        # Two taxpayers and no selection is *ambiguous*, not "none": the answer names the
        # state a person can fix (choose one), and the header says the same word.
        assert provider.query(ScreenName.DOWNLOAD).detail == "ambiguous_taxpayer"
        assert provider.query(ScreenName.PROCESS).detail == "ambiguous_taxpayer"
    finally:
        provider.close()


def test_verification_says_the_configuration_is_incomplete_while_it_is_ambiguous(
    tmp_path: Path,
) -> None:
    """``[V]``'s CONFIGURACIÓN check agrees with the header, so the two cannot disagree."""
    root = _installation(tmp_path, CLIENT_A, CLIENT_B)
    provider = _launch(tmp_path, root)
    try:
        checks = {check.check: check.ok for check in provider.query(ScreenName.VERIFY).checks}

        assert checks["settings"] is False
    finally:
        provider.close()


def test_verification_is_not_ready_for_the_only_client_until_it_is_selected(
    tmp_path: Path,
) -> None:
    """One folder and nothing saved is no choice, and ``[V]`` says so until one is made."""
    root = _installation(tmp_path, CLIENT_A)
    provider = _launch(tmp_path, root)
    try:
        assert provider.settings.values()["cliente"] == ""

        checks = {check.check: check.ok for check in provider.query(ScreenName.VERIFY).checks}
        assert checks["settings"] is False

        _select(provider, CLIENT_A)

        checks = {check.check: check.ok for check in provider.query(ScreenName.VERIFY).checks}
        assert checks["settings"] is True
    finally:
        provider.close()


def test_a_download_names_the_selected_taxpayer_and_a_switch_changes_it(tmp_path: Path) -> None:
    """One live provider, two taxpayers: the second request names the second client."""
    root = _installation(tmp_path, CLIENT_A, CLIENT_B)
    gateway = ScriptedSatGateway(
        (RequestState.COMPLETED, "5000", ("P1",)), (RequestState.COMPLETED, "5000", ("P2",))
    )
    provider = _launch(tmp_path, root, gateway=gateway)
    try:
        _select(provider, CLIENT_A)
        _download(provider)

        _select(provider, CLIENT_B)
        _download(provider)

        assert [query.rfc_solicitante.value for query in gateway.requests_seen] == [
            CLIENT_A,
            CLIENT_A,
            CLIENT_B,
            CLIENT_B,
        ], "each download asks for both directions, and names the selected client"
    finally:
        provider.close()


def test_a_switch_needs_no_restart(tmp_path: Path) -> None:
    """The very next read names the new taxpayer: nothing was cached in the constructor."""
    root = _installation(tmp_path, CLIENT_A, CLIENT_B)
    credentials = _RecordingCredentials()
    provider = _launch(tmp_path, root, credentials=credentials)
    try:
        _select(provider, CLIENT_A)
        assert _asked(provider, credentials) == CLIENT_A

        _select(provider, CLIENT_B)

        assert _asked(provider, credentials) == CLIENT_B
    finally:
        provider.close()


# --- the selection rule: the choice, the refusals, the store ------------------


def test_the_configuration_offers_exactly_the_installed_clients(tmp_path: Path) -> None:
    """The dropdown is the client folders, and nothing else is a dropdown."""
    root = _installation(tmp_path, CLIENT_A, CLIENT_B)
    (root / "respaldos").mkdir()  # a folder, not a taxpayer
    provider = _launch(tmp_path, root)
    try:
        fields = {field.field: field for field in provider.query(ScreenName.CONFIGURE).fields}

        assert fields["cliente"].options == (CLIENT_A, CLIENT_B)
        assert [name for name, field in fields.items() if field.options] == ["cliente"]
    finally:
        provider.close()


def test_a_session_launch_offers_no_choice_and_keeps_its_client(tmp_path: Path) -> None:
    """No installation, no folders: the session client is who the screens act for.

    Processing is *not* offered here, and that is the honest answer: the session client has
    no folder of its own, so it has no constancia and no evidence to read. Downloading is
    still available — it is the operation that would create that evidence.
    """
    gateway = ScriptedSatGateway((RequestState.COMPLETED, "5000", ("P1",)))
    provider = build_screen_provider(workdir=tmp_path / "source", gateway=gateway, session=True)
    try:
        fields = {field.field: field for field in provider.query(ScreenName.CONFIGURE).fields}
        assert fields["cliente"].options == ()
        process = provider.query(ScreenName.PROCESS)
        # Nothing has been configured for the session client, so the first unsatisfied
        # prerequisite is the profile — `[C]` creates it, and Process only reports it.
        assert (process.available, process.detail) == (False, "profile_missing")

        _download(provider)

        assert [query.rfc_solicitante.value for query in gateway.requests_seen] == [
            DEMO_RFC,
            DEMO_RFC,
        ], "both directions name the session client"
    finally:
        provider.close()


def test_an_unknown_selection_is_refused_and_changes_nothing(tmp_path: Path) -> None:
    root = _installation(tmp_path, CLIENT_A, CLIENT_B)
    provider = _launch(tmp_path, root)
    try:
        _select(provider, CLIENT_A)
        before = provider.settings.values()

        outcome = provider.perform(
            ScreenName.CONFIGURE, ScreenAction.SAVE, values={"cliente": NEITHER, **FORM}
        )

        assert (outcome.accepted, outcome.detail) == (False, "invalid_configuration")
        assert [(error.field, error.reason) for error in outcome.errors] == [
            ("cliente", "unknown_client")
        ]
        assert provider.settings.values() == before
    finally:
        provider.close()


def test_the_store_refuses_a_client_the_installation_does_not_hold(tmp_path: Path) -> None:
    root = _installation(tmp_path, CLIENT_A)
    store = SettingsStore(tmp_path / "configuracion.conf", clients=lambda: known_clients(root))

    errors = store.save({"cliente": NEITHER, **FORM})

    assert [(error.field, error.reason) for error in errors] == [("cliente", "unknown_client")]
    assert store.view().fields[0].field != "cliente"  # the form is a view, not a dump


def test_a_selection_whose_folder_is_gone_selects_nobody(tmp_path: Path) -> None:
    """No fallback: with other taxpayers installed, a stale choice selects nobody."""
    root = _installation(tmp_path, CLIENT_A, CLIENT_B, CLIENT_C)
    provider = _launch(tmp_path, root)
    try:
        _select(provider, CLIENT_A)
        assert provider.query(ScreenName.DOWNLOAD).available is True

        shutil.rmtree(root / CLIENT_A)

        assert provider.query(ScreenName.DOWNLOAD).detail == "ambiguous_taxpayer"
    finally:
        provider.close()


def test_a_saved_selection_survives_a_restart(tmp_path: Path) -> None:
    root = _installation(tmp_path, CLIENT_A, CLIENT_B)
    settings = tmp_path / "configuracion.conf"
    first = _launch(tmp_path, root, settings_path=settings)
    try:
        _select(first, CLIENT_B)
    finally:
        first.close()

    assert "cliente=BBB010101BBB" in settings.read_text(encoding="utf-8")

    credentials = _RecordingCredentials()
    second = _launch(tmp_path, root, settings_path=settings, credentials=credentials)
    try:
        assert _asked(second, credentials) == CLIENT_B
    finally:
        second.close()


def test_a_saved_selection_no_folder_answers_to_is_dropped_on_load(tmp_path: Path) -> None:
    """A hand-edited file degrades to "nobody selected", not to somebody else."""
    root = _installation(tmp_path, CLIENT_A, CLIENT_B)
    settings = tmp_path / "configuracion.conf"
    settings.write_text(
        f"cliente={NEITHER}\ncarpeta_descargas=descargas\n",
        encoding="utf-8",
    )

    provider = _launch(tmp_path, root, settings_path=settings)
    try:
        fields = {field.field: field for field in provider.query(ScreenName.CONFIGURE).fields}
        assert fields["cliente"].value == "", "the form drops a name no folder answers to"
        assert provider.query(ScreenName.DOWNLOAD).detail == "ambiguous_taxpayer"
    finally:
        provider.close()


# --- history: one taxpayer's runs, never another's ---------------------------


def test_history_lists_only_the_active_taxpayers_runs(tmp_path: Path) -> None:
    root = _installation(tmp_path, CLIENT_A, CLIENT_B)
    provider = _launch(tmp_path, root)
    try:
        a_run = _run(CLIENT_A, "2026-11")
        b_run = _run(CLIENT_B, "2026-10")
        provider.runs.save(a_run)
        provider.runs.save(b_run)

        _select(provider, CLIENT_A)
        assert [record.run_id for record in provider.query(ScreenName.HISTORY).records] == [
            a_run.run_id
        ]

        _select(provider, CLIENT_B)
        history = provider.query(ScreenName.HISTORY)

        assert [record.run_id for record in history.records] == [b_run.run_id]
        assert history.records[0].client_rfc == CLIENT_B
        # Isolation is the query, not a copy: A's row is exactly where it was.
        assert [run.run_id for run in provider.runs.for_client(Rfc(CLIENT_A))] == [a_run.run_id]
    finally:
        provider.close()


def test_a_run_of_another_taxpayer_cannot_be_opened_by_id(tmp_path: Path) -> None:
    root = _installation(tmp_path, CLIENT_A, CLIENT_B)
    provider = _launch(tmp_path, root)
    try:
        a_run = _run(CLIENT_A, "2026-11")
        provider.runs.save(a_run)
        _select(provider, CLIENT_B)

        with pytest.raises(ScreenRequestError):
            provider.query(ScreenName.HISTORY, record=a_run.run_id)
    finally:
        provider.close()


# --- the operations a taxpayer gates ----------------------------------------


def test_process_refuses_a_taxpayer_that_has_no_evidence_of_its_own(tmp_path: Path) -> None:
    """Evidence is per taxpayer: a folder with no package is refused, not filled with another's."""
    root = tmp_path / "instalacion"
    root.mkdir()
    build_installation(root, CLIENT_A)
    build_installation(root, CLIENT_B, evidence=False)
    settings = tmp_path / "configuracion.conf"
    settings.write_text(f"cliente={CLIENT_B}\n", encoding="utf-8")
    provider = _launch(tmp_path, root, settings_path=settings)
    try:
        view = provider.query(ScreenName.PROCESS)
        outcome = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)

        assert (view.available, view.detail) == (False, "no_evidence")
        assert (outcome.accepted, outcome.detail) == (False, "no_evidence")
        assert provider.runs.for_client(Rfc(CLIENT_B)) == (), "a refusal writes nothing"
    finally:
        provider.close()


def test_without_a_taxpayer_nothing_is_sent_and_nothing_is_written(tmp_path: Path) -> None:
    root = _installation(tmp_path, CLIENT_A, CLIENT_B)
    gateway = ScriptedSatGateway((RequestState.COMPLETED, "5000", ("P1",)))
    provider = _launch(tmp_path, root, gateway=gateway)
    try:
        download = provider.perform(
            ScreenName.DOWNLOAD, ScreenAction.RUN, desde=NOVEMBER[0], hasta=NOVEMBER[1]
        )
        process = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)

        assert (download.accepted, download.detail) == (False, "ambiguous_taxpayer")
        assert (process.accepted, process.detail) == (False, "ambiguous_taxpayer")
        assert gateway.authentications == 0, "no request leaves this machine"
        assert gateway.requests_seen == []
        assert gateway.submissions == 0
        assert provider.runs.for_client(Rfc(CLIENT_A)) == ()
        assert provider.runs.for_client(Rfc(CLIENT_B)) == ()
    finally:
        provider.close()


def test_the_field_shows_the_saved_choice_and_never_a_stale_one(tmp_path: Path) -> None:
    """``[C]`` reflects the selection it saved, and refuses to *look like* a lost one.

    Before: the form shows the client that was saved. After its folder is deleted, the same
    field reads as nothing chosen — not as the missing name, and not as another taxpayer the
    installation happens to hold.
    """
    root = _installation(tmp_path, CLIENT_A, CLIENT_B, CLIENT_C)
    settings = tmp_path / "configuracion.conf"
    settings.write_text(f"cliente={CLIENT_A}\n", encoding="utf-8")
    provider = _launch(tmp_path, root, settings_path=settings)
    try:
        fields = {field.field: field for field in provider.query(ScreenName.CONFIGURE).fields}
        assert fields["cliente"].value == CLIENT_A

        shutil.rmtree(root / CLIENT_A)

        fields = {field.field: field for field in provider.query(ScreenName.CONFIGURE).fields}
        assert (fields["cliente"].value, fields["cliente"].options) == ("", (CLIENT_B, CLIENT_C))
        assert provider.query(ScreenName.DOWNLOAD).detail == "ambiguous_taxpayer"
    finally:
        provider.close()


# --- one window, one taxpayer ------------------------------------------------


def test_the_header_and_the_screens_name_the_same_taxpayer(tmp_path: Path) -> None:
    """The defect this correction exists for: one window naming two taxpayers.

    The header reads the settings' ``cliente``; the screens resolve the same value against the
    same folders, so a save moves both — before and after, never one of the two.
    """
    root = _installation(tmp_path, CLIENT_A, CLIENT_B)
    credentials = _RecordingCredentials()
    provider = _launch(tmp_path, root, credentials=credentials)
    header = RealAppStateProvider(
        profiles=InMemoryContributorProfileRepository(),
        clock=SystemClock(),
        data_root=root,
        selected=lambda: provider.settings.values().get("cliente"),
    )
    try:
        assert header.app_state().client is None
        assert _asked(provider, credentials) is None, "no probe names a stand-in"

        _select(provider, CLIENT_B)

        state = header.app_state()
        assert state.client is not None and state.client.rfc == CLIENT_B
        assert _asked(provider, credentials) == CLIENT_B
    finally:
        provider.close()


def test_a_lone_remaining_client_is_offered_and_never_inherits_the_selection(
    tmp_path: Path,
) -> None:
    """The selected client left: the one that remains is offered, not silently selected."""
    root = _installation(tmp_path, CLIENT_A, CLIENT_B)
    provider = _launch(tmp_path, root)
    try:
        _select(provider, CLIENT_A)

        shutil.rmtree(root / CLIENT_A)

        assert provider.query(ScreenName.DOWNLOAD).available is False
        assert provider.query(ScreenName.PROCESS).available is False

        _select(provider, CLIENT_B)

        assert provider.query(ScreenName.DOWNLOAD).available is True
        assert provider.query(ScreenName.PROCESS).available is True, (
            "the remaining client is a complete installation of its own"
        )
    finally:
        provider.close()
