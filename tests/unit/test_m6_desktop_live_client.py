"""Batch 1: the live client the window builds is the *downloader's* graph, not a second one.

``build_desktop_client`` exists so a desktop run and a CLI run cannot drift: both are argument
plumbing around ``composition.downloader._wired``, which is the one place that resolves the
FIEL, opens a session, builds the use case, the ingester and the §6 manifest builder.

What is asserted here, in the order the properties matter:

- one call wires one facade over **one** identity read (``Q-D``), and the password comes from
  the injected vault — the desktop's vault is the OS keyring, which a test replaces;
- the manifest carries what the *facade* was told: the installed versions, the engine clock,
  the policy version, and the taxpayer from the query (before: ``"0.1.0"``/``"26.8"`` literals
  and ``downloaded_at`` from a frozen design instant);
- a missing password, a missing pair or an expired certificate is a ``SetupError`` with the
  problem that names it — never a session built on a guess (§7);
- ``certificate_ready`` answers *certificate* readiness from public data only — the pair's
  presence, the certificate's RFC and its validity window; never the password or the key.

No socket is opened: the SAT boundary is the same ``ScriptedSatGateway`` the rest of the
desktop tests use, injected at the seam the CLI offers tests too.
"""

from __future__ import annotations

import inspect
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.composition.downloader import (
    build_desktop_client,
    certificate_ready,
    installed_versions,
)
from sat_descarga_masiva.composition.providers.desktop import ScriptedSatGateway
from sat_descarga_masiva.domain.enums.catalog import (
    Direction,
    DocumentStatus,
    RequestType,
    ServiceType,
)
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.value_objects import DateRange, Rfc
from sat_descarga_masiva.infrastructure.credentials.vault import InMemoryCredentialVault

RFC = "AAA010101AAA"
PASSWORD = "contrasena-de-pruebas"
NOW = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
"""One key for the module: RSA generation is the slow part of this suite."""


def _cer(*, rfc: str = RFC, not_after: datetime | None = None) -> bytes:
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "FIEL DE PRUEBAS"),
            x509.NameAttribute(x509.ObjectIdentifier("2.5.4.45"), f"{rfc} / TEST"),
        ]
    )
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(_KEY.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - timedelta(days=30))
        .not_valid_after(not_after if not_after is not None else NOW + timedelta(days=300))
        .sign(_KEY, hashes.SHA256())
    )
    return certificate.public_bytes(serialization.Encoding.DER)


def _key() -> bytes:
    return _KEY.private_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.BestAvailableEncryption(PASSWORD.encode()),
    )


def _installation(tmp_path: Path, *, rfc: str = RFC, not_after: datetime | None = None) -> Path:
    """One client's folder with a real, matching FIEL pair under it (§7's layout)."""
    identity = tmp_path / rfc / "identidad"
    identity.mkdir(parents=True, exist_ok=True)
    (identity / f"{rfc}.cer").write_bytes(_cer(rfc=rfc, not_after=not_after))
    (identity / f"{rfc}.key").write_bytes(_key())
    return tmp_path


class _Clock:
    """The engine clock a run is stamped with: a fixed instant the test chooses."""

    def __init__(self, now: datetime = NOW) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


class _Progress:
    """A ``ProgressReporter`` that records nothing: the run's facts are what matter here."""

    def waiting(self, activity: object) -> None:
        return None

    def units_completed(self, progress: object) -> None:
        return None


def _query() -> DownloadQuery:
    return DownloadQuery(
        service=ServiceType.CFDI,
        direction=Direction.EMITIDOS,
        request_type=RequestType.CFDI,
        date_range=DateRange(datetime(2025, 3, 1), datetime(2025, 3, 31, 23, 59, 59)),
        rfc_solicitante=Rfc(RFC),
        document_status=DocumentStatus.VIGENTE,
    )


def _vault(password: str | None = PASSWORD) -> InMemoryCredentialVault:
    store = InMemoryCredentialVault()
    if password is not None:
        store.save(Rfc(RFC), password)
    return store


