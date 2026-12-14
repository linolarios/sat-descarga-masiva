"""P0: ``read_certificate`` must work on every supported ``cryptography`` version.

The shipped build resolved an older wheel whose ``x509.Certificate`` exposes the validity
window as **naive** ``not_valid_before``/``not_valid_after``. The adapter only read the
``*_utc`` properties (added in cryptography 42), so every certificate raised
``AttributeError`` — Configuration readiness, ``[V]``, and Download's credential resolution
all failed on a perfectly readable ``.cer``.

These tests pin both APIs: the modern one (present locally) and the legacy one, simulated,
because a test that only ran on the modern wheel would have missed the defect.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import NameOID

from sat_descarga_masiva.infrastructure.credentials.fiel import (
    _validity_window,
    read_certificate,
)

START = datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)
END = datetime(2027, 1, 2, 3, 4, 5, tzinfo=UTC)


def _der_certificate() -> bytes:
    """A real, self-signed DER certificate whose RFC and window this test controls."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name(
        [
            # SAT's RFC lives in 2.5.4.45 (x500UniqueIdentifier), not in 2.5.4.5.
            x509.NameAttribute(NameOID.X500_UNIQUE_IDENTIFIER, "AAA010101AAA"),
            x509.NameAttribute(NameOID.COMMON_NAME, "PRUEBA"),
        ]
    )
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(START)
        .not_valid_after(END)
        .sign(key, hashes.SHA256())
    )
    return certificate.public_bytes(Encoding.DER)


class _Legacy:
    """What cryptography < 42 hands back: the same instants, as naive UTC datetimes."""

    not_valid_before = START.replace(tzinfo=None)
    not_valid_after = END.replace(tzinfo=None)


def test_the_modern_api_is_used_when_it_exists() -> None:
    facts = read_certificate(_der_certificate())

    assert facts.rfc.value == "AAA010101AAA"
    assert facts.not_valid_before == START
    assert facts.not_valid_after == END
    assert facts.not_valid_before.utcoffset() == timedelta(0)


def test_the_legacy_api_is_normalized_to_utc_instead_of_raising() -> None:
    """The shipped defect: ``AttributeError`` on a certificate that parses fine."""
    not_before, not_after = _validity_window(_Legacy())  # type: ignore[arg-type]

    assert not_before == START
    assert not_after == END
    assert not_before.tzinfo is not None
    assert not_after.utcoffset() == timedelta(0)


def test_an_aware_legacy_value_is_converted_not_relabelled() -> None:
    """A non-UTC offset must be *converted*, so the instant survives the fallback."""

    class _Offset:  # noqa: D401 - a stand-in, not a public type
        not_valid_before = START.astimezone(timezone(timedelta(hours=-6)))
        not_valid_after = END.astimezone(timezone(timedelta(hours=-6)))

    not_before, not_after = _validity_window(_Offset())  # type: ignore[arg-type]

    assert not_before == START and not_after == END
    assert not_before.utcoffset() == timedelta(0)


def test_the_window_is_not_widened() -> None:
    """The fallback normalizes; it must not relax an expired certificate."""
    expired = _Legacy()
    expired.not_valid_after = datetime(2024, 1, 1)  # type: ignore[misc]

    _, not_after = _validity_window(expired)  # type: ignore[arg-type]

    assert not_after == datetime(2024, 1, 1, tzinfo=UTC)
