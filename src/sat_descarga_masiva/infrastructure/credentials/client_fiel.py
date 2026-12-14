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

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sat_descarga_masiva.application.ports.services import Clock, CredentialVault, FielLoader
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.domain.model.credentials import SigningIdentity
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.client_layout import resolve_client, resolve_fiel_pair
from sat_descarga_masiva.infrastructure.credentials.fiel import CertificateFacts, read_certificate

__all__ = [
    "ClientFielResolver",
    "ResolvedFiel",
    "as_utc",
    "ensure_in_force",
    "matched_rfc",
]


@dataclass(frozen=True, repr=False)
class ResolvedFiel:
    """Validated FIEL material plus the identity, for one run's composition (§6, §7).

    A SAT session needs two representations of the same FIEL: our opaque
    ``SigningIdentity`` and satcfdi's own ``Signer``, which must be built from the
    certificate, the key and the password. Handing those bytes back from the
    resolver is what keeps the *second* consumer from reading the files and asking
    the keyring again — one resolution, one vault read, two signing objects.

    It is **infrastructure-only**, lives for the length of one composition, and is
    never stored, logged or serialised. ``repr=False`` gives it the default
    ``object`` repr, so no field printer can put the password or the key bytes into
    a traceback, a log line or a failing assertion.
    """

    identity: SigningIdentity
    certificate: bytes
    private_key: bytes
    password: str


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
        return self.resolve_material(client).identity

    def resolve_material(self, client: str) -> ResolvedFiel:
        """Resolve once and hand back everything a SAT session needs (§7).

        The preflight order is preserved: the client folder, the pair, the
        certificate's own RFC and window, then the vault, then the key. An expired
        or foreign certificate is refused before a password is ever requested.
        """
        paths = resolve_client(self._data_root, client)
        cer_path, key_path = resolve_fiel_pair(paths)

        cer = _read(
            cer_path, problem=SetupProblem.CERTIFICATE_UNREADABLE, what="el certificado .cer"
        )
        facts = read_certificate(cer)
        rfc = matched_rfc(paths.root.name, facts)
        ensure_in_force(facts, rfc, now=as_utc(self._clock.now()))

        password = self._password(rfc, paths.identity)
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
        return ResolvedFiel(identity=identity, certificate=cer, private_key=key, password=password)

    def _password(self, rfc: Rfc, identity: Path) -> str:
        """The FIEL password: the keyring's, else the client's own ``<RFC>.clave.txt``.

        The file is the convention this application already documents for a scripted run
        (``cli.descargar`` reads exactly ``identidad/<RFC>.clave.txt``), and an installation
        that ships one next to its ``.key`` expects a run to use it. Asking a person to type
        a password that is already on disk — or refusing with ``missing_password`` — was the
        desktop ignoring a supported source.

        Only the line endings are stripped: a FIEL password may legitimately begin or end
        with a space, and ``strip()`` would silently hand a wrong secret to the key. The value
        is never logged, never returned to a surface and never written back; the ``.clave.txt``
        is read-only here.
        """
        password = self._vault.get(rfc)
        if password is not None:
            return password
        clue = _clue_file(identity, rfc)
        if clue is not None:
            try:
                from_file = clue.read_text(encoding="utf-8").rstrip("\r\n")
            except (OSError, UnicodeDecodeError) as error:
                raise SetupError(
                    "no se pudo leer el archivo de contraseña de la FIEL",
                    problem=SetupProblem.MISSING_PASSWORD,
                    detail=f"ilegible: {clue.name}",
                ) from error
            if from_file:
                return from_file
            raise SetupError(
                "el archivo de contraseña de la FIEL está vacío",
                problem=SetupProblem.MISSING_PASSWORD,
                detail=f"vacío: {clue.name}",
            )
        raise SetupError(
            "el llavero no tiene la contraseña de la FIEL",
            problem=SetupProblem.MISSING_PASSWORD,
            detail=f"RFC: {rfc.value}",
        )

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


def matched_rfc(folder_name: str, facts: CertificateFacts) -> Rfc:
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


def ensure_in_force(facts: CertificateFacts, rfc: Rfc, *, now: datetime) -> None:
    """§7's validity window: both bounds are inclusive (RFC 5280), so the last instant counts.

    Public because a readiness probe has to answer the *same* question without opening a key:
    two implementations of "is this certificate in force" would eventually disagree, and the
    one a person sees first is the ``[V]`` screen.
    """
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


def _read(path: Path, *, problem: SetupProblem, what: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        raise SetupError(
            f"no se pudo leer {what}",
            problem=problem,
            detail=f"archivo: {path.name}",
        ) from error


def _clue_file(identity: Path, rfc: Rfc) -> Path | None:
    """The client's own password file, when it is there — the documented convention first.

    ``<RFC>.clave.txt`` is the name ``cli.descargar`` reads and the one this application
    documents. An installation may hold it under another name (``<RFC>.txt``, ``clave.txt``),
    so the search widens **inside the same ``identidad/`` folder** and only to files whose
    name says they are a password: it never leaves the taxpayer's folder and never guesses by
    content, so one client's password can never be read for another.
    """
    exact = identity / f"{rfc.value}.clave.txt"
    try:
        if exact.is_file():
            return exact
        candidates = sorted(
            path
            for path in identity.glob("*.txt")
            if path.is_file()
            and (
                path.stem.casefold() == rfc.value.casefold()
                or "clave" in path.name.casefold()
                or "password" in path.name.casefold()
                or "contrasena" in path.name.casefold()
                or "contraseña" in path.name.casefold()
            )
        )
    except OSError:
        return None
    return candidates[0] if candidates else None


def as_utc(moment: datetime) -> datetime:
    """A naive instant from an injected clock is read as UTC, so the comparison is total."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
