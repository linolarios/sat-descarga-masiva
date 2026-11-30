"""FIEL loading (infrastructure). FielIdentity is repr-safe and keeps the key internal."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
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
    return CertificateFacts(
        rfc=_rfc_of(certificate),
        not_valid_before=certificate.not_valid_before_utc,
        not_valid_after=certificate.not_valid_after_utc,
    )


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
    """Implements application.ports.services.FielLoader."""

    def load(self, cer: bytes, key: bytes, password: str) -> FielIdentity:
        certificate = x509.load_der_x509_certificate(cer)
        private_key = load_der_private_key(key, password.encode("utf-8"))
        if not isinstance(private_key, RSAPrivateKey):
            raise ValueError("FIEL private key must be RSA")
        return FielIdentity(certificate, private_key, cer)