def _client(tmp_path: Path, **kwargs: object):  # type: ignore[no-untyped-def]
    gateway = kwargs.pop("gateway", None) or ScriptedSatGateway(
        (RequestState.COMPLETED, "5000", ("P1",))
    )
    return build_desktop_client(
        data_root=_installation(tmp_path),
        taxpayer=RFC,
        environment="pruebas",  # never production from a test, even with a gateway injected
        clock=_Clock(),
        progress=_Progress(),  # type: ignore[arg-type]
        application_version="1.2.3",
        vault=kwargs.pop("vault", None) or _vault(),  # type: ignore[arg-type]
        gateway=gateway,  # type: ignore[arg-type]
        **kwargs,  # type: ignore[arg-type]
    )


# --- the graph is the downloader's own --------------------------------------


def test_the_run_stores_the_package_and_stamps_the_installed_versions(tmp_path: Path) -> None:
    """§6: the manifest states the versions the build has, and the instant the run happened."""
    run = _client(tmp_path).download_and_ingest_run(_query())

    assert len(run.artifacts) == 1
    manifest = run.artifacts[0]
    assert manifest.satcfdi_version != "26.8", "an installed version, not a literal"
    assert manifest.application_version == "1.2.3"
    assert manifest.downloaded_at == NOW, "the engine clock, not a design instant"
    assert manifest.client_rfc.value == RFC
    assert manifest.direction is Direction.EMITIDOS
    assert manifest.query.direction is Direction.EMITIDOS
    assert manifest.policy_version == 1

    raw = tmp_path / RFC / "source" / "raw"
    sidecar = next(raw.glob("*.manifest.json"))
    payload = json.loads(sidecar.read_text(encoding="utf-8"))
    assert payload["satcfdi_version"] == manifest.satcfdi_version
    assert payload["application_version"] == "1.2.3"
    assert payload["direction"] == "emitidos"
    assert payload["client_rfc"] == RFC


def test_the_package_is_extracted_under_the_clients_own_source(tmp_path: Path) -> None:
    """§6: the window's evidence lands exactly where the CLI's does."""
    run = _client(tmp_path).download_and_ingest_run(_query())

    assert run.extracted, "the ingester answered what it extracted"
    assert list((tmp_path / RFC / "source" / "extracted").rglob("*.xml"))


# --- readiness is named, never guessed -------------------------------------


def test_a_missing_password_is_a_named_refusal(tmp_path: Path) -> None:
    with pytest.raises(SetupError) as caught:
        _client(tmp_path, vault=_vault(password=None))

    assert caught.value.problem is SetupProblem.MISSING_PASSWORD
    assert not list((tmp_path / RFC / "source").rglob("*"))


def _refused(tmp_path: Path, *, root: Path) -> SetupError:
    gateway = ScriptedSatGateway((RequestState.COMPLETED, "5000", ("P1",)))
    with pytest.raises(SetupError) as caught:
        build_desktop_client(
            data_root=root,
            taxpayer=RFC,
            environment="pruebas",
            clock=_Clock(),
            progress=_Progress(),  # type: ignore[arg-type]
            application_version="1.2.3",
            vault=_vault(),
            gateway=gateway,  # type: ignore[arg-type]
        )
    assert gateway.authentications == 0, "no session was built, so no request can follow"
    return caught.value


def test_an_expired_certificate_is_refused_before_the_session(tmp_path: Path) -> None:
    root = _installation(tmp_path, not_after=NOW - timedelta(days=1))

    error = _refused(tmp_path, root=root)

    assert error.problem is SetupProblem.CERTIFICATE_EXPIRED


