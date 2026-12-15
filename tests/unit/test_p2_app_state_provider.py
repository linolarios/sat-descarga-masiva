"""M6-DESKTOP-P2: the header is the taxpayer the application has, not a drawing.

``DemoAppStateProvider`` drew ``ACME SA DE CV`` and ``LISTA`` because P1 had nothing to
read. This module pins the replacement: a read model built from the installation's own
client folders, the persisted ``ContributorProfile`` and the certificate — and from the
SAT boundary for the one claim no file can make, that a session was authenticated.

Every case here is a *test of a fact source*, not of a sentence: the provider answers
with states and reasons, the page turns them into Spanish. ``FielStatusProbe`` is
covered in the same module because it is the half that reads the certificate without
ever asking for a password.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from pathlib import Path

import pytest

from fixtures.fiel_certificates import PASSWORD, certificate, private_key_bytes
from sat_descarga_masiva.application.ports.desktop import (
    ClientSource,
    CredentialReadiness,
    CredentialState,
    CredentialSummary,
    PersistenceScope,
    SatAuthentication,
)
from sat_descarga_masiva.composition.providers.app_state import (
    AMBIGUOUS_TAXPAYER,
    NO_TAXPAYER,
    STATE_UNAVAILABLE,
    RealAppStateProvider,
)
from sat_descarga_masiva.domain.model.contributor import (
    ContributorProfile,
    ContributorProfileRecord,
    PersonaTipo,
    RegimenFiscal,
    SituacionFiscal,
)
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.persistence.memory import (
    InMemoryContributorProfileRepository,
)

RFC = "AAA010101AAA"
OTHER_RFC = "BBB010101BBB"
NOW = dt.datetime(2026, 11, 28, 10, 24, tzinfo=dt.UTC)


class _Clock:
    """An injected instant, so "expired" is a fact and not a property of today."""

    def __init__(self, now: dt.datetime = NOW) -> None:
        self._now = now

    def now(self) -> dt.datetime:
        return self._now


def _certificate(
    *,
    rfc: str = RFC,
    not_before: dt.datetime | None = None,
    not_after: dt.datetime | None = None,
) -> bytes:
    """A self-signed certificate for ``rfc`` with the window asked for (never a real FIEL)."""
    return certificate(rfc=rfc, not_before=not_before, not_after=not_after)


def _key() -> bytes:
    """A private key on disk: the probe must never open it, only notice it is there."""
    return private_key_bytes()


def _installation(
    root: Path,
    *,
    rfc: str = RFC,
    cer: bytes | None = None,
    key: bool = True,
) -> Path:
    """One client folder in §7's layout: ``<root>/<RFC>/identidad/<RFC>.cer``."""
    identity = root / rfc / "identidad"
    identity.mkdir(parents=True, exist_ok=True)
    if cer is not None:
        (identity / f"{rfc}.cer").write_bytes(cer)
    if key:
        (identity / f"{rfc}.key").write_bytes(_key())
    return root


def _record(rfc: str = RFC, nombre: str = "ESCUELA KEMPER URGATE") -> ContributorProfileRecord:
    """A profile as onboarding writes it: the only source of a registered name (§7a)."""
    return ContributorProfileRecord(
        profile=ContributorProfile(
            rfc=Rfc(rfc),
            nombre=nombre,
            persona_tipo=PersonaTipo.MORAL,
            regimen_fiscal=RegimenFiscal(code="601", description="General de Ley Personas Morales"),
            situacion_fiscal=SituacionFiscal.ACTIVO,
        ),
        csf_hash="a" * 64,
        csf_obtained_at=NOW,
        profile_version=1,
        recorded_at=NOW,
    )


class _Authenticated:
    """A boundary that *did* authenticate — the only thing allowed to say ``VERIFIED``."""

    def __init__(self, result: SatAuthentication = SatAuthentication.VERIFIED) -> None:
        self._result = result

    def sat_authentication(self) -> SatAuthentication:
        return self._result


