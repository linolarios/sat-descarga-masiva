"""CLI-4C: a client is download-ready only when its FIEL actually opens (§7, §7a, §2 #6).

§7 makes *download-ready* a conjunction — ``.cer`` + ``.key`` + a password the vault
holds **and** the certificate RFC matching the folder RFC. Each failure has a
different fix (copy a file, ask the accountant, wait, request a new e.firma), so
each is a distinct :class:`SetupProblem` rather than one opaque "credentials
failed": a person reading the panel has to know *what to do next*.

Two rules shape this suite:

- the **certificate** is the authority for the RFC and the validity window, never
  the filename. A ``AAA010101AAA.cer`` carrying another taxpayer's subject is a
  mismatch, not a rename;
- validity is decided by the **injected** clock, so a test can put "now" inside or
  outside the window without waiting for a real certificate to expire.

The RFC/expiry checks run *before* the vault is touched, and that is asserted, not
merely intended: nobody should be asked for a password to fix a certificate that
belongs to someone else or has already expired.
"""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

import sat_descarga_masiva
from sat_descarga_masiva.application.ports import services
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.credentials.client_fiel import ClientFielResolver
from sat_descarga_masiva.infrastructure.credentials.fiel import (
    CryptographyFielLoader,
    read_certificate,
)

_SRC_ROOT = Path(sat_descarga_masiva.__file__ or "").parent
_CREDENTIALS = "infrastructure/credentials"

RFC = "AAA010101AAA"
OTHER_RFC = "BBB020202BBB"
PASSWORD = "contrasena-de-pruebas"
SECRET = "secreto-centinela"

NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
"""The fixed instant every test reasons from, so nothing depends on today's date."""

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
"""One key for the whole module: RSA generation is the slow part of this suite."""


def _cer(
    *,
    rfc: str | None = RFC,
    not_before: datetime | None = None,
    not_after: datetime | None = None,
) -> bytes:
    """A DER certificate whose RFC attribute and validity window the test chooses."""
    attributes = [x509.NameAttribute(NameOID.COMMON_NAME, "FIEL DE PRUEBAS")]
    if rfc is not None:
        attributes.append(x509.NameAttribute(x509.ObjectIdentifier("2.5.4.45"), f"{rfc} / TEST"))
    name = x509.Name(attributes)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(_KEY.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before if not_before is not None else NOW - timedelta(days=30))
        .not_valid_after(not_after if not_after is not None else NOW + timedelta(days=300))
        .sign(_KEY, hashes.SHA256())
    )
    return certificate.public_bytes(serialization.Encoding.DER)


def _key(password: str = PASSWORD) -> bytes:
    """The matching private key, encrypted with ``password``."""
    return _KEY.private_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.BestAvailableEncryption(password.encode()),
    )


class _Vault:
    """The password store, with no keyring behind it — and a tripwire when it must not be used."""

    def __init__(self, password: str | None = PASSWORD, *, forbidden: bool = False) -> None:
        self.password = password
        self.asked: list[str] = []
        self.forbidden = forbidden
        self.error: SetupError | None = None

    def get(self, client_rfc: Rfc) -> str | None:
        if self.forbidden:
            raise AssertionError("the vault must not be reached on this path")
        self.asked.append(client_rfc.value)
        if self.error is not None:
            raise self.error
        return self.password

    def save(self, client_rfc: Rfc, password: str) -> None:
        raise AssertionError("resolving an identity never writes a password")


class _Clock:
    """The injected source of "now"; a certificate's window is compared against it."""

    def __init__(self, now: datetime = NOW) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


def _resolver(
    data_root: Path,
    *,
    client: str = RFC,
    cer: bytes | None = None,
    key: bytes | None = None,
    vault: _Vault | None = None,
    clock: _Clock | None = None,
) -> ClientFielResolver:
    """A client folder holding one complete FIEL pair, under a chosen data root."""
    identity = data_root / client / "identidad"
    identity.mkdir(parents=True, exist_ok=True)
    (identity / f"{client}.cer").write_bytes(cer if cer is not None else _cer())
    (identity / f"{client}.key").write_bytes(key if key is not None else _key())
    return ClientFielResolver(
        data_root=data_root,
        vault=vault if vault is not None else _Vault(),
        loader=CryptographyFielLoader(),
        clock=clock if clock is not None else _Clock(),
    )


# --- the round trip ----------------------------------------------------------


def test_a_download_ready_client_resolves_to_a_signing_identity(tmp_path: Path) -> None:
    identity = _resolver(tmp_path).resolve(RFC)

    assert identity.rfc == RFC
    assert isinstance(identity.sign(b"datos"), bytes)
    assert identity.cer_base64


def test_the_password_is_read_from_the_vault_under_the_folder_rfc(tmp_path: Path) -> None:
    vault = _Vault()

    _resolver(tmp_path, vault=vault).resolve(RFC)

    assert vault.asked == [RFC]  # asked once, keyed by the folder's RFC, never by a filename


# --- the certificate is the authority for the RFC ----------------------------