def test_an_unknown_environment_is_a_caller_defect(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown SAT environment"):
        build_desktop_client(
            data_root=_installation(tmp_path),
            taxpayer=RFC,
            environment="produccion-real",
            clock=_Clock(),
            progress=_Progress(),  # type: ignore[arg-type]
            application_version="1.2.3",
            vault=_vault(),
            gateway=ScriptedSatGateway((RequestState.COMPLETED, "5000", ())),  # type: ignore[arg-type]
        )


# --- the readiness probe reads public data only -----------------------------


def test_readiness_is_true_for_a_valid_pair(tmp_path: Path) -> None:
    assert certificate_ready(data_root=_installation(tmp_path), taxpayer=RFC, clock=_Clock())


def test_readiness_is_false_without_a_pair(tmp_path: Path) -> None:
    (tmp_path / RFC / "identidad").mkdir(parents=True)

    assert not certificate_ready(data_root=tmp_path, taxpayer=RFC, clock=_Clock())


def test_readiness_is_false_for_an_expired_certificate(tmp_path: Path) -> None:
    root = _installation(tmp_path, not_after=NOW - timedelta(days=1))

    assert not certificate_ready(data_root=root, taxpayer=RFC, clock=_Clock())


def test_readiness_is_false_when_the_pair_is_half_present(tmp_path: Path) -> None:
    """A certificate without its key is not *certificate* readiness either: no pair, no run."""
    root = _installation(tmp_path)
    (root / RFC / "identidad" / f"{RFC}.key").unlink()

    assert not certificate_ready(data_root=root, taxpayer=RFC, clock=_Clock())


def test_readiness_never_asks_for_a_password() -> None:
    """The probe's *signature* is the promise: no vault, no private key, no password (§7)."""
    assert set(inspect.signature(certificate_ready).parameters) == {
        "data_root",
        "taxpayer",
        "clock",
    }


def test_the_installed_versions_are_read_not_guessed() -> None:
    """A manifest must be able to state what this build actually carries (§6)."""
    versions = installed_versions(application_version="1.2.3")

    assert versions.application_version == "1.2.3"
    assert versions.satcfdi_version and versions.satcfdi_version != "26.8"


# --- the production boundary is really the live one -------------------------


def test_a_live_client_opens_one_session_in_the_named_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """DIV-01/03/04/05: production means a real session, the real wait and the real clock.

    ``open_sat_session`` is the seam: with no gateway injected, composition *must* go through
    it, in the environment the launcher chose, with the engine clock — and the executor it
    builds must wait with ``ThreadSleeper`` rather than the scripted no-op.
    """
    from satcfdi.pacs.sat import Environment  # type: ignore[import-untyped]

    from sat_descarga_masiva.composition import downloader as composition
    from sat_descarga_masiva.infrastructure.runtime import ThreadSleeper

    opened: list[dict[str, object]] = []
    gateway = ScriptedSatGateway((RequestState.COMPLETED, "5000", ()))

    def fake_session(*, material: object, environment: object, clock: object) -> object:
        opened.append({"environment": environment, "clock": clock, "material": material})
        return type(
            "Session",
            (),
            {"identity": material.identity, "gateway": gateway},  # type: ignore[attr-defined]
        )()

    monkeypatch.setattr(composition, "open_sat_session", fake_session)
    clock = _Clock()

    client = build_desktop_client(
        data_root=_installation(tmp_path),
        taxpayer=RFC,
        environment="produccion",
        clock=clock,
        progress=_Progress(),  # type: ignore[arg-type]
        application_version="1.2.3",
        vault=_vault(),
    )

    assert opened and opened[0]["environment"] is Environment.PRODUCTION
    assert opened[0]["clock"] is clock, "the engine clock is the one composition supplied"
    assert client._clock is clock  # noqa: SLF001 - the instant a manifest is stamped with
    executor = client._executor  # noqa: SLF001 - the wiring under test
    assert isinstance(executor._sleeper, ThreadSleeper)  # noqa: SLF001
    assert executor._clock is clock  # noqa: SLF001


def test_both_environment_words_are_real_choices() -> None:
    """``--ambiente pruebas`` must be a real choice, not a word the wiring rejects."""
    from satcfdi.pacs.sat import Environment  # type: ignore[import-untyped]

    from sat_descarga_masiva.composition import downloader as composition

    assert composition.ENVIRONMENTS["produccion"] is Environment.PRODUCTION
    assert composition.ENVIRONMENTS["pruebas"] is Environment.TEST
    assert set(composition.ENVIRONMENTS) == {"produccion", "pruebas"}
