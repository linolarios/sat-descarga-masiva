"""Self-signed certificates with a *chosen* validity window, for the header's tests.

``tests/conftest.py`` provisions one session-wide FIEL de pruebas, which is what a
signing test needs. The application-state tests need the opposite: a certificate whose
window they pick, so "expired" and "not yet in force" are decided by the test's clock
and not by the day the suite runs. Nothing here is a real e.firma, and nothing is
written outside the caller's ``tmp_path``.
"""

from __future__ import annotations

import datetime as dt

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

__all__ = ["certificate", "private_key_bytes"]

#: The instant every fixture here is measured against (the design instant, in UTC).
NOW = dt.datetime(2026, 11, 28, 10, 24, tzinfo=dt.UTC)

#: A password no test needs to open: the header never asks the vault for one.
PASSWORD = "test-password"


def certificate(
    *,
    rfc: str = "AAA010101AAA",
    not_before: dt.datetime | None = None,
    not_after: dt.datetime | None = None,
) -> bytes:
    """A DER certificate for ``rfc``, in force around ``NOW`` unless told otherwise."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "FIEL DE PRUEBAS"),
            x509.NameAttribute(x509.ObjectIdentifier("2.5.4.45"), f"{rfc} / TEST"),
        ]
    )
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before or (NOW - dt.timedelta(days=1)))
        .not_valid_after(not_after or (NOW + dt.timedelta(days=365)))
    )
    return builder.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.DER)


def private_key_bytes() -> bytes:
    """An encrypted private key: on disk so the layout is complete, never opened by us."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.BestAvailableEncryption(PASSWORD.encode()),
    )