def test_a_certificate_for_another_taxpayer_is_a_mismatch(tmp_path: Path) -> None:
    vault = _Vault()

    with pytest.raises(SetupError) as caught:
        _resolver(tmp_path, cer=_cer(rfc=OTHER_RFC), vault=vault).resolve(RFC)

    assert caught.value.problem is SetupProblem.RFC_MISMATCH
    assert RFC in caught.value.detail
    assert OTHER_RFC in caught.value.detail
    assert vault.asked == []  # no password is requested for someone else's certificate


def test_a_folder_that_is_not_an_rfc_cannot_be_matched(tmp_path: Path) -> None:
    vault = _Vault()

    with pytest.raises(SetupError) as caught:
        _resolver(tmp_path, client="acme", vault=vault).resolve("acme")

    assert caught.value.problem is SetupProblem.RFC_MISMATCH
    assert "acme" in caught.value.detail
    assert vault.asked == []


def test_a_certificate_without_an_rfc_is_never_guessed(tmp_path: Path) -> None:
    resolver = _resolver(tmp_path, cer=_cer(rfc=None), vault=_Vault(forbidden=True))

    with pytest.raises(SetupError) as caught:
        resolver.resolve(RFC)

    assert caught.value.problem is SetupProblem.RFC_MISMATCH


# --- the validity window -----------------------------------------------------


def test_read_certificate_reports_the_rfc_and_an_aware_window() -> None:
    facts = read_certificate(_cer())

    assert facts.rfc == Rfc(RFC)
    assert facts.not_valid_before == NOW - timedelta(days=30)
    assert facts.not_valid_after == NOW + timedelta(days=300)
    assert facts.not_valid_before.tzinfo is UTC
    assert facts.not_valid_after.tzinfo is UTC


def test_an_expired_certificate_never_reaches_the_vault(tmp_path: Path) -> None:
    resolver = _resolver(
        tmp_path,
        cer=_cer(not_before=NOW - timedelta(days=400), not_after=NOW - timedelta(days=1)),
        vault=_Vault(forbidden=True),
    )

    with pytest.raises(SetupError) as caught:
        resolver.resolve(RFC)

    assert caught.value.problem is SetupProblem.CERTIFICATE_EXPIRED
    assert RFC in caught.value.detail


def test_a_certificate_that_is_not_in_force_yet_never_reaches_the_vault(tmp_path: Path) -> None:
    resolver = _resolver(
        tmp_path,
        cer=_cer(not_before=NOW + timedelta(days=1), not_after=NOW + timedelta(days=400)),
        vault=_Vault(forbidden=True),
    )

    with pytest.raises(SetupError) as caught:
        resolver.resolve(RFC)

    assert caught.value.problem is SetupProblem.CERTIFICATE_NOT_YET_VALID


def test_the_certificate_is_still_valid_at_its_last_instant(tmp_path: Path) -> None:
    # RFC 5280 treats both bounds as inclusive; a certificate that expires "today"
    # must not be refused for the whole of today.
    cer = _cer(not_before=NOW - timedelta(days=10), not_after=NOW)

    assert _resolver(tmp_path, cer=cer, clock=_Clock(NOW)).resolve(RFC).rfc == RFC


def test_the_injected_clock_decides_validity(tmp_path: Path) -> None:
    # One certificate, two runs: only the clock differs between them.
    cer = _cer(not_before=NOW, not_after=NOW + timedelta(days=10))

    with pytest.raises(SetupError) as caught:
        _resolver(tmp_path, cer=cer, clock=_Clock(NOW + timedelta(days=11))).resolve(RFC)
    assert caught.value.problem is SetupProblem.CERTIFICATE_EXPIRED

    inside = tmp_path / "inside"
    inside.mkdir()
    assert _resolver(inside, cer=cer, clock=_Clock(NOW + timedelta(days=1))).resolve(RFC).rfc == RFC


# --- the password ------------------------------------------------------------


def test_an_absent_password_is_reported_as_missing(tmp_path: Path) -> None:
    with pytest.raises(SetupError) as caught:
        _resolver(tmp_path, vault=_Vault(password=None)).resolve(RFC)

    assert caught.value.problem is SetupProblem.MISSING_PASSWORD
    assert RFC in caught.value.detail


def test_a_wrong_password_keeps_the_cause_of_the_failure(tmp_path: Path) -> None:
    with pytest.raises(SetupError) as caught:
        _resolver(tmp_path, vault=_Vault(password="otra-contrasena")).resolve(RFC)

    assert caught.value.problem is SetupProblem.INVALID_PASSWORD
    assert caught.value.__cause__ is not None


def test_an_unavailable_vault_travels_unchanged(tmp_path: Path) -> None:
    # 4B already decided that an unreachable keyring is not "no password"; this
    # adapter must not translate it into something else on the way through.
    unavailable = SetupError(
        "no se pudo leer la contraseña del llavero del sistema",
        problem=SetupProblem.VAULT_UNAVAILABLE,
        detail="llavero: sat-descarga-masiva",
    )
    vault = _Vault()
    vault.error = unavailable

    with pytest.raises(SetupError) as caught:
        _resolver(tmp_path, vault=vault).resolve(RFC)

    assert caught.value is unavailable
    assert caught.value.problem is SetupProblem.VAULT_UNAVAILABLE


