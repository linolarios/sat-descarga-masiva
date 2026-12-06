"""A generated self-signed FIEL pair for tests — never a real one (§2 #6).

Every test that needs a credential needs the same three bytes: a DER certificate whose
subject declares an RFC, a DER private key encrypted with a password, and a second key
that does **not** belong to that certificate (the mismatch case). Generating them per
test would spend half a second of RSA on each, so the keys are made once per module and
the `write_*` helpers write fresh copies wherever a test wants them.

The certificate is built the way a SAT FIEL declares its taxpayer: the RFC lives in the
subject's ``2.5.4.45`` attribute (``x500UniqueIdentifier``), **not** in the filename —
§7's check is only meaningful if the two are read from different places.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

__all__ = [
    "PASSWORD",
    "TODAY",
    "certificate_bytes",
    "foreign_key_bytes",
    "key_bytes",
    "write_pair",
]

PASSWORD = "contrasena-de-pruebas-fiEL-2026"

TODAY = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)
"""The instant the tests' clock reports: a fixed day, so validity windows are exact."""

_OWNER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
"""Two keys for the module: RSA generation is the slow part of a suite, and the second one
is what makes "this key is not this certificate's" a real assertion instead of a mock."""


def certificate_bytes(
    *,
    rfc: str,
    not_before: datetime | None = None,
    not_after: datetime | None = None,
) -> bytes:
    """A DER certificate for ``rfc``, valid around ``TODAY`` unless the test says otherwise."""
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
        .public_key(_OWNER_KEY.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before if not_before is not None else TODAY - timedelta(days=30))
        .not_valid_after(not_after if not_after is not None else TODAY + timedelta(days=300))
        .sign(_OWNER_KEY, hashes.SHA256())
    )
    return certificate.public_bytes(serialization.Encoding.DER)


def key_bytes(password: str = PASSWORD) -> bytes:
    """The certificate's own private key, DER-encoded and encrypted with ``password``."""
    return _OWNER_KEY.private_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.BestAvailableEncryption(password.encode()),
    )


def foreign_key_bytes(password: str = PASSWORD) -> bytes:
    """A key that opens with the same password but belongs to a **different** certificate."""
    return _OTHER_KEY.private_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.BestAvailableEncryption(password.encode()),
    )


def write_pair(
    folder: Path,
    *,
    rfc: str,
    password: str = PASSWORD,
    stem: str | None = None,
    not_before: datetime | None = None,
    not_after: datetime | None = None,
    certificate: bytes | None = None,
    private_key: bytes | None = None,
) -> tuple[Path, Path]:
    """Write a ``.cer``/``.key`` pair into ``folder`` and return both paths.

    ``stem`` names the files; it defaults to the RFC, which is the normalized name an
    installation produces. A test that wants the *un-normalized* case (a pair named something
    else, which ``resolve_fiel_pair`` still finds) passes its own.
    """
    folder.mkdir(parents=True, exist_ok=True)
    name = stem or rfc
    cer_path = folder / f"{name}.cer"
    key_path = folder / f"{name}.key"
    cer_path.write_bytes(
        certificate
        if certificate is not None
        else certificate_bytes(rfc=rfc, not_before=not_before, not_after=not_after)
    )
    key_path.write_bytes(private_key if private_key is not None else key_bytes(password=password))
    return cer_path, key_path