def _provider(
    root: Path | None = None,
    *,
    profiles: InMemoryContributorProfileRepository | None = None,
    selected: str | None = None,
    authentication: object = None,
    persistence: PersistenceScope = PersistenceScope.SESSION,
) -> RealAppStateProvider:
    kwargs: dict[str, object] = {}
    if authentication is not None:
        kwargs["authentication"] = authentication
    return RealAppStateProvider(
        profiles=profiles if profiles is not None else InMemoryContributorProfileRepository(),
        clock=_Clock(),
        data_root=root,
        selected=lambda: selected,
        persistence=persistence,
        **kwargs,  # type: ignore[arg-type]
    )


# --- no taxpayer -------------------------------------------------------------


def test_a_fresh_installation_has_no_taxpayer_and_says_why(tmp_path: Path) -> None:
    """Nothing configured is a state, not a reason to draw somebody."""
    state = _provider(tmp_path).app_state()

    assert state.ready is True
    assert state.client is None
    assert state.detail == NO_TAXPAYER
    assert state.credentials.state is CredentialState.NOT_CONFIGURED
    assert state.credentials.authentication is SatAuthentication.NOT_ATTEMPTED


def test_no_data_root_is_a_fact_and_not_a_default(tmp_path: Path) -> None:
    """A launch that was told nothing about an installation announces nobody."""
    state = _provider(None).app_state()

    assert state.client is None
    assert state.credentials.state is CredentialState.NOT_CONFIGURED


def test_a_folder_and_a_client_chosen_after_launch_reach_the_header(tmp_path: Path) -> None:
    """The root is asked on every read: choosing it in `[C]` must not need a restart."""
    (tmp_path / RFC).mkdir()
    chosen: dict[str, object] = {"root": None, "client": ""}
    header = RealAppStateProvider(
        profiles=InMemoryContributorProfileRepository(),
        clock=_Clock(),
        data_root=lambda: chosen["root"],  # type: ignore[arg-type,return-value]
        selected=lambda: str(chosen["client"]),
    )

    assert header.app_state().detail == "no_root_chosen"

    chosen["root"] = tmp_path
    assert header.app_state().detail == "no_taxpayer"

    chosen["client"] = RFC
    state = header.app_state()
    assert state.client is not None and state.client.rfc == RFC
    assert state.detail is None


def test_a_folder_that_is_not_an_rfc_is_not_a_contributor(tmp_path: Path) -> None:
    """The layout says a client folder is named by its RFC (§7); anything else is not one."""
    _installation(tmp_path, rfc="cliente-uno", cer=_certificate())

    state = _provider(tmp_path).app_state()

    assert state.client is None
    assert state.detail == NO_TAXPAYER


def test_several_contributors_are_not_a_guess(tmp_path: Path) -> None:
    """Two folders and no selection is ``ambiguous``, never the first one alphabetically."""
    _installation(tmp_path, rfc=RFC, cer=_certificate())
    _installation(tmp_path, rfc=OTHER_RFC, cer=_certificate(rfc=OTHER_RFC))

    state = _provider(tmp_path).app_state()

    assert state.client is None
    assert state.detail == AMBIGUOUS_TAXPAYER


def test_the_persisted_selection_chooses_among_several(tmp_path: Path) -> None:
    _installation(tmp_path, rfc=RFC, cer=_certificate())
    _installation(tmp_path, rfc=OTHER_RFC, cer=_certificate(rfc=OTHER_RFC))

    state = _provider(tmp_path, selected=OTHER_RFC).app_state()

    assert state.client is not None
    assert state.client.rfc == OTHER_RFC


# --- the taxpayer ------------------------------------------------------------


def test_a_stored_profile_names_the_taxpayer_and_its_rfc(tmp_path: Path) -> None:
    """The name comes from the CSF-derived profile, the RFC from the installation."""
    _installation(tmp_path, cer=_certificate())
    profiles = InMemoryContributorProfileRepository()
    profiles.save(_record())

    state = _provider(tmp_path, profiles=profiles, selected=RFC).app_state()

    assert state.client is not None
    assert state.client.name == "ESCUELA KEMPER URGATE"
    assert state.client.rfc == RFC
    assert state.client.source is ClientSource.PROFILE


