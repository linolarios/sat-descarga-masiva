"""ClientFielResolver: turns a client **name** into a usable signing identity (§6, §7, §7a).

§7 states download-ready as a conjunction — ``.cer`` + ``.key`` + a password the
vault holds **and** the certificate RFC matching the folder RFC — so this adapter
does not "load credentials" and hope: it walks those facts in order and refuses
with the one that failed.

The order is a decision, not an accident. The certificate is read and its RFC and
validity window checked **before** the vault is asked for a password, so nobody is
prompted for a secret to fix a certificate that expired or belongs to another
taxpayer; both refusals are asserted against a vault double that fails if touched.

The path layout is not re-implemented here: ``infrastructure.client_layout`` builds
it (§7), and the application only ever sees a client name.

Nothing here decides what to do with the identity; it hands back a
``SigningIdentity`` or a ``SetupError`` that the presentation layer turns into copy.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sat_descarga_masiva.application.ports.services import Clock, CredentialVault, FielLoader
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.domain.model.credentials import SigningIdentity
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.client_layout import resolve_client, resolve_fiel_pair
from sat_descarga_masiva.infrastructure.credentials.fiel import CertificateFacts, read_certificate


class ClientFielResolver:
    """Implements application.ports.services.ClientFielResolver."""

    def __init__(
        self,
        *,
        data_root: Path,
        vault: CredentialVault,
        loader: FielLoader,
        clock: Clock,
    ) -> None:
        self._data_root = data_root
        self._vault = vault
        self._loader = loader
        self._clock = clock

    def resolve(self, client: str) -> SigningIdentity:
        paths = resolve_client(self._data_root, client)
        cer_path, key_path = resolve_fiel_pair(paths)

        cer = _read(
            cer_path, problem=SetupProblem.CERTIFICATE_UNREADABLE, what="el certificado .cer"
        )
        facts = read_certificate(cer)
        rfc = _matched_rfc(paths.root.name, facts)
        self._ensure_in_force(facts, rfc)

        password = self._password(rfc)
        key = _read(key_path, problem=SetupProblem.PRIVATE_KEY_UNREADABLE, what="la llave privada")
        identity = self._load(cer, key, password, rfc)

        if identity.rfc != rfc.value:
            # Belt and braces: the certificate and the loaded identity are parsed
            # separately, and a disagreement between them is exactly the mismatch
            # §7 forbids, so it is refused rather than settled in favour of one.
            raise SetupError(
                "el RFC de la FIEL no corresponde a la carpeta del cliente",
                problem=SetupProblem.RFC_MISMATCH,
                detail=f"carpeta: {rfc.value} · identidad: {identity.rfc}",
            )
        return identity

    def _ensure_in_force(self, facts: CertificateFacts, rfc: Rfc) -> None:
        """Both bounds are inclusive (RFC 5280), so the last instant still counts."""
        now = _as_utc(self._clock.now())
        if now < facts.not_valid_before:
            raise SetupError(
                "el certificado todavía no entra en vigor",
                problem=SetupProblem.CERTIFICATE_NOT_YET_VALID,
                detail=f"vigente desde: {facts.not_valid_before:%Y-%m-%d} · RFC: {rfc.value}",
            )
        if now > facts.not_valid_after:
            raise SetupError(
                "el certificado está vencido",
                problem=SetupProblem.CERTIFICATE_EXPIRED,
                detail=f"venció: {facts.not_valid_after:%Y-%m-%d} · RFC: {rfc.value}",
            )

    def _password(self, rfc: Rfc) -> str:
        password = self._vault.get(rfc)
        if password is None:
            raise SetupError(
                "el llavero no tiene la contraseña de la FIEL",
                problem=SetupProblem.MISSING_PASSWORD,
                detail=f"RFC: {rfc.value}",
            )
        return password

    def _load(self, cer: bytes, key: bytes, password: str, rfc: Rfc) -> SigningIdentity:
        try:
            return self._loader.load(cer, key, password)
        except (ValueError, TypeError) as error:
            # `cryptography` raises the same kinds of error for "wrong password"
            # and "this is not a key" and cannot reliably tell them apart, so both
            # mean "the key did not open" — never "the key file is missing".
            raise SetupError(
                "la contraseña no abre la llave privada",
                problem=SetupProblem.INVALID_PASSWORD,
                detail=f"RFC: {rfc.value}",
            ) from error


def _matched_rfc(folder_name: str, facts: CertificateFacts) -> Rfc:
    """The folder's RFC, which the certificate must agree with (§7)."""
    try:
        expected = Rfc(folder_name)
    except ValueError as error:
        raise SetupError(
            "la carpeta del cliente no se llama como su RFC",
            problem=SetupProblem.RFC_MISMATCH,
            detail=f"carpeta: {folder_name}",
        ) from error
    if facts.rfc != expected:
        raise SetupError(
            "el RFC del certificado no corresponde a la carpeta del cliente",
            problem=SetupProblem.RFC_MISMATCH,
            detail=f"carpeta: {expected.value} · certificado: {facts.rfc.value}",
        )
    return expected


def _read(path: Path, *, problem: SetupProblem, what: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        raise SetupError(
            f"no se pudo leer {what}",
            problem=problem,
            detail=f"archivo: {path.name}",
        ) from error


def _as_utc(moment: datetime) -> datetime:
    """A naive instant from an injected clock is read as UTC, so the comparison is total."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
