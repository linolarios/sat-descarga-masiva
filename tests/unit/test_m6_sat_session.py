"""CLI-4D: the one place satcfdi is assembled for a run (§5, §7, §12).

The gateway adapter already exists; what did not exist is *who builds it*. Today
only the live acceptance test did, which is why no production path could reach SAT.
The factory takes :class:`ResolvedFiel` — already validated by CLI-4C — and turns it
into one ``SAT``, one ``SatcfdiGateway`` and the same identity, with the same
relationship the live test proved works:

    Signer.load(certificate, key, password) → SAT(signer=…, environment=…)
    → SatcfdiGateway(sat=…, signer=<our identity>, clock=…)

Two properties are load-bearing and pinned here:

- **it never acquires credentials again** — no data root, no vault, no file reads.
  A second lookup would mean a second prompt for a secret the caller already has;
- **the environment is required and explicit** — a silent default would let a run
  spend real quota, or quietly send a real run to the test environment.

Nothing here touches the network: ``SAT(...)`` is constructed, not called.
"""

from __future__ import annotations

import ast
import inspect
from datetime import UTC, datetime
from pathlib import Path

import pytest
from satcfdi.pacs.sat import Environment

import sat_descarga_masiva
from sat_descarga_masiva.infrastructure.credentials.client_fiel import ResolvedFiel
from sat_descarga_masiva.infrastructure.sat import session as session_module
from sat_descarga_masiva.infrastructure.sat.gateways.satcfdi_gateway import SatcfdiGateway
from sat_descarga_masiva.infrastructure.sat.session import SatSession, open_sat_session

_SRC_ROOT = Path(sat_descarga_masiva.__file__ or "").parent

CER = b"certificado-der"
KEY = b"llave-der"
FAKE_PASSWORD = "contrasena-de-pruebas"


class _Identity:
    """Stand-in for the opaque SigningIdentity; the gateway only reads its RFC."""

    @property
    def rfc(self) -> str:
        return "AAA010101AAA"

    @property
    def cer_base64(self) -> str:
        return "Y2VydA=="

    def sign(self, data: bytes) -> bytes:
        return b"firma"


class _Clock:
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)


class _SignerFactory:
    """Records what the factory handed to satcfdi, without decrypting anything."""

    def __init__(self) -> None:
        self.calls: list[tuple[bytes, bytes, str]] = []
        self.marker = object()

    def load(self, certificate: bytes, key: bytes, password: str, check: bool = True) -> object:
        self.calls.append((certificate, key, password))
        return self.marker


class _SatFactory:
    """Records the signer and environment SAT was constructed with."""

    def __init__(self) -> None:
        self.calls: list[tuple[object, object]] = []

    def __call__(self, *, signer: object, environment: object) -> object:
        self.calls.append((signer, environment))
        return object()


def _material() -> ResolvedFiel:
    return ResolvedFiel(
        identity=_Identity(), certificate=CER, private_key=KEY, password=FAKE_PASSWORD
    )


@pytest.fixture()
def seams(monkeypatch: pytest.MonkeyPatch) -> tuple[_SignerFactory, _SatFactory]:
    signers, sats = _SignerFactory(), _SatFactory()
    monkeypatch.setattr(session_module, "Signer", signers)
    monkeypatch.setattr(session_module, "SAT", sats)
    return signers, sats


def _open(environment: Environment = Environment.TEST) -> SatSession:
    return open_sat_session(material=_material(), environment=environment, clock=_Clock())


# --- the session -------------------------------------------------------------


def test_the_session_keeps_the_validated_identity(seams: tuple[object, object]) -> None:
    material = _material()

    session = open_sat_session(material=material, environment=Environment.TEST, clock=_Clock())

    assert session.identity is material.identity


def test_the_session_carries_one_gateway_over_one_sat(
    seams: tuple[_SignerFactory, _SatFactory],
) -> None:
    signers, sats = seams

    session = _open()

    assert isinstance(session.gateway, SatcfdiGateway)
    assert len(sats.calls) == 1  # one SAT object, one gateway
    assert sats.calls[0][0] is signers.marker  # built over the signer we asked for


def test_the_gateway_speaks_the_four_operations_the_use_case_needs(
    seams: tuple[object, object],
) -> None:
    gateway = _open().gateway

    for operation in ("authenticate", "request", "verify", "download"):
        assert callable(getattr(gateway, operation)), operation


# --- the signer --------------------------------------------------------------


def test_the_signer_is_built_from_the_material_it_was_given(
    seams: tuple[_SignerFactory, _SatFactory],
) -> None:
    signers, _ = seams

    _open()

    assert len(signers.calls) == 1  # two representations, one decryption
    certificate, key, password = signers.calls[0]
    assert certificate == CER
    assert key == KEY
    # Identity, not equality: the value is a stand-in, so a failure cannot print
    # anything resembling a secret from a real run.
    assert password is FAKE_PASSWORD


def test_the_factory_never_acquires_credentials_again(seams: tuple[object, object]) -> None:
    parameters = inspect.signature(open_sat_session).parameters

    # No data root, no vault, no loader: acquisition belongs to CLI-4C, and a second
    # one would ask the user's keyring twice for a single run.
    assert list(parameters) == ["material", "environment", "clock"]
    assert all(parameter.kind is parameter.KEYWORD_ONLY for parameter in parameters.values())


# --- the environment ---------------------------------------------------------


@pytest.mark.parametrize("environment", [Environment.TEST, Environment.PRODUCTION])
def test_the_environment_reaches_sat_construction(
    environment: Environment, seams: tuple[_SignerFactory, _SatFactory]
) -> None:
    _, sats = seams

    _open(environment)

    assert sats.calls[0][1] is environment


def test_the_environment_has_no_default(seams: tuple[object, object]) -> None:
    # A default here would decide, invisibly, whether a run spends real quota.
    with pytest.raises(TypeError):
        open_sat_session(material=_material(), clock=_Clock())  # type: ignore[call-arg]


# --- boundaries --------------------------------------------------------------


def test_satcfdi_is_imported_only_under_infrastructure() -> None:
    """The adapter belongs to `infrastructure`, and to the one root that maps environments.

    `composition/downloader.py` is the standalone downloader's wiring seam: it is the only
    module that turns argv's environment word into a `satcfdi` `Environment`, exactly as
    `infrastructure/sat/session.py` is the only module that builds a `SAT`. Neither the
    engine nor `cli/` may name the library.
    """
    allowed = ("infrastructure/", "composition/downloader.py")
    offenders: list[str] = []
    for path in sorted(_SRC_ROOT.rglob("*.py")):
        relative = path.relative_to(_SRC_ROOT).as_posix()
        roots: list[str] = []
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            if isinstance(node, ast.Import):
                roots.extend(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots.append(node.module.split(".")[0])
        if "satcfdi" in roots and not relative.startswith(allowed):
            offenders.append(relative)
    assert offenders == []


def test_this_test_names_the_importer_it_guards() -> None:
    # Non-vacuity: the guard above would pass trivially if satcfdi had moved out.
    source = (_SRC_ROOT / "infrastructure/sat/session.py").read_text(encoding="utf-8")
    assert "satcfdi" in source