def test_without_a_profile_the_rfc_is_known_and_the_name_is_not_invented(tmp_path: Path) -> None:
    """A certificate names an RFC, not a razón social: the header shows what it has."""
    _installation(tmp_path, cer=_certificate())

    state = _provider(tmp_path, selected=RFC).app_state()

    assert state.client is not None
    assert state.client.name == ""
    assert state.client.rfc == RFC
    assert state.client.source is ClientSource.CERTIFICATE


def test_the_identity_is_read_from_the_folder_the_application_would_use(tmp_path: Path) -> None:
    """The header and the download path must agree on who the client is."""
    _installation(tmp_path, cer=_certificate())

    state = _provider(tmp_path, selected=RFC).app_state()

    assert state.client is not None
    assert state.client.rfc == (tmp_path / RFC).name


def test_persistence_is_reported_as_the_store_reports_it(tmp_path: Path) -> None:
    assert _provider(tmp_path).app_state().persistence is PersistenceScope.SESSION
    persisted = _provider(tmp_path, persistence=PersistenceScope.PERSISTED).app_state()

    assert persisted.persistence is PersistenceScope.PERSISTED


# --- the FIEL ----------------------------------------------------------------


def test_an_installation_without_credentials_says_not_configured(tmp_path: Path) -> None:
    _installation(tmp_path, cer=None, key=False)

    state = _provider(tmp_path).app_state()

    assert state.credentials.state is CredentialState.NOT_CONFIGURED
    assert state.credentials.expires_on is None


def test_a_certificate_in_force_is_configured_and_publishes_its_expiry(tmp_path: Path) -> None:
    """In force is the strongest thing a file can say — and it says when it lapses."""
    _installation(tmp_path, cer=_certificate(not_after=NOW + dt.timedelta(days=30)))

    credentials = _provider(tmp_path, selected=RFC).app_state().credentials

    assert credentials.state is CredentialState.CONFIGURED
    assert credentials.expires_on == (NOW + dt.timedelta(days=30)).date().isoformat()


def test_an_expired_certificate_is_expired_not_configured(tmp_path: Path) -> None:
    _installation(tmp_path, cer=_certificate(not_after=NOW - dt.timedelta(days=1)))

    provider = _provider(tmp_path, selected=RFC)

    assert provider.app_state().credentials.state is CredentialState.CERTIFICATE_EXPIRED


def test_a_certificate_that_is_not_yet_in_force_is_its_own_state(tmp_path: Path) -> None:
    _installation(tmp_path, cer=_certificate(not_before=NOW + dt.timedelta(days=1)))

    state = _provider(tmp_path, selected=RFC).app_state().credentials.state

    assert state is CredentialState.CERTIFICATE_NOT_YET_VALID


def test_a_certificate_from_another_taxpayer_is_a_mismatch(tmp_path: Path) -> None:
    """§7's identity check: the folder is named by the RFC the certificate must match."""
    _installation(tmp_path, rfc=RFC, cer=_certificate(rfc=OTHER_RFC))

    provider = _provider(tmp_path, selected=RFC)

    assert provider.app_state().credentials.state is CredentialState.CERTIFICATE_MISMATCH


def test_bytes_that_are_not_a_certificate_are_unavailable_not_missing(tmp_path: Path) -> None:
    """Present but useless is a different fix from absent (§7)."""
    _installation(tmp_path, cer=b"not a DER certificate")

    state = _provider(tmp_path, selected=RFC).app_state().credentials.state

    assert state is CredentialState.CERTIFICATE_UNAVAILABLE


def test_a_key_without_a_certificate_is_not_configured(tmp_path: Path) -> None:
    _installation(tmp_path, cer=None)

    assert _provider(tmp_path).app_state().credentials.state is CredentialState.NOT_CONFIGURED


