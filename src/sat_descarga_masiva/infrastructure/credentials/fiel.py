"""FIEL loading (infrastructure). FielIdentity is repr-safe and keeps the key internal."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import UTC, datetime

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey, RSAPublicKey
from cryptography.hazmat.primitives.serialization import load_der_private_key

from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.domain.model.value_objects import Rfc

_OID_RFC = x509.ObjectIdentifier("2.5.4.45")


@dataclass(frozen=True)
class CertificateFacts:
    """What the certificate **itself** says, parsed once (§7).

    The RFC comes from the subject attribute, not from the filename: §7 makes
    download-ready require "the cert RFC matches the folder RFC", which is only a
    meaningful test if the two are read from different places. The window is the
    certificate's own, in aware UTC, so it can be compared against an injected
    clock rather than against the process's idea of today.
    """

    rfc: Rfc
    not_valid_before: datetime
    not_valid_after: datetime


def read_certificate(cer: bytes) -> CertificateFacts:
    """Parse a DER ``.cer`` into its RFC and validity window.

    A `.cer` that is not DER (a PEM file, an HTML error page, a truncated
    download) is a *present but useless* file: it raises
    ``SetupProblem.CERTIFICATE_UNREADABLE`` so the message can ask for the right
    bytes instead of claiming the file is missing.
    """
    try:
        certificate = x509.load_der_x509_certificate(cer)
    except ValueError as error:
        raise SetupError(
            "no se pudo leer el certificado .cer",
            problem=SetupProblem.CERTIFICATE_UNREADABLE,
            detail="se esperaba un certificado DER",
        ) from error
    not_before, not_after = _validity_window(certificate)
    return CertificateFacts(
        rfc=_rfc_of(certificate),
        not_valid_before=not_before,
        not_valid_after=not_after,
    )


def _validity_window(certificate: x509.Certificate) -> tuple[datetime, datetime]:
    """The certificate's own window as **aware UTC**, on every supported cryptography.

    ``not_valid_before_utc``/``not_valid_after_utc`` exist from cryptography 42 onwards; a
    frozen build may carry an older wheel, where the same facts are exposed as *naive*
    datetimes that cryptography documents as UTC. That is why the shipped application raised
    ``AttributeError: … has no attribute 'not_valid_before_utc'`` and both Configuration
    readiness and Download failed on a certificate they could read perfectly well.

    The fallback **normalizes, never guesses**: a naive value is interpreted as UTC (the
    library's own contract for the legacy properties) and anything already aware is
    converted to UTC. No exception is suppressed and no window is widened — a certificate
    that is expired stays expired on either API.
    """
    not_before = getattr(certificate, "not_valid_before_utc", None)
    not_after = getattr(certificate, "not_valid_after_utc", None)
    if isinstance(not_before, datetime) and isinstance(not_after, datetime):
        return _in_utc(not_before), _in_utc(not_after)
    return _in_utc(certificate.not_valid_before), _in_utc(certificate.not_valid_after)


def _in_utc(value: datetime) -> datetime:
    """One certificate timestamp as aware UTC — naive means UTC, per cryptography."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _rfc_of(certificate: x509.Certificate) -> Rfc:
    """The RFC the certificate declares, or a refusal — never a guess and never ``None``."""
    for attribute in certificate.subject.get_attributes_for_oid(_OID_RFC):
        try:
            return Rfc(str(attribute.value).split("/")[0])
        except ValueError as error:
            raise SetupError(
                "el certificado declara un RFC ilegible",
                problem=SetupProblem.RFC_MISMATCH,
                detail="atributo 2.5.4.45 ilegible",
            ) from error
    raise SetupError(
        "el certificado no declara RFC",
        problem=SetupProblem.RFC_MISMATCH,
        detail="atributo 2.5.4.45 ausente",
    )


class FielIdentity:
    """Implements domain.model.credentials.SigningIdentity structurally."""

    __slots__ = ("_certificate", "_private_key", "_cer_der")

    def __init__(
        self, certificate: x509.Certificate, private_key: RSAPrivateKey, cer_der: bytes
    ) -> None:
        self._certificate = certificate
        self._private_key = private_key
        self._cer_der = cer_der

    @property
    def rfc(self) -> str:
        for attr in self._certificate.subject.get_attributes_for_oid(_OID_RFC):
            return str(attr.value).split("/")[0].strip().upper()
        raise ValueError("RFC (OID 2.5.4.45) not present in certificate subject")

    @property
    def cer_base64(self) -> str:
        return base64.b64encode(self._cer_der).decode("ascii")

    def sign(self, data: bytes) -> bytes:
        return self._private_key.sign(data, padding.PKCS1v15(), hashes.SHA1())

    def __repr__(self) -> str:  # never leak key material
        return f"FielIdentity(rfc={self.rfc!r})"


class CryptographyFielLoader:
    """Implements application.ports.services.FielLoader — and proves the pair, not just the parse.

    ``load`` used to return an identity as soon as ``cryptography`` accepted the bytes. That
    accepts a key from *another* certificate: it opens with the right password and signs
    happily, and the only thing that reveals the mistake is SAT (or a manifest stamped with a
    taxpayer the signature does not belong to). So the pair is proven here, once, with the
    method the SAT itself uses: sign a fixed challenge with the private key and verify the
    signature with the certificate's own public key. Nothing leaves the object — the key never
    escapes ``FielIdentity`` — and a mismatch is a ``SetupProblem.PRIVATE_KEY_MISMATCH``
    rather than an ``INVALID_PASSWORD``, because the fix is a different file, not a different
    password.
    """

    #: The bytes signed to prove ownership. Constant and public: this is a check, not a protocol.
    CHALLENGE = b"sat-descarga-masiva: prueba de llave privada"

    def load(self, cer: bytes, key: bytes, password: str) -> FielIdentity:
        certificate = x509.load_der_x509_certificate(cer)
        private_key = load_der_private_key(key, password.encode("utf-8"))
        if not isinstance(private_key, RSAPrivateKey):
            raise ValueError("FIEL private key must be RSA")
        identity = FielIdentity(certificate, private_key, cer)
        _verify_pair(certificate, identity)
        return identity


def _verify_pair(certificate: x509.Certificate, identity: FielIdentity) -> None:
    """Raise ``PRIVATE_KEY_MISMATCH`` unless signing with the key verifies with the certificate."""
    public_key = certificate.public_key()
    if not isinstance(public_key, RSAPublicKey):
        # A SAT FIEL is RSA. Anything else is not a pair this application can sign with, and
        # saying so here keeps the check total instead of leaving a type the verification
        # below cannot express.
        raise SetupError(
            "el certificado no es una llave RSA",
            problem=SetupProblem.CERTIFICATE_UNREADABLE,
            detail="se esperaba una llave pública RSA",
        )
    try:
        public_key.verify(
            identity.sign(CryptographyFielLoader.CHALLENGE),
            CryptographyFielLoader.CHALLENGE,
            padding.PKCS1v15(),
            hashes.SHA1(),
        )
    except (ValueError, TypeError, InvalidSignature) as error:
        raise SetupError(
            "la llave privada no corresponde al certificado",
            problem=SetupProblem.PRIVATE_KEY_MISMATCH,
            detail="la firma de prueba no verifica con el certificado",
        ) from error