def test_the_password_never_reaches_a_message_a_repr_or_a_detail(tmp_path: Path) -> None:
    with pytest.raises(SetupError) as caught:
        _resolver(tmp_path, vault=_Vault(password=SECRET)).resolve(RFC)

    error = caught.value
    assert SECRET not in str(error)
    assert SECRET not in repr(error)
    assert SECRET not in error.detail


# --- files that are there but useless ---------------------------------------


def test_a_certificate_that_is_not_der_is_unreadable(tmp_path: Path) -> None:
    # Present and non-empty, but not a certificate: the fix is "copy the right
    # file", not "save a password".
    resolver = _resolver(tmp_path, cer=_cer().hex().encode("ascii"), vault=_Vault(forbidden=True))

    with pytest.raises(SetupError) as caught:
        resolver.resolve(RFC)

    assert caught.value.problem is SetupProblem.CERTIFICATE_UNREADABLE


def test_a_key_that_will_not_open_is_not_reported_as_a_missing_file(tmp_path: Path) -> None:
    # A wrong password and a corrupt key raise the same thing out of `cryptography`
    # and cannot be told apart; both mean "this key did not open", never "there is
    # no key file".
    with pytest.raises(SetupError) as caught:
        _resolver(tmp_path, key=b"no-es-una-llave").resolve(RFC)

    assert caught.value.problem is SetupProblem.INVALID_PASSWORD
    assert caught.value.problem is not SetupProblem.MISSING_PRIVATE_KEY


# --- the resolved material (infrastructure-only) -----------------------------


def test_resolve_material_returns_the_bytes_it_validated(tmp_path: Path) -> None:
    cer, key = _cer(), _key()

    material = _resolver(tmp_path, cer=cer, key=key).resolve_material(RFC)

    assert material.identity.rfc == RFC
    assert material.certificate == cer
    assert material.private_key == key
    assert material.password == PASSWORD
    assert material.identity.sign(b"datos")  # the same identity `resolve` hands out


def test_resolve_material_reads_the_vault_once(tmp_path: Path) -> None:
    # The whole point of the seam: a session needs the raw material *and* the
    # identity, and must not ask the user's keyring twice to get both.
    vault = _Vault()

    _resolver(tmp_path, vault=vault).resolve_material(RFC)

    assert vault.asked == [RFC]


def test_resolve_is_the_material_path_without_the_material(tmp_path: Path) -> None:
    vault = _Vault()

    identity = _resolver(tmp_path, vault=vault).resolve(RFC)

    assert identity.rfc == RFC
    assert vault.asked == [RFC]  # one resolution, one read


def test_the_material_repr_reveals_no_secret(tmp_path: Path) -> None:
    # `repr=False` gives the object its default repr, so a stray log line or an
    # assertion that prints the object cannot surface the password or the key.
    material = _resolver(
        tmp_path, key=_key(SECRET), vault=_Vault(password=SECRET)
    ).resolve_material(RFC)

    text = repr(material)

    assert SECRET not in text
    assert material.certificate.hex()[:32] not in text
    assert material.private_key.hex()[:32] not in text
    assert "object at" in text  # the dataclass default, not a field printer


def test_the_application_contract_does_not_expose_the_material() -> None:
    # `resolve_material` is an infrastructure seam: the port the application sees
    # still returns exactly one opaque identity.
    assert not hasattr(services.ClientFielResolver, "resolve_material")
    assert hasattr(services.ClientFielResolver, "resolve")


# --- boundaries --------------------------------------------------------------


def test_the_resolver_depends_on_the_port_it_implements() -> None:
    source = (_SRC_ROOT / "infrastructure/credentials/client_fiel.py").read_text(encoding="utf-8")
    imported = _imported_modules(source)

    assert "sat_descarga_masiva.application.ports.services" in imported
    assert "sat_descarga_masiva.application.setup" in imported
    # The layout it walks is the one §7 defines, and it is not re-implemented here.
    assert "sat_descarga_masiva.infrastructure.client_layout" in imported


def test_nothing_under_credentials_reads_the_wall_clock() -> None:
    """The clock is the only source of "now" — otherwise a test could not place it."""
    offenders: list[str] = []
    for path in sorted((_SRC_ROOT / _CREDENTIALS).glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            owner = node.func.value
            # `datetime.now()` / `date.today()` read the process clock. A call on an
            # injected collaborator (`self._clock.now()`) is the seam, not a breach.
            if (
                isinstance(owner, ast.Name)
                and owner.id in {"datetime", "date"}
                and node.func.attr in {"now", "utcnow", "today"}
            ):
                offenders.append(f"{path.name}:{node.lineno}:{owner.id}.{node.func.attr}")
    assert offenders == []


def _imported_modules(source: str) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
        elif isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
    return modules