def test_an_unreadable_certificate_is_an_access_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The filesystem refusing to answer is not the same fact as "there is nothing there"."""
    _installation(tmp_path, cer=_certificate())
    real = Path.read_bytes

    def refuse(self: Path) -> bytes:
        if self.suffix == ".cer":
            raise PermissionError(13, "Permission denied", str(self))
        return real(self)

    provider = _provider(tmp_path, selected=RFC)
    monkeypatch.setattr(Path, "read_bytes", refuse)

    assert provider.app_state().credentials.state is CredentialState.ACCESS_ERROR


def test_a_probe_that_cannot_answer_says_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "We could not look" is neither a check nor a cross (§7)."""
    _installation(tmp_path, cer=_certificate())
    monkeypatch.setattr(
        "sat_descarga_masiva.infrastructure.credentials.fiel_status.resolve_fiel_pair",
        _raise_ambiguous,
    )

    state = _provider(tmp_path, selected=RFC).app_state().credentials.state
    assert state is CredentialState.UNKNOWN


#: A §7 refusal the probe has no state for — "we could not decide" (§7).
def _raise_ambiguous(paths: object) -> tuple[Path, Path]:
    from sat_descarga_masiva.application.setup import SetupError, SetupProblem

    raise SetupError("hay varios pares FIEL en la carpeta", problem=SetupProblem.AMBIGUOUS_IDENTITY)


# --- authentication is not inferred from files -------------------------------


def test_a_valid_certificate_is_not_an_authenticated_session(tmp_path: Path) -> None:
    """The single claim this header must never make: files in place are not a session."""
    _installation(tmp_path, cer=_certificate())

    credentials = _provider(tmp_path, selected=RFC).app_state().credentials

    assert credentials.state is CredentialState.CONFIGURED
    assert credentials.authentication is SatAuthentication.NOT_ATTEMPTED
    assert credentials.readiness is CredentialReadiness.UNKNOWN


def test_a_real_authentication_that_succeeded_is_reported_as_ready(tmp_path: Path) -> None:
    """``READY`` exists, and only the SAT boundary can produce it."""
    _installation(tmp_path, cer=_certificate())

    provider = _provider(tmp_path, selected=RFC, authentication=_Authenticated())
    credentials = provider.app_state().credentials

    assert credentials.authentication is SatAuthentication.VERIFIED
    assert credentials.readiness is CredentialReadiness.READY


def test_a_rejected_authentication_is_never_ready(tmp_path: Path) -> None:
    _installation(tmp_path, cer=_certificate())
    rejected = _Authenticated(SatAuthentication.FAILED)

    credentials = _provider(tmp_path, selected=RFC, authentication=rejected).app_state().credentials

    assert credentials.authentication is SatAuthentication.FAILED
    assert credentials.readiness is not CredentialReadiness.READY


# --- a read that fails -------------------------------------------------------


def test_a_failing_read_is_an_explicit_unavailable_state(tmp_path: Path) -> None:
    """Never the last good state, and never demo data: the header says it does not know."""
    _installation(tmp_path, cer=_certificate())

    class _Broken(InMemoryContributorProfileRepository):
        def latest(self, client_rfc: Rfc) -> ContributorProfileRecord | None:
            raise RuntimeError("the store is gone")

    state = _provider(tmp_path, profiles=_Broken(), selected=RFC).app_state()

    assert state.ready is False
    assert state.detail == STATE_UNAVAILABLE
    assert state.client is None
    assert state.credentials.state is CredentialState.UNKNOWN


def test_the_credential_dto_carries_no_secret(tmp_path: Path) -> None:
    """A surface cannot leak what it was never given (§6): no key, no password, no path."""
    names = " ".join(field.name for field in dataclasses.fields(CredentialSummary))

    for forbidden in ("password", "key", "certificate", "path", "vault"):
        assert forbidden not in names
    state = _provider(_installation(tmp_path, cer=_certificate())).app_state()

    for secret in (PASSWORD, "private_key", ".key", ".cer", "identidad"):
        assert secret not in repr(state)


def test_a_stale_selection_never_falls_back_to_another_taxpayer(tmp_path: Path) -> None:
    """The saved name no longer exists and two folders remain: nobody, not the other one."""
    _installation(tmp_path, rfc=RFC, cer=_certificate())
    _installation(tmp_path, rfc=OTHER_RFC, cer=_certificate(rfc=OTHER_RFC))

    state = _provider(tmp_path, selected="CCC010101CCC").app_state()

    assert state.client is None
    assert state.detail == AMBIGUOUS_TAXPAYER
